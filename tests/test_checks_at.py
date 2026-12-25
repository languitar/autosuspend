import os
import subprocess
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from unittest.mock import Mock

import pytest
from pytest_mock import MockerFixture

from autosuspend.checks import Check, SevereCheckError, TemporaryCheckError
from autosuspend.checks.at import At

from . import CheckTest
from .utils import config_section

_NOW = datetime(2023, 6, 3, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def berlin_timezone() -> Iterator[None]:
    """Interpret at job times in a fixed zone with a known UTC offset."""
    old_tz = os.environ.get("TZ")
    os.environ["TZ"] = "Europe/Berlin"
    time.tzset()
    try:
        yield
    finally:
        if old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old_tz
        time.tzset()


def _mock_atq(mocker: MockerFixture, output: str) -> Mock:
    run = mocker.patch("autosuspend.checks.at.subprocess.run")
    run.return_value = subprocess.CompletedProcess(["atq"], 0, stdout=output)
    return run


class TestAt(CheckTest):
    def create_instance(self, name: str) -> Check:
        return At(name)

    def test_create_returns_instance(self) -> None:
        assert At.create("name", config_section()).name == "name"


def test_returns_the_time_of_a_single_job(mocker: MockerFixture) -> None:
    _mock_atq(mocker, "161\tSat Jun  3 20:58:00 2023\ta\troot\n")

    assert At("test").check(_NOW) == datetime(2023, 6, 3, 18, 58, tzinfo=UTC)


def test_returns_the_earliest_of_multiple_jobs(mocker: MockerFixture) -> None:
    _mock_atq(
        mocker,
        "1\tSat Jun  3 20:58:00 2023\ta\troot\n"
        "2\tSun Jun  4 10:00:00 2023\tb\tuser\n",
    )

    assert At("test").check(_NOW) == datetime(2023, 6, 3, 18, 58, tzinfo=UTC)


def test_returns_none_for_an_empty_queue(mocker: MockerFixture) -> None:
    _mock_atq(mocker, "")

    assert At("test").check(_NOW) is None


def test_skips_jobs_that_are_already_due(mocker: MockerFixture) -> None:
    # _NOW is 2023-06-03 14:00 local time, hence both jobs are not in the
    # future anymore
    _mock_atq(
        mocker,
        "1\tSat Jun  3 14:00:00 2023\ta\troot\n"
        "2\tSat Jun  3 13:59:00 2023\tb\troot\n",
    )

    assert At("test").check(_NOW) is None


def test_raises_a_temporary_error_for_unparsable_lines(
    mocker: MockerFixture,
) -> None:
    _mock_atq(mocker, "garbage without tabs\n")

    with pytest.raises(TemporaryCheckError):
        At("test").check(_NOW)


def test_raises_a_temporary_error_for_invalid_dates(
    mocker: MockerFixture,
) -> None:
    _mock_atq(mocker, "161\tSat Jun  3 25:00:00 2023\ta\troot\n")

    with pytest.raises(TemporaryCheckError):
        At("test").check(_NOW)


def test_raises_a_temporary_error_for_unknown_months(
    mocker: MockerFixture,
) -> None:
    _mock_atq(mocker, "161\tSat Wat  3 20:00:00 2023\ta\troot\n")

    with pytest.raises(TemporaryCheckError):
        At("test").check(_NOW)


def test_calls_atq_with_an_argument_list(mocker: MockerFixture) -> None:
    run = _mock_atq(mocker, "")

    At("test").check(_NOW)

    run.assert_called_once_with(
        ["atq"],
        check=True,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )


def test_raises_a_severe_error_if_atq_is_missing(mocker: MockerFixture) -> None:
    run = mocker.patch("autosuspend.checks.at.subprocess.run")
    run.side_effect = FileNotFoundError("atq")

    with pytest.raises(SevereCheckError):
        At("test").check(_NOW)


def test_raises_a_temporary_error_if_atq_fails(mocker: MockerFixture) -> None:
    run = mocker.patch("autosuspend.checks.at.subprocess.run")
    run.side_effect = subprocess.CalledProcessError(1, ["atq"])

    with pytest.raises(TemporaryCheckError):
        At("test").check(_NOW)
