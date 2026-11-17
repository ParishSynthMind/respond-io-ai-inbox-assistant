"""Settings: one YAML file plus environment variables for secrets.

Secrets (the respond.io access token, the webhook signing key, the Anthropic
key) only ever come from the environment. Nothing secret lives in the YAML.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import time
from pathlib import Path

import yaml

# respond.io Developer API v2. The version is part of the base URL, so it is
# pinned here in one place (playbook rule B17).
RESPONDIO_API_BASE = "https://api.respond.io/v2"
DEFAULT_MODEL = "claude-haiku-5-5"

DEFAULT_DISCLOSURE = "I'm an AI assistant, not a person."
DEFAULT_DISCLOSURE_AR = "أنا مساعد ذكاء اصطناعي ولست شخصًا."

DEFAULT_RISK_WORDS = {
    "refund": ["refund", "money back", "chargeback", "استرداد", "استرجاع المبلغ"],
    "legal": ["lawyer", "legal action", "sue", "court", "solicitor", "محامي", "قانوني", "محكمة"],
    "complaint": ["complaint", "complain", "unacceptable", "terrible service", "شكوى", "أشتكي"],
    "payment": ["payment", "charged twice", "card", "invoice", "billing", "دفع", "الدفع", "بطاقة", "فاتورة"],
    "personal-data": ["delete my data", "my data", "gdpr", "passport", "id number", "بياناتي", "جواز السفر", "رقم الهوية"],
}
DEFAULT_HUMAN_WORDS = ["human", "real person", "agent", "speak to someone", "talk to someone", "representative",
                       "موظف", "شخص حقيقي", "أريد التحدث"]
DEFAULT_OPT_OUT_WORDS = ["stop", "unsubscribe", "opt out", "opt-out", "do not message", "don't message",
                         "إلغاء الاشتراك", "توقف", "أوقف الرسائل"]


@dataclass
class BusinessHours:
    timezone: str = "Asia/Dubai"
    days: list[int] = field(default_factory=lambda: [0, 1, 2, 3, 4])  # Monday=0
    start: time = time(9, 0)
    end: time = time(18, 0)


@dataclass
class Settings:
    business_name: str = "Example Co"
    model: str = DEFAULT_MODEL
    approval_mode: bool = True  # human approves every AI reply before it is sent
    kill_switch: bool = False  # True stops every outbound message and AI call
    min_confidence: float = 0.7
    history_messages: int = 10
    max_customer_chars: int = 2000
    max_ai_calls_per_day: int = 500
    handover_assignee: str | None = None  # respond.io user id or email
    handover_tag: str = "ai-handover"
    ai_tag: str = "ai-answered"
    opt_out_tag: str = "opted-out"
    channel_id: int | None = None  # None = reply on the last channel the contact used
    lifecycle_on_lead: str | None = None
    lead_fields: list[str] = field(default_factory=lambda: ["company", "budget", "timeline", "interest"])
    closing_category: str = "General Inquiry"
    business_hours: BusinessHours = field(default_factory=BusinessHours)
    after_hours_message: str = "Thanks for your message. Our team is offline now; we reply from 9am to 6pm (Gulf time), Monday to Friday."
    after_hours_message_ar: str = "شكرًا لرسالتك. فريقنا غير متاح الآن؛ نرد من 9 صباحًا إلى 6 مساءً (بتوقيت الخليج)، من الاثنين إلى الجمعة."
    opt_out_confirmation: str = "You won't get any more messages from us here. Reply START if you change your mind."
    opt_out_confirmation_ar: str = "لن تصلك رسائل أخرى منا هنا. أرسل START إذا غيّرت رأيك."
    handover_message: str = "I've passed this to a member of our team, who will reply here shortly."
    handover_message_ar: str = "لقد حوّلت محادثتك إلى أحد أعضاء فريقنا، وسيرد عليك هنا قريبًا."
    risk_words: dict[str, list[str]] = field(default_factory=lambda: {k: list(v) for k, v in DEFAULT_RISK_WORDS.items()})
    human_words: list[str] = field(default_factory=lambda: list(DEFAULT_HUMAN_WORDS))
    opt_out_words: list[str] = field(default_factory=lambda: list(DEFAULT_OPT_OUT_WORDS))
    knowledge_base_dir: str = "knowledge_base"
    db_path: str = "data/assistant.db"
    ai_disclosure: str | None = DEFAULT_DISCLOSURE
    ai_disclosure_ar: str | None = DEFAULT_DISCLOSURE_AR


def resolve_ai_disclosure(env: dict | None = None) -> tuple[str | None, str | None]:
    """Playbook rule B18: on by default; a blank value falls back to the default.

    It can only be switched off by AI_DISCLOSURE_REMOVED_BY_WRITTEN_REQUEST
    holding a reference to the client's written request (date, who asked).
    """
    env = os.environ if env is None else env
    if env.get("AI_DISCLOSURE_REMOVED_BY_WRITTEN_REQUEST", "").strip():
        return None, None
    en = env.get("AI_DISCLOSURE", "").strip() or DEFAULT_DISCLOSURE
    ar = env.get("AI_DISCLOSURE_AR", "").strip() or DEFAULT_DISCLOSURE_AR
    return en, ar


def _parse_time(value) -> time:
    if isinstance(value, time):
        return value
    if isinstance(value, int):  # YAML reads 09:00 as a sexagesimal int
        return time(value // 60, value % 60)
    h, m = str(value).split(":")
    return time(int(h), int(m))


def load_settings(path: str | Path | None = None, env: dict | None = None) -> Settings:
    env = os.environ if env is None else env
    data: dict = {}
    if path and Path(path).exists():
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    s = Settings()
    hours = data.pop("business_hours", None)
    for key, value in data.items():
        if not hasattr(s, key):
            raise ValueError(f"unknown setting: {key}")
        setattr(s, key, value)
    if hours:
        s.business_hours = BusinessHours(
            timezone=hours.get("timezone", "Asia/Dubai"),
            days=list(hours.get("days", [0, 1, 2, 3, 4])),
            start=_parse_time(hours.get("start", "09:00")),
            end=_parse_time(hours.get("end", "18:00")),
        )
    if env.get("RIO_MODEL"):
        s.model = env["RIO_MODEL"]
    if env.get("RIO_APPROVAL_MODE", "").lower() in {"0", "false", "off", "no"}:
        s.approval_mode = False
    if env.get("RIO_KILL_SWITCH", "").lower() in {"1", "true", "on", "yes"}:
        s.kill_switch = True
    if env.get("RIO_DB_PATH"):
        s.db_path = env["RIO_DB_PATH"]
    s.ai_disclosure, s.ai_disclosure_ar = resolve_ai_disclosure(env)
    if not 0 <= float(s.min_confidence) <= 1:
        raise ValueError("min_confidence must be between 0 and 1")
    return s
