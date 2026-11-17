import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from rio_assistant.ai import ClaudeResponder
from rio_assistant.alerts import Alerter
from rio_assistant.assistant import Assistant
from rio_assistant.client import RespondClient
from rio_assistant.config import Settings
from rio_assistant.fake_respond import TOKEN, FakeRespond
from rio_assistant.kb import KnowledgeBase
from rio_assistant.store import Store

ROOT = Path(__file__).resolve().parent.parent
DUBAI = ZoneInfo("Asia/Dubai")
IN_HOURS = datetime(2026, 11, 16, 10, 0, tzinfo=DUBAI)  # a Monday morning
AFTER_HOURS = datetime(2026, 11, 16, 23, 0, tzinfo=DUBAI)


class FakeAnthropic:
    """Stands in for anthropic.Anthropic(): returns scripted JSON answers."""

    def __init__(self):
        self.replies = []
        self.calls = []
        self.messages = self
        self.stop_reason = "end_turn"

    def answer(self, reply, citations, confidence=0.9, lead=None, summary="asks a question"):
        self.replies.append({"action": "answer", "reply": reply, "citations": citations, "confidence": confidence,
                             "handover_reason": "", "summary": summary,
                             "lead": {"company": None, "budget": None, "timeline": None, "interest": None, **(lead or {})}})

    def handover(self, reason="not in the knowledge base"):
        self.replies.append({"action": "handover", "reply": "", "citations": [], "confidence": 0.2,
                             "handover_reason": reason, "summary": "needs a person",
                             "lead": {"company": None, "budget": None, "timeline": None, "interest": None}})

    def create(self, **kwargs):
        self.calls.append(kwargs)
        raw = self.replies.pop(0) if self.replies else {"action": "handover", "reply": "", "citations": [],
                                                         "confidence": 0, "handover_reason": "no script",
                                                         "summary": "", "lead": {}}
        text = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
        return SimpleNamespace(stop_reason=self.stop_reason, content=[SimpleNamespace(type="text", text=text)],
                               usage=SimpleNamespace(input_tokens=500, output_tokens=80))


@pytest.fixture
def fake():
    f = FakeRespond()
    f.add_contact(101, "Aisha")
    f.add_contact(102, "Omar")
    f.custom_fields = [{"id": i, "slug": f"ai_{n}", "name": f"AI {n}", "dataType": "text"}
                       for i, n in enumerate(["company", "budget", "timeline", "interest"], 1)]
    return f


@pytest.fixture
def client(fake):
    return RespondClient(TOKEN, base_url="https://api.respond.io/v2", transport=fake.transport(), sleep=lambda s: None)


@pytest.fixture
def kb():
    return KnowledgeBase.load(ROOT / "knowledge_base")


@pytest.fixture
def anthropic_fake():
    return FakeAnthropic()


@pytest.fixture
def settings():
    s = Settings(business_name="Oasis Dental Clinic", handover_assignee=76)
    s.business_hours.days = [0, 1, 2, 3, 4, 5]
    return s


@pytest.fixture
def clock():
    state = {"t": 1_800_000_000.0}

    def now():
        return state["t"]

    now.state = state
    return now


@pytest.fixture
def make_assistant(settings, client, kb, anthropic_fake, clock):
    def build(when=IN_HOURS, **overrides):
        for k, v in overrides.items():
            setattr(settings, k, v)
        responder = ClaudeResponder(settings.model, settings.business_name, client=anthropic_fake)
        return Assistant(settings, client, responder, kb, Store(":memory:", clock=clock), Alerter(), now=lambda: when)

    return build
