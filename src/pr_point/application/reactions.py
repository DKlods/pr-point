"""Reaction task configuration and update matching.

Telegram delivers personal ``message_reaction`` updates only to a bot that is an
administrator in the chat and that explicitly requested the update type. This
module is deliberately free of settlement side effects; it normalizes the
advertiser's allowed reaction set and the reaction values carried by an update.

Aggregate ``message_reaction_count`` updates never identify a performer and are
not accepted anywhere in this module.
"""

from __future__ import annotations

import secrets
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from pr_point.domain.policies import MAX_ALLOWED_REACTIONS

ANY_REACTION = "any"
REACTION_UPDATE_TYPE = "message_reaction"


class ReactionConfigError(ValueError):
    """The stored reaction configuration cannot be used safely."""


def normalize_reaction(value: object) -> str | None:
    """Return a stable string for an aiogram reaction or a plain emoji value.

    Supported Telegram reaction variants are emoji, custom emoji, and paid.
    Unknown objects are ignored instead of being guessed.
    """
    if value is None:
        return None
    emoji = getattr(value, "emoji", None)
    if isinstance(emoji, str) and emoji:
        return emoji
    custom = getattr(value, "custom_emoji_id", None)
    if isinstance(custom, str) and custom:
        return f"custom:{custom}"
    if value.__class__.__name__ == "ReactionTypePaid":
        return "paid"
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def normalize_reactions(values: Iterable[object] | None) -> tuple[str, ...]:
    if values is None:
        return ()
    normalized: list[str] = []
    for value in values:
        item = normalize_reaction(value)
        if item is not None and item not in normalized:
            normalized.append(item)
    return tuple(normalized)


@dataclass(frozen=True, slots=True)
class ReactionRequirement:
    """The reaction set that completes one task.

    ``allowed`` empty means any non-empty reaction is accepted. A removed
    reaction (empty ``new_reaction``) is never accepted.
    """

    allowed: frozenset[str]

    @property
    def accepts_any(self) -> bool:
        return not self.allowed

    def matches(self, reactions: Iterable[object] | None) -> bool:
        present = set(normalize_reactions(reactions))
        if not present:
            return False
        if not self.allowed:
            return True
        return bool(present & self.allowed)

    def as_payload(self) -> dict[str, object]:
        return {
            "mode": "any" if self.accepts_any else "specific",
            "allowed_reactions": sorted(self.allowed),
        }


def requirement_from_config(config: Mapping[str, Any] | None) -> ReactionRequirement:
    """Parse ``verifier_config`` without silently relaxing a bad value."""
    raw = (config or {}).get("allowed_reactions")
    if raw is None or raw == ANY_REACTION or raw == [] or raw == ():
        return ReactionRequirement(frozenset())
    if isinstance(raw, (str, bytes)) or not isinstance(raw, (list, tuple)):
        raise ReactionConfigError("allowed_reactions must be a list of reaction values")
    if len(raw) > MAX_ALLOWED_REACTIONS:
        raise ReactionConfigError("too many allowed reactions")
    values: list[str] = []
    for item in raw:
        normalized = normalize_reaction(item)
        if normalized is None:
            raise ReactionConfigError("allowed_reactions contains an empty value")
        if len(normalized) > 64:
            raise ReactionConfigError("reaction value is too long")
        if normalized not in values:
            values.append(normalized)
    if not values:
        return ReactionRequirement(frozenset())
    return ReactionRequirement(frozenset(values))


def updates_include_reactions(allowed_updates: Iterable[str] | None) -> bool:
    """True only when the deployment explicitly requests personal reactions."""
    return allowed_updates is not None and REACTION_UPDATE_TYPE in set(allowed_updates)


def new_reaction_nonce() -> str:
    """A non-secret, single-use identifier used by reaction diagnostics."""
    return secrets.token_urlsafe(18)


__all__ = [
    "ANY_REACTION",
    "REACTION_UPDATE_TYPE",
    "ReactionConfigError",
    "ReactionRequirement",
    "new_reaction_nonce",
    "normalize_reaction",
    "normalize_reactions",
    "requirement_from_config",
    "updates_include_reactions",
]
