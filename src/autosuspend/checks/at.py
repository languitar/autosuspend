import configparser
import subprocess
from datetime import UTC, datetime
from typing import Self

from . import SevereCheckError, TemporaryCheckError, Wakeup

_AT_MONTHS = {
    "Jan": 1,
    "Feb": 2,
    "Mar": 3,
    "Apr": 4,
    "May": 5,
    "Jun": 6,
    "Jul": 7,
    "Aug": 8,
    "Sep": 9,
    "Oct": 10,
    "Nov": 11,
    "Dec": 12,
}


def _parse_at_date(text: str) -> datetime:
    # atq prints the execution time in ctime style, which is always English
    # regardless of the locale. Thus, datetime.strptime with %a or %b cannot be
    # used because it is locale-sensitive. Anything unexpected raises while
    # evaluating the expressions below.
    _weekday, month, day, daytime, year = text.split()
    hour, minute, second = (int(token) for token in daytime.split(":"))
    # at stores local wall time
    return datetime(
        int(year), _AT_MONTHS[month], int(day), hour, minute, second
    ).astimezone(UTC)


class At(Wakeup):
    """Determine wake up times from pending at jobs.

    Queries the queue of the ``at`` command for pending jobs and wakes the system up in time for the earliest one.

    All pending at jobs are taken into account.
    The at queue does not contain any information that could be used for filtering particular jobs.
    Thus, a single unfiltered job can keep the system from longer sleep periods.
    The daemon also needs sufficient privileges to see the jobs of other users.
    Otherwise, such jobs are not covered by this check.

    Requires:

    The ``atq`` binary must be installed and executable.
    """

    @classmethod
    def create(
        cls: type[Self],
        name: str,
        config: configparser.SectionProxy | None,  # noqa: ARG003
    ) -> Self:
        return cls(name)

    def check(self, timestamp: datetime) -> datetime | None:
        next_job: datetime | None = None
        for line in self._query_queue().splitlines():
            job_time = self._parse_line(line)
            if job_time <= timestamp:
                self.logger.debug(
                    "Skipping at job at %s which is already due",
                    job_time,
                )
                continue
            if next_job is None or job_time < next_job:
                next_job = job_time
        return next_job

    def _query_queue(self) -> str:
        try:
            result = subprocess.run(
                ["atq"],
                check=True,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
            )
        except FileNotFoundError as error:
            raise SevereCheckError("atq binary not found") from error
        except subprocess.CalledProcessError as error:
            raise TemporaryCheckError("Unable to execute atq") from error
        return result.stdout

    def _parse_line(self, line: str) -> datetime:
        # lines have the form: jobid TAB asctime TAB queue TAB user
        try:
            return _parse_at_date(line.split("\t")[1])
        except (IndexError, KeyError, ValueError) as error:
            raise TemporaryCheckError(
                f"Cannot parse atq output line {line!r}"
            ) from error
