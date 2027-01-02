"""First-party sponsor slots. A visitor's proposal is never public until reviewed."""

import base64
import binascii
from datetime import date
from io import BytesIO
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException, Request
from PIL import Image, ImageOps
from pydantic import BaseModel, ConfigDict, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import StaleDataError

from . import net_guard, traffic
from .db import AdCampaign, Audit, SponsorRequest, SponsorSlot, fields
from .sources import today

Position = Literal["banner", "inline", "left", "right"]
POSITIONS = ("banner", "inline", "left", "right")


class Proposal(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    position: Position
    price: int | None = Field(default=None, ge=0, le=10000000)
    brand: str = Field(min_length=2, max_length=55)
    contact: EmailStr
    url: str = Field(min_length=9, max_length=500)
    message: str = Field(min_length=3, max_length=120)


class SlotEdit(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    price: int | None = Field(default=None, ge=0, le=10000000)
    status: Literal["open", "live", "paused", "closed"]
    version: int = Field(ge=0)
    brand: str = Field(default="", max_length=55)
    url: str = Field(default="", max_length=500)
    message: str = Field(default="", max_length=120)
    logo: str = Field(default="", max_length=300000)
    until: date | None = None
    request_id: int | None = None


def _destination(url):
    try:
        if "\\" in url:
            raise ValueError
        return net_guard.validate_public_url(url, resolve_dns=False)
    except ValueError as exc:
        raise HTTPException(422, "Enter a public HTTPS website address.") from exc


def _logo(value):
    if not value:
        return ""
    try:
        header, encoded = value.split(",", 1)
        if header not in (
            "data:image/png;base64",
            "data:image/jpeg;base64",
            "data:image/webp;base64",
        ):
            raise ValueError
        raw = base64.b64decode(encoded, validate=True)
        if len(raw) > 200_000:
            raise ValueError
        with Image.open(BytesIO(raw), formats=("PNG", "JPEG", "WEBP")) as im:
            if im.width * im.height > 4_000_000:
                raise ValueError
            im.thumbnail((160, 160))
            out = BytesIO()
            ImageOps.exif_transpose(im).convert("RGBA").save(out, "PNG", optimize=True)
            return "data:image/png;base64," + base64.b64encode(out.getvalue()).decode(
                "ascii"
            )
    except (OSError, ValueError, binascii.Error, Image.DecompressionBombError) as exc:
        raise HTTPException(
            422, "Choose a PNG, JPEG or WebP logo under 200 KB and 4 megapixels."
        ) from exc


def _describe(position, slot, *, admin=False):
    status = slot.status if slot else "open"
    expired = bool(
        slot and slot.until and slot.until < today() and status in ("live", "paused")
    )
    if expired:
        status = "open"
    data = {
        "position": position,
        "price": slot.price if slot else None,
        "status": status,
    }
    if admin:
        data.update(version=slot.version if slot else 0, expired=expired)
    if slot and (admin or status == "live"):
        data.update(slot.creative, until=slot.until)
    return data


def slots(db, *, admin=False):
    rows = {s.position: s for s in db.scalars(select(SponsorSlot))}
    return [_describe(p, rows.get(p), admin=admin) for p in POSITIONS]


def _commit(db):
    try:
        db.commit()
    except (IntegrityError, StaleDataError) as exc:
        db.rollback()
        raise HTTPException(
            409, "This placement changed. Refresh and try again."
        ) from exc


def routes(app, *, admin, session, limit):
    @app.post("/api/sponsorship/requests", status_code=201)
    def propose(data: Proposal, req: Request, db=session):
        limit(("sponsor-ip", req.client.host), 6, 3600)
        limit(("sponsor-contact", str(data.contact).lower()), 4, 3600)
        details = _describe(
            data.position, db.get(SponsorSlot, data.position, with_for_update=True)
        )
        if details["status"] != "open" or details["price"] != data.price:
            raise HTTPException(
                409, "Availability or price changed. Refresh and try again."
            )
        db.add(SponsorRequest(**{**data.model_dump(), "url": _destination(data.url)}))
        _commit(db)
        return {"ok": True}

    @app.get("/api/admin/sponsorship")
    def overview(u=admin, db=session):
        requests = db.scalars(
            select(SponsorRequest)
            .where(SponsorRequest.status == "pending")
            .order_by(SponsorRequest.id)
        )
        return {
            "slots": slots(db, admin=True),
            "traffic": traffic.audience(db),
            "campaigns": traffic.campaigns(db),
            "requests": [
                fields(r, "id position price brand url message contact created")
                for r in requests
            ],
        }

    def pending(db, rid):
        row = db.get(SponsorRequest, rid, with_for_update=True)
        if not row or row.status != "pending":
            raise HTTPException(409, "Request already handled. Refresh and try again.")
        return row

    @app.post("/api/admin/sponsorship/requests/{rid}/decline")
    def decline(rid: int, u=admin, db=session):
        row = pending(db, rid)
        row.status = "declined"
        db.add(Audit(actor=u.email, action=f"Declined sponsorship request #{rid}"))
        _commit(db)
        return {"ok": True}

    @app.put("/api/admin/sponsorship/{position}")
    def edit(position: Position, data: SlotEdit, u=admin, db=session):
        row = db.get(SponsorSlot, position, with_for_update=True)
        if data.version != (row.version if row else 0):
            raise HTTPException(409, "This placement changed. Refresh and try again.")
        if data.request_id is not None:
            request = pending(db, data.request_id)
            if (
                data.status != "live"
                or request.position != position
                or _describe(position, row)["status"] != "open"
            ):
                raise HTTPException(
                    409, "Review the request for an available placement."
                )
            request.status = "published"
        if not row:
            row = SponsorSlot(position=position)
            db.add(row)
        previous = dict(row.creative or {})
        campaign = previous.pop("campaign", None)
        expired = bool(row.until and row.until < today())
        row.status = data.status
        row.price = data.price
        row.until = None
        row.creative = {}
        if data.status in ("live", "paused"):
            if len(data.brand) < 2 or len(data.message) < 3:
                raise HTTPException(422, "Enter the sponsor name and message.")
            if data.until and data.until.isoformat() < today():
                raise HTTPException(422, "Choose today or a future end date in Dhaka.")
            row.until = data.until.isoformat() if data.until else None
            creative = {
                "brand": data.brand,
                "url": _destination(data.url),
                "message": data.message,
                "logo": data.logo
                if data.logo == previous.get("logo")
                else _logo(data.logo),
            }
            if not campaign or expired or creative != previous:
                campaign = str(uuid4())
                db.add(
                    AdCampaign(
                        id=campaign,
                        position=position,
                        brand=data.brand,
                        message=data.message,
                    )
                )
            row.creative = {**creative, "campaign": campaign}
        db.add(Audit(actor=u.email, action=f"Sponsorship {position} · {row.status}"))
        _commit(db)
        return {"ok": True}
