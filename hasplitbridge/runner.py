"""Orchestration of the bridge: main instance, satellite brokers, commands (US-003, US-004, US-009, US-014, FR-21).

The runner depends on the two ports of ``ports.py`` only. Callbacks of both libraries run on foreign threads and only
filter cheaply and enqueue one of the frozen events of ``events.py``; ONE worker thread consumes the queue and owns all
mutable state (snapshots, guards, plans, the published-payload cache, the rate limiter). The security-relevant path
therefore runs on a single thread.

Blocking: the worker performs the service calls and the publishes. A slow service call delays every other event until
it returns or the adapter's timeout (``HASPLITBRIDGE_HA_TIMEOUT``) elapses; a publish waits for the broker's
acknowledgement for at most the broker adapter's publish timeout. Tests drive the worker synchronously with
:meth:`Runner.process_pending`; the thread only loops over the same code.

Main instance: a second small thread (the connector) connects with a growing wait (:mod:`hasplitbridge.backoff`),
subscribes, reads everything and then enqueues :class:`HaConnected`; the worker never sleeps. Every satellite link is
started at start-up so the bridge can publish ``offline`` (and the last will exists) while the main instance is down or
a plan cannot be built; the subscriptions, the reconciliation and the clean-up start once the first read succeeded.

Satellite traffic cannot wedge the worker or the queue: the broker callback drops what is never needed (non-retained
discovery/state echoes), collects retained discovery/state topics (the clean-up candidates, a burst of thousands when
a filter is subscribed) in a deduplicated, bounded set per satellite that is signalled with ONE queued event,
truncates oversized payloads to one byte more than the command layer's cap (they are rejected
as before) and enqueues without blocking within a per-satellite budget; beyond it the NEWEST message is dropped and
counted, with a rate-limited warning. Main-instance and control events have their own reserved capacity.

Timers (retry of an incomplete reconciliation or of a failed registry reload, debounced birth reconciliation) are
events too: a scheduler callable (default :class:`threading.Timer`) enqueues a :class:`RetryDue`; tests inject one.

Guards fail closed (FR-20, FR-21): a guard that was set is never dropped; while a registry reload has failed, EVERY
command is rejected until a reload succeeds (see :meth:`Runner._reload_registries`).
"""

import random
import threading
import time
from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from datetime import UTC
from datetime import datetime
from queue import Empty
from queue import Full
from queue import Queue

from loguru import logger

from hasplitbridge import __version__
from hasplitbridge.backoff import BackoffPolicy
from hasplitbridge.backoff import backoff_delay
from hasplitbridge.commands import Accepted
from hasplitbridge.commands import CommandDecision
from hasplitbridge.commands import CommandLogRecord
from hasplitbridge.commands import Rejection
from hasplitbridge.commands import RejectionReason
from hasplitbridge.commands import Result
from hasplitbridge.commands import apply_rate_limit
from hasplitbridge.commands import decide
from hasplitbridge.commands import log_record
from hasplitbridge.commands import render_payload
from hasplitbridge.commands import render_text
from hasplitbridge.events import BrokerConnected
from hasplitbridge.events import BrokerDisconnected
from hasplitbridge.events import CleanupCandidates
from hasplitbridge.events import CoreStarted
from hasplitbridge.events import Event
from hasplitbridge.events import HaConnected
from hasplitbridge.events import HaDisconnected
from hasplitbridge.events import MqttMessageReceived
from hasplitbridge.events import RegistryChanged
from hasplitbridge.events import RetryDue
from hasplitbridge.events import RetryKind
from hasplitbridge.events import SatelliteStatus
from hasplitbridge.events import StateChanged
from hasplitbridge.events import StatsDue
from hasplitbridge.events import Stop
from hasplitbridge.grants import BridgeConfig
from hasplitbridge.grants import EntityGrant
from hasplitbridge.grants import SatelliteConfig
from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.hamodel import TemperatureUnit
from hasplitbridge.logsetup import LogBudget
from hasplitbridge.logsetup import describe_error
from hasplitbridge.logsetup import log_command
from hasplitbridge.mapping import SatellitePlan
from hasplitbridge.mapping import build_plan
from hasplitbridge.mapping import grant_discovery_messages
from hasplitbridge.mapping import grant_state_messages
from hasplitbridge.mapping_common import is_available
from hasplitbridge.mapping_types import GrantPlan
from hasplitbridge.mapping_types import PlanContext
from hasplitbridge.payloads import MAX_PAYLOAD_BYTES
from hasplitbridge.policy import GuardReason
from hasplitbridge.policy import is_display_only
from hasplitbridge.ports import BrokerHandlers
from hasplitbridge.ports import BrokerMessage
from hasplitbridge.ports import BrokerPort
from hasplitbridge.ports import MainInstancePort
from hasplitbridge.ports import MainLinkError
from hasplitbridge.ports import MainLinkHandlers
from hasplitbridge.ports import StateChange
from hasplitbridge.presence import PresenceAccepted
from hasplitbridge.presence import PresenceDecision
from hasplitbridge.presence import PresenceReason
from hasplitbridge.presence import PresenceRejection
from hasplitbridge.presence import decide_presence
from hasplitbridge.presence import rejection
from hasplitbridge.ratelimit import CommandRateLimiter
from hasplitbridge.ratelimit import RateLimitRegistry
from hasplitbridge.registry import MainInstanceData
from hasplitbridge.registry import Registries
from hasplitbridge.registry import classify_guards
from hasplitbridge.stats import Metric
from hasplitbridge.stats import TrafficCounters
from hasplitbridge.stats import main_summary
from hasplitbridge.stats import satellite_summary
from hasplitbridge.topics import MAX_TOPIC_LENGTH
from hasplitbridge.topics import PAYLOAD_OFFLINE
from hasplitbridge.topics import PAYLOAD_ONLINE
from hasplitbridge.topics import PRESENCE_SEGMENT
from hasplitbridge.topics import CommandTopic
from hasplitbridge.topics import TopicRoot

type BrokerFactory = Callable[[SatelliteConfig, TopicRoot], BrokerPort]
"""Creates the (not yet started) broker link of one satellite."""

type Scheduler = Callable[[float, Event], None]
"""Enqueues the given event after the given delay in seconds (the runner's timer; tests inject a recorder)."""

QUEUE_SIZE = 10_000
"""Capacity of the event queue reserved for main-instance and control events, plus every satellite's budget."""

RETAINED_COMMAND_DETAIL = "retained command message not executed"
"""Detail of the rejection of a retained (stale) command message."""

NO_PLAN_DETAIL = "satellite has no plan (main instance not read or mapping failed)"
"""Detail of the rejection of a command while the satellite has no plan."""

GUARDS_STALE_DETAIL = "guard classification could not be refreshed"
"""Detail of the rejection of a command while the registries could not be reloaded (fail closed)."""

MAIN_DOWN_DETAIL = "main instance not connected"
"""Detail of the ``failed`` record of a command that arrived while the main instance was unreachable."""

SERVICE_FAILED_DETAIL = "service call failed"
"""Detail of the ``failed`` record of a command whose service call raised."""

JOIN_TIMEOUT_SECONDS = 10.0
"""Extra time :meth:`Runner.shutdown` allows each of its threads beyond the shutdown budget."""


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
        monotonic: Monotonic seconds (rate limiting, back-off stability, debounce, log budgets).
        now: Timezone-aware wall-clock time (log records).
    """

    monotonic: Callable[[], float] = time.monotonic
    now: Callable[[], datetime] = _utc_now


@dataclass(frozen=True)
class RunnerOptions:
    """Tunables of the runner (the first two come from the settings).

    Attributes:
        birth_debounce_seconds: Minimum seconds between two birth-triggered full reconciliations of one satellite.
        satellite_queue_budget: Maximum events of one satellite waiting for the worker.
        reject_log_burst: Rejected-command WARNING lines of one satellite allowed at once.
        reject_log_per_second: Refill rate of that allowance in lines per second.
        drop_log_interval_seconds: Minimum seconds between two warnings about dropped satellite messages.
        shutdown_budget_seconds: Time within which every satellite gets its ``offline`` attempts at shutdown.
        offline_attempts: Publish attempts of ``offline`` per satellite at shutdown.
        stats_interval_seconds: Seconds between two statistics lines of the traffic counters; 0 turns them off.
        cleanup_window_seconds: How long the discovery and state filters stay subscribed after each broker connect,
            to receive and clean up retained leftovers; afterwards they are unsubscribed so the bridge does not
            receive the echo of every own publish.
        cleanup_candidate_budget: Maximum retained topics of ONE satellite waiting to be checked for clean-up;
            further ones are dropped and counted.
        startup_timeout_seconds: How long a connect waits for the main instance to finish starting before it reads
            it anyway; 0 does not wait.
        startup_poll_seconds: Seconds between two run-state checks while waiting.
    """

    birth_debounce_seconds: float = 30.0
    satellite_queue_budget: int = 1000
    reject_log_burst: int = 10
    reject_log_per_second: float = 1.0
    drop_log_interval_seconds: float = 10.0
    shutdown_budget_seconds: float = 20.0
    offline_attempts: int = 3
    stats_interval_seconds: float = 300.0
    cleanup_window_seconds: float = 30.0
    cleanup_candidate_budget: int = 50_000
    startup_timeout_seconds: float = 600.0
    startup_poll_seconds: float = 5.0


class _TimerScheduler:
    """Default scheduler: one daemon :class:`threading.Timer` per scheduled event, all cancelled at shutdown."""

    def __init__(self, submit: Callable[[Event], None]) -> None:
        """Create the scheduler.

        Args:
            submit: Enqueues an event (called on the timer thread).
        """
        self._submit = submit
        self._timers: list[threading.Timer] = []
        self._lock = threading.Lock()

    def schedule(self, delay: float, event: Event) -> None:
        """Enqueue an event after a delay.

        Args:
            delay: Seconds to wait.
            event: The event.
        """
        timer = threading.Timer(delay, self._submit, args=(event,))
        timer.daemon = True
        with self._lock:
            self._timers = [item for item in self._timers if item.is_alive()]
            self._timers.append(timer)
        timer.start()

    def cancel_all(self) -> None:
        """Cancel every pending timer."""
        with self._lock:
            timers, self._timers = self._timers, []
        for timer in timers:
            timer.cancel()


type DiscoveryInput = tuple[str, Mapping[str, object], bool] | None
"""What discovery depends on of a snapshot: entity id, attributes and availability (never the state value)."""


def discovery_input(snapshot: EntitySnapshot | None) -> DiscoveryInput:
    """Reduce a snapshot to what the discovery builders read.

    Args:
        snapshot: The snapshot discovery is built from, None if absent.

    Returns:
        The input; two snapshots with equal inputs produce the same discovery messages.
    """
    if snapshot is None:
        return None
    return (snapshot.entity_id, snapshot.attributes, is_available(snapshot))


@dataclass
class _Satellite:
    """Mutable state of one satellite; touched only by the worker thread.

    Attributes:
        config: The validated satellite file.
        root: Topic root.
        link: The broker link.
        reject_budget: Allowance of WARNING lines for rejected commands.
        plan: The current plan, None until the first read of the main instance (or if it cannot be built).
        started: Whether the link was started.
        subscribed: Whether the filters were subscribed (only once a plan exists).
        link_connected: Whether the broker connection is established.
        needs_reconcile: Whether a publish failed since the last full reconciliation (or the status is unconfirmed).
        retry_scheduled: Whether a :class:`RetryDue` for the reconciliation is pending.
        retry_attempt: Number of retries scheduled since the last success.
        last_birth: Monotonic time of the last birth-triggered reconciliation.
        birth_deferred: Whether a debounced birth reconciliation is pending.
        published: Payload cache by topic of what this process believes is retained on the broker.
        sent: Publishes confirmed by the broker since start.
        unchanged: Publishes skipped since start because the cache already held the payload.
        unconfirmed: Publishes the broker did not confirm since start.
        cleanup_open: Whether the discovery and state filters are subscribed (the clean-up window).
        cleanup_timers: Pending :class:`RetryDue` timers of the clean-up window; it closes when the last one fires.
        discovery_inputs: Per grant id the plan and discovery input of the last discovery messages that were
            confirmed; a state change with the same input skips building them again.
    """

    config: SatelliteConfig
    root: TopicRoot
    link: BrokerPort
    reject_budget: LogBudget
    plan: SatellitePlan | None = None
    started: bool = False
    subscribed: bool = False
    link_connected: bool = False
    needs_reconcile: bool = False
    retry_scheduled: bool = False
    retry_attempt: int = 0
    last_birth: float | None = None
    birth_deferred: bool = False
    published: dict[str, str] = field(default_factory=dict)
    sent: int = 0
    unchanged: int = 0
    unconfirmed: int = 0
    cleanup_open: bool = False
    cleanup_timers: int = 0
    discovery_inputs: dict[str, tuple[GrantPlan, DiscoveryInput]] = field(default_factory=dict)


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
        options: RunnerOptions | None = None,
        scheduler: Scheduler | None = None,
    ) -> None:
        """Create the runner; nothing connects before :meth:`start` or :meth:`connect_main`.

        Args:
            config: The validated configuration directory.
            main: The main-instance port.
            broker_factory: Creates the broker link of a satellite from its file and topic root.
            clocks: Time sources; defaults to the real clocks.
            backoff: Reconnect and retry back-off; defaults to :class:`BackoffPolicy` defaults.
            wait: Sleeps for the given seconds and returns True if the runner was asked to stop meanwhile; defaults
                to waiting on the stop flag. Tests inject a recorder so that nothing sleeps.
            random_source: Random numbers in ``[0, 1)`` for the back-off jitter.
            options: Debounce, budgets and log limits; defaults to :class:`RunnerOptions` defaults.
            scheduler: Enqueues an event after a delay; defaults to daemon timers. Tests inject a recorder.
        """
        self._config = config
        self._main = main
        self._clocks = clocks if clocks is not None else Clocks()
        self._options = options if options is not None else RunnerOptions()
        self._backoff = backoff if backoff is not None else BackoffPolicy()
        self._random = random_source
        # Satellite traffic is capped by the per-satellite budgets, so QUEUE_SIZE stays free for everything else.
        capacity = QUEUE_SIZE + self._options.satellite_queue_budget * len(config.satellites)
        self._queue: Queue[Event] = Queue(maxsize=capacity)
        self._stop = threading.Event()
        self._ha_lost = threading.Event()
        self._wait = wait if wait is not None else self._stop.wait
        self._timers = _TimerScheduler(self.submit)
        self._schedule: Scheduler = scheduler if scheduler is not None else self._timers.schedule
        self._granted: frozenset[str] = frozenset(
            grant.entity for sat in config.satellites for grant in sat.grants if isinstance(grant, EntityGrant)
        )
        self._worker: threading.Thread | None = None
        self._connector: threading.Thread | None = None
        # Shared with the callback threads, under the lock.
        self._pending_lock = threading.Lock()
        self._registry_event_queued = False
        self._pending: dict[str, int] = {sat.satellite: 0 for sat in config.satellites}
        self._dropped: dict[str, int] = {sat.satellite: 0 for sat in config.satellites}
        self._candidates: dict[str, set[str]] = {sat.satellite: set() for sat in config.satellites}
        self._candidates_signalled: set[str] = set()
        self._drop_budgets: dict[str, LogBudget] = {
            sat.satellite: LogBudget(
                1, 1.0 / max(self._options.drop_log_interval_seconds, 1e-9), self._clocks.monotonic
            )
            for sat in config.satellites
        }
        # Worker-owned state from here on.
        self._main_connected = False
        self._stopped = False
        self._unit = TemperatureUnit.celsius
        self._snapshots: dict[str, EntitySnapshot] = {}
        self._last_available: dict[str, EntitySnapshot] = {}
        self._registries = Registries()
        self._registries_dirty = False
        self._registry_reload_pending = False
        self._registry_retry_scheduled = False
        self._registry_attempt = 0
        self._guards: dict[str, GuardReason | None] = {}
        self._buffered: dict[str, StateChange] = {}
        self._read_complete = True
        self._core_started_seen = False
        self._limiter = CommandRateLimiter()
        self._presence_limiter: RateLimitRegistry[tuple[str, str]] = RateLimitRegistry()
        self._traffic = TrafficCounters()
        self._stats_since = self._clocks.monotonic()
        self._satellites: dict[str, _Satellite] = {}
        for sat in config.satellites:
            root = TopicRoot(config.global_config.topic_prefix, sat.satellite)
            link = broker_factory(sat, root)
            link.set_handlers(self._broker_handlers(sat.satellite, root))
            budget = LogBudget(self._options.reject_log_burst, self._options.reject_log_per_second, self._monotonic)
            self._satellites[sat.satellite] = _Satellite(config=sat, root=root, link=link, reject_budget=budget)
        main.set_handlers(
            MainLinkHandlers(
                on_state_changed=self._on_main_state_changed,
                on_registry_changed=self._on_main_registry_changed,
                on_core_started=lambda: self.submit(CoreStarted()),
                on_disconnected=self._on_main_lost,
                wants_entity=self._granted.__contains__,
                on_state_event=lambda: self._traffic.add(Metric.state_events),
            )
        )

    def _monotonic(self) -> float:
        """Read the injected monotonic clock.

        Returns:
            Monotonic seconds.
        """
        return self._clocks.monotonic()

    # ---- callbacks of the foreign threads: filter and enqueue only ---------------------------------------------

    def submit(self, event: Event) -> None:
        """Enqueue an event for the worker (blocking put; main-instance and control events are never dropped).

        Args:
            event: The event.
        """
        self._queue.put(event)

    def _enqueue_satellite(self, satellite: str, event: MqttMessageReceived | SatelliteStatus) -> None:
        """Enqueue a satellite message without blocking, within the satellite's own budget.

        Args:
            satellite: Satellite name.
            event: The event; it is dropped (the newest message) if the satellite's budget is used up.
        """
        with self._pending_lock:
            accepted = self._pending[satellite] < self._options.satellite_queue_budget
            if accepted:
                self._pending[satellite] += 1
        if accepted:
            try:
                self._queue.put_nowait(event)
            except Full:
                self._release_satellite(satellite)
            else:
                return
        self._note_drop(satellite)

    def _release_satellite(self, satellite: str) -> None:
        """Give one slot of a satellite's budget back.

        Args:
            satellite: Satellite name.
        """
        with self._pending_lock:
            self._pending[satellite] = max(0, self._pending.get(satellite, 0) - 1)

    def _note_drop(self, satellite: str) -> None:
        """Count a dropped satellite message and warn at a limited rate.

        Args:
            satellite: Satellite name.
        """
        with self._pending_lock:
            self._dropped[satellite] += 1
        self._traffic.add(Metric.messages_dropped, satellite)
        allowed, suppressed = self._drop_budgets[satellite].allow()
        if allowed:
            logger.warning(
                f"satellite {satellite}: dropped {suppressed + 1} message(s) that were oversized or exceeded the "
                f"queue budget of {self._options.satellite_queue_budget}"
            )

    def _add_candidate(self, satellite: str, topic: str) -> None:
        """Collect a retained topic for the clean-up check; signal the worker once per batch, never block long.

        Args:
            satellite: Satellite name.
            topic: A retained discovery or state topic (length already checked).
        """
        with self._pending_lock:
            pending = self._candidates[satellite]
            if topic in pending:
                return
            full = len(pending) >= self._options.cleanup_candidate_budget
            signal = False
            if not full:
                pending.add(topic)
                signal = satellite not in self._candidates_signalled
                if signal:
                    self._candidates_signalled.add(satellite)
        if full:
            self._note_drop(satellite)
        elif signal:
            self.submit(CleanupCandidates(satellite))

    def _take_candidates(self, satellite: str) -> set[str]:
        """Take the collected clean-up candidates of a satellite; the next one signals the worker again.

        Args:
            satellite: Satellite name.

        Returns:
            The topics.
        """
        with self._pending_lock:
            topics, self._candidates[satellite] = self._candidates[satellite], set()
            self._candidates_signalled.discard(satellite)
        return topics

    def dropped_messages(self, satellite: str) -> int:
        """Count the messages of a satellite that were dropped before the worker (budget or size).

        Args:
            satellite: Satellite name.

        Returns:
            The number of dropped messages since start.
        """
        with self._pending_lock:
            return self._dropped.get(satellite, 0)

    def _on_main_state_changed(self, change: StateChange) -> None:
        """Handle a state change on the reader thread: drop what no grant needs, enqueue the rest.

        Args:
            change: The change.
        """
        if change.entity_id in self._granted:
            self._traffic.add(Metric.granted_state_events)
            self.submit(StateChanged(change))

    def _on_main_registry_changed(self) -> None:
        """Handle a registry event on the reader thread: at most one reload request waits in the queue.

        A burst of registry events (start-up of the main instance) would otherwise queue one blocking reload per event.
        """
        with self._pending_lock:
            if self._registry_event_queued:
                return
            self._registry_event_queued = True
        self.submit(RegistryChanged())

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
            Handlers that filter, then enqueue events tagged with the satellite.
        """
        status_topic = root.satellite_status
        retained_only = (root.discovery_prefix + "/", root.root + "/state/")

        def on_message(message: BrokerMessage) -> None:
            """Filter and enqueue one message; never blocks and never enqueues a large payload.

            Args:
                message: The message.
            """
            self._traffic.add(Metric.messages_in, satellite)
            topic = message.topic
            if topic == status_topic:
                if len(message.payload) > MAX_PAYLOAD_BYTES:
                    self._note_drop(satellite)
                else:
                    self._enqueue_satellite(satellite, SatelliteStatus(satellite, message.payload, message.retained))
            elif topic.startswith(retained_only):
                # Only a retained, non-empty message can be a leftover to clean up; echoes are dropped here.
                if message.retained and message.payload and len(topic) <= MAX_TOPIC_LENGTH:
                    self._add_candidate(satellite, topic)
            else:
                # One byte over the cap is enough for the command layer to reject it exactly as before.
                kept = BrokerMessage(
                    topic=topic[: MAX_TOPIC_LENGTH + 1],
                    payload=message.payload[: MAX_PAYLOAD_BYTES + 1],
                    retained=message.retained,
                )
                self._enqueue_satellite(satellite, MqttMessageReceived(satellite, kept))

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

    def start_links(self) -> None:
        """Start the broker link of every satellite (once); one that fails to start does not stop the others."""
        for satellite in self._satellites.values():
            if satellite.started:
                continue
            try:
                satellite.link.start()
            except Exception as exc:
                logger.error(
                    f"satellite {satellite.config.satellite}: link could not be started: {describe_error(exc)}"
                )
            else:
                satellite.started = True

    def start(self) -> None:
        """Start the links, the worker thread and the main-instance connector thread."""
        self.start_links()
        self._worker = threading.Thread(target=self._worker_loop, name="hasplitbridge-worker", daemon=True)
        self._connector = threading.Thread(target=self._connector_loop, name="hasplitbridge-main-link", daemon=True)
        self._worker.start()
        self._connector.start()
        self.schedule_stats()

    def schedule_stats(self) -> None:
        """Schedule the next statistics line, unless the interval is 0."""
        interval = self._options.stats_interval_seconds
        if interval > 0:
            self._schedule(interval, StatsDue())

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
            self._worker.join(self._options.shutdown_budget_seconds + JOIN_TIMEOUT_SECONDS)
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
        """Handle one event; an exception is logged and never ends the worker. Then schedule needed retries.

        Args:
            event: The event.
        """
        if isinstance(event, MqttMessageReceived | SatelliteStatus):
            self._release_satellite(event.satellite)
        try:
            self._handle(event)
        except Exception as exc:
            logger.error(f"event {type(event).__name__} failed: {describe_error(exc)}")
        try:
            self._schedule_retries()
        except Exception as exc:
            logger.error(f"scheduling retries failed: {describe_error(exc)}")

    def _for_each(self, action: Callable[[_Satellite], object], what: str) -> None:
        """Run a step for every satellite; a failure on one is logged and does not skip the others (FR-2).

        Args:
            action: The step.
            what: Short name of the step for the log.
        """
        for satellite in list(self._satellites.values()):
            try:
                action(satellite)
            except Exception as exc:
                logger.error(f"satellite {satellite.config.satellite}: {what} failed: {describe_error(exc)}")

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
            if not self._wait_until_running():
                raise MainLinkError("stopped while waiting for the main instance to start")
            data = self._main.load()
        except MainLinkError as exc:
            logger.warning(f"main instance not reachable: {describe_error(exc)}")
        except Exception as exc:  # the library may raise anything, for example ValueError for a malformed URL
            logger.error(f"main instance connection attempt failed unexpectedly: {describe_error(exc)}")
        else:
            self.submit(HaConnected(data))
            return True
        self._guarded(self._main.close)
        self.submit(HaDisconnected("connection attempt failed"))
        return False

    def _wait_until_running(self) -> bool:
        """Wait, up to the start-up timeout, until the main instance reports that its start-up is finished.

        Reading earlier would find only the entities of the integrations loaded so far. On a timeout the read goes
        ahead anyway and the event ``core_config_updated`` triggers a new read later.

        Returns:
            False if the runner was asked to stop meanwhile, True otherwise.

        Raises:
            MainLinkError: If asking for the run state fails.
        """
        timeout = self._options.startup_timeout_seconds
        poll = max(self._options.startup_poll_seconds, 0.001)
        polls = int(timeout / poll)
        waited = 0.0
        for attempt in range(polls + 1):
            if self._main.core_running():
                if attempt:
                    logger.info(f"main instance finished starting after about {waited:.0f} s")
                return True
            if attempt == polls:
                break
            if attempt == 0:
                logger.info(f"main instance is still starting; waiting up to {timeout:.0f} s before reading it")
            if self._wait(poll):
                return False
            waited += poll
        if timeout > 0:
            logger.warning(
                f"main instance still starting after {timeout:.0f} s; reading it anyway, "
                "it is read again when it reports that it runs"
            )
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
        """Keep the main-instance connection alive: connect, wait for its loss, wait a growing time, repeat.

        An unexpected exception of one round is logged (redacted) and the loop backs off and continues.
        """
        attempt = 0
        while not self._stop.is_set():
            try:
                self._ha_lost.clear()
                started = self._clocks.monotonic()
                if self.connect_main():
                    self._ha_lost.wait()
                    if self._stop.is_set():
                        break
                    if self._clocks.monotonic() - started >= self._backoff.stable_after:
                        attempt = 0
            except Exception as exc:
                logger.error(f"main instance connector round failed: {describe_error(exc)}")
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
            case CoreStarted():
                self._on_core_started()
            case BrokerConnected(satellite=name):
                self._on_broker_connected(name)
            case BrokerDisconnected(satellite=name):
                self._on_broker_disconnected(name)
            case MqttMessageReceived(satellite=name, message=message):
                self._on_message(name, message)
            case CleanupCandidates(satellite=name):
                self._on_cleanup_candidates(name)
            case SatelliteStatus(satellite=name, payload=payload, retained=retained):
                self._on_satellite_status(name, payload, retained)
            case RetryDue(kind=kind, satellite=name):
                self._on_retry(kind, name)
            case StatsDue():
                self._log_stats()
                self.schedule_stats()
            case Stop():
                self._on_stop()

    # -- statistics --

    def _log_stats(self) -> None:
        """Log the traffic counters of the elapsed interval (one line for the main instance, one per satellite)."""
        now = self._monotonic()
        seconds, self._stats_since = now - self._stats_since, now
        snapshot = self._traffic.take()
        logger.info(main_summary(snapshot, seconds, self._main_connected))
        for name, satellite in self._satellites.items():
            logger.info(satellite_summary(snapshot, name, seconds, satellite.link_connected))

    # -- retries --

    def _retry_delay(self, attempt: int) -> float:
        """Compute the wait before a retry.

        Args:
            attempt: Zero-based number of the retry.

        Returns:
            Seconds, from the back-off policy.
        """
        return backoff_delay(attempt, self._backoff, self._random)

    def _schedule_retries(self) -> None:
        """Schedule a retry for every satellite that needs reconciliation and for a failed registry reload."""
        if self._stopped:
            return
        if self._registries_dirty and self._main_connected and not self._registry_retry_scheduled:
            self._registry_retry_scheduled = True
            self._schedule(self._retry_delay(self._registry_attempt), RetryDue(RetryKind.registries))
            self._registry_attempt += 1
        for satellite in self._satellites.values():
            if not satellite.needs_reconcile:
                satellite.retry_attempt = 0
            elif satellite.link_connected and not satellite.retry_scheduled:
                satellite.retry_scheduled = True
                delay = self._retry_delay(satellite.retry_attempt)
                satellite.retry_attempt += 1
                self._schedule(delay, RetryDue(RetryKind.reconcile, satellite.config.satellite))

    def _on_retry(self, kind: RetryKind, name: str | None) -> None:
        """Handle a fired timer.

        Args:
            kind: What the timer is for.
            name: The satellite, None for the registries.
        """
        if kind is RetryKind.registries:
            self._registry_retry_scheduled = False
            if self._registries_dirty and self._main_connected:
                self._reload_registries()
            return
        satellite = self._satellites.get(name) if name is not None else None
        if satellite is None:
            return
        if kind is RetryKind.reconcile:
            satellite.retry_scheduled = False
            if satellite.needs_reconcile and satellite.link_connected:
                self._retry_reconcile(satellite)
        elif kind is RetryKind.cleanup:
            satellite.cleanup_timers = max(0, satellite.cleanup_timers - 1)
            if satellite.cleanup_timers == 0:
                self._close_cleanup(satellite)
        else:
            satellite.birth_deferred = False
            satellite.last_birth = self._monotonic()
            self._reconcile(satellite, full=True)

    def _retry_reconcile(self, satellite: _Satellite) -> None:
        """Repeat what a failed publish left open: the reconciliation, or just ``offline`` without a plan.

        Args:
            satellite: The satellite.
        """
        logger.info(f"satellite {satellite.config.satellite}: retrying the unconfirmed publishes")
        if satellite.plan is None:
            satellite.needs_reconcile = not self._publish(satellite, satellite.root.bridge_status, PAYLOAD_OFFLINE)
        else:
            self._reconcile(satellite, full=False)

    # -- main instance --

    def _on_ha_connected(self, data: MainInstanceData) -> None:
        """Take over a complete read of the main instance and reconcile every satellite (FR-11).

        Args:
            data: States, registries and temperature unit read after subscribing.
        """
        if not self._main.is_connected:
            logger.warning("result of a connection that is already lost ignored; waiting for the next connection")
            return
        self._main_connected = True
        self._unit = data.temperature_unit
        states = data.snapshots()
        previous = self._snapshots
        self._snapshots = {entity_id: states[entity_id] for entity_id in sorted(self._granted) if entity_id in states}
        self._read_complete = data.running
        if not data.running:
            # Keep what was known before the restart of the main instance instead of showing it as unavailable.
            for entity_id in sorted(self._granted - self._snapshots.keys()):
                if entity_id in previous:
                    self._snapshots[entity_id] = previous[entity_id]
        self._last_available.update(
            {entity_id: snapshot for entity_id, snapshot in self._snapshots.items() if is_available(snapshot)}
        )
        for entity_id in sorted(self._granted - self._snapshots.keys()):
            logger.warning(f"granted entity {entity_id} does not exist on the main instance; shown as unavailable")
        for change in self._buffered.values():
            self._apply_change(change)
        self._buffered.clear()
        self._registries = data.registries
        self._registries_dirty = False
        self._registry_attempt = 0
        self._warn_unmatched_label(data.registries)
        self._merge_guards(
            classify_guards(
                self._granted, self._discovery_view(), data.registries, self._config.global_config.guarded_label
            )
        )
        self._for_each(lambda satellite: self._replan(satellite, full=True), "planning")
        self._for_each(self._ensure_subscribed, "subscribing")
        logger.info(f"main instance connected: {len(self._snapshots)} of {len(self._granted)} granted entities found")
        if not data.running:
            logger.warning("main instance was still starting when it was read; reading it again once it has started")
            if self._core_started_seen:
                self._core_started_seen = False
                self._on_core_started()
        if self._registry_reload_pending:
            self._registry_reload_pending = False
            self._reload_registries()

    def _on_ha_disconnected(self, reason: str) -> None:
        """React to the loss of the main instance: ``offline`` on every satellite (US-004).

        Args:
            reason: Redacted reason.
        """
        was_connected = self._main_connected
        self._main_connected = False
        self._core_started_seen = False
        self._buffered.clear()
        if not was_connected:
            return
        logger.warning(f"main instance connection lost ({reason}); bridge status offline on all satellites")
        self._for_each(lambda s: self._publish(s, s.root.bridge_status, PAYLOAD_OFFLINE), "publishing offline")

    def _discovery_view(self) -> Mapping[str, EntitySnapshot]:
        """Snapshots for discovery and guard purposes: the last AVAILABLE one wins over the current (M8).

        Home Assistant clears the attributes of an unavailable entity; a config built from them would degrade the
        satellite entity and flap on every blip. Command decisions use the current snapshots instead.

        Returns:
            Snapshots by entity id.
        """
        return {**self._snapshots, **self._last_available}

    def _merge_guards(self, new: Mapping[str, GuardReason | None]) -> None:
        """Merge a fresh guard classification; a guard that was set is kept until restart (the label only tightens).

        Args:
            new: Classification from the latest registries.
        """
        for entity_id, reason in new.items():
            if reason is not None or entity_id not in self._guards:
                self._guards[entity_id] = reason

    def _warn_unmatched_label(self, registries: Registries) -> None:
        """Warn if the configured guarded label matches no label of the main instance (nothing would be guarded).

        Args:
            registries: The registries just read.
        """
        label = self._config.global_config.guarded_label
        if label is None or any(label in (item.label_id, item.name) for item in registries.labels):
            return
        folded = label.casefold()
        hint = (
            " (a label that differs only in case exists)"
            if any(folded in (item.label_id.casefold(), item.name.casefold()) for item in registries.labels)
            else ""
        )
        logger.warning(
            f"guarded label {label!r} matches no label of the main instance{hint}; no entity is guarded by it"
        )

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
        if is_available(new_state):
            self._last_available[entity_id] = new_state
        return True

    def _on_state_changed(self, change: StateChange) -> None:
        """Handle a state change of the main instance (FR-1: only granted entities are looked at).

        A first snapshot or a changed device class re-classifies the entity BEFORE anything is published (FR-20).

        Args:
            change: The change.
        """
        entity_id = change.entity_id
        if entity_id not in self._granted:
            return
        if not self._main_connected:
            self._buffered[entity_id] = change
            return
        previous = self._snapshots.get(entity_id)
        if not self._apply_change(change):
            return
        current = self._snapshots.get(entity_id)
        logger.debug(
            f"state of {entity_id}: {'-' if previous is None else render_text(previous.state)} -> "
            f"{'-' if current is None else render_text(current.state)}"
        )
        if current is not None and (previous is None or previous.device_class != current.device_class):
            self._reclassify((entity_id,))
        self._for_each(lambda satellite: self._publish_entity(satellite, entity_id), "publishing a state")

    def _on_core_started(self) -> None:
        """Read the main instance again if it was read while it was still starting, and reconcile every satellite.

        Without a connection the event is remembered and acted on when the read arrives.
        """
        if not self._main_connected:
            self._core_started_seen = True
            return
        if self._read_complete:
            return
        try:
            if not self._main.core_running():
                logger.debug("core configuration change of the main instance received; it is still starting")
                return
            logger.info("main instance finished starting; reading it again")
            data = self._main.load()
        except MainLinkError as exc:
            delay = self._options.startup_poll_seconds
            logger.warning(f"main instance could not be read again ({describe_error(exc)}); retrying in {delay:.0f} s")
            self._schedule(delay, CoreStarted())
            return
        self._on_ha_connected(data)

    def _on_registry_changed(self) -> None:
        """Reload the registries and rebuild the affected plans (FR-21); remember it if the main instance is down."""
        with self._pending_lock:
            self._registry_event_queued = False
        self._traffic.add(Metric.registry_events)
        logger.debug("registry change of the main instance received")
        if not self._main_connected:
            self._registry_reload_pending = True
            return
        self._reload_registries()

    def _reload_registries(self) -> None:
        """Read the registries and re-classify; on a failure fail closed and retry with back-off.

        While the reload is outstanding the guard classification may be out of date, so EVERY command is rejected
        (reason ``action_not_allowed``, detail :data:`GUARDS_STALE_DETAIL`) until a reload succeeded. Display and
        state publishing continue. This is stricter than rejecting only the grants without an explicit action list,
        and simpler to audit.
        """
        self._traffic.add(Metric.registry_reloads)
        try:
            registries = self._main.load_registries()
        except MainLinkError as exc:
            self._registries_dirty = True
            logger.warning(
                f"registries could not be reloaded ({describe_error(exc)}); all commands are rejected until a "
                "reload succeeds, retrying"
            )
            return
        self._registries_dirty = False
        self._registry_attempt = 0
        logger.debug(
            f"registries reloaded: {len(registries.entities)} entities, {len(registries.devices)} devices, "
            f"{len(registries.areas)} areas, {len(registries.labels)} labels"
        )
        before = self._registries.area_refs(self._granted)
        self._registries = registries
        self._warn_unmatched_label(registries)
        after = registries.area_refs(self._granted)
        moved = frozenset(entity_id for entity_id in self._granted if before.get(entity_id) != after.get(entity_id))
        self._reclassify(self._granted, moved=moved)

    def _reclassify(self, entity_ids: Iterable[str], moved: frozenset[str] = frozenset()) -> None:
        """Re-classify entities and rebuild the plans of the satellites whose grants changed (FR-20, FR-21).

        Args:
            entity_ids: The granted entities to classify.
            moved: Granted entities whose area (id or name) changed; their satellites are re-planned as well.
        """
        before = dict(self._guards)
        self._merge_guards(
            classify_guards(
                entity_ids, self._discovery_view(), self._registries, self._config.global_config.guarded_label
            )
        )
        changed = frozenset(entity_id for entity_id, reason in self._guards.items() if before.get(entity_id) != reason)
        for entity_id in sorted(changed):
            logger.info(f"guard classification of {entity_id}: {before.get(entity_id)} -> {self._guards[entity_id]}")

        def update(satellite: _Satellite) -> None:
            """Rebuild one satellite's plan if a changed entity is part of it.

            Args:
                satellite: The satellite.
            """
            old_plan = satellite.plan
            if old_plan is None or (changed | moved).isdisjoint(old_plan.main_entity_ids):
                return
            self._replan(satellite, full=False)
            self._report_tightening(satellite, old_plan, changed, before)

        self._for_each(update, "applying a guard change")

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
            The plan, or None (logged at ERROR with the reason) if the mapping cannot be built.
        """
        context = PlanContext(
            satellite=satellite.config.satellite,
            root=satellite.root,
            global_config=self._config.global_config,
            temperature_unit=self._unit,
            bridge_version=__version__,
            entity_areas=self._registries.area_refs(self._granted),
        )
        try:
            return build_plan(satellite.config, context, self._guards)
        except (ValueError, NotImplementedError) as exc:
            logger.error(f"satellite {satellite.config.satellite}: plan cannot be built: {describe_error(exc)}")
            return None

    def _replan(self, satellite: _Satellite, *, full: bool) -> None:
        """Rebuild the plan; remove obsolete topics BEFORE publishing the new configs, then reconcile.

        If the new plan cannot be built the OLD one is dropped: the satellite goes ``offline`` and its commands are
        rejected (no stale plan).

        Args:
            satellite: The satellite.
            full: Whether to republish everything (reconnect) or only what changed (guard change).
        """
        new_plan = self._build_plan(satellite)
        old_plan = satellite.plan
        satellite.plan = new_plan
        satellite.discovery_inputs.clear()
        if new_plan is None:
            if old_plan is not None:
                logger.error(f"satellite {satellite.config.satellite}: offline and commands rejected, no valid plan")
            if satellite.link_connected:
                satellite.needs_reconcile = not self._publish(satellite, satellite.root.bridge_status, PAYLOAD_OFFLINE)
            return
        if full or old_plan is None:
            self._log_plan(new_plan)
        if not satellite.link_connected:
            return
        if old_plan is not None:
            obsolete = (old_plan.expected_discovery_topics - new_plan.expected_discovery_topics) | (
                old_plan.expected_state_topics - new_plan.expected_state_topics
            )
            for topic in sorted(obsolete):
                self._publish(satellite, topic, "")
        self._reconcile(satellite, full=full)

    @staticmethod
    def _log_plan(plan: SatellitePlan) -> None:
        """Log the size of a plan: grants, satellite entities and how many grants are guarded or display-only.

        Args:
            plan: The plan.
        """
        entities = sum(len(grant_plan.entities) for grant_plan in plan.grants)
        guarded = sum(1 for grant_plan in plan.grants if grant_plan.guard is not None)
        display_only = sum(1 for grant_plan in plan.grants if not grant_plan.effective)
        logger.info(
            f"satellite {plan.satellite}: plan with {len(plan.grants)} grant(s), {entities} satellite entities, "
            f"{guarded} guarded, {display_only} without actions"
        )

    def _ensure_subscribed(self, satellite: _Satellite) -> None:
        """Subscribe the filters of a satellite that has a plan (once); retained leftovers then arrive for clean-up.

        Args:
            satellite: The satellite.
        """
        if satellite.subscribed or satellite.plan is None:
            return
        root = satellite.root
        filters = [root.filter_commands, root.filter_satellite_status]
        if satellite.config.presence is not None:
            filters.append(root.filter_presence)
        for topic_filter in filters:
            satellite.link.subscribe(topic_filter)
        satellite.subscribed = True
        logger.info(f"satellite {satellite.config.satellite}: subscribed to {', '.join(filters)}")
        self._open_cleanup(satellite)

    @staticmethod
    def _cleanup_filters(satellite: _Satellite) -> tuple[str, str]:
        """Return the filters that deliver retained leftovers (and, while subscribed, the echo of own publishes).

        Args:
            satellite: The satellite.

        Returns:
            The discovery and the state filter.
        """
        return satellite.root.filter_discovery, satellite.root.filter_state

    def _open_cleanup(self, satellite: _Satellite) -> None:
        """Subscribe the clean-up filters (if not yet) and (re)start the window that unsubscribes them again.

        Args:
            satellite: The satellite.
        """
        window = self._options.cleanup_window_seconds
        if not satellite.cleanup_open:
            filters = self._cleanup_filters(satellite)
            for topic_filter in filters:
                satellite.link.subscribe(topic_filter)
            satellite.cleanup_open = True
            logger.info(
                f"satellite {satellite.config.satellite}: clean-up window open for {window:g} s ({', '.join(filters)})"
            )
        satellite.cleanup_timers += 1
        self._schedule(window, RetryDue(RetryKind.cleanup, satellite.config.satellite))

    def _close_cleanup(self, satellite: _Satellite) -> None:
        """Unsubscribe the clean-up filters; the next broker connect opens the window again.

        Args:
            satellite: The satellite.
        """
        if not satellite.cleanup_open:
            return
        filters = self._cleanup_filters(satellite)
        for topic_filter in filters:
            satellite.link.unsubscribe(topic_filter)
        satellite.cleanup_open = False
        logger.info(
            f"satellite {satellite.config.satellite}: clean-up window closed, unsubscribed {', '.join(filters)}"
        )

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
        name = satellite.config.satellite
        if payload and satellite.published.get(topic) == payload:
            satellite.unchanged += 1
            self._traffic.add(Metric.unchanged, name)
            return True
        if not satellite.link_connected:
            return False
        if not satellite.link.publish_retained(topic, payload):
            logger.warning(f"satellite {name}: publish to {render_text(topic)} not confirmed")
            satellite.unconfirmed += 1
            self._traffic.add(Metric.unconfirmed, name)
            satellite.needs_reconcile = True
            return False
        satellite.sent += 1
        self._traffic.add(Metric.published, name)
        if payload:
            logger.debug(f"satellite {name}: published {render_text(topic)} ({len(payload.encode())} bytes)")
            logger.trace(f"satellite {name}: payload of {render_text(topic)}: {render_text(payload)}")
        else:
            logger.debug(f"satellite {name}: deleted retained {render_text(topic)}")
        if payload:
            satellite.published[topic] = payload
        else:
            satellite.published.pop(topic, None)
        return True

    def _publish_grant(self, satellite: _Satellite, grant_plan: GrantPlan, *, force: bool) -> None:
        """Publish the discovery configs and state messages of one grant.

        Args:
            satellite: The satellite.
            grant_plan: The grant.
            force: Whether to forget the payload cache of these topics first (they were deleted on the broker).
        """
        entity_id = grant_plan.main_entity_id
        current = None if entity_id is None else self._snapshots.get(entity_id)
        discovery = current if entity_id is None else self._last_available.get(entity_id, current)
        grant_id = grant_plan.grant_id
        key = discovery_input(discovery)
        cached = satellite.discovery_inputs.pop(grant_id, None)
        unchanged = not force and cached is not None and cached[0] is grant_plan and cached[1] == key
        discovery_messages = () if unchanged else grant_discovery_messages(grant_plan, discovery)
        confirmed = True
        for message in (*discovery_messages, *grant_state_messages(grant_plan, current)):
            if force:
                satellite.published.pop(message.topic, None)
            confirmed = self._publish(satellite, message.topic, message.payload) and confirmed
        if confirmed:
            satellite.discovery_inputs[grant_id] = (grant_plan, key)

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
        for grant_plan in plan.grants_for_entity(entity_id):
            self._publish_grant(satellite, grant_plan, force=False)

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
        satellite.discovery_inputs.clear()
        if full:
            satellite.published.clear()
        started = self._monotonic()
        before = (satellite.sent, satellite.unchanged, satellite.unconfirmed)
        complete = True
        discovery = 0
        for message in plan.discovery_messages(self._discovery_view()):
            discovery += 1
            complete = self._publish(satellite, message.topic, message.payload) and complete
        states = 0
        for message in plan.state_messages(self._snapshots):
            states += 1
            complete = self._publish(satellite, message.topic, message.payload) and complete
        sent, unchanged, unconfirmed = (
            satellite.sent - before[0],
            satellite.unchanged - before[1],
            satellite.unconfirmed - before[2],
        )
        satellite.needs_reconcile = not complete
        status_topic = satellite.root.bridge_status
        if self._main_connected and complete:
            self._publish(satellite, status_topic, PAYLOAD_ONLINE)
        else:
            self._publish(satellite, status_topic, PAYLOAD_OFFLINE)
        logger.info(
            f"satellite {satellite.config.satellite}: reconciled ({'complete' if complete else 'incomplete'}), "
            f"bridge {'online' if self._main_connected and complete else 'offline'}; {discovery} discovery and "
            f"{states} state message(s): {sent} published, {unchanged} unchanged, {unconfirmed} unconfirmed, "
            f"in {self._monotonic() - started:.1f} s"
        )

    # -- brokers --

    def _on_broker_connected(self, name: str) -> None:
        """Reconcile a satellite after its broker connection was (re-)established (US-004).

        Without a plan (main instance not read yet, or the mapping failed) only ``offline`` is published.

        Args:
            name: Satellite name.
        """
        satellite = self._satellites.get(name)
        if satellite is None:
            return
        satellite.link_connected = True
        logger.info(f"satellite {name}: broker {self._broker_address(satellite)} connected")
        if satellite.plan is None:
            satellite.published.clear()
            satellite.needs_reconcile = not self._publish(satellite, satellite.root.bridge_status, PAYLOAD_OFFLINE)
            return
        self._reconcile(satellite, full=True)
        if satellite.subscribed:
            self._open_cleanup(satellite)

    @staticmethod
    def _broker_address(satellite: _Satellite) -> str:
        """Render the broker address of a satellite for a log line.

        Args:
            satellite: The satellite.

        Returns:
            ``host:port`` plus the TLS flag.
        """
        broker = satellite.config.broker
        return f"{broker.host}:{broker.port} (TLS {'on' if broker.tls else 'off'})"

    def _on_broker_disconnected(self, name: str) -> None:
        """Note that a satellite broker is down; the other satellites are not affected.

        Args:
            name: Satellite name.
        """
        satellite = self._satellites.get(name)
        if satellite is None:
            return
        satellite.link_connected = False
        logger.warning(f"satellite {name}: broker {self._broker_address(satellite)} connection lost")

    def _on_satellite_status(self, name: str, payload: bytes, retained: bool) -> None:
        """React to the satellite's birth message by publishing everything again (US-009), debounced.

        The first birth message is served immediately. Further ones within the debounce interval are coalesced into
        one reconciliation at the end of the interval, so a satellite cannot make the worker republish in a loop.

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
        now = self._monotonic()
        last = satellite.last_birth
        interval = self._options.birth_debounce_seconds
        if last is None or now - last >= interval:
            satellite.last_birth = now
            logger.info(f"satellite {name}: reported in again, republishing discovery and states")
            self._reconcile(satellite, full=True)
        elif not satellite.birth_deferred:
            satellite.birth_deferred = True
            logger.info(f"satellite {name}: reported in again too soon, republishing in {last + interval - now:.1f} s")
            self._schedule(last + interval - now, RetryDue(RetryKind.birth, name))
        else:
            logger.debug(f"satellite {name}: birth message coalesced")

    def _on_message(self, name: str, message: BrokerMessage) -> None:
        """Route a broker message: presence or command (retained discovery/state topics arrive as candidates).

        Args:
            name: Satellite name whose link delivered the message.
            message: The message.
        """
        satellite = self._satellites.get(name)
        if satellite is None:
            return
        route = "presence" if message.topic.startswith(f"{satellite.root.root}/{PRESENCE_SEGMENT}/") else "command"
        logger.debug(
            f"satellite {name}: message on {render_text(message.topic)} ({len(message.payload)} bytes"
            f"{', retained' if message.retained else ''}) -> {route}"
        )
        if route == "presence":
            self._on_presence(satellite, message)
        else:
            logger.trace(
                f"satellite {name}: command payload on {render_text(message.topic)}: {render_payload(message.payload)}"
            )
            self._on_command(satellite, message)

    def _on_cleanup_candidates(self, name: str) -> None:
        """Check every collected retained topic of a satellite against its plan.

        Args:
            name: Satellite name.
        """
        topics = self._take_candidates(name)
        satellite = self._satellites.get(name)
        if satellite is None or not topics:
            return
        logger.debug(f"satellite {name}: checking {len(topics)} retained topic(s) for clean-up")
        for topic in sorted(topics):
            self._cleanup(satellite, topic)

    def _cleanup(self, satellite: _Satellite, topic: str) -> None:
        """Delete a retained discovery or state topic that no grant expects (US-009, FR-9).

        Only retained, non-empty messages become candidates: the bridge's own live echoes and the echo of a deletion
        never lead to another publish, so there is no loop. Expected topics are never touched. When the deleted
        discovery topic belongs to an entity the plan has under another component (a component change), that
        entity's current config and state are published again, because the deletion removes the entity in the
        satellite.

        Args:
            satellite: The satellite.
            topic: A retained, non-empty topic below ``discovery/`` or ``state/``.
        """
        plan = satellite.plan
        if plan is None:
            return
        is_discovery = topic.startswith(satellite.root.discovery_prefix + "/")
        expected = plan.expected_discovery_topics if is_discovery else plan.expected_state_topics
        if topic in expected:
            return
        logger.info(f"satellite {satellite.config.satellite}: deleting revoked retained topic {render_text(topic)}")
        if not self._publish(satellite, topic, "") or not is_discovery:
            return
        parsed = satellite.root.parse_discovery_config(topic)
        if parsed is None:
            return
        for grant_plan in plan.grants:
            if any(entity.object_id == parsed.object_id for entity in grant_plan.entities):
                logger.info(
                    f"satellite {satellite.config.satellite}: component changed, republishing {parsed.object_id}"
                )
                self._publish_grant(satellite, grant_plan, force=True)

    # -- commands --

    def _on_command(self, satellite: _Satellite, message: BrokerMessage) -> None:
        """Decide a command message, call the service if it is accepted, and log the outcome (US-014, FR-16).

        A retained message is a stale command replayed by the broker and is never executed. While the main instance
        is unreachable a valid command is logged as ``failed`` and dropped, never queued. Without a plan, or while
        the guard classification is outdated, every command is rejected. EVERY command is decided and recorded; only
        the WARNING line of a rejection is rate-limited (see :meth:`_log_decision`).

        Args:
            satellite: The satellite whose link delivered the message.
            message: The message.
        """
        plan = satellite.plan
        now = self._clocks.now()
        decision: CommandDecision
        if plan is None:
            decision = self._blanket_rejection(
                satellite.config.satellite, None, message, RejectionReason.unknown_topic, NO_PLAN_DETAIL
            )
        elif message.retained:
            decision = self._blanket_rejection(
                plan.satellite,
                plan.root.parse_command(message.topic),
                message,
                RejectionReason.invalid_payload,
                RETAINED_COMMAND_DETAIL,
            )
        elif self._registries_dirty:
            decision = self._blanket_rejection(
                plan.satellite,
                plan.root.parse_command(message.topic),
                message,
                RejectionReason.action_not_allowed,
                GUARDS_STALE_DETAIL,
            )
        else:
            decision = decide(plan, message.topic, message.payload, self._snapshots)
            if self._main_connected:
                decision = apply_rate_limit(decision, plan, self._limiter, self._clocks.monotonic())
        if isinstance(decision, Rejection):
            self._log_decision(satellite, log_record(decision, now))
        elif not self._main_connected:
            self._log_decision(
                satellite, log_record(decision, now, Result.failed).model_copy(update={"detail": MAIN_DOWN_DETAIL})
            )
        else:
            self._execute(decision, now, satellite)

    @staticmethod
    def _blanket_rejection(
        satellite: str, parsed: CommandTopic | None, message: BrokerMessage, reason: RejectionReason, detail: str
    ) -> Rejection:
        """Build the rejection of a command that is refused without looking at its content.

        Args:
            satellite: Satellite name.
            parsed: The parsed command topic, or None if the topic is not a command topic.
            message: The message.
            reason: The reason from the fixed set.
            detail: Fixed description.

        Returns:
            The rejection.
        """
        return Rejection(
            satellite=satellite,
            grant_id=None if parsed is None else parsed.grant_id,
            reason=reason,
            detail=detail,
            actions=(),
            value=render_payload(message.payload),
        )

    def _log_decision(self, satellite: _Satellite, record: CommandLogRecord) -> None:
        """Log a command record; the WARNING line of a rejection is rate-limited per satellite (US-014 trade-off).

        Every command is decided and every record is written, but past the allowance of
        ``RunnerOptions.reject_log_burst`` lines (refilling at ``reject_log_per_second``) a rejection is written at
        DEBUG only, and the next WARNING line is preceded by a summary of how many were suppressed. At a log level
        above DEBUG a suppressed rejection therefore leaves no record; this bounds the log volume a flooding
        satellite can cause.

        Args:
            satellite: The satellite.
            record: The record.
        """
        metric = {
            Result.executed: Metric.commands_executed,
            Result.rejected: Metric.commands_rejected,
            Result.failed: Metric.commands_failed,
        }[record.result]
        self._traffic.add(metric, satellite.config.satellite)
        if record.result is not Result.rejected:
            log_command(record)
            return
        allowed, suppressed = satellite.reject_budget.allow()
        if not allowed:
            log_command(record, rejected_level="DEBUG")
            return
        if suppressed:
            self._log_suppressed(satellite, suppressed)
        log_command(record)

    @staticmethod
    def _log_suppressed(satellite: _Satellite, count: int) -> None:
        """Summarise suppressed rejection lines.

        Args:
            satellite: The satellite.
            count: How many WARNING lines were written at DEBUG level instead.
        """
        logger.warning(
            f"satellite {satellite.config.satellite}: {count} rejected command(s) not logged at WARNING "
            "(rate limit); the full records are at DEBUG level"
        )

    def _execute(self, decision: Accepted, now: datetime, satellite: _Satellite) -> None:
        """Call the service of an accepted command and log ``executed`` or ``failed``.

        Args:
            decision: The accepted command.
            now: Time for the log record.
            satellite: The satellite the command came from.
        """
        self._traffic.add(Metric.service_calls)
        try:
            self._main.call_service(decision.call)
        except MainLinkError as exc:
            self._traffic.add(Metric.service_calls_failed)
            logger.warning(f"service {decision.call.domain}.{decision.call.service} failed: {describe_error(exc)}")
            record = log_record(decision, now, Result.failed).model_copy(update={"detail": SERVICE_FAILED_DETAIL})
        else:
            record = log_record(decision, now, Result.executed)
        self._log_decision(satellite, record)

    # -- presence --

    def _on_presence(self, satellite: _Satellite, message: BrokerMessage) -> None:
        """Decide a presence message and forward an accepted position to the main instance.

        A position is forwarded at once or dropped, never queued: while the main instance is unreachable it is
        discarded, and the next position of the phone replaces it anyway. No log line contains a coordinate.

        Args:
            satellite: The satellite whose link delivered the message.
            message: The message.
        """
        name = satellite.config.satellite
        decision: PresenceDecision = decide_presence(
            satellite.config,
            satellite.root,
            self._config.global_config,
            message.topic,
            message.payload,
            message.retained,
        )
        presence = satellite.config.presence
        if isinstance(decision, PresenceAccepted) and presence is not None and self._main_connected:
            limit = presence.rate_limit
            key = (name, decision.tracker_id)
            if not self._presence_limiter.allow(key, limit.count, limit.seconds, self._clocks.monotonic()):
                decision = rejection(decision.tracker_id, PresenceReason.rate_limited)
        if isinstance(decision, PresenceRejection):
            self._traffic.add(Metric.presence_rejected, name)
            self._log_presence_rejection(satellite, decision)
            return
        if not self._main_connected:
            self._traffic.add(Metric.presence_failed, name)
            logger.warning(f"satellite {name}: presence {decision.tracker_id} dropped: {MAIN_DOWN_DETAIL}")
            return
        self._traffic.add(Metric.service_calls)
        try:
            self._main.call_service(decision.call)
        except MainLinkError as exc:
            self._traffic.add(Metric.service_calls_failed)
            self._traffic.add(Metric.presence_failed, name)
            logger.warning(f"satellite {name}: presence {decision.tracker_id} failed: {describe_error(exc)}")
            return
        self._traffic.add(Metric.presence_forwarded, name)
        logger.debug(f"satellite {name}: presence {decision.tracker_id} forwarded")

    def _log_presence_rejection(self, satellite: _Satellite, decision: PresenceRejection) -> None:
        """Log a discarded presence message; the WARNING line shares the satellite's rejection allowance.

        Args:
            satellite: The satellite.
            decision: The rejection.
        """
        tracker = "-" if decision.tracker_id is None else decision.tracker_id
        text = (
            f"satellite {satellite.config.satellite}: presence {tracker} rejected: "
            f"{decision.reason.value} ({decision.detail})"
        )
        allowed, suppressed = satellite.reject_budget.allow()
        if not allowed:
            logger.debug(text)
            return
        if suppressed:
            self._log_suppressed(satellite, suppressed)
        logger.warning(text)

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

    @staticmethod
    def _publish_offline_now(satellite: _Satellite) -> bool:
        """Publish ``offline`` on the status topic of a satellite, bypassing the cache.

        Args:
            satellite: The satellite.

        Returns:
            True if the broker confirmed it; a failure of the link counts as not confirmed.
        """
        try:
            return satellite.link.publish_retained(satellite.root.bridge_status, PAYLOAD_OFFLINE)
        except Exception as exc:
            logger.warning(f"satellite {satellite.config.satellite}: offline publish failed: {describe_error(exc)}")
            return False

    def _on_stop(self) -> None:
        """Publish ``offline`` everywhere, stop the links, close the main instance, end the loop.

        Every satellite gets one attempt first; only unconfirmed ones are retried (up to
        ``RunnerOptions.offline_attempts``) while the shutdown budget lasts. The library offers no public way to end
        a connection uncleanly, so a link whose ``offline`` stays unconfirmed is still stopped and an ERROR says the
        retained status may be stale (a clean disconnect discards the last will).
        """
        self._timers.cancel_all()
        deadline = self._monotonic() + self._options.shutdown_budget_seconds
        started = [satellite for satellite in self._satellites.values() if satellite.started]
        unconfirmed = [satellite for satellite in started if not self._publish_offline_now(satellite)]
        attempts = 1
        while attempts < self._options.offline_attempts and self._monotonic() < deadline:
            unconfirmed = [satellite for satellite in unconfirmed if satellite.link.is_connected]
            if not unconfirmed:
                break
            unconfirmed = [satellite for satellite in unconfirmed if not self._publish_offline_now(satellite)]
            attempts += 1
        for satellite in unconfirmed:
            if satellite.link.is_connected:
                logger.error(
                    f"satellite {satellite.config.satellite}: offline could not be confirmed; the retained bridge "
                    "status may be stale"
                )
        for satellite in started:
            self._guarded(satellite.link.stop)
        for satellite in self._satellites.values():
            suppressed = satellite.reject_budget.take_suppressed()
            if suppressed:
                self._log_suppressed(satellite, suppressed)
        self._guarded(self._main.close)
        if self._options.stats_interval_seconds > 0:
            self._log_stats()
        self._stopped = True
        logger.info("bridge stopped")
