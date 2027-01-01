"""Ephemeral run-once concurrent swarm crawler CLI for GitHub Actions & local runs."""

import argparse
import copy
import json
import sys
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import select

from . import (
    bandit_poller,
    db,
    dedup,
    dynamic_sources,
    net_guard,
    teletalk_harvester,
    vector_rag,
    worker,
)
from .db import Session, Source, now

VALID_GROUPS = ("bd", "ats", "teletalk", "remote", "liveness", "all")
FAIL_RETIRE_THRESHOLD = 10


def _parse_groups(raw: str) -> set[str]:
    parts = [p.strip().lower() for p in (raw or "all").split(",") if p.strip()]
    if not parts:
        raise ValueError("At least one crawler group is required.")
    bad = [p for p in parts if p not in VALID_GROUPS]
    if bad:
        raise ValueError(
            f"Unknown group(s): {', '.join(bad)}. Valid: {', '.join(VALID_GROUPS)}."
        )
    return set(parts)


def _source_in_groups(src_snap: dict, groups: set[str]) -> bool:
    if "all" in groups:
        return True
    kind = (src_snap.get("kind") or "").strip().lower()
    cfg = src_snap.get("config") if isinstance(src_snap.get("config"), dict) else {}
    provider = str(cfg.get("provider") or "").strip().lower()
    url = (src_snap.get("url") or "").lower()

    if "ats" in groups and (
        (kind == "ats" and provider != "json_feed") or kind == "html_jsonld"
    ):
        return True
    if "remote" in groups and (
        kind in ("rss", "json_feed", "telegram_channel", "ai_page", "sitemap")
        or (kind == "ats" and provider == "json_feed")
    ):
        return True
    return "teletalk" in groups and "teletalk.com.bd" in url


def _fetch_snapshot(snap: dict) -> dict:
    """Fetch a single source snapshot outside any DB session or transaction."""
    cfg_copy = copy.deepcopy(snap["config"])
    payload = {
        "name": snap["name"],
        "kind": snap["kind"],
        "url": snap["url"],
        "sector": snap["sector"],
        "config": cfg_copy,
    }
    rows: list[dict] = []
    error: str | None = None
    failed = False
    not_modified = False
    fetch_meta: dict = {}

    try:
        with net_guard.new_safe_client(
            timeout=12.0, user_agent="JobWatchBD/0.3 (swarm crawler)"
        ) as client:
            fetched, warnings = dynamic_sources.fetch_custom_source(client, payload)
        fetch_meta = cfg_copy.pop("_fetch_meta", {}) or {}
        not_modified = bool(fetch_meta.get("not_modified"))
        rows = list(fetched or [])
        if not_modified:
            error = None
        elif not rows and warnings:
            error = str(warnings[0])[:180]
        elif not rows:
            error = "No readable vacancies"
    except Exception as exc:  # noqa: BLE001 - isolate failing board without printing secrets
        cfg_copy.pop("_fetch_meta", None)
        error = type(exc).__name__
        failed = True

    return {
        "name": snap["name"],
        "kind": snap["kind"],
        "interval_min": snap["interval_min"],
        "cfg_copy": cfg_copy,
        "rows": rows,
        "error": error,
        "failed": failed,
        "not_modified": not_modified,
        "fetch_meta": fetch_meta,
    }


def run_crawl(
    *,
    group: str = "all",
    max_boards: int = 40,
    workers: int = 6,
    sync_catalog: bool = True,
    teletalk_max_hosts: int = 25,
    liveness_max_urls: int = 60,
) -> dict:
    """Execute one bounded run-once crawl pass across selected groups and exit."""
    groups = _parse_groups(group)
    cap_boards = max(1, min(200, int(max_boards or 40)))
    max_workers = min(8, max(1, int(workers or 6)))

    db.init()
    catalog_added = dynamic_sources.sync_board_catalog() if sync_catalog else 0

    all_new_ids: list[str] = []
    boards_checked = 0
    boards_failed = 0
    boards_not_modified = 0
    jobs_ingested = 0
    jobs_merged = 0
    retired: list[str] = []

    if groups & {"ats", "remote", "all", "teletalk"}:
        # Phase A (short read): snapshot enabled custom sources
        with Session() as rdb:
            custom_rows = list(
                rdb.scalars(
                    select(Source).where(
                        Source.custom.is_(True), Source.enabled.is_(True)
                    )
                )
            )
            snapshots = [
                {
                    "name": src.name,
                    "kind": src.kind or "ai_page",
                    "url": src.url or "",
                    "sector": src.sector or "private",
                    "interval_min": int(src.interval_min or 60),
                    "checked": src.checked,
                    "config": copy.deepcopy(
                        src.config if isinstance(src.config, dict) else {}
                    ),
                }
                for src in custom_rows
            ]

        selected = [s for s in snapshots if _source_in_groups(s, groups)]
        due = bandit_poller.sort_due_sources(selected, limit=cap_boards)

        # Phase B (no DB sessions in worker threads): concurrent network crawl
        results: list[dict] = []
        if due:
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                results = list(pool.map(_fetch_snapshot, due))

        # Phase C (short write tx per board on main thread)
        for res in results:
            boards_checked += 1
            if res["failed"]:
                boards_failed += 1
            if res["not_modified"]:
                boards_not_modified += 1
            src_new_ids: list[str] = []
            with Session.begin() as wdb:
                for crow in res["rows"]:
                    job, is_new, was_merged = dedup.upsert_canonical_job(wdb, crow)
                    if job and is_new:
                        src_new_ids.append(job.id)
                        jobs_ingested += 1
                    elif job and was_merged:
                        jobs_merged += 1

                row_src = wdb.get(Source, res["name"])
                if row_src is not None:
                    ts = now()
                    cfg_copy = res["cfg_copy"]

                    row_src.checked = ts
                    row_src.error = res["error"]
                    if not res["not_modified"] and (not res["failed"] or res["rows"]):
                        row_src.count = len({r["id"] for r in res["rows"]})
                    if not res["failed"] and (not res["error"] or res["not_modified"]):
                        row_src.success = ts

                    fast = bandit_poller.is_fast_source(res["kind"], cfg_copy)
                    base_interval = max(
                        3 if fast else 15, int(res["interval_min"] or 60)
                    )
                    meta = res["fetch_meta"]
                    updated_cfg = bandit_poller.record_outcome(
                        cfg_copy,
                        new_jobs=len(src_new_ids),
                        base_interval_min=base_interval,
                        etag=meta.get("etag"),
                        last_modified=meta.get("last_modified"),
                        not_modified=res["not_modified"],
                        current_ts=ts,
                        fast=fast,
                        failed=res["failed"],
                    )
                    if updated_cfg["_bandit"]["_fail_streak"] >= FAIL_RETIRE_THRESHOLD:
                        row_src.enabled = False
                        retired.append(res["name"])
                    row_src.config = updated_cfg
            all_new_ids.extend(src_new_ids)

    bd_fast_ingested = 0
    if "bd" in groups:
        bd_ids = worker.sync_fast_builtins(include_sectors=True)
        bd_fast_ingested = len(bd_ids)
        all_new_ids.extend(bd_ids)
        jobs_ingested += bd_fast_ingested

    teletalk_summary: dict | None = None
    if "teletalk" in groups or "all" in groups:
        teletalk_summary = teletalk_harvester.harvest_teletalk(
            max_hosts=teletalk_max_hosts
        )
        tt_new = teletalk_summary.get("new_ids") or []
        all_new_ids.extend(tt_new)
        jobs_ingested += int(teletalk_summary.get("ingested") or 0)
        jobs_merged += int(teletalk_summary.get("merged") or 0)

    liveness_summary: dict | None = None
    pruned_summary: dict | None = None
    if "liveness" in groups or "all" in groups:
        try:
            from . import liveness

            liveness_summary = liveness.check_open_jobs(max_urls=liveness_max_urls)
        except (ImportError, AttributeError):
            liveness_summary = {"skipped": "liveness_module_unavailable"}
        pruned_summary = worker.prune_stale_data()

    matched_ran = False
    reverse_alerted = 0
    backfill_summary: dict | None = None
    if all_new_ids:
        worker.match_all()
        matched_ran = True
        if vector_rag.embeddings_url():
            reverse_alerted = vector_rag.reverse_match_many(all_new_ids)

    if vector_rag.embeddings_url():
        backfill_summary = vector_rag.backfill_open_jobs(batch_size=25, max_jobs=60)

    summary: dict = {
        "ok": True,
        "groups": sorted(groups),
        "catalog_added": catalog_added,
        "boards_checked": boards_checked,
        "boards_failed": boards_failed,
        "boards_not_modified": boards_not_modified,
        "jobs_ingested": jobs_ingested,
        "jobs_merged": jobs_merged,
        "new_ids_count": len(all_new_ids),
        "retired_boards": retired,
        "bd_fast_ingested": bd_fast_ingested,
        "matched_ran": matched_ran,
        "reverse_alerted": reverse_alerted,
    }
    if teletalk_summary is not None:
        summary["teletalk"] = {
            "discovered": teletalk_summary.get("discovered", 0),
            "probed": teletalk_summary.get("probed", 0),
            "ingested": teletalk_summary.get("ingested", 0),
            "merged": teletalk_summary.get("merged", 0),
        }
    if liveness_summary is not None:
        summary["liveness"] = liveness_summary
    if pruned_summary is not None:
        summary["pruned"] = pruned_summary
    if backfill_summary is not None:
        summary["vector_backfill"] = backfill_summary
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="JobWatch BD run-once concurrent swarm crawler."
    )
    parser.add_argument(
        "--group",
        default="all",
        help="Group or comma-separated groups: ats, teletalk, remote, liveness, all.",
    )
    parser.add_argument(
        "--max-boards",
        type=int,
        default=40,
        help="Maximum due boards to crawl in this run (default: 40).",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=6,
        help="Concurrent HTTP worker threads, capped at 8 (default: 6).",
    )
    args = parser.parse_args(argv)
    try:
        summary = run_crawl(
            group=args.group,
            max_boards=args.max_boards,
            workers=args.workers,
        )
    except ValueError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 2
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
