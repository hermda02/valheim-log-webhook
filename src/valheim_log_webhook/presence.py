"""Conservative character-name correlation for socket disconnect events."""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import replace

from .events import EventType, NormalizedEvent, ParseMiss

CHARACTER_ZDO_PATTERN = re.compile(
    r"Got character ZDOID from\s+[^:]+?\s*:\s*(?P<zdo>-?\d+:\d+)\b"
)
CLEANUP_ZDO_PATTERN = re.compile(
    r"Destroying abandoned non persistent zdo\s+(?P<zdo>-?\d+:\d+)\b"
)
CONNECTION_PATTERN = re.compile(r"Got connection SteamID\s+(?P<steam_id>\d{17})\b")
DISCONNECT_PATTERN = re.compile(r"\bRPC_Disconnect\b")


class CharacterTracker:
    """Enrich leaves only after a bounded, unambiguous disconnect sequence.

    ZDO cleanup is not itself a leave: it must follow RPC_Disconnect and be
    confirmed by a socket-close event within ten seconds and 128 log lines.
    Session-only ZDO identities are discarded on server lifecycle events.
    """

    def __init__(self, *, clock_fn: Callable[[], float] | None = None) -> None:
        self._clock = time.monotonic if clock_fn is None else clock_fn
        self._characters: dict[str, str] = {}
        self._closed_sockets: set[str] = set()
        self._disconnect_at: float | None = None
        self._disconnect_lines = 0
        self._disconnect_ambiguous = False
        self._cleanup_candidates: set[str] = set()

    def observe(
        self, line: str, result: NormalizedEvent | ParseMiss
    ) -> NormalizedEvent | ParseMiss:
        """Track raw context and enrich an existing PLAYER_LEAVE event."""
        if isinstance(result, NormalizedEvent):
            if result.event_type in (EventType.SERVER_ONLINE, EventType.SERVER_OFFLINE):
                self._characters.clear()
                self._closed_sockets.clear()
                self._clear_disconnect()
                return result
            if result.event_type == EventType.PLAYER_JOIN:
                self._clear_disconnect()
                match = CHARACTER_ZDO_PATTERN.search(line)
                if (
                    match is not None
                    and match["zdo"] != "0:0"
                    and result.player_name is not None
                ):
                    # A respawn can assign a new character object.
                    self._characters = {
                        zdo: name for zdo, name in self._characters.items()
                        if name != result.player_name
                    }
                    self._characters[match["zdo"]] = result.player_name
                if result.steam_id is not None:
                    self._closed_sockets.discard(result.steam_id)
                return result

        connection = CONNECTION_PATTERN.search(line)
        if connection is not None:
            self._closed_sockets.discard(connection["steam_id"])
            self._clear_disconnect()

        if DISCONNECT_PATTERN.search(line):
            overlapping = self._disconnect_at is not None
            self._clear_disconnect()
            self._disconnect_at = self._clock()
            self._disconnect_ambiguous = overlapping

        if self._disconnect_at is not None:
            self._disconnect_lines += 1
            if (
                self._clock() - self._disconnect_at > 10
                or self._disconnect_lines > 128
            ):
                self._clear_disconnect()
            else:
                cleanup = CLEANUP_ZDO_PATTERN.search(line)
                if cleanup is not None and cleanup["zdo"] in self._characters:
                    self._cleanup_candidates.add(cleanup["zdo"])

        if isinstance(result, ParseMiss) and result.reason == "leave_missing_steam_id":
            self._clear_disconnect()

        if (
            isinstance(result, NormalizedEvent)
            and result.event_type == EventType.PLAYER_LEAVE
        ):
            candidates = self._cleanup_candidates.copy()
            name = (
                self._characters[next(iter(candidates))]
                if len(candidates) == 1 and not self._disconnect_ambiguous else None
            )
            self._clear_disconnect()
            # Retire candidates even if ambiguous; do not reuse stale evidence.
            for zdo in candidates:
                self._characters.pop(zdo, None)
            if result.steam_id in self._closed_sockets:
                return ParseMiss(line=line, reason="duplicate_socket_close")
            if result.steam_id is not None:
                self._closed_sockets.add(result.steam_id)
            if name is not None:
                return replace(result, player_name=name)
        return result

    def _clear_disconnect(self) -> None:
        self._disconnect_at = None
        self._disconnect_lines = 0
        self._disconnect_ambiguous = False
        self._cleanup_candidates.clear()
