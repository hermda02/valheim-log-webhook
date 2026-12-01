"""Backup and restart notification suppression and health checks."""

from __future__ import annotations

import logging
import subprocess
import threading
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .config import RuntimeConfig
from .events import EventType

LOGGER = logging.getLogger(__name__)

type HealthCheckFn = Callable[[RuntimeConfig], bool]
type NowFn = Callable[[], datetime]


class BackupCoordinator:
    """Coordinate maintenance-window suppression and delayed down-alert checks.

    Parameters
    ----------
    config : RuntimeConfig
        Runtime configuration.
    now_fn : NowFn, optional
        Clock provider for deterministic tests.
    healthcheck_fn : HealthCheckFn, optional
        Container responsiveness check.
    """

    def __init__(
        self,
        config: RuntimeConfig,
        *,
        now_fn: NowFn | None = None,
        healthcheck_fn: HealthCheckFn | None = None,
    ) -> None:
        self._config = config
        self._now_fn = _utc_now if now_fn is None else now_fn
        self._healthcheck_fn = (
            is_container_responsive if healthcheck_fn is None else healthcheck_fn
        )
        self._schedules = []
        if config.backups_enabled:
            schedule = _parse_daily_schedule(config.backups_cron)
            if schedule is not None:
                self._schedules.append(schedule)
        restart_schedule = _parse_daily_schedule(config.restart_cron)
        if restart_schedule is not None and restart_schedule not in self._schedules:
            self._schedules.append(restart_schedule)
        self._timezone = _resolve_timezone(config.timezone_name)
        self._healthcheck_keys: set[tuple[date, int, int]] = set()
        self._last_announced_state: EventType | None = None
        self._state_lock = threading.Lock()

    def suppression_active(self) -> bool:
        """Return whether lifecycle messages should be suppressed now."""
        local_now = self._now_fn().astimezone(self._timezone)
        for start in self._maintenance_starts(local_now):
            window_start = start - timedelta(
                minutes=self._config.backup_suppress_before_minutes
            )
            window_end = start + timedelta(
                minutes=max(
                    self._config.backup_suppress_after_minutes,
                    self._config.backup_grace_minutes,
                )
            )
            if window_start <= local_now <= window_end:
                return True
        return False

    def should_suppress_event(
        self, event_type: EventType, *, scheduled_alert: bool = False
    ) -> bool:
        """Suppress maintenance chatter and repeated lifecycle states.

        Recovery is still announced when an actual offline alert was emitted.
        The monitor and log follower share this state across their threads.
        """
        if event_type not in (EventType.SERVER_ONLINE, EventType.SERVER_OFFLINE):
            return False

        with self._state_lock:
            if self._last_announced_state == event_type:
                return True
            is_recovery = (
                event_type == EventType.SERVER_ONLINE
                and self._last_announced_state == EventType.SERVER_OFFLINE
            )
            if not scheduled_alert and not is_recovery and self.suppression_active():
                return True
            self._last_announced_state = event_type
            return False

    def _maintenance_starts(self, local_now: datetime) -> list[datetime]:
        """Include adjacent days so maintenance windows can cross midnight."""
        return [
            (local_now + timedelta(days=day_offset)).replace(
                hour=hour, minute=minute, second=0, microsecond=0
            )
            for day_offset in (-1, 0, 1)
            for hour, minute in self._schedules
        ]

    def run_scheduled_healthcheck(self, on_unhealthy: Callable[[], None]) -> None:
        """Run one health check per maintenance cycle after its grace period.

        Parameters
        ----------
        on_unhealthy : Callable[[], None]
            Callback invoked when server is still unhealthy after grace period.
        """
        local_now = self._now_fn().astimezone(self._timezone)
        self._healthcheck_keys = {
            key for key in self._healthcheck_keys
            if key[0] >= local_now.date() - timedelta(days=1)
        }
        for start in self._maintenance_starts(local_now):
            due_at = start + timedelta(minutes=self._config.backup_grace_minutes)
            # Do not run stale checks when the sidecar starts later in the day.
            check_until = max(
                due_at + timedelta(
                    seconds=max(60, 2 * self._config.backup_healthcheck_interval_seconds)
                ),
                start + timedelta(minutes=self._config.backup_suppress_after_minutes),
            )
            if not due_at <= local_now <= check_until:
                continue
            key = (start.date(), start.hour, start.minute)
            if key in self._healthcheck_keys:
                continue

            healthy = self._healthcheck_fn(self._config)
            self._healthcheck_keys.add(key)
            if healthy:
                LOGGER.info("Post-maintenance health check passed cycle=%s", start)
                continue

            LOGGER.error("Post-maintenance health check failed cycle=%s", start)
            if not self.should_suppress_event(
                EventType.SERVER_OFFLINE, scheduled_alert=True
            ):
                on_unhealthy()


def is_container_responsive(config: RuntimeConfig) -> bool:
    """Check whether Valheim container appears responsive.

    Parameters
    ----------
    config : RuntimeConfig
        Runtime configuration containing container name and health port.

    Returns
    -------
    bool
        ``True`` when the server appears healthy.
    """
    running_cmd = [
        "docker",
        "inspect",
        "-f",
        "{{.State.Running}}",
        config.container_name,
    ]
    running = subprocess.run(running_cmd, capture_output=True, text=True, check=False)
    if running.returncode != 0:
        return False

    if running.stdout.strip() != "true":
        return False

    port = str(config.healthcheck_udp_port)
    checks = [
        [
            "docker",
            "exec",
            config.container_name,
            "sh",
            "-lc",
            f"ss -H -lun 2>/dev/null | awk '{{print $5}}' | grep -Eq '(^|:){port}$'",
        ],
        [
            "docker",
            "exec",
            config.container_name,
            "sh",
            "-lc",
            f"netstat -lun 2>/dev/null | awk '{{print $4}}' | grep -Eq '(^|:){port}$'",
        ],
        [
            "docker",
            "exec",
            config.container_name,
            "sh",
            "-lc",
            "pgrep -f 'valheim_server\\.x86_64' >/dev/null",
        ],
    ]

    for command in checks:
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        if result.returncode == 0:
            return True

    return False


def _parse_daily_schedule(cron_expression: str | None) -> tuple[int, int] | None:
    """Parse hour/minute from a simple five-field cron expression."""
    if cron_expression is None:
        return None

    fields = cron_expression.split()
    if len(fields) != 5 or fields[2:] != ["*", "*", "*"]:
        LOGGER.error("Unsupported maintenance cron value: %s", cron_expression)
        return None

    minute_field, hour_field = fields[0], fields[1]
    if not minute_field.isdigit() or not hour_field.isdigit():
        LOGGER.error("Unsupported maintenance cron value: %s", cron_expression)
        return None

    hour = int(hour_field)
    minute = int(minute_field)
    if not 0 <= hour <= 23 or not 0 <= minute <= 59:
        LOGGER.error("Unsupported maintenance cron value: %s", cron_expression)
        return None

    return hour, minute


def _resolve_timezone(timezone_name: str) -> ZoneInfo:
    """Resolve configured timezone with a safe UTC fallback."""
    try:
        return ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError:
        LOGGER.error("Unknown timezone '%s'; falling back to UTC", timezone_name)
        return ZoneInfo("UTC")


def _utc_now() -> datetime:
    """Return the current UTC timestamp."""
    return datetime.now(tz=UTC)
