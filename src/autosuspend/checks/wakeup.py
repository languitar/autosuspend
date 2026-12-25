from contextlib import suppress

# isort: off

from .at import At  # noqa
from .command import CommandWakeup as Command  # noqa
from .linux import File  # noqa
from .stub import Periodic  # noqa
from .systemd import SystemdScheduledShutdown, SystemdTimer  # noqa

with suppress(ModuleNotFoundError):
    from .cron import Cron  # noqa
with suppress(ModuleNotFoundError):
    from .ical import Calendar  # noqa
with suppress(ModuleNotFoundError):
    from .xpath import XPathWakeup as XPath  # noqa
    from .xpath import XPathDeltaWakeup as XPathDelta  # noqa

# isort: on
