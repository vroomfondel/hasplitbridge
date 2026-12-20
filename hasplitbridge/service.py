"""Wiring of the ``run`` command: real adapters, signals, blocking until SIGINT or SIGTERM."""

import signal
from collections.abc import Callable
from collections.abc import Mapping
from types import FrameType

from loguru import logger

from hasplitbridge import __version__
from hasplitbridge.broker_link import BrokerLink
from hasplitbridge.grants import BridgeConfig
from hasplitbridge.grants import SatelliteConfig
from hasplitbridge.ha_link import HaLink
from hasplitbridge.logsetup import configure_logging
from hasplitbridge.logsetup import reset_logging
from hasplitbridge.ports import BrokerPort
from hasplitbridge.ports import MainInstancePort
from hasplitbridge.runner import BrokerFactory
from hasplitbridge.runner import Runner
from hasplitbridge.runner import RunnerOptions
from hasplitbridge.settings import BrokerCredentials
from hasplitbridge.settings import HaCredentials
from hasplitbridge.settings import Settings
from hasplitbridge.settings import display_url
from hasplitbridge.topics import TopicRoot

HANDLED_SIGNALS: tuple[signal.Signals, ...] = (signal.SIGINT, signal.SIGTERM)
"""Signals that stop the service cleanly."""


def build_runner(
    bridge: BridgeConfig,
    main: MainInstancePort,
    credentials: Mapping[str, BrokerCredentials],
    broker_link: Callable[[SatelliteConfig, TopicRoot, BrokerCredentials], BrokerPort] = BrokerLink,
    options: RunnerOptions | None = None,
) -> Runner:
    """Create the runner with one broker link per satellite, each with its own address and credentials (FR-2).

    Args:
        bridge: The validated configuration directory.
        main: The main-instance port.
        credentials: Broker credentials by satellite name; every satellite of ``bridge`` must have an entry.
        broker_link: Creates a broker link (tests substitute a fake).
        options: Debounce, budgets and log limits; the runner's defaults if None.

    Returns:
        The runner, not started.
    """

    def factory(satellite: SatelliteConfig, root: TopicRoot) -> BrokerPort:
        """Create the link of one satellite.

        Args:
            satellite: The satellite's grant file.
            root: Its topic root.

        Returns:
            The link.
        """
        return broker_link(satellite, root, credentials[satellite.satellite])

    broker_factory: BrokerFactory = factory
    return Runner(bridge, main, broker_factory, options=options)


def warn_insecure_transport(ha: HaCredentials) -> None:
    """Warn once if the token of the main instance travels unprotected or to an unverified peer.

    Args:
        ha: Credentials of the main instance.
    """
    if ha.url.strip().lower().startswith("http://"):
        logger.warning("the main instance URL is http://: the access token is sent unencrypted")
    if not ha.verify_tls:
        logger.warning("HASPLITBRIDGE_HA_VERIFY_TLS is false: the certificate of the main instance is not verified")


def log_startup(bridge: BridgeConfig, settings: Settings, ha: HaCredentials) -> None:
    """Log the version, the effective options and, per satellite, its file, topic root and grants.

    Broker addresses are logged by each link when it starts connecting.

    Args:
        bridge: The validated configuration directory.
        settings: The service settings.
        ha: Credentials of the main instance (only URL, TLS flag and timeout are logged).
    """
    stats = f"stats every {settings.stats_interval_seconds:g} s" if settings.stats_interval_seconds > 0 else "stats off"
    logger.info(
        f"hasplitbridge {__version__} starting: {len(bridge.satellites)} satellite(s), "
        f"log level {settings.log_level.value}, {stats}"
    )
    logger.info(
        f"main instance {display_url(ha.url)}, TLS verification {'on' if ha.verify_tls else 'OFF'}, "
        f"timeout {ha.timeout:g} s"
    )
    prefix = bridge.global_config.topic_prefix
    for satellite in bridge.satellites:
        root = TopicRoot(prefix, satellite.satellite)
        logger.info(
            f"satellite {satellite.satellite}: file {satellite.path.name}, topic root {root.root}, "
            f"discovery prefix {root.discovery_prefix}, {len(satellite.grants)} grant(s), "
            f"presence {'on' if satellite.presence is not None else 'off'}"
        )


def run_service(
    bridge: BridgeConfig,
    settings: Settings,
    ha: HaCredentials,
    brokers: Mapping[str, BrokerCredentials],
    *,
    main: MainInstancePort | None = None,
    broker_link: Callable[[SatelliteConfig, TopicRoot, BrokerCredentials], BrokerPort] = BrokerLink,
) -> None:
    """Run the bridge until SIGINT or SIGTERM, then shut down cleanly (``offline`` first).

    Args:
        bridge: The validated configuration directory.
        settings: The service settings (log options).
        ha: Credentials of the main instance.
        brokers: Broker credentials by satellite name.
        main: The main-instance port; defaults to the WebSocket adapter (tests substitute a fake).
        broker_link: Creates a broker link; defaults to the MQTT adapter (tests substitute a fake).
    """
    secrets = [ha.token.get_secret_value(), *(entry.password.get_secret_value() for entry in brokers.values())]
    configure_logging(settings.log_level.value, settings.log_json, secrets)
    log_startup(bridge, settings, ha)
    warn_insecure_transport(ha)
    options = RunnerOptions(
        birth_debounce_seconds=settings.birth_debounce_seconds,
        satellite_queue_budget=settings.satellite_queue_budget,
        stats_interval_seconds=settings.stats_interval_seconds,
        cleanup_window_seconds=settings.cleanup_window_seconds,
        startup_timeout_seconds=settings.ha_startup_timeout_seconds,
    )
    runner = build_runner(bridge, main if main is not None else HaLink(ha), brokers, broker_link, options)

    def on_signal(signum: int, frame: FrameType | None) -> None:
        """Ask the runner to stop.

        Args:
            signum: The signal number.
            frame: The interrupted frame (unused).
        """
        del signum, frame
        runner.request_stop()

    previous = {sig: signal.signal(sig, on_signal) for sig in HANDLED_SIGNALS}
    try:
        runner.start()
        runner.wait_for_stop()
        logger.info("stop requested, shutting down")
        runner.shutdown()
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        reset_logging()
