"""A local fake of the respond.io Developer API v2, for the offline tests and
the local demo. Same paths, bodies and status codes as the real API (checked
against the API reference and the official TypeScript SDK), including the 429
rate limit with Retry-After, and a helper that signs webhook events exactly
the way respond.io does.
"""
from __future__ import annotations

import itertools
import json
import time
import uuid

import httpx

from .signature import js_stringify, sign

TOKEN = "test-token"


class FakeRespond:
    def __init__(self, token: str = TOKEN):
        self.token = token
        self.contacts: dict[int, dict] = {}
        self.messages: dict[int, list[dict]] = {}
        self.comments: list[dict] = []
        self.users = [{"id": 76, "firstName": "Sara", "lastName": None, "email": "sara@example.com", "role": "agent"}]
        self.channels = [{"id": 580069, "name": "Website Chat", "source": "webchat", "created_at": 1794909697}]
        self.custom_fields: list[dict] = []
        self.closing_notes = [{"category": "General Inquiry", "description": "Questions"},
                              {"category": "Payment Issue", "description": "Billing"}]
        self.requests: list[httpx.Request] = []
        self.fail_next: list[int] = []  # status codes to return before succeeding
        self.rate_limit_next = 0
        self._ids = itertools.count(1_000_000)

    # --- test helpers -------------------------------------------------------
    def add_contact(self, cid: int, first: str = "Test", **extra) -> dict:
        c = {"id": cid, "firstName": first, "lastName": None, "phone": None, "email": None, "language": None,
             "custom_fields": [], "status": "open", "tags": [], "assignee": None, "lifecycle": None,
             "created_at": int(time.time())}
        c.update(extra)
        self.contacts[cid] = c
        self.messages.setdefault(cid, [])
        return c

    def customer_says(self, cid: int, text: str, channel_id: int = 580069, msg_type: str = "text") -> dict:
        """Store an incoming message and return the webhook event respond.io would send."""
        mid = next(self._ids)
        body = {"type": msg_type, "text": text} if msg_type == "text" else {"type": msg_type}
        m = {"messageId": mid, "channelMessageId": mid, "contactId": cid, "channelId": channel_id,
             "traffic": "incoming", "timestamp": int(time.time() * 1000) + mid % 1000, "message": body,
             "sender": {"source": "contact"}}
        self.messages[cid].append(m)
        c = self.contacts[cid]
        return {"event_type": "message.received", "event_id": str(uuid.uuid4()),
                "contact": {k: c[k] for k in ("id", "firstName", "lastName", "phone", "email", "language", "status",
                                               "assignee", "created_at")},
                "message": m, "sender": {"source": "contact"},
                "channel": {"id": channel_id, "name": "Website Chat", "source": "webchat", "created_at": 1794909697}}

    @staticmethod
    def signed(event: dict, signing_key: str) -> tuple[bytes, dict]:
        body = js_stringify(event).encode("utf-8")
        return body, {"X-Webhook-Signature": sign(body, signing_key), "Content-Type": "application/json"}

    def outgoing(self, cid: int) -> list[str]:
        return [m["message"]["text"] for m in self.messages.get(cid, []) if m["traffic"] == "outgoing"]

    # --- the API --------------------------------------------------------------
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.headers.get("Authorization") != f"Bearer {self.token}":
            return httpx.Response(401, json={"message": "Unauthorized"})
        if self.rate_limit_next:
            self.rate_limit_next -= 1
            return httpx.Response(429, headers={"Retry-After": "1", "X-RateLimit-Limit": "5",
                                                "X-RateLimit-Remaining": "0"}, json={"message": "Too Many Requests"})
        if self.fail_next:
            return httpx.Response(self.fail_next.pop(0), json={"message": "Server error"})
        path = request.url.path.removeprefix("/v2")
        parts = [p for p in path.split("/") if p]
        body = json.loads(request.content) if request.content else None
        m = request.method
        if parts[:1] == ["space"]:
            return self._space(m, parts[1:], body)
        if parts == ["contact", "list"] and m == "POST":
            if not isinstance(body, dict) or "filter" not in body or "timezone" not in body:
                return httpx.Response(400, json={"message": "filter and timezone are required"})
            limit = int(request.url.params.get("limit", 10))
            return httpx.Response(200, json={"items": list(self.contacts.values())[:limit],
                                             "pagination": {"next": None, "previous": None}})
        if parts[:1] == ["contact"] and len(parts) >= 2:
            ident = parts[1]
            if not ident.startswith("id:"):
                return httpx.Response(400, json={"message": "Only id: identifiers in the fake"})
            cid = int(ident[3:])
            if cid not in self.contacts:
                return httpx.Response(404, json={"message": "Contact not found"})
            return self._contact(m, cid, parts[2:], body, request)
        return httpx.Response(404, json={"message": "Not found"})

    def _space(self, m, parts, body):
        page = lambda items: httpx.Response(200, json={"items": items, "pagination": {"next": None, "previous": None}})
        if parts == ["user"] and m == "GET":
            return page(self.users)
        if parts == ["channel"] and m == "GET":
            return page(self.channels)
        if parts == ["closing_notes"] and m == "GET":
            return page(self.closing_notes)
        if parts == ["custom_field"] and m == "GET":
            return page(self.custom_fields)
        if parts == ["custom_field"] and m == "POST":
            if not body.get("name") or body.get("dataType") not in {"text", "list", "checkbox", "email", "number",
                                                                     "url", "date", "time"}:
                return httpx.Response(400, json={"message": "Invalid custom field"})
            f = {"id": len(self.custom_fields) + 1, **body}
            self.custom_fields.append(f)
            return httpx.Response(200, json=f)
        return httpx.Response(404, json={"message": "Not found"})

    def _contact(self, m, cid, rest, body, request):
        c = self.contacts[cid]
        if not rest and m == "GET":
            return httpx.Response(200, json=c)
        if not rest and m == "PUT":
            for f in body.get("custom_fields") or []:
                if f["name"] not in {x.get("slug") for x in self.custom_fields}:
                    return httpx.Response(400, json={"message": f"Custom field {f['name']} not found"})
                c["custom_fields"] = [x for x in c["custom_fields"] if x["name"] != f["name"]] + [f]
            for k, v in body.items():
                if k != "custom_fields":
                    c[k] = v
            return httpx.Response(200, json={"contactId": cid})
        if rest == ["tag"] and m == "POST":
            if not isinstance(body, list) or not 1 <= len(body) <= 10:
                return httpx.Response(400, json={"message": "tags must be an array of 1 to 10"})
            c["tags"] = sorted(set(c["tags"]) | set(body))
            return httpx.Response(200, json={"contactId": cid})
        if rest == ["lifecycle", "update"] and m == "POST":
            c["lifecycle"] = body.get("name")
            return httpx.Response(200, json={"contactId": cid})
        if rest == ["message", "list"] and m == "GET":
            limit = int(request.url.params.get("limit", 10))
            items = sorted(self.messages[cid], key=lambda x: -x["timestamp"])[:limit]  # newest first
            return httpx.Response(200, json={"items": items, "pagination": {"next": None, "previous": None}})
        if rest == ["message"] and m == "POST":
            msg = body.get("message") or {}
            if msg.get("type") != "text" or not msg.get("text"):
                return httpx.Response(400, json={"message": "Invalid message"})
            if len(msg["text"]) > 4096:
                return httpx.Response(400, json={"message": "Message too long"})
            mid = next(self._ids)
            self.messages[cid].append({"messageId": mid, "contactId": cid, "channelId": body.get("channelId"),
                                       "traffic": "outgoing", "timestamp": int(time.time() * 1000) + mid % 1000,
                                       "message": msg, "sender": {"source": "api"}})
            return httpx.Response(200, json={"messageId": mid})
        if rest == ["conversation", "assignee"] and m == "POST":
            a = body.get("assignee")
            user = next((u for u in self.users if a in (u["id"], u["email"], str(u["id"]))), None)
            if a is not None and not user:
                return httpx.Response(400, json={"message": "Assignee not found"})
            c["assignee"] = user
            return httpx.Response(200, json={"contactId": cid})
        if rest == ["conversation", "status"] and m == "POST":
            if body.get("status") not in ("open", "close"):
                return httpx.Response(400, json={"message": "Invalid status"})
            if body.get("category") and body["category"] not in {n["category"] for n in self.closing_notes}:
                return httpx.Response(400, json={"message": "Closing note category not found"})
            c["status"] = body["status"]
            c["closing"] = {"category": body.get("category"), "summary": body.get("summary")}
            return httpx.Response(200, json={"contactId": cid})
        if rest == ["comment"] and m == "POST":
            if not body.get("text"):
                return httpx.Response(400, json={"message": "text required"})
            self.comments.append({"contactId": cid, "text": body["text"]})
            return httpx.Response(200, json={"contactId": cid, "text": body["text"], "created_at": int(time.time())})
        return httpx.Response(404, json={"message": "Not found"})
