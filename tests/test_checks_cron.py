import os
import re
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from pytest_mock import MockerFixture

from autosuspend.checks import Check, ConfigurationError, TemporaryCheckError
from autosuspend.checks.cron import Cron, CronEntry, _parse_crontab_line

from . import CheckTest
from .utils import config_section

_NOW = datetime(2023, 6, 3, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def berlin_timezone(mocker: MockerFixture) -> None:
    """Evaluate cron schedules in a fixed zone with DST transitions."""
    mocker.patch(
        "autosuspend.checks.cron.get_localzone",
        return_value=ZoneInfo("Europe/Berlin"),
    )


class TestCron(CheckTest):
    def create_instance(self, name: str) -> Check:
        return Cron(name, re.compile(".*"), [], [])

    def test_create_raises_if_match_is_missing(self) -> None:
        with pytest.raises(ConfigurationError):
            Cron.create("somename", config_section())

    def test_create_handles_incorrect_expressions(self) -> None:
        with pytest.raises(ConfigurationError):
            Cron.create("somename", config_section({"match": "(.*"}))

    def test_create_uses_default_sources(self) -> None:
        check = Cron.create("name", config_section({"match": "foo"}))
        assert check.options()["_directories"] == [
            Path("/etc/crontab"),
            Path("/etc/cron.d"),
        ]
        assert check.options()["_spool_directories"] == [
            Path("/var/spool/cron/crontabs"),
            Path("/var/spool/cron"),
        ]

    def test_create_parses_configured_sources(self) -> None:
        check = Cron.create(
            "name",
            config_section(
                {
                    "match": "foo",
                    "directories": "/etc/crontab, /custom/cron.d",
                    "spool_directories": "/custom/spool",
                }
            ),
        )
        assert check.options()["_directories"] == [
            Path("/etc/crontab"),
            Path("/custom/cron.d"),
        ]
        assert check.options()["_spool_directories"] == [Path("/custom/spool")]


def test_finds_next_execution_in_a_system_crontab(tmp_path: Path) -> None:
    source = tmp_path / "crontab"
    source.write_text("30 4 * * * root /usr/bin/backup.sh\n")
    check = Cron("test", re.compile("backup"), [source], [])

    assert check.check(_NOW) == datetime(2023, 6, 4, 2, 30, tzinfo=UTC)


def test_ignores_non_matching_entries(tmp_path: Path) -> None:
    source = tmp_path / "crontab"
    source.write_text("30 4 * * * root /usr/bin/backup.sh\n")
    check = Cron("test", re.compile("restore"), [source], [])

    assert check.check(_NOW) is None


def test_reads_user_crontabs_from_a_spool_directory(tmp_path: Path) -> None:
    spool = tmp_path / "spool"
    spool.mkdir()
    (spool / "user").write_text("*/15 * * * * /usr/bin/backup.sh\n")
    check = Cron("test", re.compile("backup"), [], [spool])

    assert check.check(_NOW) == datetime(2023, 6, 3, 12, 15, tzinfo=UTC)


def test_selects_the_earliest_of_multiple_matching_entries(
    tmp_path: Path,
) -> None:
    spool = tmp_path / "spool"
    spool.mkdir()
    (spool / "first").write_text("0 5 * * * /usr/bin/backup-first\n")
    (spool / "second").write_text("0 3 * * * /usr/bin/backup-second\n")
    check = Cron("test", re.compile("backup"), [], [spool])

    assert check.check(_NOW) == datetime(2023, 6, 4, 1, 0, tzinfo=UTC)


def test_combines_entries_from_all_sources(tmp_path: Path) -> None:
    source = tmp_path / "crontab"
    source.write_text("0 5 * * * root /usr/bin/backup-system\n")
    spool = tmp_path / "spool"
    spool.mkdir()
    (spool / "user").write_text("0 3 * * * /usr/bin/backup-user\n")
    check = Cron("test", re.compile("backup"), [source], [spool])

    assert check.check(_NOW) == datetime(2023, 6, 4, 1, 0, tzinfo=UTC)


def test_reads_all_files_in_a_crontab_directory(tmp_path: Path) -> None:
    cron_d = tmp_path / "cron.d"
    cron_d.mkdir()
    (cron_d / "first").write_text(
        "# comment\n\nSHELL=/bin/bash\n0 5 * * * root /usr/bin/backup\n"
    )
    (cron_d / "second").write_text("0 3 * * * root /usr/bin/backup\n")
    (cron_d / "subdirectory").mkdir()
    check = Cron("test", re.compile("backup"), [cron_d], [])

    assert check.check(_NOW) == datetime(2023, 6, 4, 1, 0, tzinfo=UTC)


def test_handles_scheduled_shorthands(tmp_path: Path) -> None:
    source = tmp_path / "crontab"
    source.write_text("@daily root /usr/bin/backup\n")
    check = Cron("test", re.compile("backup"), [source], [])

    assert check.check(_NOW) == datetime(2023, 6, 3, 22, 0, tzinfo=UTC)


def test_applies_the_day_or_rule(tmp_path: Path) -> None:
    source = tmp_path / "crontab"
    # first of month or mondays
    source.write_text("0 0 1 * 1 root /usr/bin/backup\n")
    check = Cron("test", re.compile("backup"), [source], [])

    # the next Monday after 2023-06-03 is 2023-06-05
    assert check.check(_NOW) == datetime(2023, 6, 4, 22, 0, tzinfo=UTC)


def test_skips_entries_with_invalid_expressions(tmp_path: Path) -> None:
    source = tmp_path / "crontab"
    source.write_text("60 * * * * root /usr/bin/backup\n")
    check = Cron("test", re.compile("backup"), [source], [])

    assert check.check(_NOW) is None


def test_tolerates_non_existing_sources(tmp_path: Path) -> None:
    check = Cron(
        "test",
        re.compile(".*"),
        [tmp_path / "missing"],
        [tmp_path / "missing-spool"],
    )

    assert check.check(_NOW) is None


def test_skips_sources_that_are_not_regular_files(tmp_path: Path) -> None:
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    check = Cron("test", re.compile(".*"), [fifo], [])

    assert check.check(_NOW) is None


def test_raises_a_temporary_error_for_unreadable_sources(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    source = tmp_path / "crontab"
    source.write_text("30 4 * * * root /usr/bin/backup\n")
    mocker.patch.object(Path, "read_text", side_effect=PermissionError("denied"))
    check = Cron("test", re.compile(".*"), [source], [])

    with pytest.raises(TemporaryCheckError):
        check.check(_NOW)


def test_raises_a_temporary_error_for_unlistable_directories(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    spool = tmp_path / "spool"
    spool.mkdir()
    mocker.patch.object(Path, "iterdir", side_effect=PermissionError("denied"))
    check = Cron("test", re.compile(".*"), [], [spool])

    with pytest.raises(TemporaryCheckError):
        check.check(_NOW)


def test_uses_the_gap_end_for_nonexistent_local_times(tmp_path: Path) -> None:
    spool = tmp_path / "spool"
    spool.mkdir()
    (spool / "user").write_text("30 2 * * * /usr/bin/backup\n")
    check = Cron("test", re.compile("backup"), [], [spool])

    # 2023-03-26 02:30 does not exist in Europe/Berlin because the clocks
    # switch from 02:00 to 03:00. Such jobs run right after the gap, which is
    # what cron daemons do, too.
    assert check.check(datetime(2023, 3, 25, 22, 0, tzinfo=UTC)) == datetime(
        2023, 3, 26, 1, 0, tzinfo=UTC
    )


def test_uses_the_first_occurrence_of_ambiguous_local_times(
    tmp_path: Path,
) -> None:
    spool = tmp_path / "spool"
    spool.mkdir()
    (spool / "user").write_text("30 2 * * * /usr/bin/backup\n")
    check = Cron("test", re.compile("backup"), [], [spool])

    # 2023-10-29 02:30 happens twice in Europe/Berlin because the clocks
    # switch back from 03:00 to 02:00. The first occurrence is used.
    assert check.check(datetime(2023, 10, 28, 22, 0, tzinfo=UTC)) == datetime(
        2023, 10, 29, 0, 30, tzinfo=UTC
    )


def test_parse_system_crontab_line() -> None:
    assert _parse_crontab_line(
        "30 4 * * * root /usr/bin/backup --arg value",
        system_format=True,
    ) == CronEntry("30 4 * * *", "/usr/bin/backup --arg value")


def test_parse_user_crontab_line() -> None:
    assert _parse_crontab_line(
        "*/15 * * * * /usr/bin/backup",
        system_format=False,
    ) == CronEntry("*/15 * * * *", "/usr/bin/backup")


def test_parse_shorthand_schedule_in_system_crontab() -> None:
    assert _parse_crontab_line(
        "@daily root /usr/bin/backup",
        system_format=True,
    ) == CronEntry("@daily", "/usr/bin/backup")


@pytest.mark.parametrize(
    "line",
    [
        "",
        "   ",
        "# a comment",
        "SHELL=/bin/bash",
        "CRON_TZ=UTC",
        "@reboot root /usr/bin/backup",
        "@reboot /usr/bin/backup",
        "* * * *",
        "30 4 * * *",
    ],
)
def test_parse_skips_irrelevant_lines(line: str) -> None:
    assert _parse_crontab_line(line, system_format=True) is None
    assert _parse_crontab_line(line, system_format=False) is None
