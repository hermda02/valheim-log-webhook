# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.0.0-rc.3] - 2026-12-01

### Added

- Optional daily restart maintenance windows configured by `RESTART_CRON`, using
  the same timezone, grace period, and suppression settings as backups.
- Named character departures inferred from exact character-object cleanup during
  a disconnect, confirmed by socket closure. Confirmed Steam-ID/name mappings
  are saved for subsequent notifications; ambiguous evidence retains the
  existing mapping or Steam-ID fallback.

### Changed

- Normal backup and scheduled restart cycles now suppress both offline and
  online notifications. Failed post-maintenance health checks still alert, and
  recovery after an announced outage is reported.
- Compose deployments now store the player map at
  `/data/valheim-player-map.json` on the named Docker volume
  `valheim-log-webhook-player-data`. Migrate existing maps before recreating the
  sidecar. The application default outside Compose remains
  `/tmp/valheim-player-map.json`.

### Fixed

- Duplicate lifecycle messages caused by repeated shutdown or connection logs,
  including duplicate offline alerts from the health-check monitor.
- Steam-ID-only leave messages when character names and Steam IDs appear on
  separate log lines and a complete disconnect sequence is available.
- Duplicate socket-close notifications and missed join notifications after
  reconnection or server restart.
- Maintenance windows and delayed health checks crossing midnight.
- Stale post-maintenance checks running when the sidecar starts later in the day.

## [1.0.0-rc.2] - 2026-11-22

### Fixed

- Initialize the player-map file on startup when persistence is enabled, even
  before a mapping has been learned, and report its readiness in logs.

## [1.0.0-rc.1] - 2026-11-22

### Added

- Containerized Docker log streaming with reconnection support.
- Discord notifications for server online/offline, player joins/leaves, raids,
  and player deaths, with configurable filters and webhook destinations.
- Best-effort webhook delivery with one retry for transient failures.
- Backup-window offline suppression and delayed server health checks.
- Configurable player-map persistence via `VALHEIM_PLAYER_MAP_PATH`.

### Fixed

- Resolve player names in leave notifications from previously learned and
  persisted Steam-ID/name mappings.
