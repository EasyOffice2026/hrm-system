import json
import os
import re
import secrets
from collections import Counter
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.branch import Branch
from app.models.hr import Brand, Employee
from app.models.user import User
from app.models.whatsapp import WhatsAppBroadcast, WhatsAppMessage, WhatsAppSettings, WhatsAppTranslation
from app.services.whatsapp import (
    LANGUAGES, MAX_TEXT, ProviderError, Translator, employee_language, employee_phone, encrypt_secret,
    decrypt_secret, in_conversation_window, normalize_phone, personalize, source_hash,
)
from app.services import whatsapp_worker as worker
from app.utils.auth import get_current_user

router = APIRouter(prefix="/api/whatsapp", tags=["whatsapp"])

SENDER_ROLES = ("owner", "manager", "accountant")
WEBHOOK_EVENTS = ["message:delivery:update", "message:user:in"]
STATUS_RANK = {"queued": 0, "sending": 1, "sent": 2, "delivered": 3, "read": 4}
CONFIRM_THRESHOLD = 10


def _iso(dt: Optional[datetime]) -> Optional[str]:
    if not dt:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt.isoformat() + "Z"


def _parse_dt(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(400, "Invalid date/time")
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def can_send(user: User) -> bool:
    if user.role not in SENDER_ROLES:
        return False
    if user.role == "owner":
        return True
    tabs = user.get_allowed_tabs()
    return tabs is None or "whatsapp" in tabs


def _require_owner(user: User):
    if user.role != "owner":
        raise HTTPException(403, "Only the owner can configure WhatsApp")


def _check_brand_access(user: User, brand_id: int):
    allowed = user.get_allowed_brands()
    if allowed and brand_id not in allowed:
        raise HTTPException(403, "Not allowed for this company")


def _enabled_settings(db: Session, brand_id: int) -> WhatsAppSettings:
    s = db.query(WhatsAppSettings).filter(WhatsAppSettings.brand_id == brand_id).first()
    if not s or not s.enabled:
        raise HTTPException(403, "WhatsApp messaging is not enabled for this company")
    return s


def _sender_context(db: Session, user: User, brand_id: Optional[int]) -> WhatsAppSettings:
    if not can_send(user):
        raise HTTPException(403, "You do not have permission to send WhatsApp messages")
    if not brand_id:
        raise HTTPException(400, "Select a company first")
    _check_brand_access(user, brand_id)
    return _enabled_settings(db, brand_id)


def _branch_ids(db: Session, brand_id: int) -> list:
    return [b.id for b in db.query(Branch.id).filter(Branch.brand_id == brand_id).all()]


def _employee_brand(db: Session, emp: Employee) -> Optional[int]:
    b = db.query(Branch.brand_id).filter(Branch.id == emp.branch_id).first()
    return b.brand_id if b else None


def _is_left(emp: Employee) -> bool:
    left_on = emp.last_working_date or emp.termination_date
    return (emp.is_active is False) or (left_on is not None and left_on < datetime.now().date())


def _recipient_out(emp: Employee, branch_names: dict) -> dict:
    phone = employee_phone(emp)
    return {
        "id": emp.id, "staff_no": emp.staff_no or "", "name": emp.name, "name_ar": emp.name_ar or "",
        "branch_id": emp.branch_id, "branch": branch_names.get(emp.branch_id, ""),
        "position": emp.position or "", "department": emp.department or "",
        "nationality": emp.nationality or "", "language": employee_language(emp),
        "phone": phone or "", "valid_phone": bool(phone), "opt_in": emp.whatsapp_opt_in is not False,
        "active": not _is_left(emp), "in_window": in_conversation_window(emp),
    }


def _translations(db: Session, text: str, languages: list) -> dict:
    """Return {lang: text} for every requested language, using and filling the cache."""
    text = text.strip()
    src_lang = "ar" if re.search(r"[\u0600-\u06FF]", text) and not re.search(r"[A-Za-z]{3,}", text) else "en"
    h = source_hash(text)
    result, missing = {}, []
    for lang in dict.fromkeys(languages):
        if lang not in LANGUAGES:
            continue
        if lang == src_lang:
            result[lang] = text
            continue
        row = db.query(WhatsAppTranslation).filter(
            WhatsAppTranslation.source_hash == h, WhatsAppTranslation.language == lang).first()
        if row:
            result[lang] = row.text
        else:
            missing.append(lang)
    if missing:
        translated = Translator().translate_many(text, missing)
        for lang, val in translated.items():
            db.add(WhatsAppTranslation(source_hash=h, language=lang, text=val))
            result[lang] = val
        db.commit()
        for lang in missing:
            if lang not in result:
                raise ProviderError(f"Could not translate into {LANGUAGES[lang]['name']}; edit it manually", retryable=False)
    return result


def _msg_out(m: WhatsAppMessage, emp: Optional[Employee] = None) -> dict:
    return {
        "id": m.id, "employee_id": m.employee_id, "broadcast_id": m.broadcast_id,
        "employee_name": emp.name if emp else None, "employee_name_ar": (emp.name_ar or "") if emp else None,
        "direction": m.direction, "phone": m.phone, "language": m.language, "text": m.text,
        "source_text": m.source_text, "msg_type": m.msg_type, "template_id": m.template_id,
        "status": m.status, "error": m.error, "attempts": m.attempts,
        "created_at": _iso(m.created_at), "scheduled_for": _iso(m.next_attempt_at) if m.status == "queued" else None,
        "sent_at": _iso(m.sent_at), "delivered_at": _iso(m.delivered_at), "read_at": _iso(m.read_at),
        "failed_at": _iso(m.failed_at),
    }


# --- Status / settings -------------------------------------------------------------

@router.get("/status")
def status(brand_id: Optional[int] = None, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    enabled = False
    if brand_id:
        allowed = user.get_allowed_brands()
        if not allowed or brand_id in allowed:
            s = db.query(WhatsAppSettings).filter(WhatsAppSettings.brand_id == brand_id).first()
            enabled = bool(s and s.enabled)
    return {
        "enabled": enabled,
        "can_send": enabled and can_send(user),
        "translation_available": Translator().available,
        "languages": [{"code": k, **v} for k, v in LANGUAGES.items()],
    }


def _settings_out(brand: Brand, s: Optional[WhatsAppSettings]) -> dict:
    key = decrypt_secret(s.api_key_enc) if s else None
    templates = worker.get_templates(s) if s else {}
    return {
        "brand_id": brand.id, "brand_name": brand.name_en, "brand_name_ar": brand.name_ar or "",
        "enabled": bool(s and s.enabled), "provider": (s.provider if s else "zoko"),
        "has_api_key": bool(key), "api_key_hint": ("••••" + key[-4:]) if key else "",
        "templates": templates, "webhook_connected": bool(s and s.webhook_id),
    }


@router.get("/settings")
def list_settings(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _require_owner(user)
    rows = {s.brand_id: s for s in db.query(WhatsAppSettings).all()}
    return [_settings_out(b, rows.get(b.id)) for b in db.query(Brand).order_by(Brand.id).all()]


def _get_or_create_settings(db: Session, brand_id: int) -> WhatsAppSettings:
    if not db.query(Brand).filter(Brand.id == brand_id).first():
        raise HTTPException(404, "Company not found")
    s = db.query(WhatsAppSettings).filter(WhatsAppSettings.brand_id == brand_id).first()
    if not s:
        s = WhatsAppSettings(brand_id=brand_id, enabled=False, provider="zoko")
        db.add(s)
        db.flush()
    return s


@router.put("/settings/{brand_id}")
def update_settings(brand_id: int, payload: dict = Body(...), db: Session = Depends(get_db),
                    user: User = Depends(get_current_user)):
    _require_owner(user)
    s = _get_or_create_settings(db, brand_id)
    if "api_key" in payload and payload["api_key"]:
        s.api_key_enc = encrypt_secret(str(payload["api_key"]).strip())
    if "templates" in payload:
        tpl = payload["templates"] or {}
        if not isinstance(tpl, dict):
            raise HTTPException(400, "templates must be an object")
        clean = {}
        for lang, v in tpl.items():
            if lang in LANGUAGES and isinstance(v, dict) and v.get("id"):
                clean[lang] = {"id": str(v["id"]), "lang": str(v.get("lang") or "en")}
        s.templates = json.dumps(clean)
    if "enabled" in payload:
        enabled = bool(payload["enabled"])
        if enabled and not s.api_key_enc:
            raise HTTPException(400, "Add the WhatsApp API key before enabling")
        s.enabled = enabled
    if not s.webhook_token:
        s.webhook_token = secrets.token_urlsafe(24)
    db.commit()
    brand = db.query(Brand).filter(Brand.id == brand_id).first()
    return _settings_out(brand, s)


@router.post("/settings/{brand_id}/test")
def test_connection(brand_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _require_owner(user)
    s = db.query(WhatsAppSettings).filter(WhatsAppSettings.brand_id == brand_id).first()
    client = worker.client_for(s) if s else None
    if not client:
        raise HTTPException(400, "Add the WhatsApp API key first")
    try:
        rows = client.templates()
    except ProviderError as e:
        raise HTTPException(400, str(e))
    templates = [
        {"id": t.get("templateId"), "lang": t.get("templateLanguage") or "en", "type": t.get("templateType"),
         "variables": t.get("templateVariableCount") or 0, "text": (t.get("templateDesc") or "").strip()}
        for t in rows if t.get("templateId")
    ]
    return {"ok": True, "templates": templates}


def _public_url(request: Request) -> str:
    base = os.environ.get("PUBLIC_URL")
    if base:
        return base.rstrip("/")
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    return f"{proto}://{request.headers.get('host', request.url.netloc)}"


@router.post("/settings/{brand_id}/webhook")
def connect_webhook(brand_id: int, request: Request, db: Session = Depends(get_db),
                    user: User = Depends(get_current_user)):
    _require_owner(user)
    s = _get_or_create_settings(db, brand_id)
    client = worker.client_for(s)
    if not client:
        raise HTTPException(400, "Add the WhatsApp API key first")
    if not s.webhook_token:
        s.webhook_token = secrets.token_urlsafe(24)
    url = f"{_public_url(request)}/api/whatsapp/webhook/{s.webhook_token}"
    try:
        registered = {e for w in client.list_webhooks() if w.get("url") == url for e in (w.get("events") or [])}
        ids = []
        for event in WEBHOOK_EVENTS:
            if event not in registered:
                ids.append(client.create_webhook(url, [event]).get("id") or "registered")
        s.webhook_id = s.webhook_id or (ids[0] if ids else "registered")
    except ProviderError as e:
        raise HTTPException(400, str(e))
    db.commit()
    return {"ok": True, "webhook_connected": True}


# --- Composing ----------------------------------------------------------------------

@router.post("/translate-preview")
def translate_preview(payload: dict = Body(...), db: Session = Depends(get_db),
                      user: User = Depends(get_current_user)):
    brand_id = payload.get("brand_id")
    _sender_context(db, user, brand_id)
    text = (payload.get("text") or "").strip()
    if not text:
        raise HTTPException(400, "Message is empty")
    if len(text) > MAX_TEXT:
        raise HTTPException(400, "Message is too long")
    langs = [lang for lang in (payload.get("languages") or []) if lang in LANGUAGES]
    try:
        return {"translations": _translations(db, text, langs)}
    except ProviderError as e:
        raise HTTPException(502, str(e))


@router.get("/recipients")
def recipients(brand_id: Optional[int] = None, branch_id: Optional[int] = None, department: str = "",
               nationality: str = "", language: str = "", position: str = "", include_inactive: bool = False,
               db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _sender_context(db, user, brand_id)
    branches = db.query(Branch).filter(Branch.brand_id == brand_id).all()
    names = {b.id: b.name for b in branches}
    q = db.query(Employee).filter(Employee.branch_id.in_(list(names) or [-1]))
    if branch_id:
        q = q.filter(Employee.branch_id == branch_id)
    rows = []
    for emp in q.order_by(Employee.name).all():
        r = _recipient_out(emp, names)
        if not include_inactive and not r["active"]:
            continue
        if department and r["department"].lower() != department.lower():
            continue
        if nationality and r["nationality"].lower() != nationality.lower():
            continue
        if position and r["position"].lower() != position.lower():
            continue
        if language and r["language"] != language:
            continue
        rows.append(r)
    sendable = [r for r in rows if r["valid_phone"] and r["opt_in"]]
    return {
        "recipients": rows,
        "total": len(rows),
        "sendable": len(sendable),
        "languages": dict(Counter(r["language"] for r in sendable)),
    }


def _queue(db: Session, *, brand_id: int, emp: Employee, user: User, language: str, source: str, text: str,
           broadcast_id: Optional[int] = None, scheduled_at: Optional[datetime] = None) -> WhatsAppMessage:
    m = WhatsAppMessage(
        brand_id=brand_id, employee_id=emp.id, broadcast_id=broadcast_id, sender_user_id=user.id,
        direction="out", phone=employee_phone(emp), language=language, source_text=source,
        text=personalize(text, emp, language)[:MAX_TEXT], status="queued", next_attempt_at=scheduled_at,
    )
    db.add(m)
    return m


@router.post("/send")
def send_message(payload: dict = Body(...), db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    emp = db.query(Employee).filter(Employee.id == payload.get("employee_id")).first()
    if not emp:
        raise HTTPException(404, "Employee not found")
    brand_id = _employee_brand(db, emp)
    _sender_context(db, user, brand_id)
    if not employee_phone(emp):
        raise HTTPException(400, "Employee has no valid WhatsApp number")
    if emp.whatsapp_opt_in is False:
        raise HTTPException(400, "Employee has opted out of WhatsApp messages")
    source = (payload.get("text") or "").strip()
    if not source:
        raise HTTPException(400, "Message is empty")
    language = payload.get("language") or employee_language(emp)
    if language not in LANGUAGES:
        raise HTTPException(400, "Unsupported language")
    text = (payload.get("translated_text") or "").strip()
    if not text:
        try:
            text = _translations(db, source, [language])[language]
        except ProviderError as e:
            raise HTTPException(502, str(e))
    m = _queue(db, brand_id=brand_id, emp=emp, user=user, language=language, source=source, text=text)
    db.commit()
    worker.kick()
    return _msg_out(m, emp)


@router.get("/messages")
def employee_messages(employee_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    emp = db.query(Employee).filter(Employee.id == employee_id).first()
    if not emp:
        raise HTTPException(404, "Employee not found")
    _sender_context(db, user, _employee_brand(db, emp))
    rows = (db.query(WhatsAppMessage).filter(WhatsAppMessage.employee_id == employee_id)
            .order_by(WhatsAppMessage.id.desc()).limit(50).all())
    return {
        "messages": [_msg_out(m) for m in reversed(rows)],
        "in_window": in_conversation_window(emp),
        "phone": employee_phone(emp) or "",
        "language": employee_language(emp),
    }


# --- Broadcasts ---------------------------------------------------------------------

def _broadcast_counts(db: Session, bid: int) -> dict:
    counts = Counter(s for (s,) in db.query(WhatsAppMessage.status).filter(WhatsAppMessage.broadcast_id == bid).all())
    return {k: counts.get(k, 0) for k in ("queued", "sending", "sent", "delivered", "read", "failed", "cancelled")}


def _broadcast_out(db: Session, b: WhatsAppBroadcast) -> dict:
    sender = db.query(User.full_name).filter(User.id == b.created_by).first() if b.created_by else None
    return {
        "id": b.id, "brand_id": b.brand_id, "title": b.title or "", "source_text": b.source_text,
        "translations": json.loads(b.translations or "{}"), "filters": json.loads(b.filters or "{}"),
        "total": b.total, "status": b.status, "scheduled_at": _iso(b.scheduled_at),
        "created_at": _iso(b.created_at), "completed_at": _iso(b.completed_at),
        "created_by": sender.full_name if sender else "", "counts": _broadcast_counts(db, b.id),
    }


@router.post("/broadcast")
def create_broadcast(payload: dict = Body(...), db: Session = Depends(get_db),
                     user: User = Depends(get_current_user)):
    brand_id = payload.get("brand_id")
    _sender_context(db, user, brand_id)
    source = (payload.get("text") or "").strip()
    if not source:
        raise HTTPException(400, "Message is empty")
    if len(source) > MAX_TEXT:
        raise HTTPException(400, "Message is too long")
    ids = [int(i) for i in (payload.get("employee_ids") or [])]
    if not ids:
        raise HTTPException(400, "Select at least one employee")
    branch_ids = _branch_ids(db, brand_id)
    emps = db.query(Employee).filter(Employee.id.in_(ids), Employee.branch_id.in_(branch_ids or [-1])).all()
    if len(emps) != len(set(ids)):
        raise HTTPException(403, "Some selected employees do not belong to this company")
    sendable = [e for e in emps if employee_phone(e) and e.whatsapp_opt_in is not False]
    skipped = len(emps) - len(sendable)
    if not sendable:
        raise HTTPException(400, "None of the selected employees has a valid WhatsApp number")
    if len(sendable) > CONFIRM_THRESHOLD and not payload.get("confirmed"):
        raise HTTPException(409, f"Confirm sending to {len(sendable)} employees")
    scheduled_at = _parse_dt(payload.get("scheduled_at"))
    if scheduled_at and scheduled_at <= worker.utcnow():
        scheduled_at = None
    langs = sorted({employee_language(e) for e in sendable})
    given = {k: str(v).strip() for k, v in (payload.get("translations") or {}).items()
             if k in LANGUAGES and str(v).strip()}
    try:
        auto = _translations(db, source, [lang for lang in langs if lang not in given])
    except ProviderError as e:
        raise HTTPException(502, str(e))
    translations = {**auto, **given}
    b = WhatsAppBroadcast(
        brand_id=brand_id, created_by=user.id, title=(payload.get("title") or "").strip()[:200] or None,
        source_text=source, filters=json.dumps(payload.get("filters") or {}),
        translations=json.dumps({k: translations[k] for k in langs}, ensure_ascii=False),
        total=len(sendable), scheduled_at=scheduled_at, status="scheduled" if scheduled_at else "queued",
    )
    db.add(b)
    db.flush()
    for e in sendable:
        lang = employee_language(e)
        _queue(db, brand_id=brand_id, emp=e, user=user, language=lang, source=source, text=translations[lang],
               broadcast_id=b.id, scheduled_at=scheduled_at)
    db.commit()
    worker.kick()
    out = _broadcast_out(db, b)
    out["skipped"] = skipped
    return out


@router.get("/broadcasts")
def list_broadcasts(brand_id: Optional[int] = None, db: Session = Depends(get_db),
                    user: User = Depends(get_current_user)):
    _sender_context(db, user, brand_id)
    rows = (db.query(WhatsAppBroadcast).filter(WhatsAppBroadcast.brand_id == brand_id)
            .order_by(WhatsAppBroadcast.id.desc()).limit(100).all())
    return [_broadcast_out(db, b) for b in rows]


def _own_broadcast(db: Session, user: User, bid: int) -> WhatsAppBroadcast:
    b = db.query(WhatsAppBroadcast).filter(WhatsAppBroadcast.id == bid).first()
    if not b:
        raise HTTPException(404, "Broadcast not found")
    _sender_context(db, user, b.brand_id)
    return b


@router.get("/broadcasts/{bid}")
def broadcast_detail(bid: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    b = _own_broadcast(db, user, bid)
    msgs = db.query(WhatsAppMessage).filter(WhatsAppMessage.broadcast_id == bid).order_by(WhatsAppMessage.id).all()
    emps = {e.id: e for e in db.query(Employee).filter(
        Employee.id.in_([m.employee_id for m in msgs if m.employee_id] or [-1])).all()}
    out = _broadcast_out(db, b)
    out["messages"] = [_msg_out(m, emps.get(m.employee_id)) for m in msgs]
    return out


@router.post("/broadcasts/{bid}/resend-failed")
def resend_failed(bid: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    b = _own_broadcast(db, user, bid)
    failed = db.query(WhatsAppMessage).filter(WhatsAppMessage.broadcast_id == bid,
                                              WhatsAppMessage.status == "failed").all()
    for m in failed:
        m.status, m.attempts, m.next_attempt_at, m.failed_at = "queued", 0, None, None
    if failed:
        b.status, b.completed_at = "queued", None
    db.commit()
    worker.kick()
    return {"requeued": len(failed)}


@router.post("/broadcasts/{bid}/cancel")
def cancel_broadcast(bid: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    b = _own_broadcast(db, user, bid)
    n = db.query(WhatsAppMessage).filter(WhatsAppMessage.broadcast_id == bid,
                                         WhatsAppMessage.status == "queued").update({"status": "cancelled"})
    b.status = "cancelled"
    b.completed_at = worker.utcnow()
    db.commit()
    return {"cancelled": n}


# --- Provider webhook -----------------------------------------------------------------

def _apply_delivery(db: Session, brand_id: int, event: dict):
    pid = event.get("id")
    status = (event.get("deliveryStatus") or "").lower()
    if not pid or status not in ("sent", "delivered", "read", "failed"):
        return
    m = db.query(WhatsAppMessage).filter(WhatsAppMessage.brand_id == brand_id,
                                         WhatsAppMessage.provider_message_id == pid).first()
    if not m:
        return
    now = worker.utcnow()
    if status == "failed":
        if m.status not in ("delivered", "read"):
            m.status, m.failed_at = "failed", now
            m.error = event.get("errorMessage") or event.get("error") or "WhatsApp could not deliver the message"
        return
    if STATUS_RANK.get(status, 0) > STATUS_RANK.get(m.status, -1) or m.status == "failed":
        m.status = status
        m.error = None
    if status in ("delivered", "read") and not m.delivered_at:
        m.delivered_at = now
    if status == "read" and not m.read_at:
        m.read_at = now


def _apply_inbound(db: Session, brand_id: int, event: dict):
    phone = normalize_phone(event.get("platformSenderId"))
    if not phone:
        return
    branch_ids = _branch_ids(db, brand_id)
    match = None
    for emp in db.query(Employee).filter(Employee.branch_id.in_(branch_ids or [-1])).all():
        if employee_phone(emp) == phone:
            match = emp
            break
    if match is None:
        return  # not an employee (e.g. a customer chat on the same number)
    pid = event.get("id")
    if pid and db.query(WhatsAppMessage.id).filter(WhatsAppMessage.brand_id == brand_id,
                                                   WhatsAppMessage.provider_message_id == pid).first():
        return
    match.whatsapp_last_inbound_at = worker.utcnow()
    db.add(WhatsAppMessage(
        brand_id=brand_id, employee_id=match.id, direction="in", phone=phone, language=None,
        text=(event.get("text") or event.get("fileCaption") or f"[{event.get('type') or 'message'}]")[:MAX_TEXT],
        msg_type=event.get("type"), status="received", provider_message_id=pid,
    ))


@router.post("/webhook/{token}")
async def webhook(token: str, request: Request, db: Session = Depends(get_db)):
    s = db.query(WhatsAppSettings).filter(WhatsAppSettings.webhook_token == token).first()
    if not s or not token:
        raise HTTPException(404, "Not found")
    try:
        body = await request.json()
    except ValueError:
        return {"ok": True}
    events = body if isinstance(body, list) else [body]
    for ev in events:
        if not isinstance(ev, dict):
            continue
        kind = ev.get("event")
        if kind == "message:delivery:update":
            _apply_delivery(db, s.brand_id, ev)
        elif kind == "message:user:in":
            _apply_inbound(db, s.brand_id, ev)
    db.commit()
    return {"ok": True}
