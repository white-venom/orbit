"""Log intake limits, the dashboard side (docs/security-review.md C6; app/firewalls/intake.py): syslog-ng's counters
(received, over the rate limit, dropped on a full queue) over 24 hours with restarts and closed day files, the SNMP
trap limiter's hour files, odd input skipped, and the Firewalls list carrying the result."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import make_settings
from fastapi.testclient import TestClient

from app.config import Settings
from app.firewalls import intake

NOW = datetime(2026, 10, 12, 12, 0, tzinfo=UTC)


def stats(received: int, over: int, daily_drop: int, usage_drop: int = 0, day: str = "2026-10-12") -> str:
    """A "Log statistics" message the way syslog-ng 4 writes it (both counter levels for the source)."""
    return (
        "Log statistics; "
        f"processed='center(received)={received + 7}', "
        f"processed='source(s_firewalls)={received}', "
        f"processed='src.network(s_firewalls#0,udp,AF_INET(0.0.0.0:514))={received}', "
        f"processed='destination(d_over_limit)={over}', "
        f"processed='dst.file(d_over_limit#0,/var/log/orbit-syslog/intake/over-limit-{day}.log)={over}', "
        f"dropped='dst.file(d_over_limit#0,/var/log/orbit-syslog/intake/over-limit-{day}.log)={over // 2}', "
        f"dropped='dst.file(d_daily#0,/var/log/orbit-syslog/fw-{day}.log)={daily_drop}', "
        f"dropped='dst.file(d_usage#0,/var/log/orbit-syslog/usage/usage-{day}.log)={usage_drop}'"
    )


def write_day(folder: Path, day: datetime, lines: list[tuple[datetime, str]]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    text = "".join(f"{at.isoformat()} {msg}\n" for at, msg in lines)
    (folder / f"syslog-ng-{day:%Y-%m-%d}.log").write_text(text, encoding="utf-8")


def test_parse_takes_one_level_and_skips_other_lines() -> None:
    c = intake.parse_stats_line(stats(100, 6, 2, 1))
    assert c is not None
    assert c[("received", "source(s_firewalls)")] == 100
    assert c[("over_limit", "destination(d_over_limit)")] == 6
    assert ("dropped", "dst.file(d_daily#0,/var/log/orbit-syslog/fw-2026-10-12.log)") in c
    assert not any("d_over_limit" in name for g, name in c if g.startswith("dropped"))  # the sample's own drops
    assert intake.parse_stats_line("syslog-ng starting up; version='4.8.1'") is None
    assert intake.parse_stats_line("Log statistics; processed='source(s_firewalls)=x'") == {}


def test_syslog_counts_growth_in_the_window_across_restarts(tmp_path: Path) -> None:
    folder = tmp_path / "intake"
    yesterday, today = NOW - timedelta(days=1), NOW
    # Before the window (the base): 1,000 received. In the window: +500, then a restart (counters from 0) and +300.
    write_day(
        folder,
        yesterday,
        [
            (NOW - timedelta(hours=25), stats(1000, 10, 4, day="2026-10-11")),
            (NOW - timedelta(hours=20), stats(1500, 30, 9, day="2026-10-11")),
            (NOW - timedelta(hours=19), "syslog-ng: some warning, not counters"),
        ],
    )
    write_day(
        folder,
        today,
        [
            (NOW - timedelta(hours=3), stats(200, 5, 1)),  # restarted: today's file counter only
            (NOW - timedelta(minutes=5), stats(300, 8, 3, usage_drop=2)),
        ],
    )
    got = intake.syslog_intake(str(tmp_path), NOW)
    assert got is not None
    assert got.received == 500 + 300  # 1000 -> 1500, then 0 -> 200 -> 300
    assert got.over_limit == 20 + 8
    assert got.dropped == 5 + 3 + 2  # d_daily 4 -> 9, then 0 -> 1 -> 3; d_usage 0 -> 2
    assert got.last_sample_at == NOW - timedelta(minutes=5)


def test_syslog_none_without_counters(tmp_path: Path) -> None:
    assert intake.syslog_intake(str(tmp_path), NOW) is None
    write_day(tmp_path / "intake", NOW, [(NOW, "syslog-ng starting up")])
    assert intake.syslog_intake(str(tmp_path), NOW) is None


def test_traps_add_up_the_window_hours(tmp_path: Path) -> None:
    folder = tmp_path / "orbit-intake"
    folder.mkdir()

    def hour_file(at: datetime, text: str) -> None:
        (folder / f"traps-{at:%Y-%m-%dT%H}.txt").write_text(text, encoding="utf-8")

    hour_file(NOW, "received 10\npassed 6\nsize 1\nrate 2\nfull 1\n")
    hour_file(NOW - timedelta(hours=23), "received 4\npassed 4\nsize 0\nrate 0\nfull 0\n")
    hour_file(NOW - timedelta(hours=24), "received 999\npassed 999\n")  # outside the window
    hour_file(NOW - timedelta(hours=2), "received x\npassed 1; rm -rf /\nrate 99999999999999999999\n")  # skipped
    got = intake.trap_intake(str(tmp_path), NOW)
    assert got == intake.TrapIntake(received=14, passed=10, too_large=1, over_limit=2, log_full=1)
    assert intake.trap_intake(str(tmp_path / "nothing"), NOW) is None


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    write_day(tmp_path / "syslog" / "intake", datetime.now(UTC), [(datetime.now(UTC), stats(42, 3, 1))])
    return make_settings(tmp_path, syslog_dir=str(tmp_path / "syslog"), snmptrap_dir=str(tmp_path / "traps"))


def test_firewall_list_carries_the_intake(admin: TestClient) -> None:
    body = admin.get("/api/firewalls").json()
    assert body["intake"]["window_hours"] == 24
    assert body["intake"]["syslog"]["received"] == 42 and body["intake"]["syslog"]["over_limit"] == 3
    assert body["intake"]["syslog"]["dropped"] == 1 and body["intake"]["traps"] is None
