"""Pluggable open-web Search API adapters with shared TTL cache and daily budget guard."""

import hashlib
import os
from datetime import datetime, time
from urllib.parse import urlsplit

import httpx
from sqlalchemy import func, select

from .db import SearchCache, Session, now
from .sources import DH

SUPPORTED_PROVIDERS = ("serper", "tavily", "brave", "google_cse")


class BudgetExceeded(RuntimeError):
    """Server-wide daily search API quota has been reached."""


class SearchNotConfigured(RuntimeError):
    """Search provider environment variables are not configured."""


def dhaka_day_start() -> int:
    d = datetime.now(DH).date()
    return int(datetime.combine(d, time(0, 0), DH).timestamp())


def daily_budget() -> int:
    try:
        return max(0, int(os.getenv("SEARCH_DAILY_BUDGET", "100")))
    except ValueError:
        return 100


def cache_ttl() -> int:
    try:
        return max(300, int(os.getenv("SEARCH_CACHE_TTL", "21600")))
    except ValueError:
        return 21600


def configured() -> tuple[bool, str]:
    provider = (os.getenv("SEARCH_PROVIDER") or "off").strip().lower()
    if provider == "off" or provider not in SUPPORTED_PROVIDERS:
        return False, "off"
    key = (os.getenv("SEARCH_API_KEY") or "").strip()
    if not key:
        return False, provider
    if provider == "google_cse" and not (os.getenv("GOOGLE_CSE_ID") or "").strip():
        return False, provider
    return True, provider


def queries_today(db) -> int:
    start = dhaka_day_start()
    count = db.scalar(
        select(func.count(SearchCache.query_hash)).where(
            SearchCache.fetched_at >= start
        )
    )
    return int(count or 0)


def query_hash(provider: str, query: str, num: int, recency_days: int) -> str:
    norm = " ".join(query.split()).casefold()
    raw = f"{provider}|{norm}|{num}|{recency_days}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _normalize_hits(raw_items: list[dict]) -> list[dict]:
    cleaned = []
    seen = set()
    for item in raw_items:
        url = str(item.get("url") or "").strip()
        if not url:
            continue
        parts = urlsplit(url)
        if parts.scheme.lower() != "https" or not parts.hostname:
            continue
        if url in seen:
            continue
        seen.add(url)
        cleaned.append(
            {
                "title": " ".join(str(item.get("title") or "").split())[:240],
                "url": url[:2000],
                "snippet": " ".join(str(item.get("snippet") or "").split())[:600],
                "published": str(item.get("published") or "")[:64],
            }
        )
    return cleaned


def _call_upstream(
    provider: str, query: str, num: int, recency_days: int
) -> list[dict]:
    key = os.environ["SEARCH_API_KEY"].strip()
    num = max(1, min(num, 10))
    if provider == "serper":
        tbs = (
            f"qdr:d{recency_days}"
            if recency_days <= 14
            else ("qdr:m" if recency_days <= 45 else "qdr:y")
        )
        resp = httpx.post(
            "https://google.serper.dev/search",
            headers={"X-API-KEY": key, "Content-Type": "application/json"},
            json={"q": query, "gl": "bd", "hl": "en", "num": num, "tbs": tbs},
            timeout=15,
            follow_redirects=False,
        )
        resp.raise_for_status()
        data = resp.json()
        return _normalize_hits(
            [
                {
                    "title": item.get("title", ""),
                    "url": item.get("link", ""),
                    "snippet": item.get("snippet", ""),
                    "published": item.get("date", ""),
                }
                for item in data.get("organic", [])
            ]
        )

    if provider == "tavily":
        resp = httpx.post(
            "https://api.tavily.com/search",
            json={
                "api_key": key,
                "query": query,
                "max_results": num,
                "days": recency_days,
                "search_depth": "basic",
            },
            timeout=15,
            follow_redirects=False,
        )
        resp.raise_for_status()
        data = resp.json()
        return _normalize_hits(
            [
                {
                    "title": item.get("title", ""),
                    "url": item.get("url", ""),
                    "snippet": item.get("content", ""),
                    "published": item.get("published_date", ""),
                }
                for item in data.get("results", [])
            ]
        )

    if provider == "brave":
        freshness = "pw" if recency_days <= 7 else "pm"
        resp = httpx.get(
            "https://api.search.brave.com/res/v1/web/search",
            headers={"X-Subscription-Token": key, "Accept": "application/json"},
            params={"q": query, "count": num, "freshness": freshness},
            timeout=15,
            follow_redirects=False,
        )
        resp.raise_for_status()
        data = resp.json()
        return _normalize_hits(
            [
                {
                    "title": item.get("title", ""),
                    "url": item.get("url", ""),
                    "snippet": item.get("description", ""),
                    "published": item.get("age", ""),
                }
                for item in data.get("web", {}).get("results", [])
            ]
        )

    if provider == "google_cse":
        cse_id = os.environ["GOOGLE_CSE_ID"].strip()
        resp = httpx.get(
            "https://www.googleapis.com/customsearch/v1",
            params={
                "key": key,
                "cx": cse_id,
                "q": query,
                "num": num,
                "dateRestrict": f"d{max(1, recency_days)}",
            },
            timeout=15,
            follow_redirects=False,
        )
        resp.raise_for_status()
        data = resp.json()
        return _normalize_hits(
            [
                {
                    "title": item.get("title", ""),
                    "url": item.get("link", ""),
                    "snippet": item.get("snippet", ""),
                    "published": "",
                }
                for item in data.get("items", [])
            ]
        )

    raise SearchNotConfigured(f"Unsupported search provider: {provider}")


def search(
    db, query: str, *, num: int = 8, recency_days: int = 14
) -> tuple[list[dict], bool]:
    """Query the shared SearchCache first, then call the configured Search API under budget.

    When `db` is None, uses short dedicated read/write sessions so no SQLite write lock
    is held during the upstream HTTP search request.
    """
    ok, provider = configured()
    if not ok:
        raise SearchNotConfigured("Search provider is not configured.")
    cleaned = " ".join((query or "").split())[:300]
    if not cleaned:
        return [], True

    qh = query_hash(provider, cleaned, num, recency_days)
    ts = now()
    budget = daily_budget()

    if db is None:
        with Session() as rdb:
            cached = rdb.get(SearchCache, qh)
            if cached and cached.expires_at > ts:
                return list(cached.results or []), True
            if queries_today(rdb) >= budget:
                raise BudgetExceeded(f"Global daily search budget ({budget}) reached.")
        hits = _call_upstream(provider, cleaned, num, recency_days)
        ts_done = now()
        expires = ts_done + cache_ttl()
        with Session.begin() as wdb:
            cached = wdb.get(SearchCache, qh)
            if cached:
                cached.provider = provider
                cached.query_text = cleaned
                cached.results = hits
                cached.fetched_at = ts_done
                cached.expires_at = expires
            else:
                wdb.add(
                    SearchCache(
                        query_hash=qh,
                        provider=provider,
                        query_text=cleaned,
                        results=hits,
                        fetched_at=ts_done,
                        expires_at=expires,
                    )
                )
        return hits, False

    cached = db.get(SearchCache, qh)
    if cached and cached.expires_at > ts:
        return list(cached.results or []), True

    if queries_today(db) >= budget:
        raise BudgetExceeded(f"Global daily search budget ({budget}) reached.")

    hits = _call_upstream(provider, cleaned, num, recency_days)
    expires = ts + cache_ttl()
    if cached:
        cached.provider = provider
        cached.query_text = cleaned
        cached.results = hits
        cached.fetched_at = ts
        cached.expires_at = expires
    else:
        db.add(
            SearchCache(
                query_hash=qh,
                provider=provider,
                query_text=cleaned,
                results=hits,
                fetched_at=ts,
                expires_at=expires,
            )
        )
    db.flush()
    return hits, False
