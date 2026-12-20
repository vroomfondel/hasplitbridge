"""Logging with loguru: redaction of secrets, the structured command line (US-014) and the sink configuration.

Credentials never appear in logs. Three layers: (1) every secret is a ``SecretStr``; (2) code that logs an exception
text calls :func:`redact` first; (3) a loguru patcher removes the registered secrets from every message, every string
extra and the text of an attached exception, so a leak through a forgotten call is still caught. loguru is configured
with ``diagnose=False`` and ``backtrace=False``: the rendered traceback never shows variable values.
"""

import json
import logging
import re
import sys
import threading
from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Mapping
from typing import TYPE_CHECKING
from typing import TextIO

from loguru import logger

from hasplitbridge.commands import CommandLogRecord
from hasplitbridge.commands import Result

if TYPE_CHECKING:
    from loguru import Record

REDACTION = "***"
"""Replacement text for a secret."""

MIN_SECRET_LENGTH = 4
"""Shorter secrets are not registered: replacing them would mangle ordinary text."""

_FORWARDED_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})
_INTERCEPTED_LOGGERS = ("somestuff", "websockets")
_SIMPLE_VALUE = re.compile(r"[A-Za-z0-9_.:+/@-]+")
_SECRETS: tuple[str, ...] = ()
_SECRETS_LOCK = threading.Lock()


class LogBudget:
    """Token bucket for log lines, thread-safe, with an injectable clock; it counts the lines it suppressed.

    Attributes:
        burst: Lines allowed at once.
        per_second: Refill rate in lines per second.
    """

    def __init__(self, burst: int, per_second: float, clock: Callable[[], float]) -> None:
        """Create a full bucket.

        Args:
            burst: Capacity of the bucket (at least 1).
            per_second: Refill rate in lines per second.
            clock: Monotonic seconds.
        """
        self.burst = max(1, burst)
        self.per_second = per_second
        self._clock = clock
        self._tokens = float(self.burst)
        self._last = clock()
        self._suppressed = 0
        self._lock = threading.Lock()

    def allow(self) -> tuple[bool, int]:
        """Ask for one line.

        Returns:
            ``(True, n)`` if the line may be written, ``n`` being the lines suppressed since the last allowed one;
            ``(False, 0)`` if it is suppressed (and counted).
        """
        with self._lock:
            now = self._clock()
            self._tokens = min(float(self.burst), self._tokens + max(0.0, now - self._last) * self.per_second)
            self._last = now
            if self._tokens >= 1.0:
                self._tokens -= 1.0
                suppressed, self._suppressed = self._suppressed, 0
                return True, suppressed
            self._suppressed += 1
            return False, 0

    def take_suppressed(self) -> int:
        """Return and reset the number of suppressed lines (for a final summary).

        Returns:
            The count.
        """
        with self._lock:
            suppressed, self._suppressed = self._suppressed, 0
            return suppressed


def register_secrets(values: Iterable[str]) -> None:
    """Replace the set of secret values that :func:`redact` removes.

    Args:
        values: The secret values (token, passwords). Values shorter than :data:`MIN_SECRET_LENGTH` are ignored.
    """
    global _SECRETS
    cleaned = sorted({value for value in values if len(value) >= MIN_SECRET_LENGTH}, key=len, reverse=True)
    with _SECRETS_LOCK:
        _SECRETS = tuple(cleaned)


def redact(text: str) -> str:
    """Remove every registered secret from a text.

    Args:
        text: Any text, for example the message of an exception raised by a library.

    Returns:
        The text with each secret replaced by :data:`REDACTION`.
    """
    for secret in _SECRETS:
        text = text.replace(secret, REDACTION)
    return text


def describe_error(exc: BaseException) -> str:
    """Render an exception for a log line: type name and redacted message, no traceback.

    Args:
        exc: The exception.

    Returns:
        ``TypeName: message`` with secrets removed.
    """
    return redact(f"{type(exc).__name__}: {exc}")


def _patch(record: Record) -> None:
    """Loguru patcher: redact the message and string extras, fold an exception into the message.

    Args:
        record: The loguru record, modified in place.
    """
    record["message"] = redact(record["message"])
    extra = record["extra"]
    for key, value in list(extra.items()):
        if isinstance(value, str):
            extra[key] = redact(value)
    exception = record["exception"]
    if exception is not None:
        name = exception.type.__name__ if exception.type is not None else "Exception"
        record["message"] += " [" + redact(f"{name}: {exception.value}") + "]"
        record["exception"] = None


class _InterceptHandler(logging.Handler):
    """Forward standard-library log records (the WebSocket library logs with ``logging``) to loguru."""

    def emit(self, record: logging.LogRecord) -> None:
        """Forward one record without its traceback.

        Args:
            record: The standard-library record.
        """
        level = record.levelname if record.levelname in _FORWARDED_LEVELS else "INFO"
        text = record.getMessage()
        exc_info = record.exc_info
        if isinstance(exc_info, tuple) and exc_info[1] is not None:
            text += f" [{type(exc_info[1]).__name__}: {exc_info[1]}]"
        logger.log(level, "{}: {}", record.name, text)


def configure_logging(
    level: str = "INFO",
    json_lines: bool = False,
    secrets: Iterable[str] = (),
    sink: TextIO | Callable[[str], None] | None = None,
) -> None:
    """Configure loguru for the service (replaces every previous sink).

    Args:
        level: Minimum level name.
        json_lines: Write one JSON object per line (loguru ``serialize``); the command fields are then structured
            extras next to the key=value message.
        secrets: Secret values to remove from every log line.
        sink: Where to write; defaults to ``sys.stderr``.
    """
    register_secrets(secrets)
    logger.remove()
    logger.configure(patcher=_patch)
    logger.add(
        sys.stderr if sink is None else sink,
        level=level,
        format="{time:YYYY-MM-DD HH:mm:ss.SSS} | {level: <8} | {message}",
        serialize=json_lines,
        colorize=False,
        backtrace=False,
        diagnose=False,
        enqueue=False,
    )
    for name in _INTERCEPTED_LOGGERS:
        library_logger = logging.getLogger(name)
        library_logger.handlers = [
            handler for handler in library_logger.handlers if not isinstance(handler, _InterceptHandler)
        ]
        library_logger.addHandler(_InterceptHandler())
        library_logger.setLevel(logging.WARNING)
        library_logger.propagate = False


def reset_logging() -> None:
    """Remove every sink, the patcher and the registered secrets (tests; also the end of a run)."""
    logger.remove()
    logger.configure(patcher=lambda record: None)
    register_secrets(())
    for name in _INTERCEPTED_LOGGERS:
        library_logger = logging.getLogger(name)
        library_logger.handlers = [
            handler for handler in library_logger.handlers if not isinstance(handler, _InterceptHandler)
        ]
        library_logger.propagate = True


def render_value(value: str | None) -> str:
    """Render one value of the key=value line: bare if simple, else a JSON string; None is ``null``.

    Args:
        value: The field value.

    Returns:
        The rendering; it never contains a raw space, quote or control character.
    """
    if value is None:
        return "null"
    if _SIMPLE_VALUE.fullmatch(value) and value != "null":
        return value
    return json.dumps(value, ensure_ascii=False)


def command_message(fields: Mapping[str, str | None]) -> str:
    """Render the fields of a command log record as one stable ``key=value`` line.

    Args:
        fields: The result of :meth:`CommandLogRecord.fields` (field order is kept).

    Returns:
        ``command key=value key=value ...``.
    """
    return "command " + " ".join(f"{key}={render_value(value)}" for key, value in fields.items())


def log_command(record: CommandLogRecord, *, rejected_level: str = "WARNING") -> None:
    """Write the structured log line of one command (US-014, FR-16).

    The fields are bound as structured extras (visible in JSON mode) and rendered into a stable message. Rejected
    commands log at ``rejected_level`` (WARNING unless the caller rate-limits them), failed ones at ERROR, executed
    ones at INFO.

    Args:
        record: The command record.
        rejected_level: Level name for a rejected command.
    """
    fields = record.fields()
    bound = logger.bind(**{key: value for key, value in fields.items()})
    message = command_message(fields)
    if record.result is Result.executed:
        bound.info(message)
    elif record.result is Result.failed:
        bound.error(message)
    else:
        bound.log(rejected_level, message)
