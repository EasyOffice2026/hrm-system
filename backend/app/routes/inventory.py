"""Single sign-on into Nexera Inventory, a separate product with its own database.

HRM issues a short-lived signed token; Inventory verifies it with the shared INVENTORY_SSO_SECRET,
then creates or updates the user in the matching inventory company.
"""
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Body, Depends, HTTPException
from jose import jwt
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.hr import Brand
from app.models.user import User
from app.routes.auth import resolve_allowed_brands
from app.utils.auth import get_current_user

router = APIRouter(prefix="/api/inventory", tags=["inventory"])

SSO_TTL_SECONDS = 60


def inventory_url() -> str:
    return os.environ.get("INVENTORY_URL", "https://nexera-inventory.fly.dev").rstrip("/")


def inventory_role(user: User) -> Optional[str]:
    if user.role == "owner":
        return "owner"
    return user.inventory_role


def _can_use_brand(db: Session, user: User, brand_id: int) -> bool:
    allowed = resolve_allowed_brands(db, user)
    return allowed is None or brand_id in allowed


def _brand(db: Session, user: User, brand_id: Optional[int]) -> Optional[Brand]:
    if not brand_id:
        return None
    brand = db.query(Brand).filter(Brand.id == brand_id).first()
    if not brand or not brand.inventory_enabled or not _can_use_brand(db, user, brand_id):
        return None
    return brand


@router.get("/status")
def status(brand_id: Optional[int] = None, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    role = inventory_role(user)
    configured = bool(os.environ.get("INVENTORY_SSO_SECRET"))
    return {"available": bool(configured and role and _brand(db, user, brand_id)), "role": role}


@router.post("/sso")
def sso(payload: dict = Body(...), db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    secret = os.environ.get("INVENTORY_SSO_SECRET")
    if not secret:
        raise HTTPException(503, "Inventory sign-in is not configured")
    role = inventory_role(user)
    if not role:
        raise HTTPException(403, "You do not have inventory access")
    try:
        brand_id = int(payload.get("brand_id") or 0)
    except (TypeError, ValueError):
        brand_id = 0
    brand = _brand(db, user, brand_id)
    if not brand:
        raise HTTPException(403, "Inventory is not enabled for this company")
    now = datetime.now(timezone.utc)
    token = jwt.encode({
        "iss": "nexera-hrm", "aud": "nexera-inventory", "sub": str(user.id), "jti": secrets.token_urlsafe(16),
        "iat": now, "exp": now + timedelta(seconds=SSO_TTL_SECONDS),
        "username": user.username, "name": user.full_name, "role": role,
        "brand_id": brand.id, "brand_name": brand.name_en, "brand_name_ar": brand.name_ar,
    }, secret, algorithm="HS256")
    return {"url": f"{inventory_url()}/sso#token={token}"}


def _require_owner(user: User):
    if user.role != "owner":
        raise HTTPException(403, "Only the owner can configure inventory")


@router.get("/settings")
def list_settings(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _require_owner(user)
    return [{"brand_id": b.id, "brand_name": b.name_en, "brand_name_ar": b.name_ar,
             "enabled": bool(b.inventory_enabled)}
            for b in db.query(Brand).order_by(Brand.name_en).all()]


@router.put("/settings/{brand_id}")
def update_settings(brand_id: int, payload: dict = Body(...), db: Session = Depends(get_db),
                    user: User = Depends(get_current_user)):
    _require_owner(user)
    brand = db.query(Brand).filter(Brand.id == brand_id).first()
    if not brand:
        raise HTTPException(404, "Company not found")
    brand.inventory_enabled = bool(payload.get("enabled"))
    db.commit()
    return {"brand_id": brand.id, "enabled": brand.inventory_enabled}
