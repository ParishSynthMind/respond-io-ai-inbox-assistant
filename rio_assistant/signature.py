"""respond.io webhook signatures.

respond.io sends ``X-Webhook-Signature``: base64( HMAC-SHA256( signingKey,
JSON.stringify(body) ) ). Their own example re-serialises the parsed body with
JavaScript's JSON.stringify, which is compact JSON (no spaces) with non-ASCII
characters left as they are. We check the raw bytes first and then that
re-serialised form, so a body that arrives pretty-printed or with Arabic text
still verifies, and anything else is rejected.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json

HEADER = "X-Webhook-Signature"


def sign(body: bytes | str, signing_key: str) -> str:
    if isinstance(body, str):
        body = body.encode("utf-8")
    digest = hmac.new(signing_key.encode("utf-8"), body, hashlib.sha256).digest()
    return base64.b64encode(digest).decode("ascii")


def js_stringify(obj) -> str:
    """What JavaScript's JSON.stringify(obj) produces for parsed JSON."""
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)


def verify(raw_body: bytes, signature: str | None, signing_key: str) -> bool:
    if not signing_key:
        raise ValueError("no webhook signing key configured")
    if not signature or not raw_body:
        return False
    signature = signature.strip()
    if hmac.compare_digest(sign(raw_body, signing_key), signature):
        return True
    try:
        parsed = json.loads(raw_body)
    except (ValueError, UnicodeDecodeError):
        return False
    return hmac.compare_digest(sign(js_stringify(parsed), signing_key), signature)
