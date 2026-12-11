"""Pre-creation player join tokens — the OQ2 mechanism (docs/contract-freeze.md §Risks).

``characters.player_token`` only exists AFTER ``create_character``, but the WS
auth handshake precedes character creation. The join endpoint issues a
room-scoped token held in this in-process store; the hub validates a
``role="player"`` auth against EITHER a live join ticket OR a persisted
``characters.player_token`` (constant-time ``secrets.compare_digest`` on both
paths).

v1 scope note: the store is in-memory (single-process LAN server — plan §3).
A server restart invalidates pre-creation tickets; persisted character tokens
survive (they live in ``campaigns.db``). Once a character is created or a
token is rotated, the superseded ticket is discarded (``discard``) so a stale
token can never re-authenticate.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass


@dataclass(frozen=True)
class JoinTicket:
    """One issued join token's binding."""

    room_code: str
    player_name: str


class JoinTokenStore:
    """Room-scoped player join tokens (issue / validate / discard)."""

    def __init__(self) -> None:
        self._tickets: dict[str, JoinTicket] = {}

    def issue(self, room_code: str, player_name: str) -> str:
        """Mint a fresh 256-bit token for ``room_code``; returns the plaintext
        (shown once, like the host token — only the hub ever compares it)."""
        token = secrets.token_urlsafe(32)
        self._tickets[token] = JoinTicket(room_code=room_code, player_name=player_name)
        return token

    def validate(self, token: str, room_code: str) -> JoinTicket | None:
        """Constant-time match over live tickets for this room (small store —
        full scan keeps the comparison timing flat, no early exit on match)."""
        found: JoinTicket | None = None
        for candidate, ticket in self._tickets.items():
            if ticket.room_code == room_code and secrets.compare_digest(candidate, token):
                found = ticket  # keep scanning: flat timing across all tickets
        return found

    def discard(self, token: str) -> None:
        """Retire a ticket (superseded by character binding or rotation)."""
        self._tickets.pop(token, None)

    def __len__(self) -> int:
        return len(self._tickets)
