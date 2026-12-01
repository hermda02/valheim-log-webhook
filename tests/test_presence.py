"""Character departures inferred from real multi-line disconnect sequences."""

from __future__ import annotations

import pytest

from valheim_log_webhook.config import RuntimeConfig
from valheim_log_webhook.events import EventType, NormalizedEvent, ParseMiss
from valheim_log_webhook.parser import parse_line
from valheim_log_webhook.presence import CharacterTracker


def _config() -> RuntimeConfig:
    return RuntimeConfig(
        container_name="valheim-server",
        reconnect_delay_seconds=1,
        filter_online="Game server connected",
        filter_offline="Shutting down",
        filter_join="Got character ZDOID from",
        filter_leave="Closing socket",
        filter_raid="Random event set:",
        filter_death="got status effect Dead",
    )


def _observe(tracker: CharacterTracker, line: str) -> NormalizedEvent | ParseMiss:
    return tracker.observe(line, parse_line(line, _config()))


def _join(tracker: CharacterTracker, name: str = "Flios", zdo: str = "2404774073:1") -> None:
    _observe(tracker, f"Got character ZDOID from {name} : {zdo}")


def _cleanup(tracker: CharacterTracker, zdo: str = "2404774073:1") -> None:
    _observe(tracker, f"Destroying abandoned non persistent zdo {zdo} owner 2404774073")


def _leave(tracker: CharacterTracker) -> NormalizedEvent | ParseMiss:
    return _observe(tracker, "Closing socket 76561198002635888")


def test_exact_character_cleanup_and_socket_close_produce_named_leave() -> None:
    tracker = CharacterTracker()
    _join(tracker)
    _observe(tracker, "RPC_Disconnect")
    _cleanup(tracker, "2404774073:3374")
    _cleanup(tracker)
    _observe(tracker, "Disposing socket")

    result = _leave(tracker)

    assert isinstance(result, NormalizedEvent)
    assert result.event_type == EventType.PLAYER_LEAVE
    assert result.player_name == "Flios"
    assert result.steam_id == "76561198002635888"


def test_cleanup_without_socket_close_does_not_emit_leave() -> None:
    tracker = CharacterTracker()
    _join(tracker)
    _observe(tracker, "RPC_Disconnect")

    result = _observe(
        tracker, "Destroying abandoned non persistent zdo 2404774073:1 owner 2404774073"
    )

    assert isinstance(result, ParseMiss)


@pytest.mark.parametrize("with_rpc", [False, True])
def test_unconfirmed_or_unrelated_cleanup_falls_back_to_steam_id(with_rpc: bool) -> None:
    tracker = CharacterTracker()
    _join(tracker)
    if with_rpc:
        _observe(tracker, "RPC_Disconnect")
        _cleanup(tracker, "2404774073:3374")  # Same owner, wrong object.
    else:
        _cleanup(tracker)

    result = _leave(tracker)

    assert isinstance(result, NormalizedEvent)
    assert result.player_name is None


def test_ambiguous_disconnect_does_not_guess_character() -> None:
    tracker = CharacterTracker()
    _join(tracker)
    _join(tracker, "Snork", "-224033883:1")
    _observe(tracker, "RPC_Disconnect")
    _cleanup(tracker)
    _cleanup(tracker, "-224033883:1")

    result = _leave(tracker)

    assert isinstance(result, NormalizedEvent)
    assert result.player_name is None


def test_overlapping_disconnects_do_not_assign_wrong_character() -> None:
    tracker = CharacterTracker()
    _join(tracker)
    _join(tracker, "Snork", "-224033883:1")
    _observe(tracker, "RPC_Disconnect")
    _cleanup(tracker)
    _observe(tracker, "RPC_Disconnect")
    _cleanup(tracker, "-224033883:1")

    result = _leave(tracker)

    assert isinstance(result, NormalizedEvent)
    assert result.player_name is None


@pytest.mark.parametrize(
    "boundary", ["Closing socket for unknown peer", "Got connection SteamID 76561198004573272"]
)
def test_unidentified_close_or_new_connection_discards_pending_evidence(
    boundary: str,
) -> None:
    tracker = CharacterTracker()
    _join(tracker)
    _observe(tracker, "RPC_Disconnect")
    _cleanup(tracker)
    _observe(tracker, boundary)

    result = _leave(tracker)

    assert isinstance(result, NormalizedEvent)
    assert result.player_name is None


@pytest.mark.parametrize("boundary", ["Game server connected", "Shutting down"])
def test_lifecycle_boundary_clears_character_objects(boundary: str) -> None:
    tracker = CharacterTracker()
    _join(tracker)
    _observe(tracker, boundary)
    _observe(tracker, "RPC_Disconnect")
    _cleanup(tracker)

    result = _leave(tracker)

    assert isinstance(result, NormalizedEvent)
    assert result.player_name is None


def test_disconnect_context_expires() -> None:
    now = 0.0
    tracker = CharacterTracker(clock_fn=lambda: now)
    _join(tracker)
    _observe(tracker, "RPC_Disconnect")
    _cleanup(tracker)
    now = 11.0

    result = _leave(tracker)

    assert isinstance(result, NormalizedEvent)
    assert result.player_name is None


def test_disconnect_context_has_line_limit() -> None:
    tracker = CharacterTracker(clock_fn=lambda: 0)
    _join(tracker)
    _observe(tracker, "RPC_Disconnect")
    _cleanup(tracker)
    for _ in range(128):
        _observe(tracker, "noise")

    result = _leave(tracker)

    assert isinstance(result, NormalizedEvent)
    assert result.player_name is None


def test_duplicate_socket_close_is_suppressed_until_reconnection() -> None:
    tracker = CharacterTracker()
    _join(tracker)
    _observe(tracker, "RPC_Disconnect")
    _cleanup(tracker)
    assert isinstance(_leave(tracker), NormalizedEvent)
    duplicate = _leave(tracker)
    assert isinstance(duplicate, ParseMiss)
    assert duplicate.reason == "duplicate_socket_close"
    _observe(tracker, "Got connection SteamID 76561198002635888")
    assert isinstance(_leave(tracker), NormalizedEvent)


def test_zero_zdo_does_not_erase_character_and_respawn_replaces_old_object() -> None:
    tracker = CharacterTracker()
    _join(tracker)
    _join(tracker, zdo="0:0")
    _observe(tracker, "RPC_Disconnect")
    _cleanup(tracker)
    result = _leave(tracker)
    assert isinstance(result, NormalizedEvent)
    assert result.player_name == "Flios"

    _observe(tracker, "Got connection SteamID 76561198002635888")
    _join(tracker)
    _join(tracker, zdo="-224033883:50643")
    _observe(tracker, "RPC_Disconnect")
    _cleanup(tracker)  # Old object must no longer identify a character.
    result = _leave(tracker)
    assert isinstance(result, NormalizedEvent)
    assert result.player_name is None
