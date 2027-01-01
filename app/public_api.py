"""Keyless public Jobs REST API (/api/v1/*) and Hosted Read-Only MCP Server (/api/v1/mcp)."""

import asyncio
import json
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response
from sqlalchemy import func, or_, select

from . import liveness as liveness_mod
from . import vector_rag
from .db import Job, JobVector, Session, Source, has_pgvector, now
from .sources import today

router = APIRouter(prefix="/api/v1", tags=["public-v1"])

MAX_MCP_BODY_BYTES = 64 * 1024

MCP_TOOLS = [
    {
        "name": "search_jobs",
        "description": (
            "Hybrid keyword + semantic search across live Bangladesh and Remote-for-BD public job openings."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search query in English or Bangla (e.g. 'python remote', 'bank officer').",
                    "minLength": 1,
                    "maxLength": 160,
                },
                "sector": {
                    "type": "string",
                    "enum": ["all", "govt", "private"],
                    "default": "all",
                },
                "work_mode": {
                    "type": "string",
                    "enum": ["", "remote", "hybrid", "onsite"],
                    "default": "",
                },
                "seniority": {
                    "type": "string",
                    "enum": ["", "intern", "fresher", "mid", "senior"],
                    "default": "",
                },
                "posted_within": {
                    "type": "string",
                    "enum": ["all", "1h", "24h", "7d"],
                    "default": "all",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 50,
                    "default": 20,
                },
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "list_latest_jobs",
        "description": "List the newest open public job vacancies in Bangladesh and Remote-for-BD.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "sector": {
                    "type": "string",
                    "enum": ["all", "govt", "private"],
                    "default": "all",
                },
                "work_mode": {
                    "type": "string",
                    "enum": ["", "remote", "hybrid", "onsite"],
                    "default": "",
                },
                "seniority": {
                    "type": "string",
                    "enum": ["", "intern", "fresher", "mid", "senior"],
                    "default": "",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 50,
                    "default": 20,
                },
            },
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "get_job_details",
        "description": "Fetch full public details and verified circular excerpt for a specific job ID.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {
                    "type": "string",
                    "description": "Public job identifier.",
                    "minLength": 1,
                    "maxLength": 120,
                }
            },
            "required": ["job_id"],
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "get_catalog_stats",
        "description": "Get live telemetry for the JobWatch BD public jobs catalog (open count, facets, active sources).",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
]


def _rate_limit(req: Request, bucket: str, n: int, period: int = 60) -> None:
    from . import main as app_main

    host = req.client.host if req.client else "unknown"
    app_main.limit((bucket, host), n, period)


def job_view(job, *, current_ts: int | None = None) -> dict:
    """Canonical public job representation — strictly zero PII, personal data, or internals."""
    return {
        "id": job.id,
        "title": job.title or "",
        "org": job.org or "",
        "sector": job.sector or "private",
        "location": job.location or "",
        "work_mode": getattr(job, "work_mode", "") or "",
        "seniority": getattr(job, "seniority", "") or "",
        "salary": getattr(job, "salary_text", "") or "",
        "grade": job.grade,
        "deadline": job.deadline or "",
        "url": job.url or "",
        "source": job.source or "",
        "trust_tier": getattr(job, "trust_tier", "portal") or "portal",
        "liveness": liveness_mod.effective_liveness(job, current_ts=current_ts),
        "first_seen": job.first_seen,
        "also_seen_on": list(getattr(job, "also_seen_on", None) or []),
        "summary": job.info or "",
    }


def _public_job_detail(job_id: str) -> dict | None:
    clean_id = (job_id or "").strip()
    if not clean_id:
        return None
    ts = now()
    cur_today = today()
    with Session() as db:
        job = db.get(Job, clean_id)
        if (
            not job
            or job.scope != "public"
            or job.owner_id is not None
            or getattr(job, "liveness", "active") == "dead"
            or (job.deadline and job.deadline < cur_today)
            or (job.closes and job.closes <= ts)
        ):
            return None
        ev = (job.analysis.pdf if job.analysis else {}) or {}
        quote = str(ev.get("quote") or "") if ev.get("status") == "evidence" else ""
        return {
            **job_view(job, current_ts=ts),
            "quote": quote,
            "raw_excerpt": str(job.raw_excerpt or ""),
        }


def _catalog_stats() -> dict:
    ts = now()
    cur_today = today()
    cutoff_24h = ts - 86400
    open_conds = (
        Job.scope == "public",
        Job.owner_id.is_(None),
        Job.liveness != "dead",
        Job.deadline >= cur_today,
        or_(Job.closes.is_(None), Job.closes > ts),
    )
    with Session() as db:
        open_jobs = int(db.scalar(select(func.count(Job.id)).where(*open_conds)) or 0)
        fresh_24h = int(
            db.scalar(
                select(func.count(Job.id)).where(
                    *open_conds, Job.first_seen >= cutoff_24h
                )
            )
            or 0
        )
        active_sources = int(
            db.scalar(select(func.count(Source.name)).where(Source.enabled.is_(True)))
            or 0
        )
        sector_counts = {"govt": 0, "private": 0}
        for sec, cnt in db.execute(
            select(Job.sector, func.count(Job.id))
            .where(*open_conds)
            .group_by(Job.sector)
        ):
            if sec in sector_counts:
                sector_counts[sec] = int(cnt or 0)

        work_mode_counts = {"remote": 0, "hybrid": 0, "onsite": 0}
        for wm, cnt in db.execute(
            select(Job.work_mode, func.count(Job.id))
            .where(*open_conds)
            .group_by(Job.work_mode)
        ):
            if wm in work_mode_counts:
                work_mode_counts[wm] = int(cnt or 0)

        seniority_counts = {"intern": 0, "fresher": 0, "mid": 0, "senior": 0}
        for sen, cnt in db.execute(
            select(Job.seniority, func.count(Job.id))
            .where(*open_conds)
            .group_by(Job.seniority)
        ):
            if sen in seniority_counts:
                seniority_counts[sen] = int(cnt or 0)

        vector_jobs = int(db.scalar(select(func.count(JobVector.job_id))) or 0)

    return {
        "open_jobs": open_jobs,
        "fresh_24h": fresh_24h,
        "active_sources": active_sources,
        "by_sector": sector_counts,
        "by_work_mode": work_mode_counts,
        "by_seniority": seniority_counts,
        "vector_jobs": vector_jobs,
        "vector_backend": "pgvector" if has_pgvector() else "numpy",
    }


@router.get("/jobs")
def list_public_jobs(
    req: Request,
    res: Response,
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    sector: Literal["all", "govt", "private"] = "all",
    work_mode: Literal["", "remote", "hybrid", "onsite"] = "",
    seniority: Literal["", "intern", "fresher", "mid", "senior"] = "",
    posted_within: Literal["all", "1h", "24h", "7d"] = "all",
):
    _rate_limit(req, "v1-jobs", 60, 60)
    res.headers["Cache-Control"] = "public, max-age=30"
    result = vector_rag.hybrid_search_jobs(
        "",
        sector=sector,
        work_mode=work_mode,
        seniority=seniority,
        posted_within=posted_within,
        limit=limit,
        offset=offset,
    )
    return {
        "data": result["jobs"],
        "meta": {
            "total": result["total"],
            "limit": limit,
            "offset": offset,
            "updated_at": now(),
        },
    }


@router.get("/jobs/search")
async def search_public_jobs(
    req: Request,
    q: str = Query(default="", max_length=160),
    sector: Literal["all", "govt", "private"] = "all",
    work_mode: Literal["", "remote", "hybrid", "onsite"] = "",
    seniority: Literal["", "intern", "fresher", "mid", "senior"] = "",
    location: str = Query(default="", max_length=80),
    posted_within: Literal["all", "1h", "24h", "7d"] = "all",
    hide_stale: bool = False,
    limit: int = Query(default=20, ge=1, le=50),
    offset: int = Query(default=0, ge=0),
):
    _rate_limit(req, "v1-search", 60, 60)
    result = await asyncio.to_thread(
        vector_rag.hybrid_search_jobs,
        q,
        sector=sector,
        work_mode=work_mode,
        seniority=seniority,
        location=location,
        posted_within=posted_within,
        hide_stale=hide_stale,
        limit=limit,
        offset=offset,
    )
    return {
        "data": result["jobs"],
        "meta": {
            "total": result["total"],
            "limit": limit,
            "offset": offset,
            "backend": result["backend"],
            "updated_at": now(),
        },
    }


@router.get("/jobs/{job_id}")
def get_public_job(job_id: str, req: Request, res: Response):
    _rate_limit(req, "v1-job-detail", 60, 60)
    detail = _public_job_detail(job_id)
    if detail is None:
        raise HTTPException(404, "Job not found.")
    res.headers["Cache-Control"] = "public, max-age=30"
    return {"data": detail}


@router.get("/stats")
def get_public_stats(req: Request, res: Response):
    _rate_limit(req, "v1-stats", 60, 60)
    res.headers["Cache-Control"] = "public, max-age=30"
    return {
        "data": _catalog_stats(),
        "meta": {"updated_at": now()},
    }


def _rpc_error(req_id, code: int, message: str) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": code, "message": message},
    }


def _validate_enum(val, allowed: tuple[str, ...], field: str, default: str) -> str:
    if val is None:
        return default
    if not isinstance(val, str) or val not in allowed:
        raise ValueError(f"Invalid {field}: must be one of {allowed}")
    return val


def _validate_limit(val, *, default: int = 20, maximum: int = 50) -> int:
    if val is None:
        return default
    if isinstance(val, bool) or not isinstance(val, int) or val < 1 or val > maximum:
        raise ValueError(f"Invalid limit: must be an integer between 1 and {maximum}")
    return val


def _execute_mcp_tool(tool_name: str, args: dict) -> tuple[dict, bool]:
    """Run a strictly read-only MCP tool synchronously (called inside asyncio.to_thread)."""
    if tool_name == "search_jobs":
        raw_q = args.get("query")
        if not isinstance(raw_q, str) or not raw_q.strip() or len(raw_q) > 160:
            raise ValueError("search_jobs requires a non-empty string 'query' (<= 160 chars).")
        sector = _validate_enum(args.get("sector"), ("all", "govt", "private"), "sector", "all")
        work_mode = _validate_enum(
            args.get("work_mode"), ("", "remote", "hybrid", "onsite"), "work_mode", ""
        )
        seniority = _validate_enum(
            args.get("seniority"), ("", "intern", "fresher", "mid", "senior"), "seniority", ""
        )
        posted_within = _validate_enum(
            args.get("posted_within"), ("all", "1h", "24h", "7d"), "posted_within", "all"
        )
        lim = _validate_limit(args.get("limit"), default=20, maximum=50)
        res = vector_rag.hybrid_search_jobs(
            raw_q.strip(),
            sector=sector,
            work_mode=work_mode,
            seniority=seniority,
            posted_within=posted_within,
            limit=lim,
        )
        return {
            "jobs": res["jobs"],
            "total": res["total"],
            "backend": res["backend"],
        }, False

    if tool_name == "list_latest_jobs":
        sector = _validate_enum(args.get("sector"), ("all", "govt", "private"), "sector", "all")
        work_mode = _validate_enum(
            args.get("work_mode"), ("", "remote", "hybrid", "onsite"), "work_mode", ""
        )
        seniority = _validate_enum(
            args.get("seniority"), ("", "intern", "fresher", "mid", "senior"), "seniority", ""
        )
        lim = _validate_limit(args.get("limit"), default=20, maximum=50)
        res = vector_rag.hybrid_search_jobs(
            "",
            sector=sector,
            work_mode=work_mode,
            seniority=seniority,
            limit=lim,
        )
        return {"jobs": res["jobs"], "total": res["total"]}, False

    if tool_name == "get_job_details":
        raw_id = args.get("job_id")
        if not isinstance(raw_id, str) or not raw_id.strip() or len(raw_id) > 120:
            raise ValueError("get_job_details requires a non-empty string 'job_id'.")
        detail = _public_job_detail(raw_id)
        if detail is None:
            return {"error": "Job not found."}, True
        return detail, False

    if tool_name == "get_catalog_stats":
        return _catalog_stats(), False

    raise KeyError(tool_name)


_MCP_TOOL_PROPS = {
    t["name"]: set(t["inputSchema"]["properties"].keys()) for t in MCP_TOOLS
}


@router.post("/mcp")
async def mcp_endpoint(req: Request):
    """Hosted Read-Only MCP Server (Streamable HTTP JSON-RPC 2.0)."""
    _rate_limit(req, "v1-mcp", 30, 60)
    cl_hdr = req.headers.get("content-length")
    if cl_hdr:
        try:
            if int(cl_hdr) > MAX_MCP_BODY_BYTES:
                raise HTTPException(413, "MCP request payload exceeds 64 KB limit.")
        except ValueError:
            pass
    chunks = bytearray()
    async for chunk in req.stream():
        chunks.extend(chunk)
        if len(chunks) > MAX_MCP_BODY_BYTES:
            raise HTTPException(413, "MCP request payload exceeds 64 KB limit.")
    raw_body = bytes(chunks)

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _rpc_error(None, -32700, "Parse error")

    if (
        not isinstance(payload, dict)
        or payload.get("jsonrpc") != "2.0"
        or not isinstance(payload.get("method"), str)
    ):
        raw_id = payload.get("id") if isinstance(payload, dict) else None
        safe_id = (
            raw_id
            if isinstance(raw_id, (str, int, type(None))) and not isinstance(raw_id, bool)
            else None
        )
        return _rpc_error(safe_id, -32600, "Invalid Request")

    req_id = payload.get("id")
    if isinstance(req_id, bool) or not isinstance(req_id, (str, int, type(None))):
        return _rpc_error(None, -32600, "Invalid Request: id must be string, int, or null")

    method = payload["method"]
    params = payload.get("params")

    if method == "notifications/initialized":
        return Response(status_code=202)

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "jobwatch-bd", "version": "1.0.0"},
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": MCP_TOOLS},
        }

    if method == "tools/call":
        if not isinstance(params, dict):
            return _rpc_error(req_id, -32602, "Invalid params: object expected")
        tool_name = params.get("name")
        raw_args = params.get("arguments")
        if raw_args is None:
            args: dict = {}
        elif isinstance(raw_args, dict):
            args = raw_args
        else:
            return _rpc_error(req_id, -32602, "Invalid params: arguments must be an object")
        if not isinstance(tool_name, str) or tool_name not in _MCP_TOOL_PROPS:
            return _rpc_error(req_id, -32602, f"Unknown tool: {tool_name}")
        unknown_keys = sorted(set(args.keys()) - _MCP_TOOL_PROPS[tool_name])
        if unknown_keys:
            return _rpc_error(
                req_id,
                -32602,
                f"Invalid params: unexpected argument(s): {', '.join(unknown_keys)}",
            )
        try:
            tool_data, is_error = await asyncio.to_thread(
                _execute_mcp_tool, tool_name, args
            )
        except ValueError as exc:
            return _rpc_error(req_id, -32602, str(exc))
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(tool_data, ensure_ascii=False),
                    }
                ],
                "isError": is_error,
            },
        }

    return _rpc_error(req_id, -32601, f"Method not found: {method}")
