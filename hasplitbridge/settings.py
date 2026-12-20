"""Service settings: credentials and runtime options from environment variables or files (US-001).

Credentials never come from the grant files. Mechanism: the plain typed options (``HASPLITBRIDGE_HA_URL``,
``HASPLITBRIDGE_HA_VERIFY_TLS``, ``HASPLITBRIDGE_HA_TIMEOUT``, ``HASPLITBRIDGE_LOG_LEVEL``, ``HASPLITBRIDGE_LOG_JSON``,
``HASPLITBRIDGE_SECRETS_DIR``) and the direct token variable are read by pydantic-settings from the environment. Every
SECRET or per-satellite value is resolved by one small lookup with a fixed precedence, so that the main instance and
all brokers behave identically:

1. the environment variable ``NAME``;
2. the file named by the environment variable ``NAME_FILE`` (trailing whitespace is stripped);
3. the file ``<HASPLITBRIDGE_SECRETS_DIR>/NAME`` (one file per variable name, as container platforms mount secrets).

Per satellite ``<NAME>`` (the upper-cased satellite name) the bridge's credentials on that satellite's broker are
``HASPLITBRIDGE_BROKER_<NAME>_USERNAME``, ``HASPLITBRIDGE_BROKER_<NAME>_PASSWORD`` and the optional
``HASPLITBRIDGE_BROKER_<NAME>_CA_FILE``. Host, port and TLS flag come from the satellite's grant file.

All secrets are :class:`pydantic.SecretStr`; neither ``repr`` nor ``model_dump`` reveals them, and a missing credential
is reported by the name of its VARIABLE, never by a value.
"""

import os
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import SecretStr
from pydantic_settings import BaseSettings
from pydantic_settings import SettingsConfigDict

ENV_PREFIX = "HASPLITBRIDGE_"
"""Prefix of every environment variable of the bridge."""

FILE_SUFFIX = "_FILE"
"""Suffix of a variable that names a file holding the value."""


class SettingsError(Exception):
    """Required settings are missing or unreadable.

    Attributes:
        variables: The names of the variables that are missing or unreadable (never values).
    """

    def __init__(self, message: str, variables: tuple[str, ...]) -> None:
        """Create the error.

        Args:
            message: Human-readable message without any secret value.
            variables: The affected variable names.
        """
        super().__init__(message)
        self.variables = variables


class LogLevel(StrEnum):
    """Log levels accepted by ``HASPLITBRIDGE_LOG_LEVEL``."""

    TRACE = "TRACE"
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"


class HaCredentials(BaseModel):
    """Everything needed to connect to the main instance.

    Attributes:
        url: Base URL such as ``http://homeassistant.example.com:8123``.
        token: Long-lived access token.
        verify_tls: Whether to verify the server certificate.
        timeout: Handshake and request timeout in seconds.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    url: str
    token: SecretStr
    verify_tls: bool = True
    timeout: float = 10.0


class BrokerCredentials(BaseModel):
    """The bridge's login on the broker of one satellite.

    Attributes:
        username: User name.
        password: Password.
        ca_file: Optional CA bundle for TLS.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    username: str
    password: SecretStr
    ca_file: Path | None = None


def broker_variable(satellite: str, field: str) -> str:
    """Build the variable name of a broker credential.

    Args:
        satellite: Satellite name (any case).
        field: ``USERNAME``, ``PASSWORD`` or ``CA_FILE``.

    Returns:
        ``HASPLITBRIDGE_BROKER_<NAME>_<FIELD>``.
    """
    return f"{ENV_PREFIX}BROKER_{satellite.upper()}_{field}"


def _read_file(path: Path) -> str | None:
    """Read a small text file.

    Args:
        path: The file.

    Returns:
        The content without surrounding whitespace, or None if empty or unreadable.
    """
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError, UnicodeDecodeError:
        return None
    return text or None


def _is_http_url(url: str) -> bool:
    """Tell whether a text is an ``http``/``https`` URL with a host and a valid port.

    Args:
        url: The candidate.

    Returns:
        True if the scheme is http or https, a host is present and the port (if any) is valid.
    """
    try:
        parts = urlsplit(url)
        return parts.scheme in {"http", "https"} and bool(parts.hostname) and (parts.port is None or parts.port > 0)
    except ValueError:
        return False


def display_url(url: str) -> str:
    """Render a URL for a log line without user name, password, query and fragment.

    Args:
        url: The URL.

    Returns:
        ``scheme://host[:port]/path``, or ``<invalid URL>`` if it cannot be parsed.
    """
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        port = f":{parts.port}" if parts.port is not None else ""
    except ValueError:
        return "<invalid URL>"
    if ":" in host:
        host = f"[{host}]"
    return f"{parts.scheme}://{host}{port}{parts.path}"


class Settings(BaseSettings):
    """Typed options of the service; secrets are resolved by :meth:`ha_credentials` and :meth:`broker_credentials`.

    Attributes:
        ha_url: Base URL of the main instance.
        ha_token: Access token given directly (``HASPLITBRIDGE_HA_TOKEN``).
        ha_token_file: File holding the token (``HASPLITBRIDGE_HA_TOKEN_FILE``).
        ha_verify_tls: Whether to verify the TLS certificate of the main instance.
        ha_timeout: Timeout of the handshake and of every request, in seconds.
        secrets_dir: Directory with one file per variable name.
        log_level: Log level.
        log_json: Whether to write JSON lines instead of plain text.
        birth_debounce_seconds: Minimum seconds between two full reconciliations triggered by the birth message of
            the same satellite; bursts are coalesced into one trailing reconciliation.
        satellite_queue_budget: Maximum messages of ONE satellite waiting for the worker; further ones are dropped
            (newest first) so a flooding satellite cannot starve the others or the main instance.
        stats_interval_seconds: Seconds between two statistics lines of the traffic counters; 0 turns them off.
        cleanup_window_seconds: Seconds the discovery and state topics stay subscribed after each broker connect to
            clean up retained leftovers.
        ha_startup_timeout_seconds: Seconds to wait after a connect for the main instance to finish starting before
            reading it anyway; 0 does not wait.
    """

    model_config = SettingsConfigDict(env_prefix=ENV_PREFIX, extra="ignore", frozen=True)

    ha_url: str | None = None
    ha_token: SecretStr | None = None
    ha_token_file: Path | None = None
    ha_verify_tls: bool = True
    ha_timeout: Annotated[float, Field(gt=0, allow_inf_nan=False)] = 10.0
    secrets_dir: Path | None = None
    log_level: LogLevel = LogLevel.INFO
    log_json: bool = False
    birth_debounce_seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)] = 30.0
    satellite_queue_budget: Annotated[int, Field(ge=1)] = 1000
    stats_interval_seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)] = 300.0
    cleanup_window_seconds: Annotated[float, Field(gt=0, allow_inf_nan=False)] = 30.0
    ha_startup_timeout_seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)] = 600.0

    def _lookup(self, name: str, environ: Mapping[str, str]) -> str | None:
        """Resolve one value by the fixed precedence (variable, ``_FILE`` variable, secrets-dir file).

        Args:
            name: The full variable name.
            environ: The environment to read.

        Returns:
            The value, or None if no source yields a non-empty one.
        """
        direct = environ.get(name, "").strip()
        if direct:
            return direct
        file_name = environ.get(name + FILE_SUFFIX, "").strip()
        if file_name:
            return _read_file(Path(file_name))
        directory = self.secrets_dir
        if directory is None and environ.get(ENV_PREFIX + "SECRETS_DIR"):
            directory = Path(environ[ENV_PREFIX + "SECRETS_DIR"])
        return _read_file(directory / name) if directory is not None else None

    def ha_credentials(self, environ: Mapping[str, str] | None = None) -> HaCredentials:
        """Resolve the credentials of the main instance.

        Args:
            environ: The environment to read; defaults to ``os.environ``.

        Returns:
            The credentials.

        Raises:
            SettingsError: If the URL or the token is missing, or the URL is not an http(s) URL with a host; the message
                names the variable and never the value (a URL may carry a password).
        """
        env = os.environ if environ is None else environ
        url = self.ha_url or self._lookup(ENV_PREFIX + "HA_URL", env)
        token = self.ha_token.get_secret_value().strip() if self.ha_token is not None else None
        token = token or self._lookup(ENV_PREFIX + "HA_TOKEN", env)
        if token is None and self.ha_token_file is not None:
            token = _read_file(self.ha_token_file)
        missing: list[str] = []
        if not url:
            missing.append(ENV_PREFIX + "HA_URL")
        if not token:
            missing.append(ENV_PREFIX + "HA_TOKEN (or " + ENV_PREFIX + "HA_TOKEN_FILE)")
        if missing or url is None or token is None:
            raise SettingsError("missing or unreadable settings: " + ", ".join(missing), tuple(missing))
        if not _is_http_url(url):
            variable = ENV_PREFIX + "HA_URL"
            raise SettingsError(f"{variable} must be an http:// or https:// URL with a host", (variable,))
        return HaCredentials(url=url, token=SecretStr(token), verify_tls=self.ha_verify_tls, timeout=self.ha_timeout)

    def broker_credentials(
        self, satellites: tuple[str, ...], environ: Mapping[str, str] | None = None
    ) -> Mapping[str, BrokerCredentials]:
        """Resolve the broker credentials of all satellites at once.

        Args:
            satellites: Satellite names from the configuration directory.
            environ: The environment to read; defaults to ``os.environ``.

        Returns:
            Credentials by satellite name.

        Raises:
            SettingsError: If any user name or password is missing; the message names ALL missing variables.
        """
        env = os.environ if environ is None else environ
        result: dict[str, BrokerCredentials] = {}
        missing: list[str] = []
        for satellite in satellites:
            username = self._lookup(broker_variable(satellite, "USERNAME"), env)
            password = self._lookup(broker_variable(satellite, "PASSWORD"), env)
            ca_file = env.get(broker_variable(satellite, "CA_FILE"), "").strip() or None
            if username is None:
                missing.append(broker_variable(satellite, "USERNAME"))
            if password is None:
                variable = broker_variable(satellite, "PASSWORD")
                missing.append(f"{variable} (or {variable}{FILE_SUFFIX})")
            if username is not None and password is not None:
                result[satellite] = BrokerCredentials(
                    username=username,
                    password=SecretStr(password),
                    ca_file=Path(ca_file) if ca_file is not None else None,
                )
        if missing:
            raise SettingsError("missing or unreadable settings: " + ", ".join(missing), tuple(missing))
        return result
