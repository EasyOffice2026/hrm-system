"""Background sender for queued WhatsApp messages (single-process outbox worker)."""
import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import or_

from app.database import SessionLocal, engine
from app.models.hr import Employee
from app.models.whatsapp import WhatsAppBroadcast, WhatsAppMessage, WhatsAppSettings
from app.services.whatsapp import (
    ProviderError, ZokoClient, decrypt_secret, in_conversation_window, template_arg,
)

log = logging.getLogger("whatsapp")

MAX_ATTEMPTS = 3
BACKOFF = [timedelta(minutes=1), timedelta(minutes=5), timedelta(minutes=15)]
BATCH_SIZE = 20
SEND_INTERVAL = 0.25  # seconds between messages, stays well below provider rate limits
POLL_SECONDS = 3

_wake = threading.Event()
_stop = threading.Event()
_thread: Optional[threading.Thread] = None


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def kick():
    _wake.set()


def get_templates(settings: WhatsAppSettings) -> dict:
    try:
        return json.loads(settings.templates or "{}") or {}
    except ValueError:
        return {}


def client_for(settings: WhatsAppSettings) -> Optional[ZokoClient]:
    key = decrypt_secret(settings.api_key_enc)
    return ZokoClient(key, settings.api_base or "https://chat.zoko.io/v2") if key else None


def _fail(m: WhatsAppMessage, error: str):
    m.status = "failed"
    m.error = error[:1000]
    m.failed_at = utcnow()


def send_one(m: WhatsAppMessage, emp: Optional[Employee], settings: Optional[WhatsAppSettings],
             client: Optional[ZokoClient]):
    if settings is None or not settings.enabled:
        return _fail(m, "WhatsApp messaging is disabled for this company")
    if client is None:
        return _fail(m, "WhatsApp API key is not configured")
    if emp is not None and emp.whatsapp_opt_in is False:
        return _fail(m, "Employee has opted out of WhatsApp messages")
    m.attempts = (m.attempts or 0) + 1
    try:
        if emp is not None and in_conversation_window(emp):
            m.msg_type = "text"
            m.template_id = None
            pid = client.send_text(m.phone, m.text)
        else:
            templates = get_templates(settings)
            tpl = templates.get(m.language or "en") or templates.get("en")
            if not tpl or not tpl.get("id"):
                return _fail(m, "No approved WhatsApp template configured for this company")
            m.msg_type = "template"
            m.template_id = tpl["id"]
            pid = client.send_template(m.phone, tpl["id"], tpl.get("lang") or "en", [template_arg(m.text)])
    except ProviderError as e:
        if e.retryable and m.attempts < MAX_ATTEMPTS:
            m.status = "queued"
            m.error = str(e)[:1000]
            m.next_attempt_at = utcnow() + BACKOFF[min(m.attempts - 1, len(BACKOFF) - 1)]
        else:
            _fail(m, str(e))
        return
    m.status = "sent"
    m.provider_message_id = pid or None
    m.error = None
    m.sent_at = utcnow()


def _claim(db, limit: int):
    now = utcnow()
    q = (db.query(WhatsAppMessage)
         .filter(WhatsAppMessage.direction == "out", WhatsAppMessage.status == "queued",
                 or_(WhatsAppMessage.next_attempt_at == None, WhatsAppMessage.next_attempt_at <= now))  # noqa: E711
         .order_by(WhatsAppMessage.id).limit(limit))
    if engine.dialect.name == "postgresql":
        q = q.with_for_update(skip_locked=True)
    rows = q.all()
    for m in rows:
        m.status = "sending"
    db.commit()
    return rows


def _refresh_broadcasts(db, ids):
    for bid in ids:
        b = db.query(WhatsAppBroadcast).filter(WhatsAppBroadcast.id == bid).first()
        if not b or b.status in ("completed", "cancelled"):
            continue
        pending = db.query(WhatsAppMessage.id).filter(
            WhatsAppMessage.broadcast_id == bid, WhatsAppMessage.status.in_(("queued", "sending"))).count()
        if pending == 0:
            b.status = "completed"
            b.completed_at = utcnow()
        elif not (b.scheduled_at and b.scheduled_at > utcnow()):
            b.status = "sending"
    db.commit()


def process_due(db, limit: int = BATCH_SIZE, pause: float = SEND_INTERVAL) -> int:
    rows = _claim(db, limit)
    if not rows:
        return 0
    settings_cache, client_cache, broadcasts = {}, {}, set()
    for m in rows:
        if m.brand_id not in settings_cache:
            s = db.query(WhatsAppSettings).filter(WhatsAppSettings.brand_id == m.brand_id).first()
            settings_cache[m.brand_id] = s
            client_cache[m.brand_id] = client_for(s) if s else None
        emp = db.query(Employee).filter(Employee.id == m.employee_id).first() if m.employee_id else None
        send_one(m, emp, settings_cache[m.brand_id], client_cache[m.brand_id])
        db.commit()
        if m.broadcast_id:
            broadcasts.add(m.broadcast_id)
        if pause:
            time.sleep(pause)
    _refresh_broadcasts(db, broadcasts)
    return len(rows)


def recover_interrupted(db):
    """Messages left in `sending` by a crash may or may not have gone out; never resend them blindly."""
    stuck = db.query(WhatsAppMessage).filter(WhatsAppMessage.status == "sending").all()
    for m in stuck:
        _fail(m, "Sending was interrupted; check the phone before resending")
    db.commit()


def _loop():
    db = SessionLocal()
    try:
        recover_interrupted(db)
    except Exception:
        log.exception("whatsapp: recovery failed")
        db.rollback()
    finally:
        db.close()
    while not _stop.is_set():
        db = SessionLocal()
        try:
            n = process_due(db)
            # Close broadcasts whose scheduled messages were all cancelled/finished without a send cycle.
            open_ids = [b.id for b in db.query(WhatsAppBroadcast.id).filter(
                WhatsAppBroadcast.status.in_(("queued", "scheduled", "sending"))).all()]
            if open_ids:
                _refresh_broadcasts(db, open_ids)
        except Exception:
            log.exception("whatsapp: worker cycle failed")
            db.rollback()
            n = 0
        finally:
            db.close()
        if n:
            continue
        _wake.wait(POLL_SECONDS)
        _wake.clear()


def start_worker():
    global _thread
    if os.environ.get("WA_WORKER_DISABLED") == "1" or (_thread and _thread.is_alive()):
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="whatsapp-worker", daemon=True)
    _thread.start()


def stop_worker():
    _stop.set()
    _wake.set()
