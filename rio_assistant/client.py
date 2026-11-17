"""A small client for the respond.io Developer API v2.

Endpoints and bodies follow the official API reference and the official
TypeScript SDK (@respond-io/typescript-sdk 1.4.0). Every call goes through one
method that handles the rate limit (5 requests a second per method; a 429
carries Retry-After), retries server errors with backoff and never retries a
4xx that is our fault.
"""
from __future__ import annotations

import logging
import time
from urllib.parse import quote

import httpx

from .config import RESPONDIO_API_BASE

log = logging.getLogger("rio.client")


class RespondError(RuntimeError):
    def __init__(self, status: int, message: str, path: str):
        super().__init__(f"respond.io {status} on {path}: {message}")
        self.status = status
        self.path = path


def contact_ref(identifier) -> str:
    """id:123 | email:a@b.com | phone:+971... ; a bare int means a contact id."""
    if isinstance(identifier, int) or str(identifier).isdigit():
        return f"id:{identifier}"
    text = str(identifier)
    if not text.startswith(("id:", "email:", "phone:")):
        raise ValueError(f"bad contact identifier: {identifier!r}")
    return text


class RespondClient:
    def __init__(self, token: str, base_url: str = RESPONDIO_API_BASE, transport: httpx.BaseTransport | None = None,
                 max_retries: int = 4, timeout: float = 20.0, sleep=time.sleep):
        if not token:
            raise ValueError("respond.io access token missing (set RESPONDIO_API_TOKEN)")
        self._http = httpx.Client(base_url=base_url, transport=transport, timeout=timeout,
                                  headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
        self.max_retries = max_retries
        self._sleep = sleep
        self.calls = 0

    def close(self):
        self._http.close()

    # --- core ---------------------------------------------------------------
    def _request(self, method: str, path: str, *, json=None, params=None):
        attempt = 0
        while True:
            attempt += 1
            self.calls += 1
            try:
                resp = self._http.request(method, path, json=json, params=params)
            except httpx.TransportError as exc:
                if attempt > self.max_retries:
                    raise RespondError(0, f"network error: {exc}", path) from exc
                self._sleep(min(2 ** attempt, 30))
                continue
            if resp.status_code == 429 or resp.status_code >= 500:
                if attempt > self.max_retries:
                    raise RespondError(resp.status_code, _message(resp), path)
                wait = _retry_after(resp) if resp.status_code == 429 else min(2 ** attempt, 30)
                log.warning("respond.io %s on %s, retry %d in %ss", resp.status_code, path, attempt, wait)
                self._sleep(wait)
                continue
            if resp.status_code >= 400:
                raise RespondError(resp.status_code, _message(resp), path)
            if not resp.content:
                return {}
            return resp.json()

    # --- contacts -----------------------------------------------------------
    def get_contact(self, identifier):
        return self._request("GET", f"/contact/{quote(contact_ref(identifier), safe=':@+')}")

    def update_contact(self, identifier, fields: dict):
        return self._request("PUT", f"/contact/{quote(contact_ref(identifier), safe=':@+')}", json=fields)

    def add_tags(self, identifier, tags: list[str]):
        tags = [t[:255] for t in tags if t][:10]
        if not tags:
            return {}
        return self._request("POST", f"/contact/{quote(contact_ref(identifier), safe=':@+')}/tag", json=tags)

    def update_lifecycle(self, identifier, name: str | None):
        return self._request("POST", f"/contact/{quote(contact_ref(identifier), safe=':@+')}/lifecycle/update",
                             json={"name": name})

    def list_contacts(self, limit: int = 50, timezone: str = "UTC") -> list[dict]:
        body = {"search": "", "timezone": timezone, "filter": {"$and": []}}
        data = self._request("POST", "/contact/list", json=body, params={"limit": max(1, min(int(limit), 100))})
        return list(data.get("items") or [])

    # --- messages -----------------------------------------------------------
    def list_messages(self, identifier, limit: int = 10) -> list[dict]:
        limit = max(1, min(int(limit), 100))
        data = self._request("GET", f"/contact/{quote(contact_ref(identifier), safe=':@+')}/message/list",
                             params={"limit": limit})
        return list(data.get("items") or [])

    def send_text(self, identifier, text: str, channel_id: int | None = None) -> int:
        body: dict = {"message": {"type": "text", "text": text}}
        if channel_id:
            body["channelId"] = int(channel_id)
        data = self._request("POST", f"/contact/{quote(contact_ref(identifier), safe=':@+')}/message", json=body)
        return data.get("messageId")

    # --- conversation -------------------------------------------------------
    def assign(self, identifier, assignee):
        return self._request("POST", f"/contact/{quote(contact_ref(identifier), safe=':@+')}/conversation/assignee",
                             json={"assignee": assignee})

    def close_conversation(self, identifier, category: str | None = None, summary: str | None = None):
        body: dict = {"status": "close"}
        if category:
            body["category"] = category
        if summary:
            body["summary"] = summary[:1000]
        return self._request("POST", f"/contact/{quote(contact_ref(identifier), safe=':@+')}/conversation/status",
                             json=body)

    def comment(self, identifier, text: str):
        return self._request("POST", f"/contact/{quote(contact_ref(identifier), safe=':@+')}/comment",
                             json={"text": text[:1000]})

    # --- workspace ----------------------------------------------------------
    def list_users(self) -> list[dict]:
        return list(self._request("GET", "/space/user", params={"limit": 100}).get("items") or [])

    def list_channels(self) -> list[dict]:
        return list(self._request("GET", "/space/channel", params={"limit": 100}).get("items") or [])

    def list_custom_fields(self) -> list[dict]:
        return list(self._request("GET", "/space/custom_field", params={"limit": 100}).get("items") or [])

    def create_custom_field(self, name: str, slug: str, data_type: str = "text", description: str = ""):
        return self._request("POST", "/space/custom_field",
                             json={"name": name, "slug": slug, "dataType": data_type, "description": description})

    def list_closing_notes(self) -> list[dict]:
        return list(self._request("GET", "/space/closing_notes", params={"limit": 100}).get("items") or [])


def _retry_after(resp: httpx.Response) -> float:
    try:
        return max(1.0, min(float(resp.headers.get("Retry-After", "1")), 60.0))
    except ValueError:
        return 1.0


def _message(resp: httpx.Response) -> str:
    try:
        data = resp.json()
        return str(data.get("message") or data)[:300]
    except ValueError:
        return resp.text[:300]
