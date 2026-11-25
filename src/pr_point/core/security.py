"""Small, shared authentication helpers.

The view-post confirmation callback is authenticated with a server-side HMAC.
The value is bound to the attempt, its owner, its nonce, and the callback issue
time, so a copied or edited callback cannot be replayed for another attempt or
user. The signing secret is supplied by configuration and is never rendered.
"""

from __future__ import annotations

import hashlib
import hmac
import uuid

# 64 bits of a SHA-256 digest, rendered as lowercase hexadecimal. This is
# enough for a short-lived Telegram callback while keeping callback_data under
# Telegram's 64-byte limit.
VIEW_CONFIRM_TOKEN_LENGTH = 16


def view_confirm_token(
    secret: str,
    *,
    attempt_id: int,
    user_id: int,
    nonce: uuid.UUID | str,
    issued: int,
) -> str:
    """Return a deterministic HMAC for one confirmation callback."""
    if not secret:
        raise ValueError("view confirmation secret is required")
    message = f"view_confirm:v1:{attempt_id}:{user_id}:{nonce}:{issued}".encode()
    digest = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()
    return digest[:VIEW_CONFIRM_TOKEN_LENGTH]
