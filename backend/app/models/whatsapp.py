from sqlalchemy import Column, Integer, String, Boolean, DateTime, ForeignKey, Text, UniqueConstraint
from datetime import datetime, timezone
from app.database import Base


def _now():
    return datetime.now(timezone.utc)


class WhatsAppSettings(Base):
    """Per-company WhatsApp configuration; messaging is off unless `enabled`."""
    __tablename__ = "wa_settings"

    id = Column(Integer, primary_key=True, index=True)
    brand_id = Column(Integer, ForeignKey("brands.id"), unique=True, nullable=False)
    enabled = Column(Boolean, default=False, nullable=False)
    provider = Column(String, default="zoko", nullable=False)
    api_key_enc = Column(Text, nullable=True)
    api_base = Column(String, default="https://chat.zoko.io/v2", nullable=False)
    # JSON object: {"en": {"id": "...", "lang": "en"}, "ar": {...}}; "en" is the fallback
    templates = Column(Text, nullable=True)
    webhook_token = Column(String, nullable=True, index=True)
    webhook_id = Column(String, nullable=True)
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class WhatsAppBroadcast(Base):
    __tablename__ = "wa_broadcasts"

    id = Column(Integer, primary_key=True, index=True)
    brand_id = Column(Integer, ForeignKey("brands.id"), nullable=False, index=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    title = Column(String, nullable=True)
    source_text = Column(Text, nullable=False)
    filters = Column(Text, nullable=True)  # JSON
    translations = Column(Text, nullable=True)  # JSON {lang: text}
    total = Column(Integer, default=0)
    scheduled_at = Column(DateTime, nullable=True)
    status = Column(String, default="queued")  # queued, sending, completed, cancelled
    created_at = Column(DateTime, default=_now)
    completed_at = Column(DateTime, nullable=True)


class WhatsAppMessage(Base):
    __tablename__ = "wa_messages"

    id = Column(Integer, primary_key=True, index=True)
    brand_id = Column(Integer, ForeignKey("brands.id"), nullable=False, index=True)
    employee_id = Column(Integer, ForeignKey("employees.id"), nullable=True, index=True)
    broadcast_id = Column(Integer, ForeignKey("wa_broadcasts.id"), nullable=True, index=True)
    sender_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    direction = Column(String, default="out", nullable=False)  # out, in
    phone = Column(String, nullable=False)  # E.164 with +
    language = Column(String, nullable=True)
    source_text = Column(Text, nullable=True)
    text = Column(Text, nullable=False)  # final text delivered (translated)
    msg_type = Column(String, nullable=True)  # text, template
    template_id = Column(String, nullable=True)
    status = Column(String, default="queued", index=True)  # queued, sending, sent, delivered, read, failed, cancelled, received
    provider_message_id = Column(String, nullable=True, index=True)
    error = Column(Text, nullable=True)
    attempts = Column(Integer, default=0, nullable=False)
    next_attempt_at = Column(DateTime, nullable=True, index=True)
    created_at = Column(DateTime, default=_now)
    sent_at = Column(DateTime, nullable=True)
    delivered_at = Column(DateTime, nullable=True)
    read_at = Column(DateTime, nullable=True)
    failed_at = Column(DateTime, nullable=True)


class WhatsAppTranslation(Base):
    """Cache: one translation per (source hash, language)."""
    __tablename__ = "wa_translations"
    __table_args__ = (UniqueConstraint("source_hash", "language", name="uq_wa_translation"),)

    id = Column(Integer, primary_key=True, index=True)
    source_hash = Column(String, nullable=False, index=True)
    language = Column(String, nullable=False)
    text = Column(Text, nullable=False)
    created_at = Column(DateTime, default=_now)
