"""Opaque cheque codes: generation, keyed lookup digest, and reversible ciphertext.

A cheque code is a bearer secret. It is never stored or logged in plaintext.
The database keeps an HMAC-SHA256 lookup digest (``cheques.code_hash``) and an
AES-256-GCM ciphertext (``cheques.code_ciphertext``) so the creator can re-open
their own cheque screen.

Key versions
------------
Every cheque stores the key version used for both its digest and its
ciphertext (``cheques.code_key_version``). Version 0 is the original format:
its keys are derived from ``CHEQUE_SECRET`` exactly as in the first Phase 8
release, so existing rows and deep links keep working without a data rewrite.
Newer versions are supplied through ``CHEQUE_KEYS`` and selected with
``CHEQUE_ACTIVE_KEY_VERSION``.

Each version derives three separate keys from its own secret with HKDF-SHA256
and distinct domain labels (``lookup``, ``ciphertext``, ``claim-token``). A
versioned derivation includes the version in the HKDF ``info`` value, so two
versions never share key material even if an operator accidentally supplies
the same secret. Version 0 deliberately keeps the original labels to preserve
already-issued cheques.

Codes are 160 random bits rendered as lowercase, unpadded base32. That is 32
characters from ``[a-z2-7]``, all inside Telegram's ``A-Za-z0-9_-`` start
payload alphabet. ``cheque_`` plus 32 characters is 39 characters, comfortably
below Telegram's 64-character limit. Version-0 links keep that original format.
Non-zero versions add a non-secret ``cheque_<version>_<code>`` hint, at most 45
characters, so a missing historical key can be reported explicitly. The
database row remains authoritative for the version used by a cheque.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import struct
from collections.abc import Mapping

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

CHEQUE_CODE_BYTES = 20
CHEQUE_CODE_LENGTH = 32
CHEQUE_CLAIM_TOKEN_LENGTH = 24
CHEQUE_LEGACY_KEY_VERSION = 0
CHEQUE_MAX_KEY_VERSION = 65535

_CODE_RE = re.compile(rf"^[a-z2-7]{{{CHEQUE_CODE_LENGTH}}}$")
_NONCE_BYTES = 12
_AAD = b"pr-point-cheque-v1"
_HKDF_SALT = b"pr-point-cheque-v1"
_MIN_SECRET_LENGTH = 32
_SEAL_MAGIC = b"PRCQ1"
_SEAL_HEADER = len(_SEAL_MAGIC) + 2


class ChequeTokenError(ValueError):
    """A cheque code, key configuration, or ciphertext is structurally invalid."""


class ChequeKeyError(ChequeTokenError):
    """A required cheque key version is not configured in this process.

    The message contains only the version number, never key material.
    """

    def __init__(self, key_version: int) -> None:
        super().__init__(f"cheque key version {key_version} is not configured")
        self.key_version = key_version


def generate_cheque_code() -> str:
    """Return a fresh 160-bit code in Telegram-safe lowercase base32."""
    return base64.b32encode(secrets.token_bytes(CHEQUE_CODE_BYTES)).decode("ascii").lower()


def normalize_cheque_code(raw: str | None) -> str | None:
    """Normalize a user-supplied code, returning ``None`` when it is invalid.

    Case is folded to lowercase because generated codes are lowercase base32.
    Whitespace from copy/paste is trimmed. No other characters are accepted.
    """
    if raw is None:
        return None
    code = raw.strip().lower()
    if not _CODE_RE.fullmatch(code):
        return None
    return code


class ChequeTokenCodec:
    """Derive per-version, domain-separated keys and expose code operations.

    ``ChequeTokenCodec(secret)`` keeps the original single-key API and maps it
    to legacy version 0. Multi-version deployments pass ``keys`` and
    ``active_version``.
    """

    def __init__(
        self,
        secret: str | None = None,
        *,
        keys: Mapping[int, str] | None = None,
        active_version: int = CHEQUE_LEGACY_KEY_VERSION,
    ) -> None:
        material: dict[int, str] = {}
        if secret is not None:
            material[CHEQUE_LEGACY_KEY_VERSION] = self._validate_secret(
                secret, CHEQUE_LEGACY_KEY_VERSION
            )
        for version, value in (keys or {}).items():
            if (
                not isinstance(version, int)
                or isinstance(version, bool)
                or not 0 <= version <= CHEQUE_MAX_KEY_VERSION
            ):
                raise ChequeTokenError("cheque key version is out of range")
            if version in material:
                raise ChequeTokenError(f"duplicate cheque key version {version}")
            material[version] = self._validate_secret(value, version)
        if not material:
            raise ChequeTokenError("no cheque keys configured")
        if active_version not in material:
            raise ChequeKeyError(active_version)

        self._active_version = active_version
        self._lookup_keys = {
            version: self._derive(value, self._info(b"lookup", version))
            for version, value in material.items()
        }
        self._cipher_keys = {
            version: self._derive(value, self._info(b"ciphertext", version))
            for version, value in material.items()
        }
        self._claim_keys = {
            version: self._derive(value, self._info(b"claim-token", version))
            for version, value in material.items()
        }

    @staticmethod
    def _validate_secret(secret: str, version: int) -> str:
        if not isinstance(secret, str) or len(secret) < _MIN_SECRET_LENGTH:
            raise ChequeTokenError(
                f"cheque key version {version} must contain at least "
                f"{_MIN_SECRET_LENGTH} characters"
            )
        return secret

    @staticmethod
    def _info(label: bytes, version: int) -> bytes:
        # Version 0 must keep the exact original derivation so already-issued
        # cheques remain resolvable after this change.
        return (
            label
            if version == CHEQUE_LEGACY_KEY_VERSION
            else label + b":" + str(version).encode("ascii")
        )

    @staticmethod
    def _aad(version: int) -> bytes:
        return (
            _AAD
            if version == CHEQUE_LEGACY_KEY_VERSION
            else _AAD + b":" + str(version).encode("ascii")
        )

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

    @property
    def key_versions(self) -> tuple[int, ...]:
        return tuple(sorted(self._lookup_keys))

    def _version(self, version: int | None) -> int:
        return self._active_version if version is None else version

    def _lookup_key(self, version: int) -> bytes:
        try:
            return self._lookup_keys[version]
        except KeyError:
            raise ChequeKeyError(version) from None

    def _cipher_key(self, version: int) -> bytes:
        try:
            return self._cipher_keys[version]
        except KeyError:
            raise ChequeKeyError(version) from None

    def _claim_key(self, version: int) -> bytes:
        try:
            return self._claim_keys[version]
        except KeyError:
            raise ChequeKeyError(version) from None

    def digest(self, code: str, *, version: int | None = None) -> bytes:
        """Return the keyed lookup digest for one key version."""
        normalized = normalize_cheque_code(code)
        if normalized is None:
            raise ChequeTokenError("invalid cheque code")
        key = self._lookup_key(self._version(version))
        return hmac.new(key, normalized.encode("ascii"), hashlib.sha256).digest()

    def candidate_digests(self, code: str) -> dict[int, bytes]:
        """Return digests for every configured version, newest first.

        Lookup must try every retained key because the deep link does not carry
        a version. Claim validity still comes from the database row and the
        row's own version, not from this candidate list.
        """
        return {
            version: self.digest(code, version=version)
            for version in sorted(self._lookup_keys, reverse=True)
        }

    def matches(self, code: str, *, version: int, digest: bytes) -> bool:
        """Constant-time check that ``digest`` belongs to ``code`` under a version."""
        try:
            expected = self.digest(code, version=version)
        except ChequeKeyError:
            return False
        return hmac.compare_digest(expected, digest)

    def encrypt(self, code: str, *, version: int | None = None) -> bytes:
        """Return ``nonce || ciphertext`` bound to the selected key version."""
        normalized = normalize_cheque_code(code)
        if normalized is None:
            raise ChequeTokenError("invalid cheque code")
        selected = self._version(version)
        nonce = secrets.token_bytes(_NONCE_BYTES)
        ciphertext = AESGCM(self._cipher_key(selected)).encrypt(
            nonce, normalized.encode("ascii"), self._aad(selected)
        )
        return nonce + ciphertext

    def decrypt(self, payload: bytes, *, version: int | None = None) -> str:
        """Recover a code from stored ciphertext. Never log the result.

        The caller must pass the row's stored key version. An unknown version
        raises :class:`ChequeKeyError` instead of trying another key.
        """
        selected = self._version(version)
        if len(payload) <= _NONCE_BYTES:
            raise ChequeTokenError("invalid cheque ciphertext")
        nonce, ciphertext = payload[:_NONCE_BYTES], payload[_NONCE_BYTES:]
        try:
            plaintext = AESGCM(self._cipher_key(selected)).decrypt(
                nonce, ciphertext, self._aad(selected)
            )
        except ChequeKeyError:
            raise
        except Exception as exc:  # cryptography raises InvalidTag without detail
            raise ChequeTokenError("cheque ciphertext could not be decrypted") from exc
        code = plaintext.decode("ascii")
        if normalize_cheque_code(code) is None:
            raise ChequeTokenError("decrypted cheque code is invalid")
        return code

    def seal_for_state(self, code: str, *, version: int | None = None) -> str:
        """Encrypt a code for short-lived FSM state (base64 for JSON storage).

        The wizard keeps the generated code between steps so a duplicate confirm
        reuses the same idempotency key. FSM data lives in Redis, so it must not
        contain the bearer code in plaintext. The envelope carries the key
        version, so a rotation between steps does not break an in-flight wizard.
        """
        selected = self._version(version)
        payload = self.encrypt(code, version=selected)
        envelope = _SEAL_MAGIC + struct.pack(">H", selected) + payload
        return base64.urlsafe_b64encode(envelope).decode("ascii")

    def unseal_state(self, sealed: str) -> tuple[str, int]:
        """Recover ``(code, key_version)`` from a value made by :meth:`seal_for_state`."""
        try:
            envelope = base64.urlsafe_b64decode(sealed.encode("ascii"))
        except Exception as exc:
            raise ChequeTokenError("invalid sealed cheque code") from exc
        if envelope.startswith(_SEAL_MAGIC) and len(envelope) > _SEAL_HEADER:
            version = struct.unpack(">H", envelope[len(_SEAL_MAGIC) : _SEAL_HEADER])[0]
            payload = envelope[_SEAL_HEADER:]
            return self.decrypt(payload, version=version), version
        # Legacy FSM values created before key versioning carried only
        # ``nonce || ciphertext`` and always used version 0.
        return self.decrypt(envelope, version=CHEQUE_LEGACY_KEY_VERSION), CHEQUE_LEGACY_KEY_VERSION

    def unseal_from_state(self, sealed: str) -> str:
        """Compatibility helper returning only the code."""
        return self.unseal_state(sealed)[0]

    def claim_token(
        self, *, cheque_id: int, user_id: int, issued: int, version: int | None = None
    ) -> str:
        """Bind a short-lived claim button to one cheque, user, and issue time."""
        selected = self._version(version)
        message = f"cheque_claim:{cheque_id}:{user_id}:{issued}".encode("ascii")
        return hmac.new(self._claim_key(selected), message, hashlib.sha256).hexdigest()[
            :CHEQUE_CLAIM_TOKEN_LENGTH
        ]

    def valid_claim_token(
        self,
        token: str,
        *,
        cheque_id: int,
        user_id: int,
        issued: int,
    ) -> bool:
        """Accept a token made by any retained version.

        A preview may be issued just before an active-key rotation; accepting
        the retained versions keeps that short-lived button usable. Tokens are
        still bound to the cheque, user, and issue time.
        """
        if len(token) != CHEQUE_CLAIM_TOKEN_LENGTH:
            return False
        matched = False
        for version in self._claim_keys:
            expected = self.claim_token(
                cheque_id=cheque_id, user_id=user_id, issued=issued, version=version
            )
            matched |= hmac.compare_digest(expected, token)
        return matched
