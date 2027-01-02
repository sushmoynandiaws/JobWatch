"""First-party, rolling traffic totals. No IP addresses, profile identifiers or URLs stored."""

import re
from typing import Literal

from fastapi import HTTPException, Request
from pydantic import UUID4, BaseModel, ConfigDict
from sqlalchemy import and_, distinct, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .db import AdCampaign, AdEvent, PageView, SponsorSlot, now
from .messaging import digest
from .sources import today

WINDOW = 30 * 86400
BOT = re.compile(
    r"bot\b|crawler|spider|headless|lighthouse|uptimerobot|preview|python-|curl/|wget/",
    re.IGNORECASE,
)


class View(BaseModel):
    model_config = ConfigDict(extra="forbid")
    view: UUID4
    visitor: UUID4
    kind: Literal["view"]


class Interaction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    view: UUID4
    campaign: UUID4
    kind: Literal["impression", "click"]


def audience(db):
    visitors, views, first = db.execute(
        select(
            func.count(distinct(PageView.visitor)),
            func.count(),
            func.min(PageView.created),
        ).where(PageView.created >= now() - WINDOW)
    ).one()
    return {"visitors": visitors, "views": views, "first": first}


def campaigns(db):
    cutoff = now() - WINDOW
    q = (
        select(
            AdCampaign.id,
            AdCampaign.position,
            AdCampaign.brand,
            AdCampaign.message,
            AdCampaign.created,
            func.count().filter(AdEvent.kind == "impression").label("impressions"),
            func.count().filter(AdEvent.kind == "click").label("clicks"),
        )
        .outerjoin(
            AdEvent, and_(AdEvent.campaign == AdCampaign.id, AdEvent.created >= cutoff)
        )
        .group_by(
            AdCampaign.id,
            AdCampaign.position,
            AdCampaign.brand,
            AdCampaign.message,
            AdCampaign.created,
        )
        .order_by(AdCampaign.created.desc(), AdCampaign.id)
    )
    return [dict(row) for row in db.execute(q).mappings()]


def routes(app, *, session, optional, limit):
    @app.get("/api/sponsorship/traffic")
    def public_traffic(db=session):
        return audience(db)

    @app.post("/api/sponsorship/traffic", status_code=204)
    def record(data: View | Interaction, req: Request, u=optional, db=session):
        if (
            (u and u.admin)
            or req.headers.get("dnt") == "1"
            or req.headers.get("sec-gpc") == "1"
            or BOT.search(req.headers.get("user-agent", ""))
        ):
            return
        limit(("traffic", req.client.host), 360, 60)
        ts = now()
        insert = (
            pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
        )
        if isinstance(data, View):
            stmt = insert(PageView).values(
                id=str(data.view), visitor=digest(str(data.visitor)), created=ts
            )
        else:
            # Verify both the page and the currently published ad without fetching its logo.
            campaign = str(data.campaign)
            valid = db.scalar(
                select(SponsorSlot.position).where(
                    SponsorSlot.status == "live",
                    SponsorSlot.until.is_(None) | (SponsorSlot.until >= today()),
                    SponsorSlot.creative["campaign"].as_string() == campaign,
                    select(PageView.id)
                    .where(
                        PageView.id == str(data.view), PageView.created >= ts - WINDOW
                    )
                    .exists(),
                )
            )
            if not valid:
                raise HTTPException(409, "Inactive ad or page.")
            stmt = insert(AdEvent).values(
                campaign=campaign, view=str(data.view), kind=data.kind, created=ts
            )
        db.execute(stmt.on_conflict_do_nothing())
        db.commit()
