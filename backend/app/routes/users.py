from fastapi import APIRouter, Depends, HTTPException, Form, Body
from sqlalchemy.orm import Session
from typing import Optional
from datetime import datetime, timezone
import json

from app.database import get_db
from app.models.user import User
from app.models.branch import Branch
from app.utils.auth import get_current_user, hash_password

router = APIRouter(prefix="/api/users", tags=["users"])


def _parse_brands(raw: Optional[str]) -> Optional[list[int]]:
    """Parse a comma-separated brand id string. Empty/None -> None (all/derive)."""
    if raw is None:
        return None
    raw = raw.strip()
    if not raw:
        return None
    ids = []
    for part in raw.split(","):
        part = part.strip()
        if part.isdigit():
            ids.append(int(part))
    return ids or None


def _parse_expires(raw: Optional[str]) -> Optional[datetime]:
    """ISO-8601 date/datetime string -> aware UTC datetime. Empty -> None (never expires)."""
    if raw is None:
        return None
    raw = raw.strip()
    if not raw or raw == "null":
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(400, "expires_at must be an ISO date/datetime")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


INVENTORY_ROLES = ("owner", "purchasing", "workshop", "viewer")


def _parse_inventory_role(raw: Optional[str]) -> Optional[str]:
    raw = (raw or "").strip().lower()
    if not raw or raw == "none":
        return None
    if raw not in INVENTORY_ROLES:
        raise HTTPException(400, "Invalid inventory role")
    return raw


@router.get("/")
def list_users(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if user.role not in ("owner", "manager", "accountant"):
        raise HTTPException(403, "Not authorized")
    users = db.query(User).order_by(User.id).all()
    scope = set(user.get_allowed_brands() or [])
    if scope:
        branch_brand = {b.id: b.brand_id for b in db.query(Branch.id, Branch.brand_id).all()}

        def in_scope(u: User) -> bool:
            if u.id == user.id:
                return True
            ub = u.get_allowed_brands()
            if ub:
                return bool(scope & set(ub))
            return u.branch_id is not None and branch_brand.get(u.branch_id) in scope

        users = [u for u in users if in_scope(u)]
    return [
        {
            "id": u.id,
            "username": u.username,
            "full_name": u.full_name,
            "role": u.role,
            "branch_id": u.branch_id,
            "is_active": u.is_active,
            "expires_at": u.expires_at.isoformat() if u.expires_at else None,
            "is_expired": u.is_expired(),
            "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None,
            "login_count": u.login_count or 0,
            "allowed_tabs": u.get_allowed_tabs(),
            "allowed_brands": u.get_allowed_brands(),
            "inventory_role": u.inventory_role,
        }
        for u in users
    ]


@router.post("/")
def create_user(
    username: str = Form(...),
    password: str = Form(...),
    full_name: str = Form(...),
    role: str = Form("staff"),
    branch_id: Optional[int] = Form(None),
    allowed_brands: Optional[str] = Form(None),
    expires_at: Optional[str] = Form(None),
    inventory_role: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if user.role != "owner":
        raise HTTPException(403, "Only owner can create users")
    existing = db.query(User).filter(User.username == username).first()
    if existing:
        raise HTTPException(400, "Username already exists")
    new_user = User(
        username=username,
        password_hash=hash_password(password),
        full_name=full_name,
        role=role,
        branch_id=branch_id if role == "staff" else None,
        is_active=True,
        expires_at=_parse_expires(expires_at),
        inventory_role=_parse_inventory_role(inventory_role),
    )
    new_user.set_allowed_brands(_parse_brands(allowed_brands))
    db.add(new_user)
    db.commit()
    db.refresh(new_user)
    return {"id": new_user.id, "username": new_user.username, "message": "User created"}


@router.put("/{user_id}")
def update_user(
    user_id: int,
    username: str = Form(None),
    password: str = Form(None),
    full_name: str = Form(None),
    role: str = Form(None),
    branch_id: Optional[str] = Form(None),
    allowed_brands: Optional[str] = Form(None),
    is_active: str = Form(None),
    expires_at: Optional[str] = Form(None),
    inventory_role: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if user.role != "owner":
        raise HTTPException(403, "Only owner can edit users")
    target = db.query(User).filter(User.id == user_id).first()
    if not target:
        raise HTTPException(404, "User not found")
    if username:
        dup = db.query(User).filter(User.username == username, User.id != user_id).first()
        if dup:
            raise HTTPException(400, "Username already exists")
        target.username = username
    if password:
        target.password_hash = hash_password(password)
    if full_name:
        target.full_name = full_name
    if role:
        target.role = role
        if role != "staff":
            target.branch_id = None
    if branch_id is not None:
        target.branch_id = int(branch_id) if branch_id and branch_id != "null" else None
    if is_active is not None:
        target.is_active = is_active.lower() in ("true", "1", "yes")
    if allowed_brands is not None:
        target.set_allowed_brands(_parse_brands(allowed_brands))
    if expires_at is not None:
        target.expires_at = _parse_expires(expires_at)
    if inventory_role is not None:
        target.inventory_role = _parse_inventory_role(inventory_role)
    db.commit()
    return {"message": "User updated"}


@router.delete("/{user_id}")
def delete_user(
    user_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if user.role != "owner":
        raise HTTPException(403, "Only owner can delete users")
    target = db.query(User).filter(User.id == user_id).first()
    if not target:
        raise HTTPException(404, "User not found")
    if target.id == user.id:
        raise HTTPException(400, "Cannot delete yourself")
    db.delete(target)
    db.commit()
    return {"message": "User deleted"}


@router.put("/{user_id}/permissions")
def update_user_permissions(
    user_id: int,
    payload: dict = Body(...),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if user.role != "owner":
        raise HTTPException(403, "Only owner can manage permissions")
    target = db.query(User).filter(User.id == user_id).first()
    if not target:
        raise HTTPException(404, "User not found")
    tabs = payload.get("allowed_tabs")
    if tabs is not None and not isinstance(tabs, list):
        raise HTTPException(400, "allowed_tabs must be a list or null")
    target.set_allowed_tabs(tabs)
    db.commit()
    return {"message": "Permissions updated", "allowed_tabs": target.get_allowed_tabs()}
