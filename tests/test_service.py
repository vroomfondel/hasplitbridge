"""Tests of the wiring of ``run``: one link per satellite, SIGTERM shutdown, and the ``run`` command's refusals."""

import os
import shutil
import signal
import threading
import time
from pathlib import Path

import pytest
from pydantic import SecretStr
from typer.testing import CliRunner

from hasplitbridge.broker_link import BrokerLink
from hasplitbridge.cli import app
from hasplitbridge.grants import SatelliteConfig
from hasplitbridge.ports import BrokerPort
from hasplitbridge.service import build_runner
from hasplitbridge.service import log_startup
from hasplitbridge.service import run_service
from hasplitbridge.service import warn_insecure_transport
from hasplitbridge.settings import BrokerCredentials
from hasplitbridge.settings import HaCredentials
from hasplitbridge.settings import Settings
from hasplitbridge.topics import TopicRoot
from tests.conftest import SECRET_PASSWORD
from tests.conftest import SECRET_TOKEN
from tests.mapping_fixtures import grant
from tests.runner_fakes import FakeBroker
from tests.runner_fakes import FakeMain
from tests.runner_fakes import bridge_config
from tests.runner_fakes import instance_data
from tests.runner_fakes import satellite_config
from tests.runner_fakes import state
from tests.test_broker_link import FakeWrapper

DATA = Path(__file__).parent / "data"
cli = CliRunner()


def test_every_satellite_gets_its_own_link_with_its_own_address_and_credentials() -> None:
    FakeWrapper.created = []
    config = bridge_config(
        satellite_config("example", grant("light.example_ceiling")),
        satellite_config("second", grant("light.example_other")),
    )
    credentials = {
        name: BrokerCredentials(username=f"bridge_{name}", password=SecretStr(f"password-{name}"))
        for name in ("example", "second")
    }

    def link(satellite: SatelliteConfig, root: TopicRoot, creds: BrokerCredentials) -> BrokerPort:
        return BrokerLink(satellite, root, creds, wrapper_factory=FakeWrapper)

    build_runner(config, FakeMain(instance_data()), credentials, link)
    assert [(w.host, w.username, w.password, w.will.topic) for w in FakeWrapper.created] == [
        ("broker-example.example.com", "bridge_example", "password-example", "sat/example/bridge/status"),
        ("broker-second.example.com", "bridge_second", "password-second", "sat/second/bridge/status"),
    ]
    assert len({w.client_id for w in FakeWrapper.created}) == 2


def test_sigterm_publishes_offline_stops_the_links_and_returns(logs: list[str]) -> None:
    config = bridge_config(satellite_config("example", grant("light.example_ceiling")))
    main = FakeMain(instance_data(state("light.example_ceiling", "on")))
    brokers: dict[str, FakeBroker] = {}

    def link(satellite: SatelliteConfig, root: TopicRoot, creds: BrokerCredentials) -> BrokerPort:
        brokers[satellite.satellite] = FakeBroker(root=root)
        return brokers[satellite.satellite]

    def terminate() -> None:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not (brokers and brokers["example"].started):
            time.sleep(0.001)
        brokers["example"].connect()
        while time.monotonic() < deadline and brokers["example"].retained.get("sat/example/bridge/status") != "online":
            time.sleep(0.001)
        os.kill(os.getpid(), signal.SIGTERM)

    previous = signal.getsignal(signal.SIGTERM)
    killer = threading.Thread(target=terminate, name="test-terminator")
    killer.start()
    run_service(
        config,
        Settings(),
        HaCredentials(url="http://homeassistant.example.com:8123", token=SecretStr(SECRET_TOKEN)),
        {"example": BrokerCredentials(username="bridge", password=SecretStr(SECRET_PASSWORD))},
        main=main,
        broker_link=link,
    )
    killer.join(5)
    assert signal.getsignal(signal.SIGTERM) == previous
    broker = brokers["example"]
    assert broker.retained["sat/example/bridge/status"] == "offline"
    assert broker.stopped
    assert main.closes >= 1
    assert not any(t.name.startswith("hasplitbridge-") for t in threading.enumerate())


@pytest.fixture
def config_dir(tmp_path: Path) -> Path:
    shutil.copy(DATA / "example_global.yaml", tmp_path / "global.yaml")
    shutil.copy(DATA / "example_satellite.yaml", tmp_path / "example.yaml")
    return tmp_path


def test_run_refuses_to_start_without_credentials_and_names_the_variables(config_dir: Path) -> None:
    result = cli.invoke(app, ["run", "--config", str(config_dir)])
    assert result.exit_code == 1
    for name in (
        "HASPLITBRIDGE_HA_URL",
        "HASPLITBRIDGE_HA_TOKEN",
        "HASPLITBRIDGE_BROKER_EXAMPLE_USERNAME",
        "HASPLITBRIDGE_BROKER_EXAMPLE_PASSWORD",
    ):
        assert name in result.output


def test_run_names_only_the_missing_variable_and_never_a_value(
    config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HASPLITBRIDGE_HA_URL", "http://homeassistant.example.com:8123")
    monkeypatch.setenv("HASPLITBRIDGE_HA_TOKEN", SECRET_TOKEN)
    monkeypatch.setenv("HASPLITBRIDGE_BROKER_EXAMPLE_USERNAME", "bridge")
    result = cli.invoke(app, ["run", "--config", str(config_dir)])
    assert result.exit_code == 1
    assert "HASPLITBRIDGE_BROKER_EXAMPLE_PASSWORD" in result.output
    assert "HASPLITBRIDGE_HA_TOKEN" not in result.output
    assert SECRET_TOKEN not in result.output


def test_run_refuses_an_invalid_configuration_before_looking_at_credentials(tmp_path: Path) -> None:
    (tmp_path / "broken.yaml").write_text("satellite: example\nunknown_key: 1\n", encoding="utf-8")
    result = cli.invoke(app, ["run", "--config", str(tmp_path)])
    assert result.exit_code == 1
    assert "broken.yaml" in result.output
    assert "HASPLITBRIDGE" not in result.output


def test_run_rejects_an_invalid_setting_without_echoing_its_value(
    config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HASPLITBRIDGE_LOG_LEVEL", "secret-looking-value")
    result = cli.invoke(app, ["run", "--config", str(config_dir)])
    assert result.exit_code == 1
    assert "log_level" in result.output
    assert "secret-looking-value" not in result.output


def test_l6_an_http_url_and_disabled_tls_verification_are_warned_about_once(logs: list[str]) -> None:
    warn_insecure_transport(HaCredentials(url="http://homeassistant.example.com:8123", token=SecretStr(SECRET_TOKEN)))
    assert sum("unencrypted" in line for line in logs) == 1
    assert not any("not verified" in line for line in logs)
    warn_insecure_transport(
        HaCredentials(url="https://homeassistant.example.com", token=SecretStr(SECRET_TOKEN), verify_tls=False)
    )
    assert sum("not verified" in line for line in logs) == 1
    assert sum("unencrypted" in line for line in logs) == 1
    warn_insecure_transport(HaCredentials(url="https://homeassistant.example.com", token=SecretStr(SECRET_TOKEN)))
    assert len([line for line in logs if "WARNING" in line]) == 2


def test_startup_logs_version_options_main_instance_and_satellites_without_credentials(
    logs: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HASPLITBRIDGE_STATS_INTERVAL_SECONDS", "120")
    config = bridge_config(satellite_config("example", grant("light.example_ceiling"), grant("light.example_other")))
    ha = HaCredentials(
        url="https://user:example-password@homeassistant.example.com/ha?x=1", token=SecretStr(SECRET_TOKEN)
    )
    log_startup(config, Settings(), ha)
    text = "".join(logs)
    assert "satellite(s), log level INFO, stats every 120 s" in text
    assert "main instance https://homeassistant.example.com/ha, TLS verification on, timeout 10 s" in text
    assert "satellite example: file " in text
    assert "topic root sat/example, discovery prefix sat/example/discovery, 2 grant(s), presence off" in text
    assert "user:" not in text
    assert "x=1" not in text


def test_startup_says_when_statistics_are_off(logs: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HASPLITBRIDGE_STATS_INTERVAL_SECONDS", "0")
    config = bridge_config(satellite_config("example", grant("light.example_ceiling")))
    log_startup(config, Settings(), HaCredentials(url="https://ha.example.com", token=SecretStr(SECRET_TOKEN)))
    assert "stats off" in "".join(logs)
