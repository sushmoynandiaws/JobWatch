"""Pluggable multi-provider open-web Search API router (Exa, Serper, Tavily, Brave, Google CSE)
with shared TTL cache, automatic failover, and global daily budget guard."""

import hashlib
import logging
import os
from datetime import UTC, datetime, time, timedelta
from urllib.parse import urlsplit

import httpx
from sqlalchemy import func, select

from .db import SearchCache, Session, now
from .sources import DH

log = logging.getLogger("jobwatch.search")

_ORIG_HTTPX_POST = httpx.post
_ORIG_HTTPX_GET = httpx.get

SUPPORTED_PROVIDERS = ("exa", "serper", "tavily", "brave", "google_cse")

_PROVIDER_KEY_ENV = {
    "exa": "EXA_API_KEY",
    "serper": "SERPER_API_KEY",
    "tavily": "TAVILY_API_KEY",
    "brave": "BRAVE_API_KEY",
    "google_cse": "GOOGLE_CSE_API_KEY",
}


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


def _provider_api_key(provider: str) -> str:
    specific = (os.getenv(_PROVIDER_KEY_ENV.get(provider, "")) or "").strip()
    if specific:
        return specific
    # Backward compatibility: allow SEARCH_API_KEY for a single configured provider
    primary = (os.getenv("SEARCH_PROVIDER") or "off").strip().lower()
    listed = [
        p.strip().lower()
        for p in (os.getenv("SEARCH_PROVIDERS") or "").split(",")
        if p.strip()
    ]
    generic = (os.getenv("SEARCH_API_KEY") or "").strip()
    if generic and (
        primary == provider or not listed or (len(listed) == 1 and listed[0] == provider)
    ):
        return generic
    return ""


def _provider_ready(provider: str) -> bool:
    if provider not in SUPPORTED_PROVIDERS:
        return False
    if not _provider_api_key(provider):
        return False
    return not (
        provider == "google_cse" and not (os.getenv("GOOGLE_CSE_ID") or "").strip()
    )


def active_providers() -> list[str]:
    """Return configured search providers in priority order."""
    raw_list = (os.getenv("SEARCH_PROVIDERS") or "").strip()
    if raw_list:
        candidates = [p.strip().lower() for p in raw_list.split(",") if p.strip()]
    else:
        single = (os.getenv("SEARCH_PROVIDER") or "off").strip().lower()
        candidates = [] if single == "off" else [single]

    ready: list[str] = []
    for prov in candidates:
        if prov in SUPPORTED_PROVIDERS and prov not in ready and _provider_ready(prov):
            ready.append(prov)
    return ready


def configured() -> tuple[bool, str]:
    ready = active_providers()
    if ready:
        return True, ready[0]
    raw_list = (os.getenv("SEARCH_PROVIDERS") or "").strip()
    if raw_list:
        first = raw_list.split(",")[0].strip().lower()
        return False, first if first in SUPPORTED_PROVIDERS else "off"
    primary = (os.getenv("SEARCH_PROVIDER") or "off").strip().lower()
    if primary == "off" or primary not in SUPPORTED_PROVIDERS:
        return False, "off"
    return False, primary


def queries_today(db) -> int:
    start = dhaka_day_start()
    count = db.scalar(
        select(func.count(SearchCache.query_hash)).where(
            SearchCache.fetched_at >= start
        )
    )
    return int(count or 0)


def query_hash(
    provider: str,
    query: str,
    num: int,
    recency_days: int,
    recency_hours: int | None = None,
) -> str:
    norm = " ".join(query.split()).casefold()
    window = f"h{recency_hours}" if recency_hours is not None else f"d{recency_days}"
    raw = f"{provider}|{norm}|{num}|{window}"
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
        entry = {
            "title": " ".join(str(item.get("title") or "").split())[:240],
            "url": url[:2000],
            "snippet": " ".join(str(item.get("snippet") or "").split())[:600],
            "published": str(item.get("published") or "")[:64],
        }
        content = str(item.get("content") or "").strip()
        if content:
            entry["content"] = content[:2400]
        cleaned.append(entry)
    return cleaned


def _serper_tbs(recency_days: int, recency_hours: int | None) -> str:
    if recency_hours is not None:
        if recency_hours <= 1:
            return "qdr:h"
        if recency_hours <= 3:
            return "qdr:h3"
        if recency_hours <= 24:
            return "qdr:d"
    if recency_days <= 14:
        return f"qdr:d{max(1, recency_days)}"
    if recency_days <= 45:
        return "qdr:m"
    return "qdr:y"


def _make_upstream_client(timeout: float = 15.0) -> httpx.Client:
    return httpx.Client(trust_env=False, follow_redirects=False, timeout=timeout)


def _upstream_post(url: str, *, timeout: float = 15.0, **kwargs) -> httpx.Response:
    if httpx.post is not _ORIG_HTTPX_POST:
        return httpx.post(url, timeout=timeout, follow_redirects=False, **kwargs)
    with _make_upstream_client(timeout=timeout) as client:
        return client.post(url, **kwargs)


def _upstream_get(url: str, *, timeout: float = 15.0, **kwargs) -> httpx.Response:
    if httpx.get is not _ORIG_HTTPX_GET:
        return httpx.get(url, timeout=timeout, follow_redirects=False, **kwargs)
    with _make_upstream_client(timeout=timeout) as client:
        return client.get(url, **kwargs)


def _call_upstream(
    provider: str,
    query: str,
    num: int,
    recency_days: int,
    recency_hours: int | None = None,
) -> list[dict]:
    key = _provider_api_key(provider)
    if not key:
        raise SearchNotConfigured(f"Missing API key for provider: {provider}")
    num = max(1, min(num, 10))

    if provider == "exa":
        delta = (
            timedelta(hours=max(1, recency_hours))
            if recency_hours is not None
            else timedelta(days=max(1, recency_days))
        )
        start_iso = (datetime.now(UTC) - delta).strftime("%Y-%m-%dT%H:%M:%SZ")
        resp = _upstream_post(
            "https://api.exa.ai/search",
            headers={"x-api-key": key, "Content-Type": "application/json"},
            json={
                "query": query,
                "numResults": num,
                "type": "auto",
                "startPublishedDate": start_iso,
                "contents": {
                    "highlights": {"maxCharacters": 1200},
                    "text": {"maxCharacters": 2400},
                },
            },
            timeout=18,
        )
        resp.raise_for_status()
        data = resp.json()
        items = []
        for item in data.get("results", []):
            highlights = item.get("highlights") or []
            snippet = (
                " ... ".join(str(h) for h in highlights if h)
                if isinstance(highlights, list) and highlights
                else str(item.get("text") or "")[:600]
            )
            items.append(
                {
                    "title": item.get("title", ""),
                    "url": item.get("url", ""),
                    "snippet": snippet,
                    "content": str(item.get("text") or "")[:2400],
                    "published": item.get("publishedDate", ""),
                }
            )
        return _normalize_hits(items)

    if provider == "serper":
        resp = _upstream_post(
            "https://google.serper.dev/search",
            headers={"X-API-KEY": key, "Content-Type": "application/json"},
            json={
                "q": query,
                "gl": "bd",
                "hl": "en",
                "num": num,
                "tbs": _serper_tbs(recency_days, recency_hours),
            },
            timeout=15,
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
        days = 1 if (recency_hours is not None and recency_hours <= 24) else recency_days
        resp = _upstream_post(
            "https://api.tavily.com/search",
            json={
                "api_key": key,
                "query": query,
                "max_results": num,
                "days": max(1, days),
                "search_depth": "basic",
            },
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        return _normalize_hits(
            [
                {
                    "title": item.get("title", ""),
                    "url": item.get("url", ""),
                    "snippet": str(item.get("content") or "")[:600],
                    "content": str(item.get("content") or "")[:2400],
                    "published": item.get("published_date", ""),
                }
                for item in data.get("results", [])
            ]
        )

    if provider == "brave":
        freshness = (
            "pd"
            if (recency_hours is not None and recency_hours <= 24)
            else ("pw" if recency_days <= 7 else "pm")
        )
        resp = _upstream_get(
            "https://api.search.brave.com/res/v1/web/search",
            headers={"X-Subscription-Token": key, "Accept": "application/json"},
            params={"q": query, "count": num, "freshness": freshness},
            timeout=15,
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
        days = 1 if (recency_hours is not None and recency_hours <= 24) else recency_days
        resp = _upstream_get(
            "https://www.googleapis.com/customsearch/v1",
            params={
                "key": key,
                "cx": cse_id,
                "q": query,
                "num": num,
                "dateRestrict": f"d{max(1, days)}",
            },
            timeout=15,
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


def _is_failover_error(exc: Exception) -> bool:
    if isinstance(exc, BudgetExceeded):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in (402, 429) or exc.response.status_code >= 500
    return isinstance(exc, httpx.RequestError)


def _save_cache(db, qh: str, provider: str, query: str, hits: list[dict], ts: int):
    expires = ts + cache_ttl()
    cached = db.get(SearchCache, qh)
    if cached:
        cached.provider = provider
        cached.query_text = query
        cached.results = hits
        cached.fetched_at = ts
        cached.expires_at = expires
    else:
        db.add(
            SearchCache(
                query_hash=qh,
                provider=provider,
                query_text=query,
                results=hits,
                fetched_at=ts,
                expires_at=expires,
            )
        )


def search_routed(
    db,
    query: str,
    *,
    num: int = 8,
    recency_days: int = 14,
    recency_hours: int | None = None,
) -> tuple[list[dict], bool, str]:
    """Query SearchCache across active providers, then call providers in failover order.

    Returns `(hits, from_cache, provider_used)`. When `db` is None, holds no SQLite write
    lock during upstream HTTP calls.
    """
    providers = active_providers()
    if not providers:
        raise SearchNotConfigured("Search provider is not configured.")
    cleaned = " ".join((query or "").split())[:300]
    if not cleaned:
        return [], True, providers[0]

    ts = now()
    budget = daily_budget()
    hashes = {
        prov: query_hash(prov, cleaned, num, recency_days, recency_hours)
        for prov in providers
    }

    if db is None:
        with Session() as rdb:
            for prov in providers:
                cached = rdb.get(SearchCache, hashes[prov])
                if cached and cached.expires_at > ts:
                    return list(cached.results or []), True, prov
            if queries_today(rdb) >= budget:
                raise BudgetExceeded(f"Global daily search budget ({budget}) reached.")
    else:
        for prov in providers:
            cached = db.get(SearchCache, hashes[prov])
            if cached and cached.expires_at > ts:
                return list(cached.results or []), True, prov
        if queries_today(db) >= budget:
            raise BudgetExceeded(f"Global daily search budget ({budget}) reached.")

    last_exc: Exception | None = None
    for idx, prov in enumerate(providers):
        try:
            hits = _call_upstream(
                prov, cleaned, num, recency_days, recency_hours=recency_hours
            )
            ts_done = now()
            if db is None:
                with Session.begin() as wdb:
                    _save_cache(wdb, hashes[prov], prov, cleaned, hits, ts_done)
            else:
                _save_cache(db, hashes[prov], prov, cleaned, hits, ts_done)
                db.flush()
            return hits, False, prov
        except Exception as exc:
            last_exc = exc
            if idx + 1 < len(providers) and _is_failover_error(exc):
                log.warning(
                    "Search provider %s failed (%s); failing over to %s",
                    prov,
                    type(exc).__name__,
                    providers[idx + 1],
                )
                continue
            raise

    assert last_exc is not None
    raise last_exc


def search(
    db,
    query: str,
    *,
    num: int = 8,
    recency_days: int = 14,
    recency_hours: int | None = None,
) -> tuple[list[dict], bool]:
    """Backward-compatible search entry point returning (hits, from_cache)."""
    hits, from_cache, _ = search_routed(
        db,
        query,
        num=num,
        recency_days=recency_days,
        recency_hours=recency_hours,
    )
    return hits, from_cache
