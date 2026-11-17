"""Polling mode: the same handler, fed from the API instead of a webhook.

respond.io webhooks are only on the Advanced plan and above. On the Growth
plan (and on a trial) the assistant can poll instead: it lists recent
contacts, reads their latest messages and passes every new incoming message
to Assistant.handle_event in exactly the shape a webhook would deliver. The
message-id key in the store means a message is handled once, whichever way it
arrived, and switching to webhooks later needs no other change.
"""
from __future__ import annotations

import logging
import time

log = logging.getLogger("rio.poller")


def message_time(m: dict) -> int:
    """Milliseconds. The list endpoint leaves out 'timestamp'; its message ids
    are the send time in microseconds (seen live, November 2026)."""
    if m.get("timestamp"):
        return int(m["timestamp"])
    mid = m.get("messageId") or 0
    return int(mid) // 1000 if int(mid) > 10**15 else 0


def as_event(contact: dict, msg: dict) -> dict:
    return {
        "event_type": "message.received",
        "event_id": f"poll:{msg.get('messageId')}",
        "contact": contact,
        "message": msg,
        "sender": msg.get("sender") or {"source": "contact"},
        "channel": {"id": msg.get("channelId")},
    }


def poll_once(assistant, since_ms: int, contacts: int = 50, per_contact: int = 5, pause: float = 0.25,
              sleep=time.sleep) -> tuple[list[str], int]:
    """Handle every incoming message newer than since_ms. Returns (outcomes, new cursor)."""
    outcomes: list[str] = []
    cursor = since_ms
    for contact in assistant.client.list_contacts(limit=contacts):
        msgs = assistant.client.list_messages(contact["id"], limit=per_contact)
        sleep(pause)  # stay well under 5 requests a second per method
        new = [m for m in msgs if m.get("traffic") == "incoming" and message_time(m) > since_ms]
        new.sort(key=lambda m: (message_time(m), m.get("messageId") or 0))
        for m in new:
            cursor = max(cursor, message_time(m))
            ev = as_event(contact, m)
            ev["sender"] = {"source": "contact"} if not m.get("sender") else m["sender"]
            try:
                outcomes.append(assistant.handle_event(ev))
            except Exception as exc:  # noqa: BLE001 - alerted inside handle_event; carry on with the rest
                log.error("message %s failed: %s", m.get("messageId"), exc)
                outcomes.append("failed")
    return outcomes, cursor
