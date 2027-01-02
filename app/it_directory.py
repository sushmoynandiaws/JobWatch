"""Incremental public Bangladesh IT directory. No database session spans network work."""

import csv
import hashlib
import io
import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
from sqlalchemy import func, select

from . import crawl, dedup, it_careers, net_guard
from .db import ITCompany, ITDirectoryState, Session, Source, now

SEED = Path(__file__).with_name("it_companies.csv")
BASIS = "https://basis.org.bd"
MEMBER = re.compile(r"(?:GE-)?\d{2}-\d{2}-\d{3,4}")
DAY = 86400
log = logging.getLogger("jobwatch.it_directory")


def _directory_get(client, path):
    final, body, _ = net_guard.safe_fetch(
        client,
        BASIS + path,
        allowed_types=("application/json",),
        max_bytes=1_000_000,
        host_spacing=1,
        timeout=12,
    )
    if not final.startswith(BASIS + "/"):
        raise ValueError("Unexpected directory redirect")
    return json.loads(body)


def basis_page(client, page):
    payload = _directory_get(client, f"/get-member-list?page={page}")
    meta = payload["meta"]
    if int(meta["current_page"]) != page or not payload["data"]:
        raise ValueError("Invalid BASIS page")
    members = {}
    for row in payload["data"]:
        key = str(row.get("membership_no") or "")
        name = " ".join(str(row.get("company_name") or "").split())[:180]
        if MEMBER.fullmatch(key) and name:
            members[key] = name
    if not members:
        raise ValueError("Empty directory page")
    return members, 1 if page >= int(meta["last_page"]) else page + 1


def website(client, key):
    if not MEMBER.fullmatch(key):
        return ""
    member = _directory_get(client, "/get-company-profile/" + key)["member"]
    if member.get("membership_no") != key:
        raise ValueError("Unexpected member")
    # Never persist contact details or the full member response.
    return it_careers.clean_url(member.get("website"))


def board_key(link):
    board = it_careers.ats(link)
    if board:
        return f"{board['provider']}:{board['board']}".casefold()
    return dedup.canonical_url(link)


def register(db, employers):
    """Do not re-enable paused sources or replace hand-configured ATS filters."""
    entries = {}
    for company in employers:
        for url in company.boards or ():
            url = it_careers.clean_url(url)
            if url:
                entries.setdefault(board_key(url), (company, url))
    if not entries:
        return 0
    # Check only the submitted URLs and the small pre-existing non-directory catalog.
    urls = [url for _, url in entries.values()]
    existing = db.scalars(
        select(Source.url).where((Source.kind != "career") | Source.url.in_(urls))
    )
    known = {board_key(url) for url in existing if url}
    rows = []
    for key, (company, url) in entries.items():
        if key in known:
            continue
        board = it_careers.ats(url)
        config = dict(board["config"]) if board else {}
        config.update(org=company.name, _company=company.id)
        if board:
            config.update(
                location_filter="bangladesh,dhaka,sylhet,chattogram,chittagong,khulna,rajshahi,bd",
                max_age_days=90,
            )
        # Stable across employer renames and alternate links to the same board.
        label = "IT · " + hashlib.sha256(key.encode()).hexdigest()[:16]
        rows.append(
            {
                "name": label,
                "kind": "career",
                "url": url,
                "config": config,
                "enabled": True,
                "custom": True,
                "created_by": "it_directory",
                "sector": "private",
                "interval_min": 120,
            }
        )
    if not rows:
        return 0
    if db.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    statement = (
        insert(Source).values(rows).on_conflict_do_nothing(index_elements=["name"])
    )
    return db.execute(statement).rowcount


def bootstrap(path=SEED):
    """Read compact public facts once per seed version, never overwriting live discoveries."""
    data = path.read_bytes()
    version = hashlib.sha256(data).hexdigest()
    with Session.begin() as db:
        state = db.get(ITDirectoryState, "basis")
        if not state:
            state = ITDirectoryState(id="basis")
            db.add(state)
        if state.seed == version:
            return 0
        known = {c.id: c for c in db.scalars(select(ITCompany))}
        boards = []
        for item in csv.DictReader(io.StringIO(data.decode("utf-8-sig"))):
            key = item["id"]
            site = it_careers.clean_url(item["website"])
            links = [
                link
                for raw in item["careers"].split(" ")
                if (link := it_careers.clean_url(raw))
            ]
            company = known.get(key)
            if not company:
                company = ITCompany(
                    id=key, name=item["name"], website=site, boards=links
                )
                company.status = "linked" if links else "pending"
                company.next_check = now() + 7 * DAY if links else 0
                db.add(company)
                known[key] = company
            elif links:
                company.boards = list(dict.fromkeys((company.boards or []) + links))
                company.status = "linked"
            if not company.website and site:
                company.website = site
            if links:
                boards.append(company)
        state.seed = version
        return register(db, boards)


def _refresh_members(client, page_count):
    ts = now()
    with Session() as db:
        state = db.get(ITDirectoryState, "basis")
        if state.next_check > ts:
            return 0
        page = state.page
    added = 0
    for _ in range(page_count):
        members, following = basis_page(client, page)
        with Session.begin() as db:
            known = {
                c.id: c
                for c in db.scalars(select(ITCompany).where(ITCompany.id.in_(members)))
            }
            for key, name in members.items():
                if key in known:
                    known[key].name = name
                else:
                    db.add(ITCompany(id=key, name=name))
                    added += 1
            state = db.get(ITDirectoryState, "basis")
            state.page = following
            if following == 1:
                state.next_check = ts + DAY
        page = following
        if following == 1:
            break
    return added


def _scan_home(company):
    try:
        with net_guard.new_safe_client() as client:
            url = company.website
            if not url:
                return [], "no_website"
            if it_careers.ats(url):
                return [url], "linked"
            final, body, _, _, _ = it_careers.fetch_page(client, url)
            if it_careers.ats(final):
                return [final], "linked"
            if not it_careers.same_site(url, final):
                return [], "redirect_review"
            links = it_careers.discover(body.decode("utf8", "replace"), final)
            return links, "linked" if links else "no_link_found"
    except httpx.HTTPStatusError as exc:
        return [], f"http_{exc.response.status_code}"
    except PermissionError:
        return [], "robots_denied"
    except (ValueError, httpx.HTTPError, OSError, RecursionError) as exc:
        return [], type(exc).__name__


def refresh(*, limit=32, pages=3, workers=6):
    """Bounded progress, including retries. A failed directory does not stop healthy boards."""
    ts = now()
    added = 0
    with Session() as db:
        batch = list(
            db.scalars(
                select(ITCompany)
                .where(ITCompany.next_check <= ts)
                .order_by(ITCompany.next_check, ITCompany.id)
                .limit(limit)
            )
        )
    failed = set()
    with net_guard.new_safe_client() as client:
        try:
            added = _refresh_members(client, pages)
            for c in batch:
                if MEMBER.fullmatch(c.id) and (not c.website or c.checked):
                    try:
                        site = website(client, c.id)
                        if site:
                            c.website = site
                    except (ValueError, KeyError, TypeError, httpx.HTTPError) as exc:
                        failed.add(c.id)
                        if isinstance(
                            exc, httpx.HTTPStatusError
                        ) and exc.response.status_code in (403, 429, 503):
                            raise
        except (KeyError, TypeError, ValueError, httpx.HTTPError) as exc:
            log.warning("Directory refresh paused: %s", type(exc).__name__)
            failed.update(c.id for c in batch if not c.website)
    probe = [c for c in batch if c.id not in failed]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        found = dict(zip((c.id for c in probe), pool.map(_scan_home, probe)))
    with Session.begin() as db:
        # Admin links may have changed while the network requests were in flight.
        current = {
            row.id: row
            for row in db.scalars(
                select(ITCompany)
                .where(ITCompany.id.in_([c.id for c in batch]))
                .with_for_update()
            )
        }
        for snapshot in batch:
            c = current[snapshot.id]
            c.website = snapshot.website
            links, status = found.get(c.id, ([], "profile_retry"))
            c.status, c.checked = status, ts
            c.boards = list(dict.fromkeys((c.boards or []) + links))[:12]
            delay = (
                7 * DAY
                if status == "linked"
                else 2 * DAY
                if status in ("no_link_found", "no_website")
                else 12 * 3600
            )
            c.next_check = ts + delay
        registered = register(db, current.values())
    return {
        "new_members": added,
        "checked": len(batch),
        "registered": registered,
        "retry": sum(
            c.status not in {"linked", "no_link_found", "no_website"}
            for c in current.values()
        ),
    }


def register_embedded(results):
    names = [r["name"] for r in results if not r["error"]]
    if not names:
        return 0
    with Session.begin() as db:
        updates = {}
        for config in db.scalars(select(Source.config).where(Source.name.in_(names))):
            if config.get("_company") and config.get("linked_ats"):
                updates.setdefault(config["_company"], set()).update(
                    config["linked_ats"]
                )
        if not updates:
            return 0
        companies = list(
            db.scalars(
                select(ITCompany).where(ITCompany.id.in_(updates)).with_for_update()
            )
        )
        for c in companies:
            c.boards = list(dict.fromkeys((c.boards or []) + sorted(updates[c.id])))[
                :12
            ]
        return register(db, companies)


def run(*, limit=64, workers=6):
    from . import worker

    seed = bootstrap()
    stats = refresh(limit=min(limit, 32), workers=workers)
    results = crawl.run(custom=True, careers=True, limit=limit, workers=workers)
    embedded = register_embedded(results)
    ids = worker._process_new(results)
    with Session() as db:
        companies = db.scalar(select(func.count()).select_from(ITCompany))
    return {
        "companies": companies,
        "seeded": seed,
        "discovery": stats,
        "embedded": embedded,
        "boards_checked": len(results),
        "board_errors": sum(bool(r["error"]) for r in results),
        "new_jobs": len(ids),
    }


if __name__ == "__main__":
    from . import db, dynamic_sources

    db.init()
    dynamic_sources.sync_board_catalog()
    print(json.dumps(run()))
