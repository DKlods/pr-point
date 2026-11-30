"""Short-lived, single-use identifiers for Web App confirmation."""

from __future__ import annotations

import secrets


def new_web_app_nonce() -> str:
    """Return a URL-safe nonce that is bound to one attempt in PostgreSQL."""
    return secrets.token_urlsafe(24)


__all__ = ["new_web_app_nonce"]
