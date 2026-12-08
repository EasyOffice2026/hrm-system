"""WhatsApp messaging helpers: phone numbers, languages, secrets, Zoko and OpenAI clients."""
import base64
import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx
from cryptography.fernet import Fernet, InvalidToken

LANGUAGES = {
    "en": {"name": "English", "native": "English", "rtl": False},
    "ar": {"name": "Arabic", "native": "العربية", "rtl": True},
    "hi": {"name": "Hindi", "native": "हिन्दी", "rtl": False},
    "ml": {"name": "Malayalam", "native": "മലയാളം", "rtl": False},
    "ta": {"name": "Tamil", "native": "தமிழ்", "rtl": False},
    "ur": {"name": "Urdu", "native": "اردو", "rtl": True},
    "bn": {"name": "Bengali", "native": "বাংলা", "rtl": False},
    "tl": {"name": "Tagalog", "native": "Tagalog", "rtl": False},
    "ne": {"name": "Nepali", "native": "नेपाली", "rtl": False},
    "si": {"name": "Sinhala", "native": "සිංහල", "rtl": False},
}

ARABIC_NATIONALITIES = {
    "kuwait", "kuwaiti", "egypt", "egyptian", "syria", "syrian", "lebanon", "lebanese", "jordan", "jordanian",
    "saudi", "saudi arabia", "saudi arabian", "iraq", "iraqi", "yemen", "yemeni", "sudan", "sudanese",
    "palestine", "palestinian", "bahrain", "bahraini", "qatar", "qatari", "oman", "omani", "uae", "emirati",
    "morocco", "moroccan", "tunisia", "tunisian", "algeria", "algerian", "libya", "libyan", "bedoon",
}
NATIONALITY_LANGUAGE = {
    "india": "hi", "indian": "hi",
    "pakistan": "ur", "pakistani": "ur",
    "bangladesh": "bn", "bangladeshi": "bn",
    "philippines": "tl", "filipino": "tl", "filipina": "tl", "philippine": "tl",
    "nepal": "ne", "nepali": "ne", "nepalese": "ne",
    "sri lanka": "si", "sri lankan": "si",
}

# Meta allows free-form text only within 24h of the employee's last message.
CONVERSATION_WINDOW = timedelta(hours=24)
# Template variables may not contain newlines/tabs or more than 4 consecutive spaces.
TEMPLATE_ARG_MAX = 900
MAX_TEXT = 4096


def language_for_nationality(nationality: Optional[str]) -> str:
    n = (nationality or "").strip().lower()
    if not n:
        return "en"
    if n in ARABIC_NATIONALITIES or "عرب" in n or "كويت" in n:
        return "ar"
    return NATIONALITY_LANGUAGE.get(n, "en")


def employee_language(emp) -> str:
    lang = (getattr(emp, "preferred_language", None) or "").strip()
    if lang in LANGUAGES:
        return lang
    return language_for_nationality(getattr(emp, "nationality", None))


def normalize_phone(raw: Optional[str], default_country: str = "965") -> Optional[str]:
    """Return an E.164 number (+XXXXXXXX) or None if the input is not a plausible number."""
    if not raw:
        return None
    s = re.sub(r"[\s\-().]", "", str(raw))
    if s.startswith("00"):
        s = "+" + s[2:]
    if s.startswith("+"):
        digits = s[1:]
    elif len(s) == 8 and default_country == "965":
        digits = default_country + s
    else:
        digits = s
    if not digits.isdigit():
        return None
    if digits.startswith("965"):
        if len(digits) != 11 or digits[3] not in "124569":
            return None
    elif not (8 <= len(digits) <= 15):
        return None
    return "+" + digits


def employee_phone(emp) -> Optional[str]:
    return normalize_phone(getattr(emp, "whatsapp_number", None)) or normalize_phone(getattr(emp, "phone", None))


def in_conversation_window(emp, now: Optional[datetime] = None) -> bool:
    last = getattr(emp, "whatsapp_last_inbound_at", None)
    if not last:
        return False
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    return (now or datetime.now(timezone.utc)) - last < CONVERSATION_WINDOW


def template_arg(text: str) -> str:
    s = re.sub(r"[\r\n\t]+", " ", text)
    s = re.sub(r" {4,}", "   ", s).strip()
    return s[:TEMPLATE_ARG_MAX]


def personalize(text: str, emp, language: str) -> str:
    name = getattr(emp, "name", "") or ""
    if language in ("ar", "ur") and getattr(emp, "name_ar", None):
        name = emp.name_ar
    return text.replace("{name}", name).replace("{staff_no}", getattr(emp, "staff_no", "") or "")


# --- Secret storage --------------------------------------------------------

def _fernet() -> Fernet:
    secret = os.environ.get("WA_ENCRYPTION_KEY") or os.environ.get("JWT_SECRET", "hrm-secret-key-change-in-production")
    key = base64.urlsafe_b64encode(hashlib.sha256(("wa:" + secret).encode()).digest())
    return Fernet(key)


def encrypt_secret(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def decrypt_secret(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    try:
        return _fernet().decrypt(value.encode()).decode()
    except InvalidToken:
        return None


# --- Zoko --------------------------------------------------------------------

class ProviderError(Exception):
    def __init__(self, message: str, retryable: bool):
        super().__init__(message)
        self.retryable = retryable


class ZokoClient:
    def __init__(self, api_key: str, base: str = "https://chat.zoko.io/v2", timeout: float = 20):
        self.base = base.rstrip("/")
        self.headers = {"apikey": api_key, "accept": "application/json", "content-type": "application/json"}
        self.timeout = timeout

    def _request(self, method: str, path: str, payload=None):
        try:
            r = httpx.request(method, self.base + path, headers=self.headers, json=payload, timeout=self.timeout)
        except httpx.HTTPError as e:
            raise ProviderError(f"Network error: {e.__class__.__name__}", retryable=True)
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code >= 400:
            err_type = data.get("type", "") if isinstance(data, dict) else ""
            msg = (data.get("message") if isinstance(data, dict) else None) or r.text[:300]
            retryable = r.status_code >= 500 or r.status_code == 429 or err_type in ("rate_limit_error", "api_error")
            raise ProviderError(f"Zoko {r.status_code} {err_type}: {msg}".strip(), retryable=retryable)
        return data

    def templates(self) -> list:
        data = self._request("GET", "/account/templates")
        return data if isinstance(data, list) else []

    def send_text(self, phone: str, text: str) -> str:
        data = self._request("POST", "/message", {
            "channel": "whatsapp", "recipient": phone.lstrip("+"), "type": "text", "message": text[:MAX_TEXT],
        })
        return data.get("messageId") or ""

    def send_template(self, phone: str, template_id: str, language: str, args: list) -> str:
        data = self._request("POST", "/message", {
            "channel": "whatsapp", "recipient": phone.lstrip("+"), "type": "template",
            "templateId": template_id, "templateLanguage": language, "templateArgs": args,
        })
        return data.get("messageId") or ""

    def list_webhooks(self) -> list:
        data = self._request("GET", "/webhook")
        return data if isinstance(data, list) else []

    def create_webhook(self, url: str, events: list) -> dict:
        return self._request("POST", "/webhook", {"url": url, "events": events})

    def delete_webhook(self, webhook_id: str):
        return self._request("DELETE", f"/webhook/{webhook_id}")


# --- Translation -------------------------------------------------------------

_PROTECT_RE = re.compile(
    r"\{[a-zA-Z_]+\}"                       # placeholders like {name}
    r"|https?://\S+"                         # links
    r"|\b(?:KWD|KD|K\.D\.)\s?\d[\d,.]*"       # amounts with currency
    r"|\d[\d,.:/\-]*\s?(?:KWD|KD|K\.D\.)\b"
    r"|\b\d{1,4}[/\-.]\d{1,2}[/\-.]\d{1,4}\b"  # dates
    r"|\d[\d,.:]*"                           # other numbers / times
)


def protect(text: str):
    tokens = []

    def repl(m):
        tokens.append(m.group(0))
        return f"[[{len(tokens) - 1}]]"
    return _PROTECT_RE.sub(repl, text), tokens


def restore(text: str, tokens: list) -> Optional[str]:
    for i in range(len(tokens)):
        if f"[[{i}]]" not in text:
            return None
    for i, tok in enumerate(tokens):
        text = text.replace(f"[[{i}]]", tok)
    return text


def source_hash(text: str) -> str:
    return hashlib.sha256(text.strip().encode()).hexdigest()


class Translator:
    def __init__(self):
        self.api_key = os.environ.get("OPENAI_API_KEY")
        self.base = (os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
        self.model = os.environ.get("OPENAI_TRANSLATION_MODEL", "gpt-4o-mini")

    @property
    def available(self) -> bool:
        return bool(self.api_key)

    def translate_many(self, text: str, languages: list) -> dict:
        """Translate `text` into each language code; returns {lang: translated}."""
        if not languages:
            return {}
        if not self.available:
            raise ProviderError("Translation is not configured (OPENAI_API_KEY missing)", retryable=False)
        masked, tokens = protect(text)
        targets = {code: LANGUAGES[code]["name"] for code in languages}
        system = (
            "You translate HR messages from a company in Kuwait to its employees. "
            "Translate the user's message into each requested language. Keep the tone polite and natural for "
            "WhatsApp. Keep every [[n]] marker exactly as written and in a sensible position; never translate, "
            "drop or renumber them. Do not translate personal names, company names or brand names. "
            "Keep line breaks. Return only JSON: an object whose keys are the language codes given."
        )
        user = json.dumps({"languages": targets, "message": masked}, ensure_ascii=False)
        try:
            r = httpx.post(
                f"{self.base}/chat/completions",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json={
                    "model": self.model, "temperature": 0.2,
                    "response_format": {"type": "json_object"},
                    "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                },
                timeout=60,
            )
        except httpx.HTTPError as e:
            raise ProviderError(f"Translation network error: {e.__class__.__name__}", retryable=True)
        if r.status_code >= 400:
            raise ProviderError(f"Translation failed ({r.status_code})", retryable=r.status_code >= 500 or r.status_code == 429)
        try:
            content = r.json()["choices"][0]["message"]["content"]
            data = json.loads(content)
        except (KeyError, IndexError, ValueError):
            raise ProviderError("Translation returned an unexpected response", retryable=True)
        out = {}
        for code in languages:
            val = data.get(code)
            if not isinstance(val, str) or not val.strip():
                continue
            restored = restore(val.strip(), tokens)
            if restored is not None:
                out[code] = restored
        return out
