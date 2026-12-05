"""Opaque cheque codes: generation, keyed lookup digest, and reversible ciphertext.

A cheque code is a bearer secret. It is never stored or logged in plaintext.
The database keeps an HMAC-SHA256 lookup digest (``cheques.code_hash``) and an
AES-256-GCM ciphertext (``cheques.code_ciphertext``) so the creator can re-open
their own cheque screen. Both keys are derived from one configured secret with
HKDF and separate domain labels; the claim-token key is separate again so a
short-lived inline callback token can never be confused with a lookup digest.

Codes are 160 random bits rendered as lowercase, unpadded base32. That is 32
characters from ``[a-z2-7]``, all inside Telegram's ``A-Za-z0-9_-`` start
payload alphabet. ``cheque_`` plus 32 characters is 39 characters, comfortably
below Telegram's 64-character limit.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

CHEQUE_CODE_BYTES = 20
CHEQUE_CODE_LENGTH = 32
CHEQUE_CLAIM_TOKEN_LENGTH = 24

_CODE_RE = re.compile(rf"^[a-z2-7]{{{CHEQUE_CODE_LENGTH}}}$")
_NONCE_BYTES = 12
_AAD = b"pr-point-cheque-v1"
_HKDF_SALT = b"pr-point-cheque-v1"
_MIN_SECRET_LENGTH = 32


class ChequeTokenError(ValueError):
    """A cheque code or ciphertext is structurally invalid."""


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
    """Derive domain-separated keys and expose code operations.

    The configured secret is high-entropy and never leaves the process. A
    missing or short secret fails at construction instead of silently using a
    weak default.
    """

    def __init__(self, secret: str) -> None:
        if not isinstance(secret, str) or len(secret) < _MIN_SECRET_LENGTH:
            raise ChequeTokenError(
                f"cheque secret must contain at least {_MIN_SECRET_LENGTH} characters"
            )
        material = secret.encode("utf-8")
        self._lookup_key = self._derive(material, b"lookup")
        self._cipher_key = self._derive(material, b"ciphertext")
        self._claim_key = self._derive(material, b"claim-token")

    @staticmethod
    def _derive(material: bytes, info: bytes) -> bytes:
        return HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=_HKDF_SALT,
            info=info,
        ).derive(material)

    def digest(self, code: str) -> bytes:
        """Return the keyed lookup digest stored in ``cheques.code_hash``."""
        normalized = normalize_cheque_code(code)
        if normalized is None:
            raise ChequeTokenError("invalid cheque code")
        return hmac.new(self._lookup_key, normalized.encode("ascii"), hashlib.sha256).digest()

    def encrypt(self, code: str) -> bytes:
        """Return ``nonce || ciphertext`` for creator re-display."""
        normalized = normalize_cheque_code(code)
        if normalized is None:
            raise ChequeTokenError("invalid cheque code")
        nonce = secrets.token_bytes(_NONCE_BYTES)
        ciphertext = AESGCM(self._cipher_key).encrypt(nonce, normalized.encode("ascii"), _AAD)
        return nonce + ciphertext

    def decrypt(self, payload: bytes) -> str:
        """Recover a code from stored ciphertext. Never log the result."""
        if len(payload) <= _NONCE_BYTES:
            raise ChequeTokenError("invalid cheque ciphertext")
        nonce, ciphertext = payload[:_NONCE_BYTES], payload[_NONCE_BYTES:]
        try:
            plaintext = AESGCM(self._cipher_key).decrypt(nonce, ciphertext, _AAD)
        except Exception as exc:  # cryptography raises InvalidTag without detail
            raise ChequeTokenError("cheque ciphertext could not be decrypted") from exc
        code = plaintext.decode("ascii")
        if normalize_cheque_code(code) is None:
            raise ChequeTokenError("decrypted cheque code is invalid")
        return code

    def seal_for_state(self, code: str) -> str:
        """Encrypt a code for short-lived FSM state (base64 for JSON storage).

        The wizard keeps the generated code between steps so a duplicate confirm
        reuses the same idempotency key. FSM data lives in Redis, so it must not
        contain the bearer code in plaintext.
        """
        return base64.urlsafe_b64encode(self.encrypt(code)).decode("ascii")

    def unseal_from_state(self, sealed: str) -> str:
        """Recover a code sealed by :meth:`seal_for_state`."""
        try:
            payload = base64.urlsafe_b64decode(sealed.encode("ascii"))
        except Exception as exc:
            raise ChequeTokenError("invalid sealed cheque code") from exc
        return self.decrypt(payload)

    def claim_token(self, *, cheque_id: int, user_id: int, issued: int) -> str:
        """Bind a short-lived claim button to one cheque, user, and issue time."""
        message = f"cheque_claim:{cheque_id}:{user_id}:{issued}".encode("ascii")
        return hmac.new(self._claim_key, message, hashlib.sha256).hexdigest()[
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
        if len(token) != CHEQUE_CLAIM_TOKEN_LENGTH:
            return False
        expected = self.claim_token(cheque_id=cheque_id, user_id=user_id, issued=issued)
        return hmac.compare_digest(expected, token)
