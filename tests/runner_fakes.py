"""In-memory fakes of both ports and a harness around the runner (invented example data only)."""

from collections.abc import Callable
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from datetime import UTC
from datetime import datetime
from pathlib import Path

from hasplitbridge.backoff import BackoffPolicy
from hasplitbridge.commands import ServiceCall
from hasplitbridge.events import Event
from hasplitbridge.events import RetryDue
from hasplitbridge.events import RetryKind
from hasplitbridge.grants import BridgeConfig
from hasplitbridge.grants import Broker
from hasplitbridge.grants import GlobalConfig
from hasplitbridge.grants import Grant
from hasplitbridge.grants import SatelliteConfig
from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.hamodel import TemperatureUnit
from hasplitbridge.ports import BrokerHandlers
from hasplitbridge.ports import BrokerMessage
from hasplitbridge.ports import BrokerPort
from hasplitbridge.ports import MainLinkError
from hasplitbridge.ports import MainLinkHandlers
from hasplitbridge.ports import StateChange
from hasplitbridge.registry import DeviceRegistryItem
from hasplitbridge.registry import EntityRegistryItem
from hasplitbridge.registry import LabelRegistryItem
from hasplitbridge.registry import MainInstanceData
from hasplitbridge.registry import Registries
from hasplitbridge.runner import Clocks
from hasplitbridge.runner import Runner
from hasplitbridge.runner import RunnerOptions
from hasplitbridge.topics import TopicRoot

NOW = datetime(2026, 12, 9, 12, 0, 0, tzinfo=UTC)
"""Fixed wall-clock time of the harness."""


def matches(topic_filter: str, topic: str) -> bool:
    """Match a topic against a filter that is either exact or ends with ``/#``.

    Args:
        topic_filter: The filter.
        topic: The topic.

    Returns:
        True if it matches.
    """
    if topic_filter.endswith("/#"):
        return topic.startswith(topic_filter[:-1])
    return topic == topic_filter


def satellite_config(
    name: str,
    *grants: Grant,
    rate_limit: Mapping[str, float] | None = None,
    presence: Mapping[str, object] | None = None,
) -> SatelliteConfig:
    """Build a satellite file.

    Args:
        name: Satellite name.
        *grants: The grants.
        rate_limit: Optional ``{count, seconds}``.
        presence: Optional ``presence`` block.

    Returns:
        The validated satellite configuration.
    """
    return SatelliteConfig.model_validate(
        {
            "path": Path(f"{name}.yaml"),
            "satellite": name,
            "broker": Broker(host=f"broker-{name}.example.com", port=1883),
            "rate_limit": rate_limit,
            "grants": grants,
            "presence": presence,
        }
    )


def bridge_config(*satellites: SatelliteConfig, global_config: GlobalConfig | None = None) -> BridgeConfig:
    """Build a configuration directory.

    Args:
        *satellites: The satellites.
        global_config: The global configuration.

    Returns:
        The configuration.
    """
    return BridgeConfig(global_config=global_config or GlobalConfig(), satellites=tuple(satellites))


def state(entity_id: str, value: str, **attributes: object) -> EntitySnapshot:
    """Build a snapshot.

    Args:
        entity_id: Entity id.
        value: The state.
        **attributes: Attributes.

    Returns:
        The snapshot.
    """
    return EntitySnapshot.model_validate({"entity_id": entity_id, "state": value, "attributes": attributes})


def instance_data(
    *states: EntitySnapshot,
    registries: Registries | None = None,
    unit: TemperatureUnit = TemperatureUnit.celsius,
) -> MainInstanceData:
    """Build what a read of the main instance returns.

    Args:
        *states: The states.
        registries: The registries (empty by default).
        unit: The temperature unit.

    Returns:
        The data.
    """
    return MainInstanceData(states=states, registries=registries or Registries(), temperature_unit=unit)


def label_registries(entity_id: str, label_name: str = "example_guarded", *, on_device: bool = False) -> Registries:
    """Build registries in which one entity carries a label (directly or through its device).

    Args:
        entity_id: The entity.
        label_name: Name of the label (its id is ``label_<name>``).
        on_device: Put the label on the entity's device instead of on the entity.

    Returns:
        The registries.
    """
    label_id = f"label_{label_name}"
    return Registries(
        entities=(
            EntityRegistryItem(
                entity_id=entity_id,
                device_id="device_one",
                labels=frozenset() if on_device else frozenset({label_id}),
            ),
        ),
        devices=(DeviceRegistryItem(id="device_one", labels=frozenset({label_id}) if on_device else frozenset()),),
        labels=(LabelRegistryItem(label_id=label_id, name=label_name),),
    )


class FakeMain:
    """In-memory main-instance port."""

    def __init__(self, data: MainInstanceData) -> None:
        """Create the fake.

        Args:
            data: What :meth:`load` returns.
        """
        self.data = data
        self.registries = data.registries
        self.handlers: MainLinkHandlers | None = None
        self.connected = False
        self.fail_connects = 0
        self.connect_attempts = 0
        self.subscriptions = 0
        self.closes = 0
        self.calls: list[ServiceCall] = []
        self.call_error: MainLinkError | None = None
        self.registry_error: MainLinkError | None = None
        self.during_load: Callable[[], None] | None = None
        self.running = True
        self.run_checks = 0
        self.becomes_running_after: int | None = None
        self.load_error: MainLinkError | None = None

    def set_handlers(self, handlers: MainLinkHandlers) -> None:
        """Store the handlers.

        Args:
            handlers: The callbacks.
        """
        self.handlers = handlers

    def connect(self) -> None:
        """Connect unless a failure was scheduled.

        Raises:
            MainLinkError: While scheduled failures remain.
        """
        self.connect_attempts += 1
        if self.fail_connects > 0:
            self.fail_connects -= 1
            raise MainLinkError("connection refused")
        self.connected = True

    def subscribe(self) -> None:
        """Count a subscription round."""
        self.subscriptions += 1

    def core_running(self) -> bool:
        """Report the run state; it turns True after ``becomes_running_after`` checks if that is set.

        Returns:
            True once the fake main instance has finished starting.
        """
        self.run_checks += 1
        if self.becomes_running_after is not None and self.run_checks > self.becomes_running_after:
            self.running = True
        return self.running

    def load(self) -> MainInstanceData:
        """Return the prepared data, flagged as read while starting if the fake is not running.

        Returns:
            The data.

        Raises:
            MainLinkError: If an error was scheduled.
        """
        if self.load_error is not None:
            raise self.load_error
        if self.during_load is not None:
            self.during_load()
        return self.data.model_copy(update={"running": self.running})

    def load_registries(self) -> Registries:
        """Return the prepared registries.

        Returns:
            The registries.

        Raises:
            MainLinkError: If an error was scheduled.
        """
        if self.registry_error is not None:
            raise self.registry_error
        return self.registries

    def call_service(self, call: ServiceCall) -> None:
        """Record a call.

        Args:
            call: The call.

        Raises:
            MainLinkError: If an error was scheduled.
        """
        if self.call_error is not None:
            raise self.call_error
        self.calls.append(call)

    def close(self) -> None:
        """Close the fake connection."""
        self.connected = False
        self.closes += 1

    @property
    def is_connected(self) -> bool:
        """Connection flag.

        Returns:
            True while connected.
        """
        return self.connected

    def emit_state(
        self, new_state: EntitySnapshot | None, entity_id: str | None = None, malformed: bool = False
    ) -> None:
        """Deliver a state change as the adapter's reader thread would.

        Args:
            new_state: The new state, None for removal.
            entity_id: Entity id; defaults to the state's.
            malformed: Mark the change malformed.
        """
        assert self.handlers is not None
        identifier = entity_id if entity_id is not None else (new_state.entity_id if new_state is not None else "")
        self.handlers.on_state_event()
        if not self.handlers.wants_entity(identifier):
            return
        self.handlers.on_state_changed(StateChange(entity_id=identifier, new_state=new_state, malformed=malformed))

    def emit_registry_change(self) -> None:
        """Deliver a registry event."""
        assert self.handlers is not None
        self.handlers.on_registry_changed()

    def emit_core_started(self, running: bool = True) -> None:
        """Deliver ``core_config_updated``.

        Args:
            running: Run state the fake reports from now on.
        """
        assert self.handlers is not None
        self.running = running
        self.handlers.on_core_started()

    def drop(self) -> None:
        """Lose the connection unexpectedly."""
        assert self.handlers is not None
        self.connected = False
        self.handlers.on_disconnected("lost")


@dataclass
class FakeBroker:
    """In-memory broker port with a model of the retained messages on the broker.

    Attributes:
        root: Topic root of the satellite.
        handlers: The runner's callbacks.
        connected: Connection flag.
        started: Whether :meth:`start` was called.
        stopped: Whether :meth:`stop` was called.
        subscriptions: Subscribed filters in order.
        publishes: Every confirmed publish ``(topic, payload)`` in order.
        retained: Retained messages currently on the fake broker.
        publish_ok: Whether publishes are confirmed.
        echo: Whether every publish is echoed back as a live message on matching subscriptions.
        events: Order of lifecycle calls.
        fail_next: Number of upcoming publishes that are not confirmed.
        raise_on_publish: Whether publishing raises (a broken adapter).
        fail_start: Whether :meth:`start` raises.
        journal: Optional list shared between brokers that receives ``publish``/``stop`` entries in global order.
        publish_attempts: Every call of :meth:`publish_retained`, confirmed or not.
        unsubscriptions: Every unsubscribed filter in order.
    """

    root: TopicRoot
    handlers: BrokerHandlers | None = None
    connected: bool = False
    started: bool = False
    stopped: bool = False
    subscriptions: list[str] = field(default_factory=list)
    publishes: list[tuple[str, str]] = field(default_factory=list)
    retained: dict[str, str] = field(default_factory=dict)
    publish_ok: bool = True
    echo: bool = False
    events: list[str] = field(default_factory=list)
    fail_next: int = 0
    raise_on_publish: bool = False
    fail_start: bool = False
    journal: list[str] | None = None
    publish_attempts: int = 0
    unsubscriptions: list[str] = field(default_factory=list)

    def set_handlers(self, handlers: BrokerHandlers) -> None:
        """Store the handlers.

        Args:
            handlers: The callbacks.
        """
        self.handlers = handlers

    def subscribe(self, topic_filter: str) -> None:
        """Remember a subscription.

        Args:
            topic_filter: The filter.
        """
        self.subscriptions.append(topic_filter)

    def unsubscribe(self, topic_filter: str) -> None:
        """Forget a subscription.

        Args:
            topic_filter: The filter.
        """
        self.subscriptions = [item for item in self.subscriptions if item != topic_filter]
        self.unsubscriptions.append(topic_filter)

    def start(self) -> None:
        """Mark as started.

        Raises:
            RuntimeError: If a failure was scheduled.
        """
        if self.fail_start:
            raise RuntimeError("cannot start")
        self.started = True
        self.events.append("start")

    def stop(self) -> None:
        """Mark as stopped and disconnected."""
        self.stopped = True
        self.connected = False
        self.events.append("stop")
        if self.journal is not None:
            self.journal.append(f"stop {self.root.name}")

    @property
    def is_connected(self) -> bool:
        """Connection flag.

        Returns:
            True while connected.
        """
        return self.connected

    def publish_retained(self, topic: str, payload: str) -> bool:
        """Record a publish and update the retained model.

        Args:
            topic: The topic.
            payload: The payload.

        Returns:
            Whether it is confirmed.

        Raises:
            RuntimeError: If the broker is scheduled to break.
        """
        self.publish_attempts += 1
        if self.raise_on_publish:
            raise RuntimeError("broken adapter")
        if self.fail_next > 0:
            self.fail_next -= 1
            return False
        if not self.connected or not self.publish_ok:
            return False
        if self.journal is not None:
            self.journal.append(f"publish {self.root.name} {topic}")
        self.publishes.append((topic, payload))
        self.events.append(f"publish {topic}")
        if payload:
            self.retained[topic] = payload
        else:
            self.retained.pop(topic, None)
        if self.echo and any(matches(item, topic) for item in self.subscriptions):
            assert self.handlers is not None
            self.handlers.on_message(BrokerMessage(topic=topic, payload=payload.encode(), retained=False))
        return True

    def connect(self) -> None:
        """Establish the connection as the wrapper would: subscriptions first, then the connect callback."""
        assert self.handlers is not None
        self.connected = True
        self.handlers.on_connected()

    def disconnect(self) -> None:
        """Lose the connection."""
        assert self.handlers is not None
        self.connected = False
        self.handlers.on_disconnected()

    def deliver_retained(self) -> None:
        """Deliver every retained message matching a subscription, as a broker does after SUBACK."""
        assert self.handlers is not None
        for topic, payload in list(self.retained.items()):
            if any(matches(item, topic) for item in self.subscriptions):
                self.handlers.on_message(BrokerMessage(topic=topic, payload=payload.encode(), retained=True))

    def inject(self, topic: str, payload: bytes | str, retained: bool = False) -> None:
        """Deliver a live message.

        Args:
            topic: The topic.
            payload: The payload.
            retained: The retained flag.
        """
        assert self.handlers is not None
        data = payload.encode() if isinstance(payload, str) else payload
        self.handlers.on_message(BrokerMessage(topic=topic, payload=data, retained=retained))

    def count(self, prefix: str) -> int:
        """Count the publishes whose topic starts with a prefix.

        Args:
            prefix: The prefix.

        Returns:
            The number of publishes.
        """
        return sum(1 for topic, _ in self.publishes if topic.startswith(prefix))


@dataclass
class Harness:
    """A runner with its fakes.

    Attributes:
        runner: The runner under test (no thread started).
        main: The fake main instance.
        brokers: The fake brokers by satellite name.
        waits: Every back-off wait the runner asked for.
        clock: One-element list holding the monotonic time.
        scheduled: Every timer the runner asked for ``(delay, event)``, not yet fired.
    """

    runner: Runner
    main: FakeMain
    brokers: dict[str, FakeBroker]
    waits: list[float]
    clock: list[float]
    scheduled: list[tuple[float, Event]] = field(default_factory=list)

    def fire(self) -> int:
        """Fire every pending timer at once (nothing sleeps) and process the resulting events.

        Returns:
            The number of timers that were fired.
        """
        due, self.scheduled[:] = list(self.scheduled), []
        for _, event in due:
            self.runner.submit(event)
        self.pump()
        return len(due)

    def timers(self) -> list[tuple[float, Event]]:
        """Return the pending timers except those of the clean-up window.

        Returns:
            The timers ``(delay, event)``.
        """
        return [
            item for item in self.scheduled if not (isinstance(item[1], RetryDue) and item[1].kind is RetryKind.cleanup)
        ]

    def end_cleanup(self) -> int:
        """Fire only the timers of the clean-up window and process them.

        Returns:
            The number of timers that were fired.
        """
        others = self.timers()
        due = [item for item in self.scheduled if item not in others]
        self.scheduled[:] = others
        for _, event in due:
            self.runner.submit(event)
        self.pump()
        return len(due)

    def pump(self) -> None:
        """Process every queued event."""
        self.runner.process_pending()

    def boot(self, connect_brokers: bool = True) -> None:
        """Start the links, connect the main instance and (optionally) every broker, processing all events."""
        self.runner.start_links()
        assert self.runner.connect_main()
        self.pump()
        if connect_brokers:
            for broker in self.brokers.values():
                broker.connect()
            self.pump()

    def clear_publishes(self) -> None:
        """Forget the recorded publishes of every broker."""
        for broker in self.brokers.values():
            broker.publishes.clear()
            broker.events.clear()


def make_harness(
    config: BridgeConfig,
    data: MainInstanceData,
    *,
    random_value: float = 0.5,
    policy: BackoffPolicy | None = None,
    stop_after_waits: int | None = None,
    options: RunnerOptions | None = None,
) -> Harness:
    """Create a runner wired to fakes.

    Args:
        config: The configuration directory.
        data: What the fake main instance returns.
        random_value: The constant random source (0.5 means no jitter).
        policy: Back-off parameters.
        stop_after_waits: If given, the waiter reports a stop after this many waits.
        options: Runner options (debounce, budgets, log limits).

    Returns:
        The harness.
    """
    main = FakeMain(data)
    brokers: dict[str, FakeBroker] = {}
    waits: list[float] = []
    clock = [0.0]

    def factory(satellite: SatelliteConfig, root: TopicRoot) -> BrokerPort:
        broker = FakeBroker(root=root)
        brokers[satellite.satellite] = broker
        return broker

    def wait(seconds: float) -> bool:
        waits.append(seconds)
        return stop_after_waits is not None and len(waits) >= stop_after_waits

    clocks = Clocks(monotonic=lambda: clock[0], now=lambda: NOW)

    def random_source() -> float:
        return random_value

    scheduled: list[tuple[float, Event]] = []

    def schedule(delay: float, event: Event) -> None:
        scheduled.append((delay, event))

    runner = Runner(
        config,
        main,
        factory,
        clocks=clocks,
        backoff=policy,
        wait=wait,
        random_source=random_source,
        options=options,
        scheduler=schedule,
    )
    return Harness(runner=runner, main=main, brokers=brokers, waits=waits, clock=clock, scheduled=scheduled)
