"""Tests of the settings: environment, ``_FILE`` variants, secrets directory, errors and secrecy."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from hasplitbridge.settings import LogLevel
from hasplitbridge.settings import Settings
from hasplitbridge.settings import SettingsError
from hasplitbridge.settings import broker_variable
from hasplitbridge.settings import display_url
from tests.conftest import SECRET_PASSWORD
from tests.conftest import SECRET_TOKEN

URL = "http://homeassistant.example.com:8123"


def test_credentials_come_from_environment_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HASPLITBRIDGE_HA_URL", URL)
    monkeypatch.setenv("HASPLITBRIDGE_HA_TOKEN", SECRET_TOKEN)
    monkeypatch.setenv("HASPLITBRIDGE_HA_VERIFY_TLS", "false")
    monkeypatch.setenv("HASPLITBRIDGE_HA_TIMEOUT", "7.5")
    monkeypatch.setenv("HASPLITBRIDGE_BROKER_EXAMPLE_USERNAME", "bridge")
    monkeypatch.setenv("HASPLITBRIDGE_BROKER_EXAMPLE_PASSWORD", SECRET_PASSWORD)
    monkeypatch.setenv("HASPLITBRIDGE_BROKER_EXAMPLE_CA_FILE", "/etc/example/ca.pem")
    settings = Settings()
    ha = settings.ha_credentials()
    assert (ha.url, ha.token.get_secret_value(), ha.verify_tls, ha.timeout) == (URL, SECRET_TOKEN, False, 7.5)
    broker = settings.broker_credentials(("example",))["example"]
    assert broker.username == "bridge"
    assert broker.password.get_secret_value() == SECRET_PASSWORD
    assert broker.ca_file == Path("/etc/example/ca.pem")


def test_file_variants_are_read_and_stripped(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "token").write_text(f"{SECRET_TOKEN}\n", encoding="utf-8")
    (tmp_path / "password").write_text(f"{SECRET_PASSWORD}\n", encoding="utf-8")
    monkeypatch.setenv("HASPLITBRIDGE_HA_URL", URL)
    monkeypatch.setenv("HASPLITBRIDGE_HA_TOKEN_FILE", str(tmp_path / "token"))
    monkeypatch.setenv("HASPLITBRIDGE_BROKER_EXAMPLE_USERNAME", "bridge")
    monkeypatch.setenv("HASPLITBRIDGE_BROKER_EXAMPLE_PASSWORD_FILE", str(tmp_path / "password"))
    settings = Settings()
    assert settings.ha_credentials().token.get_secret_value() == SECRET_TOKEN
    assert settings.broker_credentials(("example",))["example"].password.get_secret_value() == SECRET_PASSWORD


def test_a_secrets_directory_has_one_file_per_variable_name(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name, value in {
        "HASPLITBRIDGE_HA_URL": URL,
        "HASPLITBRIDGE_HA_TOKEN": SECRET_TOKEN,
        "HASPLITBRIDGE_BROKER_SECOND_USERNAME": "bridge",
        "HASPLITBRIDGE_BROKER_SECOND_PASSWORD": SECRET_PASSWORD,
    }.items():
        (tmp_path / name).write_text(value + "\n", encoding="utf-8")
    monkeypatch.setenv("HASPLITBRIDGE_SECRETS_DIR", str(tmp_path))
    settings = Settings()
    assert settings.ha_credentials().url == URL
    assert settings.ha_credentials().token.get_secret_value() == SECRET_TOKEN
    assert settings.broker_credentials(("second",))["second"].username == "bridge"


def test_the_environment_wins_over_a_file_and_the_file_over_the_secrets_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "HASPLITBRIDGE_HA_TOKEN").write_text("from-secrets-dir", encoding="utf-8")
    (tmp_path / "other").write_text("from-file", encoding="utf-8")
    monkeypatch.setenv("HASPLITBRIDGE_HA_URL", URL)
    monkeypatch.setenv("HASPLITBRIDGE_SECRETS_DIR", str(tmp_path))
    assert Settings().ha_credentials().token.get_secret_value() == "from-secrets-dir"
    monkeypatch.setenv("HASPLITBRIDGE_HA_TOKEN_FILE", str(tmp_path / "other"))
    assert Settings().ha_credentials().token.get_secret_value() == "from-file"
    monkeypatch.setenv("HASPLITBRIDGE_HA_TOKEN", "from-environment")
    assert Settings().ha_credentials().token.get_secret_value() == "from-environment"


def test_a_missing_main_instance_credential_is_named_by_variable() -> None:
    with pytest.raises(SettingsError) as raised:
        Settings().ha_credentials()
    assert "HASPLITBRIDGE_HA_URL" in str(raised.value)
    assert "HASPLITBRIDGE_HA_TOKEN" in str(raised.value)
    assert raised.value.variables[0] == "HASPLITBRIDGE_HA_URL"


def test_missing_broker_credentials_name_every_variable_and_no_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HASPLITBRIDGE_BROKER_EXAMPLE_USERNAME", "bridge")
    with pytest.raises(SettingsError) as raised:
        Settings().broker_credentials(("example", "second"))
    message = str(raised.value)
    assert "HASPLITBRIDGE_BROKER_EXAMPLE_PASSWORD" in message
    assert "HASPLITBRIDGE_BROKER_SECOND_USERNAME" in message
    assert "HASPLITBRIDGE_BROKER_SECOND_PASSWORD" in message
    assert "bridge" not in message


def test_an_unreadable_file_counts_as_missing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HASPLITBRIDGE_HA_URL", URL)
    monkeypatch.setenv("HASPLITBRIDGE_HA_TOKEN_FILE", str(tmp_path / "does-not-exist"))
    with pytest.raises(SettingsError, match="HASPLITBRIDGE_HA_TOKEN"):
        Settings().ha_credentials()


def test_log_options_have_defaults_and_are_validated(monkeypatch: pytest.MonkeyPatch) -> None:
    assert Settings().log_level is LogLevel.INFO
    assert Settings().log_json is False
    monkeypatch.setenv("HASPLITBRIDGE_LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("HASPLITBRIDGE_LOG_JSON", "true")
    assert (Settings().log_level, Settings().log_json) == (LogLevel.DEBUG, True)
    monkeypatch.setenv("HASPLITBRIDGE_LOG_LEVEL", "LOUD")
    with pytest.raises(ValidationError):
        Settings()


def test_repr_and_dump_do_not_reveal_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HASPLITBRIDGE_HA_URL", URL)
    monkeypatch.setenv("HASPLITBRIDGE_HA_TOKEN", SECRET_TOKEN)
    monkeypatch.setenv("HASPLITBRIDGE_BROKER_EXAMPLE_USERNAME", "bridge")
    monkeypatch.setenv("HASPLITBRIDGE_BROKER_EXAMPLE_PASSWORD", SECRET_PASSWORD)
    settings = Settings()
    credentials = settings.ha_credentials()
    broker = settings.broker_credentials(("example",))["example"]
    shown = [
        repr(settings),
        str(settings),
        str(settings.model_dump()),
        str(settings.model_dump(mode="json")),
        settings.model_dump_json(),
        repr(credentials),
        credentials.model_dump_json(),
        repr(broker),
        broker.model_dump_json(),
    ]
    for text in shown:
        assert SECRET_TOKEN not in text
        assert SECRET_PASSWORD not in text


def test_broker_variable_names_use_the_upper_cased_satellite_name() -> None:
    assert broker_variable("example", "PASSWORD") == "HASPLITBRIDGE_BROKER_EXAMPLE_PASSWORD"


def test_l6_a_token_given_directly_is_stripped_of_whitespace_and_newlines(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HASPLITBRIDGE_HA_URL", URL)
    monkeypatch.setenv("HASPLITBRIDGE_HA_TOKEN", "  " + SECRET_TOKEN + "\n")
    assert Settings().ha_credentials().token.get_secret_value() == SECRET_TOKEN


@pytest.mark.parametrize(
    "url",
    ["ftp://example.com", "http://", "homeassistant.example.com", "http://user:pw-example@:8123", "http://h:99999"],
)
def test_m5_a_url_that_is_not_http_with_a_host_refuses_the_start_without_echoing_it(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    monkeypatch.setenv("HASPLITBRIDGE_HA_URL", url)
    monkeypatch.setenv("HASPLITBRIDGE_HA_TOKEN", SECRET_TOKEN)
    with pytest.raises(SettingsError) as raised:
        Settings().ha_credentials()
    assert raised.value.variables == ("HASPLITBRIDGE_HA_URL",)
    assert "pw-example" not in str(raised.value)


def test_io_options_have_defaults_and_are_validated(monkeypatch: pytest.MonkeyPatch) -> None:
    assert Settings().birth_debounce_seconds == 30.0
    assert Settings().satellite_queue_budget == 1000
    monkeypatch.setenv("HASPLITBRIDGE_BIRTH_DEBOUNCE_SECONDS", "5")
    monkeypatch.setenv("HASPLITBRIDGE_SATELLITE_QUEUE_BUDGET", "10")
    assert (Settings().birth_debounce_seconds, Settings().satellite_queue_budget) == (5.0, 10)
    monkeypatch.setenv("HASPLITBRIDGE_SATELLITE_QUEUE_BUDGET", "0")
    with pytest.raises(ValidationError):
        Settings()


def test_the_statistics_interval_defaults_to_five_minutes_and_is_validated(monkeypatch: pytest.MonkeyPatch) -> None:
    assert Settings().stats_interval_seconds == 300.0
    monkeypatch.setenv("HASPLITBRIDGE_STATS_INTERVAL_SECONDS", "30")
    assert Settings().stats_interval_seconds == 30.0
    monkeypatch.setenv("HASPLITBRIDGE_STATS_INTERVAL_SECONDS", "0")
    assert Settings().stats_interval_seconds == 0.0
    monkeypatch.setenv("HASPLITBRIDGE_STATS_INTERVAL_SECONDS", "-1")
    with pytest.raises(ValidationError):
        Settings()


def test_display_url_drops_credentials_query_and_fragment() -> None:
    assert display_url("https://user:pw@ha.example.com:8443/base?token=x#y") == "https://ha.example.com:8443/base"
    assert display_url("http://[::1]:8123") == "http://[::1]:8123"
    assert display_url("http://ha.example.com:99999") == "<invalid URL>"


def test_the_cleanup_window_defaults_to_thirty_seconds_and_must_be_positive(monkeypatch: pytest.MonkeyPatch) -> None:
    assert Settings().cleanup_window_seconds == 30.0
    monkeypatch.setenv("HASPLITBRIDGE_CLEANUP_WINDOW_SECONDS", "5")
    assert Settings().cleanup_window_seconds == 5.0
    monkeypatch.setenv("HASPLITBRIDGE_CLEANUP_WINDOW_SECONDS", "0")
    with pytest.raises(ValidationError):
        Settings()


def test_the_startup_timeout_defaults_to_ten_minutes_and_may_be_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    assert Settings().ha_startup_timeout_seconds == 600.0
    monkeypatch.setenv("HASPLITBRIDGE_HA_STARTUP_TIMEOUT_SECONDS", "0")
    assert Settings().ha_startup_timeout_seconds == 0.0
    monkeypatch.setenv("HASPLITBRIDGE_HA_STARTUP_TIMEOUT_SECONDS", "-1")
    with pytest.raises(ValueError):
        Settings()
