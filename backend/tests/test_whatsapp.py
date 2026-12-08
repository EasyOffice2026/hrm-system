import os
import tempfile
from datetime import timedelta

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
os.environ["DATABASE_URL"] = f"sqlite:///{_db.name}"
os.environ["WA_WORKER_DISABLED"] = "1"
os.environ.pop("OPENAI_API_KEY", None)

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.database import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models.branch import Branch  # noqa: E402
from app.models.hr import Brand, Employee  # noqa: E402
from app.models.user import User  # noqa: E402
from app.models.whatsapp import WhatsAppBroadcast, WhatsAppMessage, WhatsAppSettings, WhatsAppTranslation  # noqa: E402
from app.services import whatsapp as wa  # noqa: E402
from app.services import whatsapp_worker as worker  # noqa: E402
from app.utils.auth import create_access_token  # noqa: E402

client = TestClient(app)


class FakeZoko:
    sent = []
    fail_with = None

    def __init__(self, *a, **k):
        pass

    def send_text(self, phone, text):
        return self._send(("text", phone, text))

    def send_template(self, phone, template_id, lang, args):
        return self._send(("template", phone, template_id, lang, args))

    def _send(self, rec):
        if FakeZoko.fail_with:
            raise FakeZoko.fail_with
        FakeZoko.sent.append(rec)
        return f"pid-{len(FakeZoko.sent)}"


class FakeTranslator:
    calls = []

    def __init__(self):
        pass

    available = True

    def translate_many(self, text, languages):
        FakeTranslator.calls.append((text, tuple(languages)))
        return {lang: f"<{lang}> {text}" for lang in languages}


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    monkeypatch.setattr(worker, "ZokoClient", FakeZoko)
    monkeypatch.setattr("app.routes.whatsapp.Translator", FakeTranslator)
    FakeZoko.sent, FakeZoko.fail_with, FakeTranslator.calls = [], None, []
    db = SessionLocal()
    yas, demo = Brand(id=1, name_en="Yas"), Brand(id=2, name_en="Demo")
    db.add_all([yas, demo])
    db.add_all([Branch(id=1, brand_id=1, name="Yas HQ"), Branch(id=2, brand_id=2, name="Demo HQ")])
    db.add_all([
        User(id=1, username="owner", password_hash="x", full_name="Owner", role="owner"),
        User(id=2, username="yas", password_hash="x", full_name="Yas", role="manager", allowed_brands="[1]"),
        User(id=3, username="staff", password_hash="x", full_name="Staff", role="staff", branch_id=1),
        User(id=4, username="noperm", password_hash="x", full_name="NP", role="manager",
             allowed_brands="[1]", allowed_tabs='["hr"]'),
    ])
    db.add_all([
        Employee(id=1, branch_id=1, name="Ali", phone="50000001", nationality="Egyptian", department="Sales"),
        Employee(id=2, branch_id=1, name="Raj", phone="50000002", nationality="Indian", preferred_language="ml"),
        Employee(id=3, branch_id=1, name="NoPhone", phone=""),
        Employee(id=4, branch_id=1, name="OptOut", phone="50000004", whatsapp_opt_in=False),
        Employee(id=5, branch_id=2, name="DemoEmp", phone="50000005"),
    ])
    db.add(WhatsAppSettings(brand_id=1, enabled=True, api_key_enc=wa.encrypt_secret("k"), webhook_token="tok",
                            templates='{"en": {"id": "support_en", "lang": "en"}, "ar": {"id": "support_ar", "lang": "ar"}}'))
    db.add(WhatsAppSettings(brand_id=2, enabled=False, api_key_enc=wa.encrypt_secret("k2"), webhook_token="tok2"))
    db.commit()
    db.close()
    yield


def h(uid):
    return {"Authorization": f"Bearer {create_access_token({'sub': str(uid)})}"}


def run_worker():
    db = SessionLocal()
    try:
        return worker.process_due(db, pause=0)
    finally:
        db.close()


# --- helpers ---

def test_phone_normalization():
    assert wa.normalize_phone("50000001") == "+96550000001"
    assert wa.normalize_phone("+965 5000-0001") == "+96550000001"
    assert wa.normalize_phone("0096550000001") == "+96550000001"
    assert wa.normalize_phone("+919876543210") == "+919876543210"
    assert wa.normalize_phone("1234") is None
    assert wa.normalize_phone("+96530000001") is None  # invalid Kuwait prefix
    assert wa.normalize_phone("abc12345") is None


def test_language_defaults():
    assert wa.language_for_nationality("Egyptian") == "ar"
    assert wa.language_for_nationality("Pakistani") == "ur"
    assert wa.language_for_nationality("Filipino") == "tl"
    assert wa.language_for_nationality("") == "en"


def test_protect_restore_preserves_tokens():
    text = "Hi {name}, salary KWD 350.500 paid on 01/12/2026 at 10:30. See https://x.io/a"
    masked, tokens = wa.protect(text)
    assert "{name}" not in masked and "350.500" not in masked and "https://" not in masked
    assert wa.restore(masked, tokens) == text
    assert wa.restore(masked.replace("[[0]]", ""), tokens) is None


def test_template_arg_flattens_newlines():
    assert wa.template_arg("a\nb c      d") == "a b c   d"


# --- access control ---

def test_status_and_company_activation():
    assert client.get("/api/whatsapp/status?brand_id=1", headers=h(2)).json()["can_send"] is True
    assert client.get("/api/whatsapp/status?brand_id=2", headers=h(1)).json()["enabled"] is False
    assert client.get("/api/whatsapp/status?brand_id=2", headers=h(2)).json()["enabled"] is False
    assert client.get("/api/whatsapp/status?brand_id=1", headers=h(4)).json()["can_send"] is False


def test_yas_cannot_reach_demo_company():
    assert client.get("/api/whatsapp/recipients?brand_id=2", headers=h(2)).status_code == 403
    r = client.post("/api/whatsapp/send", json={"employee_id": 5, "text": "hi"}, headers=h(2))
    assert r.status_code == 403
    r = client.post("/api/whatsapp/broadcast", json={"brand_id": 1, "text": "hi", "employee_ids": [1, 5]}, headers=h(2))
    assert r.status_code == 403


def test_disabled_company_and_permissions_blocked():
    r = client.post("/api/whatsapp/send", json={"employee_id": 5, "text": "hi"}, headers=h(1))
    assert r.status_code == 403  # demo company not activated
    assert client.post("/api/whatsapp/send", json={"employee_id": 1, "text": "hi"}, headers=h(3)).status_code == 403
    assert client.post("/api/whatsapp/send", json={"employee_id": 1, "text": "hi"}, headers=h(4)).status_code == 403
    assert client.get("/api/whatsapp/settings", headers=h(2)).status_code == 403


def test_settings_owner_only_and_key_hidden():
    r = client.put("/api/whatsapp/settings/2", json={"enabled": True, "api_key": "secret-1234"}, headers=h(1))
    assert r.status_code == 200
    body = r.json()
    assert body["enabled"] is True and body["api_key_hint"] == "••••1234"
    assert "secret-1234" not in r.text
    assert client.put("/api/whatsapp/settings/1", json={"enabled": False}, headers=h(2)).status_code == 403


def test_recipients_filters_and_breakdown():
    r = client.get("/api/whatsapp/recipients?brand_id=1", headers=h(2)).json()
    assert r["total"] == 4 and r["sendable"] == 2
    assert r["languages"] == {"ar": 1, "ml": 1}
    r = client.get("/api/whatsapp/recipients?brand_id=1&department=sales", headers=h(2)).json()
    assert [x["name"] for x in r["recipients"]] == ["Ali"]
    r = client.get("/api/whatsapp/recipients?brand_id=1&language=ml", headers=h(2)).json()
    assert [x["name"] for x in r["recipients"]] == ["Raj"]


# --- sending ---

def test_send_one_uses_template_outside_window_and_caches_translation():
    r = client.post("/api/whatsapp/send", json={"employee_id": 1, "text": "Hello {name}"}, headers=h(2))
    assert r.status_code == 200, r.text
    assert r.json()["text"] == "<ar> Hello Ali"
    assert run_worker() == 1
    assert FakeZoko.sent == [("template", "+96550000001", "support_ar", "ar", ["<ar> Hello Ali"])]
    client.post("/api/whatsapp/send", json={"employee_id": 1, "text": "Hello {name}"}, headers=h(2))
    assert len(FakeTranslator.calls) == 1  # second send served from cache
    db = SessionLocal()
    assert db.query(WhatsAppTranslation).count() == 1
    m = db.query(WhatsAppMessage).first()
    assert m.status == "sent" and m.provider_message_id == "pid-1" and m.sender_user_id == 2
    db.close()


def test_send_free_text_inside_window_and_edited_translation():
    db = SessionLocal()
    db.query(Employee).filter(Employee.id == 2).update({"whatsapp_last_inbound_at": worker.utcnow() - timedelta(hours=1)})
    db.commit()
    db.close()
    r = client.post("/api/whatsapp/send", json={"employee_id": 2, "text": "Hi", "translated_text": "Edited line1\nline2"},
                    headers=h(2))
    assert r.status_code == 200
    run_worker()
    assert FakeZoko.sent == [("text", "+96550000002", "Edited line1\nline2")]
    assert FakeTranslator.calls == []


def test_send_rejects_opt_out_and_missing_phone():
    assert client.post("/api/whatsapp/send", json={"employee_id": 4, "text": "x"}, headers=h(2)).status_code == 400
    assert client.post("/api/whatsapp/send", json={"employee_id": 3, "text": "x"}, headers=h(2)).status_code == 400


def test_retry_with_backoff_then_fail():
    FakeZoko.fail_with = wa.ProviderError("Zoko 429 rate_limit_error", retryable=True)
    client.post("/api/whatsapp/send", json={"employee_id": 1, "text": "x", "translated_text": "x"}, headers=h(2))
    run_worker()
    db = SessionLocal()
    m = db.query(WhatsAppMessage).first()
    assert m.status == "queued" and m.attempts == 1 and m.next_attempt_at > worker.utcnow()
    assert run_worker() == 0  # not due yet
    for _ in range(2):
        db.query(WhatsAppMessage).update({"next_attempt_at": None})
        db.commit()
        run_worker()
    db.expire_all()
    m = db.query(WhatsAppMessage).first()
    assert m.status == "failed" and m.attempts == 3
    db.close()


def test_non_retryable_fails_immediately():
    FakeZoko.fail_with = wa.ProviderError("Zoko 400 validation_error", retryable=False)
    client.post("/api/whatsapp/send", json={"employee_id": 1, "text": "x", "translated_text": "x"}, headers=h(2))
    run_worker()
    db = SessionLocal()
    assert db.query(WhatsAppMessage).first().status == "failed"
    db.close()


def test_missing_template_fails_with_clear_error():
    db = SessionLocal()
    db.query(WhatsAppSettings).filter(WhatsAppSettings.brand_id == 1).update({"templates": "{}"})
    db.commit()
    client.post("/api/whatsapp/send", json={"employee_id": 1, "text": "x", "translated_text": "x"}, headers=h(2))
    run_worker()
    m = db.query(WhatsAppMessage).first()
    assert m.status == "failed" and "template" in m.error
    db.close()


# --- broadcasts ---

def test_broadcast_flow_resend_failed_and_skip():
    r = client.post("/api/whatsapp/broadcast", headers=h(2), json={
        "brand_id": 1, "text": "Meeting at 5", "employee_ids": [1, 2, 3, 4], "translations": {"ml": "ML edited"}})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["total"] == 2 and b["skipped"] == 2
    assert b["translations"] == {"ar": "<ar> Meeting at 5", "ml": "ML edited"}
    FakeZoko.fail_with = wa.ProviderError("bad", retryable=False)
    run_worker()
    d = client.get(f"/api/whatsapp/broadcasts/{b['id']}", headers=h(2)).json()
    assert d["counts"]["failed"] == 2 and d["status"] == "completed"
    FakeZoko.fail_with = None
    assert client.post(f"/api/whatsapp/broadcasts/{b['id']}/resend-failed", headers=h(2)).json()["requeued"] == 2
    run_worker()
    d = client.get(f"/api/whatsapp/broadcasts/{b['id']}", headers=h(2)).json()
    assert d["counts"]["sent"] == 2 and d["status"] == "completed"
    assert {m["text"] for m in d["messages"]} == {"<ar> Meeting at 5", "ML edited"}


def test_broadcast_requires_confirmation_over_ten():
    db = SessionLocal()
    for i in range(11):
        db.add(Employee(id=100 + i, branch_id=1, name=f"E{i}", phone=f"6000{i:04d}"))
    db.commit()
    db.close()
    ids = list(range(100, 111))
    payload = {"brand_id": 1, "text": "x", "employee_ids": ids, "translations": {"en": "x"}}
    assert client.post("/api/whatsapp/broadcast", json=payload, headers=h(2)).status_code == 409
    assert client.post("/api/whatsapp/broadcast", json={**payload, "confirmed": True}, headers=h(2)).status_code == 200


def test_scheduled_broadcast_waits_and_cancel():
    future = (worker.utcnow() + timedelta(hours=2)).isoformat() + "Z"
    b = client.post("/api/whatsapp/broadcast", headers=h(2), json={
        "brand_id": 1, "text": "x", "employee_ids": [1], "translations": {"ar": "x"}, "scheduled_at": future}).json()
    assert b["status"] == "scheduled"
    assert run_worker() == 0
    assert client.post(f"/api/whatsapp/broadcasts/{b['id']}/cancel", headers=h(2)).json()["cancelled"] == 1
    db = SessionLocal()
    assert db.query(WhatsAppBroadcast).first().status == "cancelled"
    db.close()


# --- webhook ---

def test_webhook_status_updates_are_idempotent_and_monotonic():
    client.post("/api/whatsapp/send", json={"employee_id": 1, "text": "x", "translated_text": "x"}, headers=h(2))
    run_worker()
    ev = lambda s: {"event": "message:delivery:update", "id": "pid-1", "deliveryStatus": s}  # noqa: E731
    assert client.post("/api/whatsapp/webhook/tok", json=ev("delivered")).status_code == 200
    client.post("/api/whatsapp/webhook/tok", json=ev("read"))
    client.post("/api/whatsapp/webhook/tok", json=ev("read"))
    client.post("/api/whatsapp/webhook/tok", json=ev("delivered"))  # late, out of order
    db = SessionLocal()
    m = db.query(WhatsAppMessage).first()
    assert m.status == "read" and m.delivered_at and m.read_at
    db.close()
    # another company's webhook token cannot touch Yas messages
    client.post("/api/whatsapp/webhook/tok2", json=ev("failed"))
    db = SessionLocal()
    assert db.query(WhatsAppMessage).first().status == "read"
    db.close()
    assert client.post("/api/whatsapp/webhook/wrong", json=ev("read")).status_code == 404


def test_webhook_inbound_reply_opens_window_and_ignores_customers():
    body = {"event": "message:user:in", "id": "in-1", "platformSenderId": "96550000001", "text": "Thanks",
            "type": "text", "direction": "FROM_CUSTOMER"}
    client.post("/api/whatsapp/webhook/tok", json=body)
    client.post("/api/whatsapp/webhook/tok", json=body)  # duplicate delivery
    client.post("/api/whatsapp/webhook/tok", json={**body, "id": "in-2", "platformSenderId": "96599999999"})
    db = SessionLocal()
    msgs = db.query(WhatsAppMessage).filter(WhatsAppMessage.direction == "in").all()
    assert len(msgs) == 1 and msgs[0].employee_id == 1 and msgs[0].text == "Thanks"
    assert wa.in_conversation_window(db.get(Employee, 1))
    db.close()
    hist = client.get("/api/whatsapp/messages?employee_id=1", headers=h(2)).json()
    assert hist["in_window"] is True and hist["messages"][0]["direction"] == "in"


def test_employee_whatsapp_fields_validated():
    form = {"branch_id": "1", "name": "New", "whatsapp_number": "12", "preferred_language": "ar"}
    assert client.post("/api/hr/employees", data=form, headers=h(1)).status_code == 400
    form["whatsapp_number"] = "55551234"
    r = client.post("/api/hr/employees", data=form, headers=h(1))
    assert r.status_code == 200, r.text
    emps = client.get("/api/hr/employees?brand_id=1", headers=h(1)).json()
    new = [e for e in emps if e["name"] == "New"][0]
    assert new["whatsapp_number"] == "+96555551234" and new["preferred_language"] == "ar"
