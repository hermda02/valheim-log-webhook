"""Backup suppression and post-backup health-check tests."""

from __future__ import annotations

from datetime import UTC, datetime
from dataclasses import replace

import pytest

from valheim_log_webhook.config import RuntimeConfig
from valheim_log_webhook.events import EventType
from valheim_log_webhook.maintenance import BackupCoordinator


def _config() -> RuntimeConfig:
    return RuntimeConfig(
        container_name="valheim-server",
        reconnect_delay_seconds=0.01,
        filter_online="Game server connected",
        filter_offline="Shutting down",
        filter_join="Got character ZDOID from",
        filter_leave="Closing socket",
        filter_raid="Random event set:",
        filter_death="got status effect Dead",
        backups_enabled=True,
        backups_cron="5 4 * * *",
        backup_grace_minutes=25,
        backup_suppress_before_minutes=5,
        backup_suppress_after_minutes=25,
        timezone_name="Europe/Oslo",
    )


def test_suppression_is_active_inside_backup_window() -> None:
    now = datetime(2026, 1, 1, 3, 10, tzinfo=UTC)
    coordinator = BackupCoordinator(_config(), now_fn=lambda: now)

    assert coordinator.suppression_active() is True


def test_suppression_is_inactive_outside_backup_window() -> None:
    now = datetime(2026, 1, 1, 5, 0, tzinfo=UTC)
    coordinator = BackupCoordinator(_config(), now_fn=lambda: now)

    assert coordinator.suppression_active() is False


def test_scheduled_healthcheck_emits_offline_once_per_day() -> None:
    now_holder = {"now": datetime(2026, 1, 1, 3, 30, tzinfo=UTC)}
    unhealthy_calls = {"count": 0}

    def on_unhealthy() -> None:
        unhealthy_calls["count"] += 1

    coordinator = BackupCoordinator(
        _config(),
        now_fn=lambda: now_holder["now"],
        healthcheck_fn=lambda _config: False,
    )

    coordinator.run_scheduled_healthcheck(on_unhealthy)
    coordinator.run_scheduled_healthcheck(on_unhealthy)

    assert unhealthy_calls["count"] == 1


def test_scheduled_healthcheck_skips_alert_when_healthy() -> None:
    now = datetime(2026, 1, 1, 3, 30, tzinfo=UTC)
    unhealthy_calls = {"count": 0}

    coordinator = BackupCoordinator(
        _config(),
        now_fn=lambda: now,
        healthcheck_fn=lambda _config: True,
    )

    coordinator.run_scheduled_healthcheck(
        lambda: unhealthy_calls.__setitem__("count", 1)
    )

    assert unhealthy_calls["count"] == 0


def test_restart_schedule_is_loaded_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RESTART_CRON", "10 5 * * *")

    assert RuntimeConfig.from_env().restart_cron == "10 5 * * *"


@pytest.mark.parametrize("month,utc_hour", [(1, 4), (7, 3)])
def test_restart_window_uses_oslo_timezone_in_winter_and_summer(
    month: int, utc_hour: int
) -> None:
    coordinator = BackupCoordinator(
        replace(_config(), restart_cron="10 5 * * *"),
        now_fn=lambda: datetime(2026, month, 1, utc_hour, 10, tzinfo=UTC),
    )

    assert coordinator.suppression_active()
    assert coordinator.should_suppress_event(EventType.SERVER_OFFLINE)
    assert coordinator.should_suppress_event(EventType.SERVER_ONLINE)
    assert not coordinator.should_suppress_event(EventType.PLAYER_JOIN)


def test_restart_window_can_be_enabled_without_backups() -> None:
    coordinator = BackupCoordinator(
        replace(_config(), backups_enabled=False, restart_cron="10 5 * * *"),
        now_fn=lambda: datetime(2026, 1, 1, 4, 10, tzinfo=UTC),
    )

    assert coordinator.suppression_active()


@pytest.mark.parametrize(
    "cron,now",
    [
        ("5 0 * * *", datetime(2026, 1, 1, 23, 59, tzinfo=UTC)),
        ("55 23 * * *", datetime(2026, 1, 2, 0, 5, tzinfo=UTC)),
    ],
)
def test_suppression_window_crosses_midnight(cron: str, now: datetime) -> None:
    coordinator = BackupCoordinator(
        replace(
            _config(),
            timezone_name="UTC",
            backups_cron=cron,
            backup_suppress_before_minutes=10,
        ),
        now_fn=lambda: now,
    )

    assert coordinator.suppression_active()


def test_suppression_covers_full_grace_period() -> None:
    coordinator = BackupCoordinator(
        replace(_config(), backup_suppress_after_minutes=5),
        now_fn=lambda: datetime(2026, 1, 1, 3, 20, tzinfo=UTC),
    )

    assert coordinator.suppression_active()


def test_healthchecks_run_once_for_each_maintenance_cycle() -> None:
    now = datetime(2026, 1, 1, 3, 30, tzinfo=UTC)
    checks: list[str] = []
    coordinator = BackupCoordinator(
        replace(_config(), restart_cron="10 5 * * *"),
        now_fn=lambda: now,
        healthcheck_fn=lambda config: checks.append(config.container_name) or True,
    )

    coordinator.run_scheduled_healthcheck(lambda: pytest.fail("Unexpected down alert"))
    coordinator.run_scheduled_healthcheck(lambda: pytest.fail("Unexpected down alert"))
    now = datetime(2026, 1, 1, 4, 35, tzinfo=UTC)
    coordinator.run_scheduled_healthcheck(lambda: pytest.fail("Unexpected down alert"))
    coordinator.run_scheduled_healthcheck(lambda: pytest.fail("Unexpected down alert"))

    assert checks == ["valheim-server", "valheim-server"]


def test_restart_failure_alerts_once_and_announces_recovery() -> None:
    now = datetime(2026, 1, 1, 4, 10, tzinfo=UTC)
    alerts: list[str] = []
    coordinator = BackupCoordinator(
        replace(_config(), restart_cron="10 5 * * *"),
        now_fn=lambda: now,
        healthcheck_fn=lambda _config: False,
    )

    assert coordinator.should_suppress_event(EventType.SERVER_OFFLINE)
    assert coordinator.should_suppress_event(EventType.SERVER_OFFLINE)
    coordinator.run_scheduled_healthcheck(lambda: alerts.append("offline"))
    assert alerts == []

    now = datetime(2026, 1, 1, 4, 35, tzinfo=UTC)
    coordinator.run_scheduled_healthcheck(lambda: alerts.append("offline"))
    coordinator.run_scheduled_healthcheck(lambda: alerts.append("offline"))
    now = datetime(2026, 1, 1, 4, 36, tzinfo=UTC)
    assert coordinator.should_suppress_event(EventType.SERVER_OFFLINE)
    assert not coordinator.should_suppress_event(EventType.SERVER_ONLINE)
    assert coordinator.should_suppress_event(EventType.SERVER_ONLINE)
    assert alerts == ["offline"]


def test_recovery_is_announced_inside_window_after_real_outage() -> None:
    now = datetime(2026, 1, 1, 2, 0, tzinfo=UTC)
    coordinator = BackupCoordinator(_config(), now_fn=lambda: now)

    assert not coordinator.should_suppress_event(EventType.SERVER_OFFLINE)
    now = datetime(2026, 1, 1, 3, 10, tzinfo=UTC)
    assert not coordinator.should_suppress_event(EventType.SERVER_ONLINE)


def test_healthcheck_does_not_repeat_an_existing_offline_alert() -> None:
    now = datetime(2026, 1, 1, 2, 0, tzinfo=UTC)
    coordinator = BackupCoordinator(
        _config(),
        now_fn=lambda: now,
        healthcheck_fn=lambda _config: False,
    )

    assert not coordinator.should_suppress_event(EventType.SERVER_OFFLINE)
    now = datetime(2026, 1, 1, 3, 30, tzinfo=UTC)
    coordinator.run_scheduled_healthcheck(lambda: pytest.fail("Duplicate offline alert"))


def test_healthcheck_runs_again_the_next_day_after_recovery() -> None:
    now = datetime(2026, 1, 1, 3, 30, tzinfo=UTC)
    alerts: list[str] = []
    coordinator = BackupCoordinator(
        _config(),
        now_fn=lambda: now,
        healthcheck_fn=lambda _config: False,
    )

    coordinator.run_scheduled_healthcheck(lambda: alerts.append("offline"))
    assert not coordinator.should_suppress_event(EventType.SERVER_ONLINE)
    now = datetime(2026, 1, 2, 3, 30, tzinfo=UTC)
    coordinator.run_scheduled_healthcheck(lambda: alerts.append("offline"))

    assert alerts == ["offline", "offline"]


def test_healthcheck_skips_stale_cycles_on_afternoon_startup() -> None:
    coordinator = BackupCoordinator(
        replace(_config(), restart_cron="10 5 * * *"),
        now_fn=lambda: datetime(2026, 1, 1, 14, 0, tzinfo=UTC),
        healthcheck_fn=lambda _config: pytest.fail("Stale health check"),
    )

    coordinator.run_scheduled_healthcheck(lambda: pytest.fail("Stale down alert"))


def test_healthcheck_handles_grace_period_crossing_midnight() -> None:
    alerts: list[str] = []
    coordinator = BackupCoordinator(
        replace(_config(), timezone_name="UTC", backups_cron="55 23 * * *"),
        now_fn=lambda: datetime(2026, 1, 2, 0, 20, tzinfo=UTC),
        healthcheck_fn=lambda _config: False,
    )

    coordinator.run_scheduled_healthcheck(lambda: alerts.append("offline"))
    coordinator.run_scheduled_healthcheck(lambda: alerts.append("offline"))

    assert alerts == ["offline"]


@pytest.mark.parametrize("cron", ["bad", "*/5 * * * *", "5 4 * * 1", "60 4 * * *"])
def test_unsupported_schedules_do_not_suppress_notifications(cron: str) -> None:
    coordinator = BackupCoordinator(
        replace(_config(), backups_cron=cron),
        now_fn=lambda: datetime(2026, 1, 1, 3, 10, tzinfo=UTC),
    )

    assert not coordinator.suppression_active()
