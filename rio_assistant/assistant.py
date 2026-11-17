"""The assistant: what happens to one incoming respond.io message.

Order matters and every step is code, not the model:
duplicate? -> not from a contact? -> opt-in/opt-out -> kill switch ->
already with a person? -> risk words / asked for a person / injection ->
spend cap -> Claude (answer from the knowledge base with citations, or hand
over) -> checks on its answer -> approval queue (default) or send.
"""
from __future__ import annotations

import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from . import guard
from .ai import Decision
from .client import RespondClient
from .config import Settings
from .kb import KnowledgeBase
from .store import Store

log = logging.getLogger("rio.assistant")


class Assistant:
    def __init__(self, settings: Settings, client: RespondClient, responder, kb: KnowledgeBase, store: Store,
                 alerter=None, now=None):
        self.s = settings
        self.client = client
        self.responder = responder
        self.kb = kb
        self.store = store
        self.alerter = alerter
        self._now = now or (lambda: datetime.now(ZoneInfo(settings.business_hours.timezone)))

    # --- helpers ------------------------------------------------------------
    def now(self) -> datetime:
        return self._now()

    def in_hours(self) -> bool:
        bh = self.s.business_hours
        n = self.now().astimezone(ZoneInfo(bh.timezone))
        return n.weekday() in bh.days and bh.start <= n.time() < bh.end

    def _disclosure(self, lang: str) -> str | None:
        return self.s.ai_disclosure_ar if lang == "ar" else self.s.ai_disclosure

    def _with_disclosure(self, contact_id: int, text: str, lang: str, force: bool = False) -> tuple[str, bool]:
        line = self._disclosure(lang)
        if line and (force or self.store.needs_disclosure(contact_id)):
            return f"{line}\n\n{text}", True
        return text, False

    def _send(self, contact_id: int, text: str, channel_id: int | None) -> int:
        if self.s.kill_switch:
            raise RuntimeError("kill switch is on: nothing is sent")
        return self.client.send_text(contact_id, text, channel_id or self.s.channel_id)

    # --- entry point --------------------------------------------------------
    def handle_event(self, event: dict) -> str:
        etype = event.get("event_type")
        if etype == "conversation.closed":
            cid = (event.get("contact") or {}).get("id")
            if cid:
                self.store.reset_disclosure(int(cid))
                self.store.log(int(cid), "conversation-closed")
            return "conversation-closed"
        if etype != "message.received":
            return "ignored-event"
        msg = event.get("message") or {}
        contact = event.get("contact") or {}
        sender = event.get("sender") or {}
        cid = contact.get("id") or msg.get("contactId")
        if not cid:
            return "ignored-no-contact"
        cid = int(cid)
        if msg.get("traffic") not in (None, "incoming") or sender.get("source") not in (None, "contact"):
            return "ignored-not-from-contact"
        key = f"msg:{msg.get('messageId')}" if msg.get("messageId") else f"event:{event.get('event_id')}"
        if not self.store.claim(key, cid):
            self.store.log(cid, "duplicate", {"key": key})
            return "duplicate"
        try:
            outcome = self._process(cid, contact, msg, key, (event.get("channel") or {}).get("id"))
        except Exception as exc:
            self.store.release(key)  # let respond.io's retry try again
            self.store.log(cid, "error", {"key": key, "error": str(exc)[:300]})
            if self.alerter:
                self.alerter.failure(f"respond.io assistant failed on contact {cid}: {exc}")
            raise
        self.store.finish(key, outcome)
        if self.alerter:
            self.alerter.heartbeat()
        return outcome

    def _process(self, cid: int, contact: dict, msg: dict, key: str, channel_id) -> str:
        body = msg.get("message") or {}
        mtype = body.get("type")
        text = guard.clean(body.get("text") or "", self.s.max_customer_chars)
        lang = guard.language(text)
        self.store.log(cid, "received", {"type": mtype, "chars": len(text), "lang": lang})

        if self.store.is_opted_out(cid):
            if guard.is_opt_in(text):
                self.store.opt_in(cid)
                self.store.log(cid, "opt-in")
                if not self.s.kill_switch:
                    self.client.comment(cid, "Contact opted back in (sent START).")
                return "opted-in"
            self.store.log(cid, "opted-out-ignored")
            return "opted-out-ignored"
        if mtype == "text" and guard.is_opt_out(text, self.s.opt_out_words):
            return self._opt_out(cid, text, lang, channel_id)
        if self.s.kill_switch:
            self.store.log(cid, "kill-switch")
            return "kill-switch"
        if contact.get("assignee"):
            self.store.log(cid, "with-human", {"assignee": (contact["assignee"] or {}).get("id")})
            return "assigned-to-human"
        if mtype != "text" or not text:
            return self._handover(cid, lang, channel_id, reason=f"non-text message ({mtype})", summary="")

        risks = guard.risk_categories(text, self.s.risk_words)
        if risks:
            return self._handover(cid, lang, channel_id, reason="risk words: " + ", ".join(risks), summary=text[:200],
                                  risks=risks)
        if guard.wants_human(text, self.s.human_words):
            return self._handover(cid, lang, channel_id, reason="customer asked for a person", summary=text[:200])
        if guard.injection_flags(text):
            self.store.log(cid, "injection-attempt", {"text": text[:200]})
            return self._handover(cid, lang, channel_id, reason="possible prompt injection", summary=text[:200])

        day = self.now().strftime("%Y-%m-%d")
        if self.store.ai_calls(day) >= self.s.max_ai_calls_per_day:
            return self._handover(cid, lang, channel_id, reason="daily AI limit reached", summary=text[:200])
        self.store.count_ai_call(day)

        history = self._history(cid, msg.get("messageId"))
        articles = self.kb.search(" ".join([text] + [h["text"] for h in history if h["role"] == "customer"][-2:]))
        decision: Decision = self.responder.decide(history, text, articles, lang, self.s.min_confidence)
        self.store.log(cid, "ai", {"action": decision.action, "confidence": decision.confidence,
                                   "citations": decision.citations, "reason": decision.reason,
                                   "tokens": [decision.input_tokens, decision.output_tokens]})
        if decision.lead:
            self._write_lead(cid, decision.lead)
        if decision.action != "answer":
            return self._handover(cid, lang, channel_id, reason=decision.reason, summary=decision.summary)

        if self.s.approval_mode:
            did = self.store.add_draft(cid, key, decision.reply, decision.citations, lang, channel_id, decision.summary)
            preview, _ = self._with_disclosure(cid, decision.reply, lang)
            self.client.comment(cid, f"AI draft #{did} waiting for approval (sources: {', '.join(decision.citations)}):"
                                     f"\n{preview}")
            if not self.in_hours() and self.store.after_hours_once(cid, day):
                note = self.s.after_hours_message_ar if lang == "ar" else self.s.after_hours_message
                out, disclosed = self._with_disclosure(cid, note, lang)
                self._send(cid, out, channel_id)
                if disclosed:
                    self.store.mark_disclosed(cid)
                self.store.log(cid, "after-hours-note")
            self.store.log(cid, "queued", {"draft": did})
            return "queued"
        out, disclosed = self._with_disclosure(cid, decision.reply, lang)
        mid = self._send(cid, out, channel_id)
        if disclosed:
            self.store.mark_disclosed(cid)
        self.client.add_tags(cid, [self.s.ai_tag])
        self.store.log(cid, "answered", {"message_id": mid, "citations": decision.citations})
        return "answered"

    # --- pieces ---------------------------------------------------------------
    def _history(self, cid: int, current_id) -> list[dict]:
        items = self.client.list_messages(cid, limit=self.s.history_messages + 1)
        items = [m for m in items if m.get("messageId") != current_id]
        items.sort(key=lambda m: m.get("messageId") or 0)  # ids grow with time
        out = []
        for m in items[-self.s.history_messages:]:
            body = m.get("message") or {}
            if body.get("type") != "text":
                continue
            role = "customer" if m.get("traffic") == "incoming" else "business"
            out.append({"role": role, "text": guard.clean(body.get("text", ""), 600)})
        return out

    def _write_lead(self, cid: int, lead: dict):
        fields = [{"name": f"ai_{k}", "value": v} for k, v in lead.items() if k in self.s.lead_fields and v]
        if not fields:
            return
        try:
            self.client.update_contact(cid, {"custom_fields": fields})
            if self.s.lifecycle_on_lead:
                self.client.update_lifecycle(cid, self.s.lifecycle_on_lead)
            self.store.log(cid, "lead-fields", {f["name"]: f["value"] for f in fields})
        except Exception as exc:  # a missing custom field must not stop the reply
            log.warning("could not write lead fields for %s: %s", cid, exc)
            self.store.log(cid, "lead-fields-failed", str(exc)[:200])

    def _opt_out(self, cid: int, text: str, lang: str, channel_id) -> str:
        self.store.opt_out(cid, text)
        self.store.log(cid, "opt-out")
        if self.s.kill_switch:
            return "opted-out"
        self.client.add_tags(cid, [self.s.opt_out_tag])
        note = self.s.opt_out_confirmation_ar if lang == "ar" else self.s.opt_out_confirmation
        self._send(cid, note, channel_id)
        self.client.comment(cid, "Contact opted out. The AI assistant will not message them again.")
        return "opted-out"

    def _handover(self, cid: int, lang: str, channel_id, reason: str, summary: str, risks: list[str] | None = None) -> str:
        tags = [self.s.handover_tag] + [f"risk-{r}" for r in (risks or [])]
        if self.s.handover_assignee:
            self.client.assign(cid, self.s.handover_assignee)
        self.client.add_tags(cid, tags)
        self.client.comment(cid, f"AI handed over to a person. Reason: {reason}." + (f" Customer said: {summary}" if summary else ""))
        if self.in_hours():
            note = self.s.handover_message_ar if lang == "ar" else self.s.handover_message
        else:
            note = self.s.after_hours_message_ar if lang == "ar" else self.s.after_hours_message
        out, _ = self._with_disclosure(cid, note, lang, force=True)  # B18: disclose on every handover
        self._send(cid, out, channel_id)
        self.store.mark_disclosed(cid)
        self.store.log(cid, "handover", {"reason": reason, "tags": tags, "assignee": self.s.handover_assignee})
        return "handover"

    # --- the approval queue ----------------------------------------------------
    def approve(self, draft_id: int, who: str, edited_text: str | None = None) -> int:
        d = self.store.draft(draft_id)
        if not d:
            raise KeyError(f"no draft {draft_id}")
        if self.s.kill_switch:
            raise RuntimeError("kill switch is on: nothing is sent")
        if not self.store.lock_draft(draft_id, "sending", who):
            raise RuntimeError(f"draft {draft_id} is already {d['status']}")
        cid = d["contact_id"]
        if self.store.is_opted_out(cid):
            self.store.set_draft(draft_id, status="cancelled-opted-out")
            raise RuntimeError("contact opted out after the draft was written; nothing sent")
        text = (edited_text or d["text"]).strip()
        out, disclosed = self._with_disclosure(cid, text, d["lang"])
        try:
            mid = self._send(cid, out, d["channel_id"])
        except Exception:
            self.store.set_draft(draft_id, status="pending")  # can be approved again
            raise
        self.store.set_draft(draft_id, status="sent", sent_message_id=mid, text=text)
        if disclosed:
            self.store.mark_disclosed(cid)
        self.client.add_tags(cid, [self.s.ai_tag])
        self.store.log(cid, "approved-sent", {"draft": draft_id, "by": who, "message_id": mid, "edited": bool(edited_text)})
        return mid

    def reject(self, draft_id: int, who: str, hand_over: bool = True) -> None:
        d = self.store.draft(draft_id)
        if not d:
            raise KeyError(f"no draft {draft_id}")
        if not self.store.lock_draft(draft_id, "rejected", who):
            raise RuntimeError(f"draft {draft_id} is already {d['status']}")
        self.store.log(d["contact_id"], "rejected", {"draft": draft_id, "by": who})
        if hand_over and not self.s.kill_switch:
            self._handover(d["contact_id"], d["lang"], d["channel_id"], reason=f"draft #{draft_id} rejected by {who}",
                           summary=d["summary"] or "")

    def close(self, cid: int, summary: str, category: str | None = None):
        """Close the conversation in respond.io with a closing note."""
        if self.s.kill_switch:
            raise RuntimeError("kill switch is on")
        self.client.close_conversation(cid, category or self.s.closing_category, summary)
        self.store.reset_disclosure(cid)
        self.store.log(cid, "closed", {"category": category or self.s.closing_category})

    # --- daily summary ---------------------------------------------------------
    def daily_summary(self, hours: int = 24) -> dict:
        since = self.store.clock() - hours * 3600
        c = self.store.counts(since)
        summary = {
            "received": c.get("received", 0),
            "answered": c.get("answered", 0) + c.get("approved-sent", 0),
            "queued_now": len(self.store.pending()),
            "handovers": c.get("handover", 0),
            "opt_outs": c.get("opt-out", 0),
            "duplicates_ignored": c.get("duplicate", 0),
            "injection_attempts": c.get("injection-attempt", 0),
            "errors": c.get("error", 0),
            "leads_updated": c.get("lead-fields", 0),
        }
        if self.alerter and summary["received"] == 0:
            self.alerter.empty_run(f"respond.io assistant: no incoming messages in the last {hours} hours")
        return summary


def format_summary(s: dict, business: str) -> str:
    lines = [f"Daily summary for {business}", ""]
    labels = [("received", "Messages received"), ("answered", "Answered by AI (sent)"),
              ("queued_now", "Drafts waiting for approval"), ("handovers", "Handed to a person"),
              ("opt_outs", "Opt-outs"), ("leads_updated", "Lead fields written"),
              ("injection_attempts", "Prompt-injection attempts"), ("duplicates_ignored", "Duplicate webhooks ignored"),
              ("errors", "Errors")]
    width = max(len(label) for _, label in labels)
    lines += [f"{label.ljust(width)}  {s.get(key, 0)}" for key, label in labels]
    return "\n".join(lines)
