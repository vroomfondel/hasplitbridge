"""Orchestration of the bridge: main instance, satellite brokers, commands (US-003, US-004, US-009, US-014, FR-21).

The runner depends on the two ports of ``ports.py`` only. Callbacks of both libraries run on foreign threads and only
enqueue one of the frozen events of ``events.py``; ONE worker thread consumes the queue and owns all mutable state
(snapshots, guards, plans, the published-payload cache, the rate limiter). The security-relevant path therefore runs
on a single thread.

Blocking: the worker performs the service calls and the publishes. A slow service call delays every other event until
it returns or the adapter's timeout (``HASPLITBRIDGE_HA_TIMEOUT``) elapses; a publish waits for the broker's
acknowledgement for at most the broker adapter's publish timeout. Tests drive the worker synchronously with
:meth:`Runner.process_pending`; the thread only loops over the same code.

Main instance: a second small thread (the connector) connects with a growing wait (:mod:`hasplitbridge.backoff`),
subscribes, reads everything and then enqueues :class:`HaConnected`; the worker never sleeps. Brokers are started only
after the first successful read, because plans (and with them the clean-up of revoked topics) need the states.
"""

import random
import threading
import time
from collections.abc import Callable
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from datetime import UTC
from datetime import datetime
from queue import Empty
from queue import Queue

from loguru import logger

from hasplitbridge import __version__
from hasplitbridge.backoff import BackoffPolicy
from hasplitbridge.backoff import backoff_delay
from hasplitbridge.commands import Accepted
from hasplitbridge.commands import CommandDecision
from hasplitbridge.commands import Rejection
from hasplitbridge.commands import RejectionReason
from hasplitbridge.commands import Result
from hasplitbridge.commands import apply_rate_limit
from hasplitbridge.commands import decide
from hasplitbridge.commands import log_record
from hasplitbridge.commands import render_payload
from hasplitbridge.events import BrokerConnected
from hasplitbridge.events import BrokerDisconnected
from hasplitbridge.events import Event
from hasplitbridge.events import HaConnected
from hasplitbridge.events import HaDisconnected
from hasplitbridge.events import MqttMessageReceived
from hasplitbridge.events import RegistryChanged
from hasplitbridge.events import SatelliteStatus
from hasplitbridge.events import StateChanged
from hasplitbridge.events import Stop
from hasplitbridge.grants import BridgeConfig
from hasplitbridge.grants import EntityGrant
from hasplitbridge.grants import SatelliteConfig
from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.hamodel import TemperatureUnit
from hasplitbridge.logsetup import describe_error
from hasplitbridge.logsetup import log_command
from hasplitbridge.mapping import SatellitePlan
from hasplitbridge.mapping import build_plan
from hasplitbridge.mapping import grant_discovery_messages
from hasplitbridge.mapping import grant_state_messages
from hasplitbridge.mapping_types import PlanContext
from hasplitbridge.policy import GuardReason
from hasplitbridge.policy import is_display_only
from hasplitbridge.ports import BrokerHandlers
from hasplitbridge.ports import BrokerMessage
from hasplitbridge.ports import BrokerPort
from hasplitbridge.ports import MainInstancePort
from hasplitbridge.ports import MainLinkError
from hasplitbridge.ports import MainLinkHandlers
from hasplitbridge.ports import StateChange
from hasplitbridge.ratelimit import CommandRateLimiter
from hasplitbridge.registry import MainInstanceData
from hasplitbridge.registry import classify_guards
from hasplitbridge.topics import PAYLOAD_OFFLINE
from hasplitbridge.topics import PAYLOAD_ONLINE
from hasplitbridge.topics import TopicRoot

type BrokerFactory = Callable[[SatelliteConfig, TopicRoot], BrokerPort]
"""Creates the (not yet started) broker link of one satellite."""

QUEUE_SIZE = 10_000
"""Capacity of the event queue; a flooding peer is slowed down instead of exhausting memory."""

RETAINED_COMMAND_DETAIL = "retained command message not executed"
"""Detail of the rejection of a retained (stale) command message."""

MAIN_DOWN_DETAIL = "main instance not connected"
"""Detail of the ``failed`` record of a command that arrived while the main instance was unreachable."""

SERVICE_FAILED_DETAIL = "service call failed"
"""Detail of the ``failed`` record of a command whose service call raised."""

JOIN_TIMEOUT_SECONDS = 10.0
"""How long :meth:`Runner.shutdown` waits for each of its threads."""


def _utc_now() -> datetime:
    """Return the current time as a timezone-aware UTC datetime.

    Returns:
        The current time.
    """
    return datetime.now(UTC)


@dataclass(frozen=True)
class Clocks:
    """The time sources of the runner, injectable for tests.

    Attributes:
        monotonic: Monotonic seconds (rate limiting, back-off stability).
        now: Timezone-aware wall-clock time (log records).
    """

    monotonic: Callable[[], float] = time.monotonic
    now: Callable[[], datetime] = _utc_now


@dataclass
class _Satellite:
    """Mutable state of one satellite; touched only by the worker thread.

    Attributes:
        config: The validated satellite file.
        root: Topic root.
        link: The broker link.
        plan: The current plan, None until the first read of the main instance (or if it cannot be built).
        started: Whether the link was subscribed and started.
        link_connected: Whether the broker connection is established.
        needs_reconcile: Whether a publish failed since the last full reconciliation.
        published: Payload cache by topic of what this process believes is retained on the broker.
    """

    config: SatelliteConfig
    root: TopicRoot
    link: BrokerPort
    plan: SatellitePlan | None = None
    started: bool = False
    link_connected: bool = False
    needs_reconcile: bool = False
    published: dict[str, str] = field(default_factory=dict)


class Runner:
    """The bridge service: wires the main instance, the satellite brokers and the command path together."""

    def __init__(
        self,
        config: BridgeConfig,
        main: MainInstancePort,
        broker_factory: BrokerFactory,
        *,
        clocks: Clocks | None = None,
        backoff: BackoffPolicy | None = None,
        wait: Callable[[float], bool] | None = None,
        random_source: Callable[[], float] = random.random,
    ) -> None:
        """Create the runner; nothing connects before :meth:`start` or :meth:`connect_main`.

        Args:
            config: The validated configuration directory.
            main: The main-instance port.
            broker_factory: Creates the broker link of a satellite from its file and topic root.
            clocks: Time sources; defaults to the real clocks.
            backoff: Reconnect back-off; defaults to :class:`BackoffPolicy` defaults.
            wait: Sleeps for the given seconds and returns True if the runner was asked to stop meanwhile; defaults
                to waiting on the stop flag. Tests inject a recorder so that nothing sleeps.
            random_source: Random numbers in ``[0, 1)`` for the back-off jitter.
        """
        self._config = config
        self._main = main
        self._clocks = clocks if clocks is not None else Clocks()
        self._backoff = backoff if backoff is not None else BackoffPolicy()
        self._random = random_source
        self._queue: Queue[Event] = Queue(maxsize=QUEUE_SIZE)
        self._stop = threading.Event()
        self._ha_lost = threading.Event()
        self._wait = wait if wait is not None else self._stop.wait
        self._granted: frozenset[str] = frozenset(
            grant.entity for sat in config.satellites for grant in sat.grants if isinstance(grant, EntityGrant)
        )
        self._worker: threading.Thread | None = None
        self._connector: threading.Thread | None = None
        # Worker-owned state from here on.
        self._main_connected = False
        self._stopped = False
        self._unit = TemperatureUnit.celsius
        self._snapshots: dict[str, EntitySnapshot] = {}
        self._guards: dict[str, GuardReason | None] = {}
        self._buffered: dict[str, StateChange] = {}
        self._limiter = CommandRateLimiter()
        self._satellites: dict[str, _Satellite] = {}
        for sat in config.satellites:
            root = TopicRoot(config.global_config.topic_prefix, sat.satellite)
            link = broker_factory(sat, root)
            link.set_handlers(self._broker_handlers(sat.satellite, root))
            self._satellites[sat.satellite] = _Satellite(config=sat, root=root, link=link)
        main.set_handlers(
            MainLinkHandlers(
                on_state_changed=self._on_main_state_changed,
                on_registry_changed=lambda: self.submit(RegistryChanged()),
                on_disconnected=self._on_main_lost,
            )
        )

    # ---- callbacks of the foreign threads: enqueue only ---------------------------------------------------------

    def submit(self, event: Event) -> None:
        """Enqueue an event for the worker; the only way callbacks reach it.

        Args:
            event: The event.
        """
        self._queue.put(event)

    def _on_main_state_changed(self, change: StateChange) -> None:
        """Handle a state change on the reader thread: drop what no grant needs, enqueue the rest.

        Args:
            change: The change.
        """
        if change.entity_id in self._granted:
            self.submit(StateChanged(change))

    def _on_main_lost(self, reason: str) -> None:
        """Handle the loss of the main connection on the reader thread.

        Args:
            reason: Redacted reason from the adapter.
        """
        self.submit(HaDisconnected(reason))
        self._ha_lost.set()

    def _broker_handlers(self, satellite: str, root: TopicRoot) -> BrokerHandlers:
        """Build the callbacks of one broker link.

        Args:
            satellite: Satellite name.
            root: Topic root of the satellite.

        Returns:
            Handlers that enqueue events tagged with the satellite.
        """
        status_topic = root.satellite_status

        def on_message(message: BrokerMessage) -> None:
            """Enqueue a message, recognising the satellite's status topic.

            Args:
                message: The message.
            """
            if message.topic == status_topic:
                self.submit(SatelliteStatus(satellite, message.payload, message.retained))
            else:
                self.submit(MqttMessageReceived(satellite, message))

        return BrokerHandlers(
            on_connected=lambda: self.submit(BrokerConnected(satellite)),
            on_disconnected=lambda: self.submit(BrokerDisconnected(satellite)),
            on_message=on_message,
        )

    # ---- threads -----------------------------------------------------------------------------------------------

    @property
    def snapshot_ids(self) -> frozenset[str]:
        """The entity ids whose state is currently stored (only granted entities ever are).

        Returns:
            The ids; read it only while the worker is idle (tests).
        """
        return frozenset(self._snapshots)

    def start(self) -> None:
        """Start the worker thread and the main-instance connector thread."""
        self._worker = threading.Thread(target=self._worker_loop, name="hasplitbridge-worker", daemon=True)
        self._connector = threading.Thread(target=self._connector_loop, name="hasplitbridge-main-link", daemon=True)
        self._worker.start()
        self._connector.start()

    def request_stop(self) -> None:
        """Ask the runner to stop; safe to call from a signal handler (only sets flags)."""
        self._stop.set()
        self._ha_lost.set()

    def wait_for_stop(self, timeout: float | None = None) -> bool:
        """Block until a stop was requested.

        Args:
            timeout: Maximum seconds to wait, None for no limit.

        Returns:
            True if a stop was requested.
        """
        return self._stop.wait(timeout)

    def shutdown(self) -> None:
        """Stop everything: end the connector, publish ``offline``, stop the links, close the main instance.

        The final steps run on the worker thread (or synchronously when no thread was started).
        """
        self.request_stop()
        if self._connector is not None:
            self._connector.join(JOIN_TIMEOUT_SECONDS)
        self.submit(Stop())
        if self._worker is not None:
            self._worker.join(JOIN_TIMEOUT_SECONDS)
        else:
            self.process_pending()

    def _worker_loop(self) -> None:
        """Consume events until a :class:`Stop` was handled."""
        while not self._stopped:
            self._dispatch(self._queue.get())

    def process_pending(self) -> int:
        """Handle every queued event on the calling thread and return (tests; the worker loops over the same code).

        Returns:
            The number of handled events.
        """
        handled = 0
        while not self._stopped:
            try:
                event = self._queue.get_nowait()
            except Empty:
                break
            self._dispatch(event)
            handled += 1
        return handled

    def _dispatch(self, event: Event) -> None:
        """Handle one event; an exception is logged and never ends the worker.

        Args:
            event: The event.
        """
        try:
            self._handle(event)
        except Exception as exc:
            logger.error(f"event {type(event).__name__} failed: {describe_error(exc)}")

    # ---- main-instance connector --------------------------------------------------------------------------------

    def connect_main(self) -> bool:
        """Make ONE attempt to connect, subscribe and read the main instance, then hand the result to the worker.

        Returns:
            True if :class:`HaConnected` was enqueued; False if the attempt failed (the connection is closed and
            :class:`HaDisconnected` is enqueued so that events of the half-open connection are discarded).
        """
        try:
            self._main.connect()
            self._main.subscribe()
            data = self._main.load()
        except MainLinkError as exc:
            logger.warning(f"main instance not reachable: {describe_error(exc)}")
            self._main.close()
            self.submit(HaDisconnected("connection attempt failed"))
            return False
        self.submit(HaConnected(data))
        return True

    def connect_main_with_backoff(self) -> bool:
        """Retry :meth:`connect_main` with growing waits until it succeeds or a stop is requested.

        Returns:
            True after a successful attempt, False if stopped first.
        """
        attempt = 0
        while not self._stop.is_set():
            if self.connect_main():
                return True
            delay = backoff_delay(attempt, self._backoff, self._random)
            attempt += 1
            logger.info(f"retrying the main instance in {delay:.1f} s")
            if self._wait(delay):
                return False
        return False

    def _connector_loop(self) -> None:
        """Keep the main-instance connection alive: connect, wait for its loss, wait a growing time, repeat."""
        attempt = 0
        while not self._stop.is_set():
            self._ha_lost.clear()
            started = self._clocks.monotonic()
            if self.connect_main():
                self._ha_lost.wait()
                if self._stop.is_set():
                    break
                if self._clocks.monotonic() - started >= self._backoff.stable_after:
                    attempt = 0
            delay = backoff_delay(attempt, self._backoff, self._random)
            attempt += 1
            logger.info(f"reconnecting to the main instance in {delay:.1f} s")
            if self._wait(delay):
                break

    # ---- the worker: event handling ----------------------------------------------------------------------------

    def _handle(self, event: Event) -> None:
        """Route one event to its handler.

        Args:
            event: The event.
        """
        if self._stopped:
            return
        match event:
            case HaConnected(data=data):
                self._on_ha_connected(data)
            case HaDisconnected(reason=reason):
                self._on_ha_disconnected(reason)
            case StateChanged(change=change):
                self._on_state_changed(change)
            case RegistryChanged():
                self._on_registry_changed()
            case BrokerConnected(satellite=name):
                self._on_broker_connected(name)
            case BrokerDisconnected(satellite=name):
                self._on_broker_disconnected(name)
            case MqttMessageReceived(satellite=name, message=message):
                self._on_message(name, message)
            case SatelliteStatus(satellite=name, payload=payload, retained=retained):
                self._on_satellite_status(name, payload, retained)
            case Stop():
                self._on_stop()

    # -- main instance --

    def _on_ha_connected(self, data: MainInstanceData) -> None:
        """Take over a complete read of the main instance and reconcile every satellite (FR-11).

        Args:
            data: States, registries and temperature unit read after subscribing.
        """
        self._main_connected = True
        self._unit = data.temperature_unit
        states = data.snapshots()
        self._snapshots = {entity_id: states[entity_id] for entity_id in sorted(self._granted) if entity_id in states}
        for entity_id in sorted(self._granted - self._snapshots.keys()):
            logger.warning(f"granted entity {entity_id} does not exist on the main instance; shown as unavailable")
        self._merge_guards(
            classify_guards(self._granted, self._snapshots, data.registries, self._config.global_config.guarded_label)
        )
        for change in self._buffered.values():
            self._apply_change(change)
        self._buffered.clear()
        for satellite in self._satellites.values():
            self._replan(satellite, full=True)
        self._start_links()
        logger.info(f"main instance connected: {len(self._snapshots)} of {len(self._granted)} granted entities found")

    def _on_ha_disconnected(self, reason: str) -> None:
        """React to the loss of the main instance: ``offline`` on every satellite (US-004).

        Args:
            reason: Redacted reason.
        """
        was_connected = self._main_connected
        self._main_connected = False
        self._buffered.clear()
        if not was_connected:
            return
        logger.warning(f"main instance connection lost ({reason}); bridge status offline on all satellites")
        for satellite in self._satellites.values():
            self._publish(satellite, satellite.root.bridge_status, PAYLOAD_OFFLINE)

    def _merge_guards(self, new: Mapping[str, GuardReason | None]) -> None:
        """Merge a fresh guard classification; a guard that was set is kept until restart (the label only tightens).

        Args:
            new: Classification from the latest registries.
        """
        for entity_id, reason in new.items():
            if reason is not None or entity_id not in self._guards:
                self._guards[entity_id] = reason

    def _apply_change(self, change: StateChange) -> bool:
        """Apply a state change to the stored snapshots.

        Args:
            change: The change of a granted entity.

        Returns:
            True if the stored state changed and the satellites should be updated.
        """
        entity_id = change.entity_id
        new_state = change.new_state
        if change.malformed or (new_state is not None and new_state.entity_id != entity_id):
            logger.warning(f"malformed state of granted entity {entity_id} dropped")
            return False
        if new_state is None:
            if self._snapshots.pop(entity_id, None) is None:
                return False
            logger.warning(f"granted entity {entity_id} disappeared from the main instance; shown as unavailable")
            return True
        self._snapshots[entity_id] = new_state
        return True

    def _on_state_changed(self, change: StateChange) -> None:
        """Handle a state change of the main instance (FR-1: only granted entities are looked at).

        Args:
            change: The change.
        """
        if change.entity_id not in self._granted:
            return
        if not self._main_connected:
            self._buffered[change.entity_id] = change
            return
        if self._apply_change(change):
            for satellite in self._satellites.values():
                self._publish_entity(satellite, change.entity_id)

    def _on_registry_changed(self) -> None:
        """Reload the registries, re-classify the granted entities and rebuild the affected plans (FR-21)."""
        if not self._main_connected:
            return
        try:
            registries = self._main.load_registries()
        except MainLinkError as exc:
            logger.warning(f"registries could not be reloaded, guard classification unchanged: {describe_error(exc)}")
            return
        before = dict(self._guards)
        self._merge_guards(
            classify_guards(self._granted, self._snapshots, registries, self._config.global_config.guarded_label)
        )
        changed = frozenset(entity_id for entity_id, reason in self._guards.items() if before.get(entity_id) != reason)
        for entity_id in sorted(changed):
            logger.info(f"guard classification of {entity_id}: {before.get(entity_id)} -> {self._guards[entity_id]}")
        for satellite in self._satellites.values():
            old_plan = satellite.plan
            affected = old_plan is not None and not changed.isdisjoint(old_plan.main_entity_ids)
            if affected:
                self._replan(satellite, full=False)
                self._report_tightening(satellite, old_plan, changed, before)

    def _report_tightening(
        self,
        satellite: _Satellite,
        old_plan: SatellitePlan | None,
        changed: frozenset[str],
        before: Mapping[str, GuardReason | None],
    ) -> None:
        """Log every grant that was controllable and is display-only now because of a guard (FR-21).

        Args:
            satellite: The satellite.
            old_plan: Its plan before the change.
            changed: Entities whose guard classification changed.
            before: Guard classification before the change.
        """
        if old_plan is None or satellite.plan is None:
            return
        global_config = self._config.global_config
        for grant_plan in satellite.plan.grants:
            entity_grant = grant_plan.entity_grant
            if entity_grant is None or entity_grant.entity not in changed:
                continue
            was_open = not is_display_only(entity_grant, global_config, before.get(entity_grant.entity))
            if was_open and is_display_only(entity_grant, global_config, grant_plan.guard):
                logger.warning(
                    f"satellite {satellite.config.satellite}: {entity_grant.entity} is guarded now "
                    f"({grant_plan.guard}) and has no explicit action list; it is display-only from now on"
                )

    # -- plans --

    def _build_plan(self, satellite: _Satellite) -> SatellitePlan | None:
        """Build the plan of a satellite from the current guards and temperature unit.

        Args:
            satellite: The satellite.

        Returns:
            The plan, or None (logged) if the mapping cannot be built.
        """
        context = PlanContext(
            satellite=satellite.config.satellite,
            root=satellite.root,
            global_config=self._config.global_config,
            temperature_unit=self._unit,
            bridge_version=__version__,
        )
        try:
            return build_plan(satellite.config, context, self._guards)
        except (ValueError, NotImplementedError) as exc:
            logger.error(f"satellite {satellite.config.satellite}: plan cannot be built: {describe_error(exc)}")
            return None

    def _replan(self, satellite: _Satellite, *, full: bool) -> None:
        """Rebuild the plan; remove obsolete topics BEFORE publishing the new configs, then reconcile.

        Args:
            satellite: The satellite.
            full: Whether to republish everything (reconnect) or only what changed (guard change).
        """
        new_plan = self._build_plan(satellite)
        if new_plan is None:
            return
        old_plan = satellite.plan
        satellite.plan = new_plan
        if not satellite.link_connected:
            return
        if old_plan is not None:
            obsolete = (old_plan.expected_discovery_topics - new_plan.expected_discovery_topics) | (
                old_plan.expected_state_topics - new_plan.expected_state_topics
            )
            for topic in sorted(obsolete):
                self._publish(satellite, topic, "")
        self._reconcile(satellite, full=full)

    def _start_links(self) -> None:
        """Subscribe and start the broker link of every satellite that has a plan and was not started yet."""
        for satellite in self._satellites.values():
            if satellite.started or satellite.plan is None:
                continue
            root = satellite.root
            for topic_filter in (
                root.filter_commands,
                root.filter_satellite_status,
                root.filter_discovery,
                root.filter_state,
            ):
                satellite.link.subscribe(topic_filter)
            satellite.link.start()
            satellite.started = True

    # -- publishing --

    def _publish(self, satellite: _Satellite, topic: str, payload: str) -> bool:
        """Publish one retained message unless the cache says it is already there.

        Args:
            satellite: The satellite.
            topic: The topic.
            payload: The payload; empty deletes the retained message.

        Returns:
            True if the message is published (or was already), False if the broker did not confirm it.
        """
        if payload and satellite.published.get(topic) == payload:
            return True
        if not satellite.link_connected:
            return False
        if not satellite.link.publish_retained(topic, payload):
            logger.warning(f"satellite {satellite.config.satellite}: publish to {topic} not confirmed")
            satellite.needs_reconcile = True
            return False
        if payload:
            satellite.published[topic] = payload
        else:
            satellite.published.pop(topic, None)
        return True

    def _publish_entity(self, satellite: _Satellite, entity_id: str) -> None:
        """Publish the discovery configs and states of all grants on one entity of one satellite.

        Args:
            satellite: The satellite.
            entity_id: The main-instance entity that changed.
        """
        plan = satellite.plan
        if plan is None or not satellite.link_connected:
            return
        if satellite.needs_reconcile:
            self._reconcile(satellite, full=True)
            return
        snapshot = self._snapshots.get(entity_id)
        for grant_plan in plan.grants_for_entity(entity_id):
            for message in grant_discovery_messages(grant_plan, snapshot):
                self._publish(satellite, message.topic, message.payload)
            for message in grant_state_messages(grant_plan, snapshot):
                self._publish(satellite, message.topic, message.payload)

    def _reconcile(self, satellite: _Satellite, *, full: bool) -> None:
        """Publish all discovery configs, all states, then the bridge status (FR-11).

        ``online`` is published only while the main instance is connected and every message of this reconciliation
        was confirmed; otherwise ``offline``.

        Args:
            satellite: The satellite.
            full: Whether to forget the payload cache first, so that every message is sent again.
        """
        plan = satellite.plan
        if plan is None or not satellite.link_connected:
            return
        if full:
            satellite.published.clear()
        complete = True
        for message in plan.discovery_messages(self._snapshots):
            complete = self._publish(satellite, message.topic, message.payload) and complete
        for message in plan.state_messages(self._snapshots):
            complete = self._publish(satellite, message.topic, message.payload) and complete
        satellite.needs_reconcile = not complete
        status_topic = satellite.root.bridge_status
        if self._main_connected and complete:
            self._publish(satellite, status_topic, PAYLOAD_ONLINE)
        else:
            self._publish(satellite, status_topic, PAYLOAD_OFFLINE)
        logger.info(
            f"satellite {satellite.config.satellite}: reconciled ({'complete' if complete else 'incomplete'}), "
            f"bridge {'online' if self._main_connected and complete else 'offline'}"
        )

    # -- brokers --

    def _on_broker_connected(self, name: str) -> None:
        """Reconcile a satellite after its broker connection was (re-)established (US-004).

        Args:
            name: Satellite name.
        """
        satellite = self._satellites.get(name)
        if satellite is None:
            return
        satellite.link_connected = True
        logger.info(f"satellite {name}: broker connected")
        self._reconcile(satellite, full=True)

    def _on_broker_disconnected(self, name: str) -> None:
        """Note that a satellite broker is down; the other satellites are not affected.

        Args:
            name: Satellite name.
        """
        satellite = self._satellites.get(name)
        if satellite is None:
            return
        satellite.link_connected = False
        logger.warning(f"satellite {name}: broker connection lost")

    def _on_satellite_status(self, name: str, payload: bytes, retained: bool) -> None:
        """React to the satellite's birth message by publishing everything again (US-009).

        Args:
            name: Satellite name.
            payload: The raw payload.
            retained: Whether the broker delivered it as retained (a replay on subscribe, already reconciled).
        """
        satellite = self._satellites.get(name)
        if satellite is None:
            return
        if retained or payload != PAYLOAD_ONLINE.encode():
            logger.debug(f"satellite {name}: status message ignored")
            return
        logger.info(f"satellite {name}: reported in again, republishing discovery and states")
        self._reconcile(satellite, full=True)

    def _on_message(self, name: str, message: BrokerMessage) -> None:
        """Route a broker message: clean-up of retained leftovers, or a command.

        Args:
            name: Satellite name whose link delivered the message.
            message: The message.
        """
        satellite = self._satellites.get(name)
        if satellite is None:
            return
        root = satellite.root
        if message.topic.startswith(root.discovery_prefix + "/") or message.topic.startswith(root.root + "/state/"):
            self._cleanup(satellite, message)
        else:
            self._on_command(satellite, message)

    def _cleanup(self, satellite: _Satellite, message: BrokerMessage) -> None:
        """Delete a retained discovery or state topic that no grant expects (US-009, FR-9).

        Only retained, non-empty messages count: the bridge's own live echoes and the echo of a deletion never lead
        to another publish, so there is no loop. Expected topics are never touched.

        Args:
            satellite: The satellite.
            message: A message on ``discovery/#`` or ``state/#``.
        """
        plan = satellite.plan
        if plan is None or not message.retained or not message.payload:
            return
        topic = message.topic
        if topic.startswith(satellite.root.discovery_prefix + "/"):
            expected = plan.expected_discovery_topics
        else:
            expected = plan.expected_state_topics
        if topic in expected:
            return
        logger.info(f"satellite {satellite.config.satellite}: deleting revoked retained topic {topic}")
        self._publish(satellite, topic, "")

    # -- commands --

    def _on_command(self, satellite: _Satellite, message: BrokerMessage) -> None:
        """Decide a command message, call the service if it is accepted, and log the outcome (US-014, FR-16).

        A retained message is a stale command replayed by the broker and is never executed. While the main instance
        is unreachable a valid command is logged as ``failed`` and dropped, never queued.

        Args:
            satellite: The satellite whose link delivered the message.
            message: The message.
        """
        plan = satellite.plan
        if plan is None:
            return
        now = self._clocks.now()
        decision: CommandDecision
        if message.retained:
            parsed = plan.root.parse_command(message.topic)
            decision = Rejection(
                satellite=plan.satellite,
                grant_id=None if parsed is None else parsed.grant_id,
                reason=RejectionReason.invalid_payload,
                detail=RETAINED_COMMAND_DETAIL,
                actions=(),
                value=render_payload(message.payload),
            )
        else:
            decision = decide(plan, message.topic, message.payload, self._snapshots)
            if self._main_connected:
                decision = apply_rate_limit(decision, plan, self._limiter, self._clocks.monotonic())
        if isinstance(decision, Rejection):
            log_command(log_record(decision, now))
        elif not self._main_connected:
            log_command(log_record(decision, now, Result.failed).model_copy(update={"detail": MAIN_DOWN_DETAIL}))
        else:
            self._execute(decision, now)

    def _execute(self, decision: Accepted, now: datetime) -> None:
        """Call the service of an accepted command and log ``executed`` or ``failed``.

        Args:
            decision: The accepted command.
            now: Time for the log record.
        """
        try:
            self._main.call_service(decision.call)
        except MainLinkError as exc:
            logger.warning(f"service {decision.call.domain}.{decision.call.service} failed: {describe_error(exc)}")
            record = log_record(decision, now, Result.failed).model_copy(update={"detail": SERVICE_FAILED_DETAIL})
        else:
            record = log_record(decision, now, Result.executed)
        log_command(record)

    # -- shutdown --

    @staticmethod
    def _guarded[**P](action: Callable[P, object], *args: P.args, **kwargs: P.kwargs) -> None:
        """Run one shutdown step; a failure is logged and does not stop the remaining steps.

        Args:
            action: The step.
            *args: Positional arguments of the step.
            **kwargs: Keyword arguments of the step.
        """
        try:
            action(*args, **kwargs)
        except Exception as exc:
            logger.warning(f"shutdown step failed: {describe_error(exc)}")

    def _on_stop(self) -> None:
        """Publish ``offline`` on every satellite, stop the links, close the main instance, end the loop."""
        for satellite in self._satellites.values():
            if satellite.started:
                self._guarded(satellite.link.publish_retained, satellite.root.bridge_status, PAYLOAD_OFFLINE)
        for satellite in self._satellites.values():
            if satellite.started:
                self._guarded(satellite.link.stop)
        self._guarded(self._main.close)
        self._stopped = True
        logger.info("bridge stopped")
