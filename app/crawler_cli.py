"""Ephemeral run-once concurrent swarm crawler CLI for GitHub Actions & local runs."""

import argparse
import json
import sys

from . import (
    crawl,
    db,
    dynamic_sources,
    teletalk_harvester,
    vector_rag,
    worker,
)

VALID_GROUPS = ("bd", "ats", "teletalk", "remote", "liveness", "all")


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
        kind in ("rss", "json_feed", "telegram_channel", "ai_page", "sitemap", "search_query")
        or (kind == "ats" and provider == "json_feed")
    ):
        return True
    return "teletalk" in groups and "teletalk.com.bd" in url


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

    results = crawl.run(
        feeds=worker.FEEDS if groups & {"bd", "all"} else None,
        custom=lambda src: _source_in_groups(vars(src), groups),
        limit=cap_boards,
        workers=max_workers,
    )
    all_new_ids = crawl.new_ids(results)
    boards_checked = len(results)
    boards_failed = sum(bool(r["error"]) for r in results)
    boards_not_modified = sum(bool(r["unchanged"]) for r in results)
    jobs_ingested = len(all_new_ids)
    jobs_merged = sum(r["merged"] for r in results)
    retired = [r["name"] for r in results if r["retired"]]
    bd_fast_ingested = sum(len(r["new_ids"]) for r in results if not r["custom"])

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
    if groups - {"liveness"}:
        # Recover alerts after a previous process committed rows but died before matching.
        worker.match_all()
        matched_ran = True
        if vector_rag.vectors_enabled():
            reverse_alerted = vector_rag.reverse_match_many(all_new_ids)

    if vector_rag.vectors_enabled():
        backfill_summary = vector_rag.backfill_open_jobs(batch_size=25, max_jobs=60)

    summary: dict = {
        "ok": True,
        "groups": sorted(groups),
        "catalog_added": catalog_added,
        "boards_checked": boards_checked,
        "boards_failed": boards_failed,
        "failures": {r["name"]: r["error"] for r in results if r["error"]},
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
        help="Group or comma-separated groups: bd, ats, teletalk, remote, liveness, all.",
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
