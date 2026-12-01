# Decision Log — valheim-log-webhook-sidecar

## D-1 — Follow Docker container logs directly

- **Decision:** The tool will read logs via `docker logs -f` semantics from the running `valheim-server` container.
- **Why:** This keeps the server container unchanged and avoids introducing shared file-path assumptions for log access.
- **Rejected:** Reading from a mounted log file path (more filesystem coupling) and supporting both sources in v1 (larger scope).

## D-2 — Keep v1 event scope small with core player and lifecycle events

- **Decision:** v1 covers server online, server offline, player join, player leave, raid start, and player death.
- **Why:** This delivers the most useful operator/player signals immediately while keeping parsing and testing scope small.
- **Rejected:** Backup events and full parity with all existing hook logic, which increases scope and implementation risk for the first release.

## D-3 — Discord-only webhooks with fixed env mapping

- **Decision:** v1 sends Discord incoming webhooks only, with fixed routing by environment variables for debug, log, and players channels, and one retry on transient failure.
- **Why:** This matches current operational usage and minimizes configuration complexity in the initial version.
- **Rejected:** Generic multi-provider webhook support and per-event dynamic routing in v1 due to added configuration and validation complexity.

## D-4 — Persist Steam ID to player-name mappings for player-leave notifications

- **Decision:** The sidecar maintains an internal Steam ID to player-name mapping learned from events that include both identifiers, persists that mapping to disk, and uses it to enrich player-leave messages.
- **Why:** Player-leave log lines may only include Steam ID, while player-facing notifications should show character names when known.
- **Rejected:** Keeping the mapping in memory only (loses names on process restart) and sending Steam ID-only leave messages (worse player readability).

## D-5 — Make the player map path configurable with a sensible default

- **Decision:** The persisted player map file path is configurable via `VALHEIM_PLAYER_MAP_PATH`, defaulting to `/tmp/valheim-player-map.json`.
- **Why:** Operators can keep the default for simple setups or point to a mounted persistent path for restart-safe behavior across container recreation.
- **Rejected:** Hardcoding one path with no override (less portable across deployments).

## D-6 — Keep planned backups and daily restarts silent

- **Decision:** Suppress both online and offline notifications during daily maintenance windows configured by `BACKUPS_CRON` and optional `RESTART_CRON`, interpreted in `TZ`. Apply the existing backup grace/suppression settings to both schedules. Deduplicate lifecycle notifications across the log follower and health-check monitor; a failed post-maintenance check can still announce an outage, followed by recovery.
- **Why:** The deployed server backs up at 04:05 Europe/Oslo but separately restarts when idle at 05:10. The restart emits two shutdown lines and one connection line; backup-only offline suppression cannot silence this routine cycle.
- **Rejected:** Extending the backup window across the entire hour between these jobs (hides unrelated outages), changing the server's runtime schedule, and notifying on every matching shutdown line.

## D-7 — Craft named departures from character-object cleanup and socket closure

- **Decision:** Track character ZDOID/name pairs from joins. Enrich a socket-close leave event only when exactly one tracked character object was cleaned up after `RPC_Disconnect` within ten seconds and 128 lines. Overlapping disconnect blocks are ambiguous. Persist the resulting Steam-ID/name mapping, deduplicate socket closes until reconnection, and clear transient character identities on server lifecycle changes.
- **Why:** The deployed server logs Steam IDs on connection/socket closure and character names with ZDOIDs on separate lines. It does not emit a named departure, and the old same-line mapping assumption leaves the map empty.
- **Rejected:** Treating arbitrary object cleanup as a departure, pairing joins and connections solely by arrival order (unsafe with simultaneous players), changing the game server, and guessing when correlation is ambiguous. Existing persisted mappings and Steam IDs remain fallbacks.

## D-8 — Store the player map on a named Docker volume

- **Decision:** Configure Compose deployments to use `VALHEIM_PLAYER_MAP_PATH=/data/valheim-player-map.json`, with the named volume `valheim-log-webhook-player-data` mounted at `/data`. Preserve the existing map when migrating. The application default remains `/tmp/valheim-player-map.json` outside Compose.
- **Why:** The previous map lived in the container's writable layer and would be lost on recreation or image upgrades. Mounting the directory also supports the existing atomic temporary-file replacement.
- **Rejected:** Keeping the map only inside the container, mounting only the JSON file (interferes with atomic replacement), and persisting transient character ZDOIDs across server sessions.
- **Verification (2026-12-01):** Migrated the existing empty map, recreated only the sidecar, and verified map loading, writable storage, atomic replacement, and access from a separate container. Do not remove the volume or use `docker compose down -v` unless erasing mappings is intended.

## D-9 — Release and deploy maintenance, departure, and persistence fixes as 1.0.0-rc.3

- **Decision:** Advance the existing prerelease from `1.0.0-rc.2` to `1.0.0-rc.3` in `pyproject.toml` and `uv.lock`. Build and publish `registry.dch-data.net/valheim-log-webhook:1.0.0-rc.3`, update the current local `compose.yml` to that tag, and redeploy only the sidecar under its existing Compose project.
- **Why:** A versioned release makes the maintenance and named-departure fixes deployable without changing the Valheim server, Discord settings, or persistent player-data volume.
- **Rejected:** Reusing the previous release tag, deploying an unversioned image, prematurely promoting the release candidate to stable, and restarting the Valheim server for a sidecar-only update.
- **Verification (2026-12-01):** All 65 tests passed against the installed package in the built image. Pushed and pulled the image, confirmed the running image matched it, verified Docker log streaming and a passing server health check, and confirmed webhook settings, the data volume, and the server's original start time were preserved. The map remained empty; future confirmed departures will populate it.
- **Registry digest:** `sha256:aea573f09535a57191dfb4e357dfe373d5530bae9f52d760f1b91fd3c890a6a0`.
- **Release commit:** `a39fe7f` — `build(release): bump version to 1.0.0-rc.3`. The deployment-specific `compose.yml` remains untracked.
