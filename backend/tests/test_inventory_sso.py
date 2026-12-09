import os
import tempfile

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
os.environ["DATABASE_URL"] = f"sqlite:///{_db.name}"
os.environ["WA_WORKER_DISABLED"] = "1"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from jose import jwt  # noqa: E402

from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app.models.hr import Brand  # noqa: E402
from app.models.user import User  # noqa: E402
from app.utils.auth import create_access_token, hash_password  # noqa: E402

SECRET = "sso-test-secret"


@pytest.fixture(scope="module")
def env():
    os.environ["INVENTORY_SSO_SECRET"] = SECRET
    with TestClient(app) as c:
        db = SessionLocal()
        yas = Brand(name_en="Yas Inv", inventory_enabled=True)
        other = Brand(name_en="Other Inv", inventory_enabled=False)
        db.add_all([yas, other])
        db.flush()

        def mk(name, role, inv=None, brands=None):
            u = User(username=name, password_hash=hash_password("x"), full_name=name, role=role, inventory_role=inv)
            u.set_allowed_brands(brands)
            db.add(u)
            db.flush()
            return {"Authorization": f"Bearer {create_access_token({'sub': str(u.id)})}"}

        h = {
            "owner": mk("inv_owner", "owner"),
            "mgr": mk("inv_mgr", "manager", "purchasing", [yas.id]),
            "noinv": mk("inv_none", "manager", None, [yas.id]),
            "outsider": mk("inv_out", "manager", "viewer", [other.id]),
        }
        ids = {"yas": yas.id, "other": other.id}
        db.commit()
        db.close()
        yield c, h, ids


def _claims(url):
    token = url.split("#token=", 1)[1]
    return jwt.decode(token, SECRET, algorithms=["HS256"], audience="nexera-inventory", issuer="nexera-hrm")


def test_sso_token_for_enabled_company(env):
    c, h, ids = env
    assert c.get(f"/api/inventory/status?brand_id={ids['yas']}", headers=h["mgr"]).json()["available"] is True
    r = c.post("/api/inventory/sso", json={"brand_id": ids["yas"]}, headers=h["mgr"])
    assert r.status_code == 200
    claims = _claims(r.json()["url"])
    assert claims["role"] == "purchasing" and claims["brand_id"] == ids["yas"] and claims["username"] == "inv_mgr"
    assert claims["exp"] - claims["iat"] <= 60


def test_owner_gets_owner_role(env):
    c, h, ids = env
    r = c.post("/api/inventory/sso", json={"brand_id": ids["yas"]}, headers=h["owner"])
    assert _claims(r.json()["url"])["role"] == "owner"


def test_denied_cases(env):
    c, h, ids = env
    assert c.post("/api/inventory/sso", json={"brand_id": ids["yas"]}, headers=h["noinv"]).status_code == 403
    assert c.get(f"/api/inventory/status?brand_id={ids['yas']}", headers=h["noinv"]).json()["available"] is False
    assert c.post("/api/inventory/sso", json={"brand_id": ids["yas"]}, headers=h["outsider"]).status_code == 403
    assert c.post("/api/inventory/sso", json={"brand_id": ids["other"]}, headers=h["outsider"]).status_code == 403
    assert c.post("/api/inventory/sso", json={"brand_id": ids["other"]}, headers=h["owner"]).status_code == 403
    assert c.post("/api/inventory/sso", json={"brand_id": ids["yas"]}).status_code == 401


def test_not_available_without_secret(env, monkeypatch):
    c, h, ids = env
    monkeypatch.delenv("INVENTORY_SSO_SECRET")
    assert c.get(f"/api/inventory/status?brand_id={ids['yas']}", headers=h["mgr"]).json()["available"] is False
    assert c.post("/api/inventory/sso", json={"brand_id": ids["yas"]}, headers=h["mgr"]).status_code == 503


def test_settings_owner_only(env):
    c, h, ids = env
    assert c.put(f"/api/inventory/settings/{ids['other']}", json={"enabled": True}, headers=h["mgr"]).status_code == 403
    assert c.put(f"/api/inventory/settings/{ids['other']}", json={"enabled": True}, headers=h["owner"]).status_code == 200
    assert c.post("/api/inventory/sso", json={"brand_id": ids["other"]}, headers=h["outsider"]).status_code == 200
    rows = c.get("/api/inventory/settings", headers=h["owner"]).json()
    assert any(r["brand_id"] == ids["other"] and r["enabled"] for r in rows)


def test_user_inventory_role_field(env):
    c, h, ids = env
    r = c.post("/api/users/", data={"username": "inv_new", "password": "pw123456", "full_name": "N", "role": "manager",
                                    "inventory_role": "workshop"}, headers=h["owner"])
    assert r.status_code == 200
    uid = r.json()["id"]
    row = next(u for u in c.get("/api/users/", headers=h["owner"]).json() if u["id"] == uid)
    assert row["inventory_role"] == "workshop"
    assert c.put(f"/api/users/{uid}", data={"inventory_role": "none"}, headers=h["owner"]).status_code == 200
    row = next(u for u in c.get("/api/users/", headers=h["owner"]).json() if u["id"] == uid)
    assert row["inventory_role"] is None
    assert c.put(f"/api/users/{uid}", data={"inventory_role": "admin"}, headers=h["owner"]).status_code == 400
