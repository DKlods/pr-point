"""Encrypted private invite-link handling for managed chats.

Private Telegram invite links are bearer secrets. They are never stored as
plaintext, never logged, and never placed in outbox payloads. The managed-chat
row keeps an AES-256-GCM envelope plus a keyed fingerprint for equality checks.

The codec derives domain-separated keys from the existing cheque key material
through HKDF. Reusing the configured master secret avoids adding another
deployment secret while still keeping the invite-link keys independent from the
cheque lookup, ciphertext, and claim keys. A deployment without cheque key
material simply cannot set a private invite link; the feature fails closed.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import struct
from collections.abc import Mapping
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

INVITE_LINK_MAX_LENGTH = 512
INVITE_LINK_TOKEN_MIN_LENGTH = 8
INVITE_LINK_KEY_MAX_VERSION = 65535

_NONCE_BYTES = 12
_MAGIC = b"PRIL1"
_HEADER = len(_MAGIC) + 2
_HKDF_SALT = b"pr-point-managed-chat-invite-v1"
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{8,256}$")
_PUBLIC_HOSTS = frozenset({"t.me", "telegram.me", "www.t.me", "www.telegram.me"})


class InviteLinkError(ValueError):
    """An invite link, ciphertext, or key configuration is invalid."""


class InviteLinkKeyError(InviteLinkError):
    """A required invite-link key version is not configured."""

    def __init__(self, key_version: int) -> None:
        super().__init__(f"invite-link key version {key_version} is not configured")
        self.key_version = key_version


def normalize_invite_link(raw: str | None) -> str | None:
    """Return a canonical private invite URL, or ``None`` when unsupported.

    Only a Telegram invite token (``https://t.me/+<token>`` and the legacy
    ``/joinchat/<token>`` form) is accepted. Public ``t.me/<username>`` links,
    ``t.me/c/...`` links, and arbitrary URLs are rejected; they are not proof
    of a resolvable private chat.
    """
    if raw is None:
        return None
    value = raw.strip()
    if not value or len(value) > INVITE_LINK_MAX_LENGTH:
        return None
    if not value.lower().startswith(("http://", "https://")):
        value = "https://" + value
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if host not in _PUBLIC_HOSTS:
        return None
    path = parts.path.strip("/")
    token: str | None = None
    if path.startswith("+"):
        token = path[1:]
    elif path.startswith("joinchat/"):
        token = path[len("joinchat/") :]
    if token is None or not _TOKEN_RE.fullmatch(token):
        return None
    return f"https://t.me/+{token}"


def mask_invite_link(link: str | None) -> str:
    """Render a non-secret indicator for owner-facing diagnostics."""
    if not link:
        return ""
    return "https://t.me/+••••••••"


class InviteLinkCodec:
    """AES-GCM invite-link envelopes with keyed fingerprints."""

    def __init__(
        self,
        secret: str | None = None,
        *,
        keys: Mapping[int, str] | None = None,
        active_version: int = 0,
    ) -> None:
        material: dict[int, str] = {}
        if secret is not None:
            material[0] = self._validate_secret(secret, 0)
        for version, value in (keys or {}).items():
            if (
                not isinstance(version, int)
                or isinstance(version, bool)
                or not 0 <= version <= INVITE_LINK_KEY_MAX_VERSION
            ):
                raise InviteLinkError("invite-link key version is out of range")
            if version in material:
                raise InviteLinkError(f"duplicate invite-link key version {version}")
            material[version] = self._validate_secret(value, version)
        if not material:
            raise InviteLinkError("no invite-link keys configured")
        if active_version not in material:
            raise InviteLinkKeyError(active_version)
        self._active_version = active_version
        self._lookup_keys = {
            version: self._derive(value, self._info(b"lookup", version))
            for version, value in material.items()
        }
        self._cipher_keys = {
            version: self._derive(value, self._info(b"ciphertext", version))
            for version, value in material.items()
        }

    @staticmethod
    def _validate_secret(secret: str, version: int) -> str:
        if not isinstance(secret, str) or len(secret) < 32:
            raise InviteLinkError(
                f"invite-link key version {version} must contain at least 32 characters"
            )
        return secret

    @staticmethod
    def _info(label: bytes, version: int) -> bytes:
        return label if version == 0 else label + b":" + str(version).encode("ascii")

    @staticmethod
    def _aad(version: int) -> bytes:
        return _MAGIC if version == 0 else _MAGIC + b":" + str(version).encode("ascii")

    @staticmethod
    def _derive(material: str, info: bytes) -> bytes:
        return HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=_HKDF_SALT,
            info=info,
        ).derive(material.encode("utf-8"))

    @property
    def active_version(self) -> int:
        return self._active_version

    def _key(self, mapping: dict[int, bytes], version: int) -> bytes:
        try:
            return mapping[version]
        except KeyError:
            raise InviteLinkKeyError(version) from None

    def fingerprint(self, link: str, *, version: int | None = None) -> bytes:
        normalized = normalize_invite_link(link)
        if normalized is None:
            raise InviteLinkError("invalid private invite link")
        selected = self._active_version if version is None else version
        key = self._key(self._lookup_keys, selected)
        return hmac.new(key, normalized.encode("ascii"), hashlib.sha256).digest()

    def matches(self, link: str, fingerprint: bytes) -> bool:
        """Check a fingerprint against every retained key version."""
        for version in self._lookup_keys:
            try:
                expected = self.fingerprint(link, version=version)
            except InviteLinkError:
                return False
            if hmac.compare_digest(expected, fingerprint):
                return True
        return False

    def encrypt(self, link: str, *, version: int | None = None) -> bytes:
        normalized = normalize_invite_link(link)
        if normalized is None:
            raise InviteLinkError("invalid private invite link")
        selected = self._active_version if version is None else version
        key = self._key(self._cipher_keys, selected)
        nonce = secrets.token_bytes(_NONCE_BYTES)
        ciphertext = AESGCM(key).encrypt(nonce, normalized.encode("ascii"), self._aad(selected))
        return _MAGIC + struct.pack(">H", selected) + nonce + ciphertext

    def decrypt(self, payload: bytes) -> str:
        if not payload.startswith(_MAGIC) or len(payload) <= _HEADER + _NONCE_BYTES:
            raise InviteLinkError("invalid invite-link ciphertext")
        version = struct.unpack(">H", payload[len(_MAGIC) : _HEADER])[0]
        body = payload[_HEADER:]
        nonce, ciphertext = body[:_NONCE_BYTES], body[_NONCE_BYTES:]
        key = self._key(self._cipher_keys, version)
        try:
            plaintext = AESGCM(key).decrypt(nonce, ciphertext, self._aad(version))
        except Exception as exc:  # cryptography raises InvalidTag without detail
            raise InviteLinkError("invite-link ciphertext could not be decrypted") from exc
        link = normalize_invite_link(plaintext.decode("ascii", errors="strict"))
        if link is None:
            raise InviteLinkError("decrypted invite link is invalid")
        return link
