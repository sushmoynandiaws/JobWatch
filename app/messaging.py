import hashlib
import json
import logging
import os
import re
import secrets
import smtplib
import ssl
import subprocess
from datetime import datetime, time, timedelta
from email.message import EmailMessage
from email.utils import parseaddr
from urllib.parse import urlsplit

import httpx
import pywebpush
import requests
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError

from .db import (
    AgentWatch,
    Delivery,
    Job,
    Notice,
    Plan,
    PushSubscription,
    Reminder,
    Saved,
    Session,
    Token,
    User,
    effective,
    now,
)
from .sources import DH, today

log = logging.getLogger("jobwatch.messaging")


def digest(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


def secret(db, user, kind, lifetime=900):
    if kind != "session":
        db.execute(delete(Token).where(Token.user_id == user.id, Token.kind == kind))
    raw = secrets.token_urlsafe(32)
    db.add(
        Token(digest=digest(raw), user_id=user.id, kind=kind, expires=now() + lifetime)
    )
    return raw


def email_transport():
    if not os.getenv("SMTP_FROM"):
        return None
    if os.getenv("RESEND_API_KEY"):
        return "resend"
    if os.getenv("BREVO_API_KEY"):
        return "brevo"
    return "smtp" if os.getenv("SMTP_HOST") else None


def configured():
    return {
        "email": bool(email_transport()),
        "telegram": bool(
            os.getenv("TELEGRAM_BOT_TOKEN") and os.getenv("TELEGRAM_BOT_NAME")
        ),
        "push": bool(
            os.getenv("VAPID_PUBLIC_KEY")
            and os.getenv("VAPID_PRIVATE_KEY")
            and os.getenv("VAPID_SUBJECT")
        ),
    }


def mail(address, title, body):
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = os.environ["SMTP_FROM"], address, title
    msg.set_content(body)
    transport = email_transport()
    if transport in ("resend", "brevo"):
        if transport == "resend":
            endpoint = "https://api.resend.com/emails"
            headers = {"Authorization": "Bearer " + os.environ["RESEND_API_KEY"]}
            data = {"from": str(msg["From"]), "to": [address], "subject": title, "text": body}
            receipt = "id"
        else:
            endpoint = "https://api.brevo.com/v3/smtp/email"
            headers = {"api-key": os.environ["BREVO_API_KEY"]}
            sender_name, sender_email = parseaddr(str(msg["From"]))
            data = {
                "sender": {"name": sender_name or "JobWatch BD", "email": sender_email},
                "to": [{"email": address}], "subject": title, "textContent": body,
            }
            receipt = "messageId"
        response = httpx.post(endpoint, headers=headers, json=data, timeout=12, follow_redirects=False)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict) or not payload.get(receipt):
            raise RuntimeError("Email provider did not acknowledge the message")
        return
    host, mode = os.environ["SMTP_HOST"], os.getenv("SMTP_SECURITY", "starttls")
    port = int(os.getenv("SMTP_PORT", "587"))
    ctx = ssl.create_default_context()
    if mode == "ssl":
        smtp = smtplib.SMTP_SSL(host, port, timeout=10, context=ctx)
    else:
        smtp = smtplib.SMTP(host, port, timeout=10)
    with smtp:
        if mode == "starttls":
            smtp.starttls(context=ctx)
        elif mode != "ssl" and not (
            mode == "local" and host in ("127.0.0.1", "localhost")
        ):
            raise ValueError("TLS required")
        if os.getenv("SMTP_USER"):
            smtp.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
        smtp.send_message(msg)


def bot(method, data):
    r = httpx.post(
        f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/{method}",
        json=data,
        timeout=10,
    )
    r.raise_for_status()
    res = r.json()
    if not res.get("ok"):
        raise RuntimeError("Telegram refused")
    return res["result"]


def _inline_keyboard(job_id: str) -> dict:
    return {
        "inline_keyboard": [
            [
                {"text": "Applied", "callback_data": f"cb:st:{job_id}:applied"},
                {"text": "Snooze 1d", "callback_data": f"cb:sn:{job_id}:1"},
                {"text": "Skip", "callback_data": f"cb:st:{job_id}:dismissed"},
            ]
        ]
    }


def download_telegram_file(file_path: str, max_bytes: int = 6 * 1024 * 1024) -> bytes:
    cleaned = (file_path or "").lstrip("/")
    if (
        not cleaned
        or ".." in cleaned
        or not re.fullmatch(r"[A-Za-z0-9._/\-]+", cleaned)
    ):
        raise ValueError("Invalid Telegram file path.")
    url = f"https://api.telegram.org/file/bot{os.environ['TELEGRAM_BOT_TOKEN']}/{cleaned}"
    if urlsplit(url).hostname != "api.telegram.org":
        raise ValueError("Unexpected Telegram file host.")
    buf = bytearray()
    with (
        httpx.Client(trust_env=False, timeout=20) as client,
        client.stream("GET", url, follow_redirects=False) as resp,
    ):
            resp.raise_for_status()
            cl = resp.headers.get("content-length")
            if cl and cl.isdigit() and int(cl) > max_bytes:
                raise ValueError("Telegram file exceeds 6 MiB limit.")
            for chunk in resp.iter_bytes(65536):
                buf.extend(chunk)
                if len(buf) > max_bytes:
                    raise ValueError("Telegram file exceeds 6 MiB limit.")
    return bytes(buf)


def _safe_bot(method: str, data: dict):
    try:
        return bot(method, data)
    except Exception:  # noqa: BLE001 - interactive reply failure must not stall update offset
        return None


def _handle_callback_query(cb: dict):
    from . import companion

    cb_id = cb.get("id")
    data = cb.get("data") or ""
    msg = cb.get("message") or {}
    chat = msg.get("chat") or {}
    chat_id = str(chat.get("id", ""))
    if not cb_id or not chat_id:
        return

    parts = data.split(":")
    if len(parts) != 4 or parts[0] != "cb":
        _safe_bot("answerCallbackQuery", {"callback_query_id": cb_id, "text": "Unsupported action."})
        return

    _, action, job_id, arg = parts
    reply_toast = "Done."
    reply_msg = None

    with Session.begin() as db:
        u = db.scalar(select(User).where(User.tg_chat == chat_id))
        if not u or not u.active:
            _safe_bot(
                "answerCallbackQuery",
                {"callback_query_id": cb_id, "text": "Account not linked."},
            )
            return
        job = db.get(Job, job_id)
        if not job or (job.scope != "public" and job.owner_id != u.id):
            _safe_bot(
                "answerCallbackQuery",
                {"callback_query_id": cb_id, "text": "Job unavailable."},
            )
            return

        if action == "st" and arg in ("applied", "dismissed"):
            res = companion.set_saved_status(db, u, job, arg)
            label = "Applied" if arg == "applied" else "Skipped"
            reply_toast = f"Marked as {label}."
            cancelled = res["auto_reminders_cancelled"]
            extra = f" Cancelled {cancelled} auto-reminder(s)." if cancelled else ""
            reply_msg = f"{label} · {job.title} ({job.org}).{extra}"
        elif action == "sn" and arg == "1":
            if job.deadline < today() or (job.closes and job.closes <= now()):
                reply_toast = "Deadline already passed."
            else:
                tomorrow = datetime.now(DH).date() + timedelta(days=1)
                due = int(datetime.combine(tomorrow, time(9, 0), DH).timestamp())
                if tomorrow.isoformat() > job.deadline or (job.closes and due >= job.closes):
                    alt = now() + 3 * 3600
                    if datetime.fromtimestamp(alt, DH).date().isoformat() <= job.deadline and (
                        not job.closes or alt < job.closes
                    ):
                        due = alt
                    else:
                        due = 0
                if due:
                    existing = db.scalar(
                        select(Reminder.id).where(
                            Reminder.user_id == u.id,
                            Reminder.job_id == job.id,
                            Reminder.due == due,
                        )
                    )
                    if not existing:
                        db.execute(
                            update(User)
                            .where(User.id == u.id)
                            .values(version=User.version + 1)
                        )
                        plan = db.get(Plan, effective(u))
                        pending_count = (
                            db.scalar(
                                select(func.count(Reminder.id)).where(
                                    Reminder.user_id == u.id,
                                    Reminder.status == "pending",
                                )
                            )
                            or 0
                        )
                        if plan and plan.reminder_limit and pending_count >= plan.reminder_limit:
                            reply_toast = "Active reminder limit reached for your plan."
                            reply_msg = None
                        else:
                            db.add(
                                Reminder(
                                    user_id=u.id,
                                    job_id=job.id,
                                    due=due,
                                    days_before=None,
                                    status="pending",
                                    origin="manual",
                                )
                            )
                            try:
                                db.flush()
                            except IntegrityError:
                                db.rollback()
                            reply_toast = "Snoozed for 1 day."
                            reply_msg = f"Snoozed · We'll remind you about {job.title} tomorrow at 9:00 AM (Dhaka)."
                    else:
                        reply_toast = "Already scheduled for tomorrow."
                        reply_msg = f"Snoozed · You already have a reminder for {job.title} tomorrow at 9:00 AM (Dhaka)."
                else:
                    reply_toast = "Too close to deadline to snooze."
        else:
            reply_toast = "Unknown action."

    _safe_bot("answerCallbackQuery", {"callback_query_id": cb_id, "text": reply_toast})
    if reply_msg:
        _safe_bot("sendMessage", {"chat_id": chat_id, "text": reply_msg[:3800]})


def _handle_private_message(msg: dict):
    from . import companion, social_capture

    chat = msg.get("chat") or {}
    if chat.get("type") != "private":
        return
    chat_id = str(chat["id"])
    raw_text = (msg.get("text") or "").strip()
    cmd, _, arg = raw_text.partition(" ")
    arg = arg.strip()

    # Preserve exact /start and /stop linking behavior (no extra sendMessage)
    if cmd in ("/start", "/stop"):
        with Session.begin() as db:
            previous = db.scalar(select(User).where(User.tg_chat == chat_id))
            if cmd == "/stop" and previous:
                previous.tg_chat, previous.tg_on = None, False
            if cmd == "/start" and arg:
                tok = db.get(Token, digest(arg))
                if tok and tok.expires > now() and tok.kind == "telegram":
                    u = db.get(User, tok.user_id)
                    if u.active and (not previous or previous.id == u.id):
                        u.tg_chat, u.tg_on = chat_id, True
                    db.delete(tok)
        return

    reply_payload = None
    with Session.begin() as db:
        u = db.scalar(select(User).where(User.tg_chat == chat_id))
        if not u or not u.active:
            return
        plan = db.get(Plan, effective(u))

        if cmd == "/watch":
            if not arg or len(arg) < 5:
                reply_payload = {
                    "chat_id": chat_id,
                    "text": "Usage: /watch <career goal>\nExample: /watch Grade 9 Assistant Programmer or Django jobs in Dhaka",
                }
            elif not plan or plan.ai_watches_limit <= 0:
                reply_payload = {
                    "chat_id": chat_id,
                    "text": "AI Job Watches require the Pro plan.",
                }
            else:
                count = db.scalar(
                    select(func.count(AgentWatch.id)).where(AgentWatch.user_id == u.id)
                ) or 0
                if count >= plan.ai_watches_limit:
                    reply_payload = {
                        "chat_id": chat_id,
                        "text": f"AI watch limit ({plan.ai_watches_limit}) reached. Remove one in JobWatch BD first.",
                    }
                else:
                    w = AgentWatch(
                        user_id=u.id,
                        name=arg[:60],
                        prompt=arg[:500],
                        queries=[],
                        include_social=True,
                        cadence_hours=12,
                        enabled=True,
                        next_run=now(),
                    )
                    db.add(w)
                    db.flush()
                    reply_payload = {
                        "chat_id": chat_id,
                        "text": f"AI Watch #{w.id} created: {w.name}\nScout will scan the open web for matching Bangladesh roles.",
                    }

        elif cmd == "/brief":
            if not plan or not plan.briefings:
                reply_payload = {
                    "chat_id": chat_id,
                    "text": "Smart briefings require the Pro plan.",
                }
            else:
                pkey = companion.current_period_key("daily")
                built = companion.build_briefing(db, u)
                companion.send_briefing(db, u, pkey, force=True)
                if built:
                    summary = f"{built[0]}\n\n{built[1]}"
                else:
                    summary = "Job Briefing · No urgent deadlines within 72 hours."
                reply_payload = {"chat_id": chat_id, "text": summary[:3800]}

        elif cmd == "/status":
            rows = list(
                db.execute(
                    select(Saved, Job)
                    .join(Job, Saved.job_id == Job.id)
                    .where(
                        Saved.user_id == u.id,
                        Saved.status.in_(("saved", "preparing")),
                        Job.deadline >= today(),
                    )
                    .order_by(Job.deadline)
                    .limit(10)
                )
            )
            if not rows:
                reply_payload = {
                    "chat_id": chat_id,
                    "text": "No upcoming saved or preparing deadlines right now.",
                }
            else:
                lines = ["Upcoming saved deadlines (Dhaka):"]
                for s, j in rows:
                    lines.append(f"• {j.title} · {j.org} [{s.status}] — {j.deadline}")
                reply_payload = {"chat_id": chat_id, "text": "\n".join(lines)[:3800]}

        elif msg.get("photo"):
            photos = msg["photo"]
            chosen = photos[-1]
            if chosen.get("file_size", 0) > social_capture.MAX_IMAGE_BYTES:
                reply_payload = {
                    "chat_id": chat_id,
                    "text": "Photo exceeds the 6 MiB limit. Please send a smaller screenshot.",
                }
            else:
                try:
                    info = bot("getFile", {"file_id": chosen["file_id"]})
                    img_bytes = download_telegram_file(info["file_path"])
                    caption = (msg.get("caption") or "").strip()
                    res = social_capture.capture(
                        db,
                        u,
                        text=caption,
                        image_bytes=img_bytes,
                        auto_remind=True,
                    )
                    j = res["job"]
                    warn_note = (
                        "\n⚠️ Deadline not found — set 14-day review date; edit in app."
                        if "no_deadline" in res["warnings"]
                        else ""
                    )
                    reply_payload = {
                        "chat_id": chat_id,
                        "text": (
                            f"Captured privately · {j.title}\n"
                            f"Org: {j.org}\n"
                            f"Deadline: {j.deadline} (Dhaka){warn_note}"
                        )[:3800],
                        "reply_markup": _inline_keyboard(j.id),
                    }
                except (
                    social_capture.QuotaExceeded,
                    social_capture.LoginWallError,
                    ValueError,
                ) as exc:
                    reply_payload = {"chat_id": chat_id, "text": str(exc)[:500]}
                except (
                    httpx.HTTPError,
                    subprocess.CalledProcessError,
                    subprocess.TimeoutExpired,
                    OSError,
                    json.JSONDecodeError,
                ):
                    reply_payload = {
                        "chat_id": chat_id,
                        "text": "Could not read that screenshot right now. Please try a clearer image or paste the post text.",
                    }

        elif raw_text and not raw_text.startswith("/") and len(raw_text) >= 40:
            try:
                res = social_capture.capture(
                    db, u, text=raw_text, auto_remind=True
                )
                j = res["job"]
                warn_note = (
                    "\n⚠️ Deadline not found — set 14-day review date; edit in app."
                    if "no_deadline" in res["warnings"]
                    else ""
                )
                reply_payload = {
                    "chat_id": chat_id,
                    "text": (
                        f"Captured privately · {j.title}\n"
                        f"Org: {j.org}\n"
                        f"Deadline: {j.deadline} (Dhaka){warn_note}"
                    )[:3800],
                    "reply_markup": _inline_keyboard(j.id),
                }
            except (
                social_capture.QuotaExceeded,
                social_capture.LoginWallError,
                ValueError,
            ) as exc:
                reply_payload = {"chat_id": chat_id, "text": str(exc)[:500]}
            except (
                httpx.HTTPError,
                subprocess.CalledProcessError,
                subprocess.TimeoutExpired,
                OSError,
                json.JSONDecodeError,
            ):
                reply_payload = {
                    "chat_id": chat_id,
                    "text": "Could not process that post right now. Please try again shortly.",
                }

    if reply_payload:
        _safe_bot("sendMessage", reply_payload)


def telegram_updates(offset):
    if not configured()["telegram"]:
        return offset
    events = bot(
        "getUpdates",
        {
            "offset": offset,
            "allowed_updates": ["message", "callback_query"],
            "timeout": 0,
        },
    )
    for e in events:
        offset = e["update_id"] + 1
        try:
            if e.get("callback_query"):
                _handle_callback_query(e["callback_query"])
            elif e.get("message"):
                _handle_private_message(e["message"])
        except Exception as exc:  # noqa: BLE001 - never let a poison-pill update stall polling
            log.warning(
                "Telegram update %s failed: %s", e.get("update_id"), type(exc).__name__
            )
    return offset


def allowed(user, plan, channel):
    if channel == "email":
        return plan.email and user.verified and user.mail_on
    if channel == "push":
        return bool(plan.push and user.push_on)
    return plan.telegram and user.tg_on and bool(user.tg_chat)


def notify(db, user, key, kind, title, body, job=None, external=True):
    from . import live_bus

    if db.scalar(select(Notice.id).where(Notice.user_id == user.id, Notice.key == key)):
        return
    n = Notice(
        user_id=user.id,
        job_id=job.id if job else None,
        key=key,
        kind=kind,
        title=title,
        body=body,
    )
    db.add(n)
    db.flush()
    live_bus.defer_notice(db, user.id, n)
    if external:
        plan = db.get(Plan, effective(user))
        # Remote crawlers share the outbox with the app. Credentials stay on the
        # delivery host. Never consume a user's match without queuing its alert.
        queue_only = os.getenv("CRAWLER_QUEUE_ONLY") == "1"
        for channel, ready in configured().items():
            if (ready or queue_only) and allowed(user, plan, channel):
                db.add(Delivery(notice_id=n.id, channel=channel))


class _SafePushSession(requests.Session):
    """Hardened requests.Session for pywebpush: no proxy env, no redirects, public HTTPS only."""

    def __init__(self):
        super().__init__()
        self.trust_env = False

    def request(self, method, url, *args, **kwargs):
        from . import net_guard

        net_guard.validate_public_url(url)
        kwargs["allow_redirects"] = False
        return super().request(method, url, *args, **kwargs)


def deliver(limit=25):
    if os.getenv("CRAWLER_QUEUE_ONLY") == "1":
        return
    # Claim the next delivery before network I/O, including during rolling deploys.
    for _ in range(limit):
        with Session.begin() as db:
            row = db.scalar(
                select(Delivery)
                .where(Delivery.status == "pending", Delivery.next_try <= now())
                .order_by(Delivery.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if not row:
                return
            n = db.get(Notice, row.notice_id)
            u = db.get(User, n.user_id)
            if n.job_id and n.kind in ("match", "reminder"):
                j = db.get(Job, n.job_id)
                if (
                    not j
                    or j.deadline < today()
                    or (j.closes and j.closes <= now())
                    or j.deadline not in n.body
                ):
                    row.status = "cancelled"
                    continue
            elif n.job_id and n.kind == "exam":
                saved_row = db.get(Saved, (u.id, n.job_id))
                if not saved_row or saved_row.status == "dismissed":
                    row.status = "cancelled"
                    continue
            if not u.active or not allowed(u, db.get(Plan, effective(u)), row.channel):
                row.status = "cancelled"
                continue
            push_subs = []
            if row.channel == "push":
                push_subs = [
                    {
                        "id": s.id,
                        "endpoint": s.endpoint,
                        "p256dh": s.p256dh,
                        "auth": s.auth,
                    }
                    for s in db.scalars(
                        select(PushSubscription).where(PushSubscription.user_id == u.id)
                    )
                ]
                if not push_subs:
                    row.status = "cancelled"
                    continue
            target = u.email if row.channel == "email" else u.tg_chat
            subject = "JobWatch BD · " + " ".join(n.title.split())
            base_url = (
                os.getenv("PUBLIC_URL")
                or os.getenv("RENDER_EXTERNAL_URL")
                or "http://127.0.0.1:8765"
            ).rstrip("/")
            body_short = n.body[:220]
            text = n.body + "\n" + base_url + "/#inbox"
            channel, row_id, job_id, kind, uid = (
                row.channel,
                row.id,
                n.job_id,
                n.kind,
                u.id,
            )
            row.next_try = now() + 90
        dead_sub_ids = []
        try:
            if channel == "email":
                mail(target, subject, text)
                result = "accepted"
            elif channel == "push":
                from . import net_guard

                push_payload = json.dumps(
                    {"title": subject, "body": body_short, "url": "/#inbox"}
                )
                sent_any = False
                with _SafePushSession() as push_session:
                    for sub in push_subs:
                        try:
                            net_guard.validate_public_url(sub["endpoint"])
                            pywebpush.webpush(
                                subscription_info={
                                    "endpoint": sub["endpoint"],
                                    "keys": {
                                        "p256dh": sub["p256dh"],
                                        "auth": sub["auth"],
                                    },
                                },
                                data=push_payload,
                                vapid_private_key=os.environ["VAPID_PRIVATE_KEY"],
                                vapid_claims={"sub": os.environ["VAPID_SUBJECT"]},
                                timeout=10,
                                requests_session=push_session,
                            )
                            sent_any = True
                        except net_guard.UnsafeURL:
                            dead_sub_ids.append(sub["id"])
                        except pywebpush.WebPushException as exc:
                            status = getattr(
                                getattr(exc, "response", None), "status_code", None
                            )
                            if status in (404, 410):
                                dead_sub_ids.append(sub["id"])
                        except Exception as exc:  # noqa: BLE001 - continue remaining subscriptions
                            log.warning("Web push attempt failed: %s", type(exc).__name__)
                if sent_any:
                    result = "accepted"
                elif dead_sub_ids and len(dead_sub_ids) == len(push_subs):
                    result = "cancelled"
                else:
                    result = "pending"
            else:
                payload = {
                    "chat_id": target,
                    "text": (subject + "\n" + text)[:3800],
                }
                if job_id and kind in ("match", "reminder"):
                    payload["reply_markup"] = _inline_keyboard(job_id)
                bot("sendMessage", payload)
                result = "accepted"
        except Exception:  # noqa: BLE001 - provider failures retry with a bound and no sensitive logging
            result = "pending"
        with Session.begin() as db:
            if dead_sub_ids:
                db.execute(
                    delete(PushSubscription).where(
                        PushSubscription.id.in_(dead_sub_ids)
                    )
                )
                remaining = (
                    db.scalar(
                        select(func.count(PushSubscription.id)).where(
                            PushSubscription.user_id == uid
                        )
                    )
                    or 0
                )
                if remaining == 0:
                    usr = db.get(User, uid)
                    if usr:
                        usr.push_on = False
            row = db.get(Delivery, row_id)
            row.attempts += 1
            row.next_try = now() + min(3600, 30 * 2**row.attempts)
            row.status = (
                "failed" if result == "pending" and row.attempts >= 5 else result
            )
