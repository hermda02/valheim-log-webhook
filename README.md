# Valheim Log Webhook Sidecar

Containerized sidecar that follows `valheim-server` logs and sends Discord webhook notifications.

See [CHANGELOG.md](CHANGELOG.md) for release notes and upgrade information.

It is maintenance-aware: normal backup and scheduled restart cycles are silent, and a down alert is only sent after the configured grace period if health checks still fail. Repeated online/offline log messages are deduplicated.

## Build

```bash
docker build -t valheim-log-webhook:local .
```

## Docker Compose Snippet

Add this service next to your existing `valheim-server` service:

```yaml
services:
  valheim-log-webhook:
    image: valheim-log-webhook:local
    container_name: valheim-log-webhook
    restart: unless-stopped
    environment:
      TZ: Europe/Oslo
      BACKUPS: "true"
      BACKUPS_CRON: "5 4 * * *"
      RESTART_CRON: "10 5 * * *"
      BACKUP_GRACE_MINUTES: "25"
      BACKUP_SUPPRESS_BEFORE_MINUTES: "5"
      BACKUP_SUPPRESS_AFTER_MINUTES: "25"
      BACKUP_HEALTHCHECK_INTERVAL_SECONDS: "30"
      HEALTHCHECK_UDP_PORT: "2456"
      VALHEIM_CONTAINER_NAME: valheim-server
      LOG_LEVEL: INFO
      LOG_RECONNECT_DELAY_SECONDS: "5"
      WEBHOOK_TIMEOUT_SECONDS: "5"
      WEBHOOK_RETRY_DELAY_SECONDS: "1"
      VALHEIM_PLAYER_MAP_PATH: /data/valheim-player-map.json
      DISCORD_WEBHOOK_DEBUG: ${DISCORD_WEBHOOK_DEBUG}
      DISCORD_WEBHOOK_LOG: ${DISCORD_WEBHOOK_LOG}
      DISCORD_WEBHOOK_PLAYERS: ${DISCORD_WEBHOOK_PLAYERS}
      # Optional filter overrides:
      # VALHEIM_LOG_FILTER_ONLINE: "Game server connected"
      # VALHEIM_LOG_FILTER_OFFLINE: "Shutting down"
      # VALHEIM_LOG_FILTER_JOIN: "Got character ZDOID from"
      # VALHEIM_LOG_FILTER_LEAVE: "Closing socket"
      # VALHEIM_LOG_FILTER_RAID: "Random event set:"
      # VALHEIM_LOG_FILTER_DEATH: "got status effect Dead"
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock:ro
      - player-data:/data

volumes:
  player-data:
    name: valheim-log-webhook-player-data
```

## Run

```bash
docker compose up -d valheim-log-webhook
docker compose logs -f valheim-log-webhook
```

Note: this sidecar uses Docker log streaming from the host daemon, so it needs read access to `/var/run/docker.sock` and a Docker CLI in the sidecar image.

### Player-map persistence

Both Compose files store `/data/valheim-player-map.json` on the named Docker
volume `valheim-log-webhook-player-data`, so learned names survive sidecar
recreation and image upgrades. The sidecar loads the map on startup and writes
updates atomically via a short-lived `*.tmp` file. Mount the directory, not just
the JSON file, so atomic replacement works.

The application default without Compose remains `/tmp/valheim-player-map.json`.
When migrating an existing installation, copy its map into the volume before
recreating the sidecar. Do not remove the volume or run `docker compose down -v`
unless you intend to erase the saved mappings. Transient character/session state
is not persisted.

## Named Character Departures

The sidecar crafts `[LEAVE] Flios left the realm.` from the server's multi-line
disconnect logs:

```text
Got character ZDOID from Flios : 2404774073:1
RPC_Disconnect
Destroying abandoned non persistent zdo 2404774073:1 owner 2404774073
Closing socket 76561198002635888
```

It matches the **exact character object**, not just its owner number, and requires
socket closure within ten seconds and 128 lines of `RPC_Disconnect`. Cleanup alone
does not emit a departure. Missing or ambiguous evidence falls back to the
persisted Steam-ID/name map, then the Steam ID. Repeated socket-close lines are
suppressed until reconnection. Character-object tracking is session-only and
resets on server online/offline events; confirmed Steam-ID/name mappings are saved
to `VALHEIM_PLAYER_MAP_PATH`. Mount that path on persistent storage to retain the
map across container recreation. Existing logs are not replayed on startup.

## Backup and Restart Maintenance

- Both offline and online log events are suppressed around `BACKUPS_CRON` (when `BACKUPS=true`) and optional `RESTART_CRON`. These must match the server's schedules; all times use `TZ`. Only daily `minute hour * * *` schedules are supported.
- The supplied Compose example matches `../vhserver`: backups at **04:05**, idle-server restarts at **05:10**, both in **Europe/Oslo**. These are separate maintenance cycles.
- Each window starts `BACKUP_SUPPRESS_BEFORE_MINUTES` before its scheduled time and lasts for the longer of `BACKUP_SUPPRESS_AFTER_MINUTES` and `BACKUP_GRACE_MINUTES` afterward. These settings apply to both cycles, including windows crossing midnight.
- After `BACKUP_GRACE_MINUTES`, a scheduled health check runs once per cycle. Checks are only run near the end of that maintenance window, not retroactively on an unrelated afternoon startup.
- If the check fails, one offline webhook is sent; duplicate shutdown lines do not produce additional alerts. Recovery after an announced outage still produces an online message, even inside a maintenance window.
- Outside maintenance, repeated lifecycle states are deduplicated until the opposite state is announced. This state is in memory and resets when the sidecar restarts.
- Health check order is: UDP port listener check (`ss`), fallback listener check (`netstat`), then process check (`pgrep valheim_server.x86_64`) inside the `valheim-server` container.
