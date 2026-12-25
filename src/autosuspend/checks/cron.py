import configparser
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from re import Pattern
from typing import Self

from croniter import CroniterError, croniter
from tzlocal import get_localzone

from . import ConfigurationError, TemporaryCheckError, Wakeup
from ..config import ParameterType, config_param

_DEFAULT_DIRECTORIES = "/etc/crontab,/etc/cron.d"
_DEFAULT_SPOOL_DIRECTORIES = "/var/spool/cron/crontabs,/var/spool/cron"


@dataclass(frozen=True)
class CronEntry:
    """A cron schedule expression together with the command it triggers."""

    expression: str
    command: str


def _parse_path_setting(value: str) -> list[Path]:
    return [Path(entry.strip()) for entry in value.split(",") if entry.strip()]


def _is_ignorable_crontab_line(tokens: list[str]) -> bool:
    if not tokens:
        # empty line
        return True
    if tokens[0].startswith("#"):
        # comment
        return True
    if "=" in tokens[0]:
        # variable assignment
        return True
    # such jobs only run after a reboot and have no next execution time
    return tokens[0].lower() == "@reboot"


def _parse_crontab_line(line: str, *, system_format: bool) -> CronEntry | None:
    stripped = line.strip()
    tokens = stripped.split()
    if _is_ignorable_crontab_line(tokens):
        return None
    # named schedules such as @daily consist of a single field while regular
    # ones have five. System crontabs have a user field between the schedule
    # and the command.
    schedule_fields = 1 if tokens[0].startswith("@") else 5
    split_fields = schedule_fields + (1 if system_format else 0)
    try:
        parts = stripped.split(maxsplit=split_fields)
        # the command is the last field. Indexing it fails for lines without
        # the expected fields, which are skipped.
        command = parts[split_fields]
        return CronEntry(
            expression=" ".join(parts[:schedule_fields]),
            command=command,
        )
    except IndexError:
        return None


def _parse_crontab(data: str, *, system_format: bool) -> list[CronEntry]:
    entries = []
    for line in data.splitlines():
        parsed = _parse_crontab_line(line, system_format=system_format)
        if parsed is not None:
            entries.append(parsed)
    return entries


@config_param(
    "match",
    ParameterType.STRING,
    "A regular expression that is searched against the full command line of each cron entry. Only entries whose command matches are used to determine the next wake up time. This allows ignoring frequently running system jobs which would otherwise keep the system awake forever.",
    required=True,
)
@config_param(
    "directories",
    ParameterType.STRING,
    "A comma-separated list of crontab sources in system format with a user field, for instance ``minute hour day month weekday user command``. An entry can be a file, which is parsed directly, or a directory, in which each regular file is parsed as a system crontab. Directories are not scanned recursively.",
    default=_DEFAULT_DIRECTORIES,
)
@config_param(
    "spool_directories",
    ParameterType.STRING,
    "A comma-separated list of directories containing per-user crontabs in the format without a user field, for instance ``minute hour day month weekday command``, as stored by the ``crontab`` command. The defaults cover both Debian-style and RedHat-style layouts. Directories that also contain at jobs are harmless because only regular files are parsed.",
    default=_DEFAULT_SPOOL_DIRECTORIES,
)
class Cron(Wakeup):
    """Determine wake up times from cron jobs.

    Inspects the configured crontab sources and determines when a matching job is scheduled to run next.
    The system is woken up in time for this execution.
    Together with the ``min_sleep_time`` setting in the ``[general]`` section, this also prevents suspending shortly before such a job is due.

    Cron schedules are evaluated in the local time zone of the system.
    Per-entry ``TZ`` and ``CRON_TZ`` variables are not honored.
    ``@reboot`` jobs have no next execution time and are therefore ignored.

    Only the crontab sources listed below are inspected.
    Jobs scheduled through anacron and ``/etc/cron.daily``-style directories are not covered by this check.
    On systems using systemd, such jobs are usually triggered by systemd timers, which can be covered with the :ref:`wakeup-systemd-timer` check.

    Requires:

    * `croniter`_
    * `tzlocal`_
    """

    @classmethod
    def create(cls: type[Self], name: str, config: configparser.SectionProxy) -> Self:
        try:
            return cls(
                name,
                re.compile(config["match"]),
                _parse_path_setting(
                    config.get("directories", fallback=_DEFAULT_DIRECTORIES)
                ),
                _parse_path_setting(
                    config.get("spool_directories", fallback=_DEFAULT_SPOOL_DIRECTORIES)
                ),
            )
        except (KeyError, re.error, ValueError, TypeError) as error:
            raise ConfigurationError(str(error)) from error

    def __init__(
        self,
        name: str,
        match: Pattern,
        directories: list[Path],
        spool_directories: list[Path],
    ) -> None:
        Wakeup.__init__(self, name)
        self._match = match
        self._directories = directories
        self._spool_directories = spool_directories

    def check(self, timestamp: datetime) -> datetime | None:
        entries = self._collect_entries()
        # cron schedules are defined in the local time zone of the system.
        # astimezone without an argument would only attach the current UTC
        # offset, which cannot express DST transitions. Thus, the actual local
        # zone is required for croniter to skip nonexistent and repeat
        # ambiguous local times the same way as cron daemons do.
        local_now = timestamp.astimezone(get_localzone())
        next_execution: datetime | None = None
        for entry in entries:
            if not self._match.search(entry.command):
                self.logger.debug(
                    "Ignoring cron entry with non-matching command %r",
                    entry.command,
                )
                continue
            try:
                next_local = croniter(entry.expression, local_now).get_next(datetime)
            except CroniterError as error:
                self.logger.warning(
                    "Skipping cron entry %r with invalid schedule %r: %s",
                    entry.command,
                    entry.expression,
                    error,
                )
                continue
            execution = next_local.astimezone(UTC)
            self.logger.debug(
                "Cron entry %r with schedule %r executes next at %s",
                entry.command,
                entry.expression,
                execution,
            )
            if next_execution is None or execution < next_execution:
                next_execution = execution
        return next_execution

    def _collect_entries(self) -> list[CronEntry]:
        entries = []
        for directory in self._directories:
            entries.extend(self._entries_from_source(directory, system_format=True))
        for spool_directory in self._spool_directories:
            entries.extend(
                self._entries_from_source(spool_directory, system_format=False)
            )
        return entries

    def _entries_from_source(
        self, source: Path, *, system_format: bool
    ) -> list[CronEntry]:
        try:
            files = self._list_crontab_files(source)
        except NotADirectoryError:
            # not a directory, treat the source as a single crontab file
            if not source.is_file():
                self.logger.warning(
                    "Crontab source %s is not a regular file or directory and is skipped",
                    source,
                )
                return []
            files = [source]
        except FileNotFoundError:
            self.logger.debug("Crontab source %s does not exist and is skipped", source)
            return []
        except OSError as error:
            raise TemporaryCheckError(
                f"Cannot access crontab source {source}"
            ) from error
        entries = []
        for file in files:
            entries.extend(
                _parse_crontab(self._read_crontab(file), system_format=system_format)
            )
        return entries

    @staticmethod
    def _list_crontab_files(directory: Path) -> list[Path]:
        # OSError propagates to the caller, which knows how to map the
        # different error kinds to check results
        return sorted(entry for entry in directory.iterdir() if entry.is_file())

    @staticmethod
    def _read_crontab(path: Path) -> str:
        try:
            return path.read_text(encoding="utf-8", errors="replace")
        except OSError as error:
            raise TemporaryCheckError(f"Cannot read crontab file {path}") from error
