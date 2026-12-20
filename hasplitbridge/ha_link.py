"""Adapter from :class:`hasplitbridge.ports.MainInstancePort` to ``somestuff-hassstuff`` (public API only).

The library is synchronous, has no auto-reconnect and runs event callbacks on its reader thread. This adapter
validates everything it receives into this project's frozen models at the boundary and hands events to the handlers
(which only enqueue). Registry entries that fail validation make a read fail (fail closed: a missed label could
loosen a guard), whereas a malformed STATE is dropped with a warning.

:func:`read_main_instance` is the read-only entry point for commands that only look at the main instance.
"""

import time
from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Mapping

from loguru import logger
from pydantic import BaseModel
from pydantic import ValidationError
from somestuff.hassstuff.client import HassConfig
from somestuff.hassstuff.client import HassError
from somestuff.hassstuff.client import HassWebSocket
from somestuff.hassstuff.client import JsonObject
from somestuff.hassstuff.client import JsonValue as LibJsonValue

from hasplitbridge.commands import ServiceCall
from hasplitbridge.commands import render_text
from hasplitbridge.grants import JsonValue
from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.hamodel import TemperatureUnit
from hasplitbridge.ports import MainInstancePort
from hasplitbridge.ports import MainLinkError
from hasplitbridge.ports import MainLinkHandlers
from hasplitbridge.ports import StateChange
from hasplitbridge.registry import AreaRegistryItem
from hasplitbridge.registry import DeviceRegistryItem
from hasplitbridge.registry import EntityRegistryItem
from hasplitbridge.registry import LabelRegistryItem
from hasplitbridge.registry import MainInstanceData
from hasplitbridge.registry import Registries
from hasplitbridge.settings import HaCredentials
from hasplitbridge.settings import Settings
from hasplitbridge.settings import display_url

type ClientFactory = Callable[[HassConfig, Callable[[BaseException | None], None]], HassWebSocket]
"""Creates the WebSocket client from its configuration and the disconnect hook."""

type LinkFactory = Callable[[HaCredentials], MainInstancePort]
"""Creates a main-instance port from credentials."""

EVENT_STATE_CHANGED = "state_changed"
"""Event type of a state change."""

EVENT_CORE_CONFIG_UPDATED = "core_config_updated"
"""Event type fired when the core configuration changes and right after the run state becomes ``RUNNING``.

``homeassistant_started`` is refused for users without administrator rights.
"""

CORE_STATE_RUNNING = "RUNNING"
"""Value of ``state`` in the core configuration once the start-up is finished."""

REGISTRY_EVENT_TYPES: tuple[str, ...] = (
    "entity_registry_updated",
    "device_registry_updated",
    "label_registry_updated",
    "area_registry_updated",
)
"""Events after which the guard classification or the area of an entity may change."""


def _plain(value: JsonValue) -> LibJsonValue:
    """Turn an immutable JSON-like value into the mutable one the library serialises.

    Args:
        value: A value of the validated service data.

    Returns:
        Dicts for mappings, lists for tuples, scalars unchanged.
    """
    if isinstance(value, Mapping):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_plain(item) for item in value]
    return value


class HaLink:
    """The WebSocket connection to the main instance behind :class:`MainInstancePort`."""

    def __init__(
        self,
        credentials: HaCredentials,
        *,
        client_factory: ClientFactory = HassWebSocket,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        """Create the link; nothing connects before :meth:`connect`.

        Args:
            credentials: URL, token, TLS verification and timeout.
            client_factory: Creates the library client (tests may substitute it).
            monotonic: Monotonic seconds for the duration of a read.
        """
        self._token = credentials.token.get_secret_value()
        self._url = display_url(credentials.url)
        self._monotonic = monotonic
        self._config = HassConfig(
            url=credentials.url,
            token=self._token,
            verify_tls=credentials.verify_tls,
            timeout=credentials.timeout,
        )
        self._client = client_factory(self._config, self._on_disconnect)
        self._handlers: MainLinkHandlers | None = None

    def _redact(self, text: str) -> str:
        """Remove the token from a text.

        Args:
            text: Any text.

        Returns:
            The text with the token replaced by ``***``.
        """
        return text.replace(self._token, "***") if self._token else text

    def _error(self, exc: BaseException) -> MainLinkError:
        """Wrap a library or validation error into a :class:`MainLinkError` without credentials.

        Args:
            exc: The error.

        Returns:
            The error to raise.
        """
        return MainLinkError(self._redact(f"{type(exc).__name__}: {exc}"))

    def set_handlers(self, handlers: MainLinkHandlers) -> None:
        """Install the callbacks.

        Args:
            handlers: The callbacks.
        """
        self._handlers = handlers

    @property
    def is_connected(self) -> bool:
        """Whether an authenticated connection is usable.

        Returns:
            True while connected.
        """
        return self._client.is_connected

    def connect(self) -> None:
        """Open and authenticate the connection (again after a loss; the same client object is reused).

        Raises:
            MainLinkError: If connecting or authenticating fails.
        """
        logger.info(f"connecting to main instance {self._url}")
        try:
            self._client.connect()
        except HassError as exc:
            raise self._error(exc) from exc
        logger.info(f"main instance {self._url}: connected and authenticated")

    def close(self) -> None:
        """Close the connection; idempotent."""
        try:
            self._client.close()
        except HassError as exc:
            logger.warning(f"closing the main instance connection failed: {self._error(exc)}")

    def _on_disconnect(self, cause: BaseException | None) -> None:
        """Library hook (reader thread): report an unexpected end of the connection.

        Args:
            cause: The exception that ended the connection.
        """
        if self._handlers is not None:
            reason = "closed" if cause is None else self._redact(type(cause).__name__)
            self._handlers.on_disconnected(reason)

    def subscribe(self) -> None:
        """Subscribe to state changes and to the registry events of this connection.

        Raises:
            MainLinkError: If a subscription fails.
        """
        try:
            self._client.subscribe_events(self._on_state_event, EVENT_STATE_CHANGED)
            for event_type in REGISTRY_EVENT_TYPES:
                self._client.subscribe_events(self._on_registry_event, event_type)
            self._client.subscribe_events(self._on_core_started_event, EVENT_CORE_CONFIG_UPDATED)
        except HassError as exc:
            raise self._error(exc) from exc
        events = (EVENT_STATE_CHANGED, *REGISTRY_EVENT_TYPES, EVENT_CORE_CONFIG_UPDATED)
        logger.debug(f"main instance: subscribed to {', '.join(events)}")

    def _on_core_started_event(self, event: JsonObject) -> None:
        """Library callback (reader thread): the core configuration changed, the start-up may be finished.

        Args:
            event: The event object (unused).
        """
        del event
        if self._handlers is not None:
            self._handlers.on_core_started()

    @staticmethod
    def _is_running(configuration: JsonObject) -> bool:
        """Read the run state from the core configuration.

        Args:
            configuration: Result of ``get_config``.

        Returns:
            False while the reported state is not ``RUNNING``; True if it is, or if none is reported.
        """
        state = configuration.get("state")
        return not isinstance(state, str) or state == CORE_STATE_RUNNING

    def core_running(self) -> bool:
        """Ask whether the main instance has finished starting.

        Returns:
            True if it runs (or does not report a run state), False while it is still starting.

        Raises:
            MainLinkError: If the request fails.
        """
        try:
            return self._is_running(self._client.get_config())
        except HassError as exc:
            raise self._error(exc) from exc

    def _on_state_event(self, event: JsonObject) -> None:
        """Library callback (reader thread): validate a ``state_changed`` event and pass it on.

        Args:
            event: The event object.
        """
        handlers = self._handlers
        if handlers is None:
            return
        handlers.on_state_event()
        data = event.get("data")
        if not isinstance(data, dict):
            return
        entity_id = data.get("entity_id")
        if not isinstance(entity_id, str) or not handlers.wants_entity(entity_id):
            return
        new_state = data.get("new_state")
        if new_state is None:
            handlers.on_state_changed(StateChange(entity_id=entity_id, new_state=None))
            return
        try:
            snapshot = EntitySnapshot.model_validate(new_state)
        except ValidationError:
            handlers.on_state_changed(StateChange(entity_id=entity_id, new_state=None, malformed=True))
            return
        handlers.on_state_changed(StateChange(entity_id=entity_id, new_state=snapshot))

    def _on_registry_event(self, event: JsonObject) -> None:
        """Library callback (reader thread): a registry changed.

        Args:
            event: The event object (its content is not needed; the registries are read again).
        """
        del event
        if self._handlers is not None:
            self._handlers.on_registry_changed()

    def load(self) -> MainInstanceData:
        """Read all states, the registries and the temperature unit.

        Malformed states are dropped. One WARNING gives their number; the entity ids are logged only for entities the
        installed handlers want (granted ones), never for the rest of the main instance (FR-1).

        Returns:
            The data.

        Raises:
            MainLinkError: If a request fails or a registry entry or the unit is malformed.
        """
        started = self._monotonic()
        try:
            raw_states = self._client.get_states()
            configuration = self._client.get_config()
            registries = self.load_registries()
        except HassError as exc:
            raise self._error(exc) from exc
        states: list[EntitySnapshot] = []
        malformed = 0
        for raw in raw_states:
            try:
                states.append(EntitySnapshot.model_validate(raw))
            except ValidationError:
                malformed += 1
                entity_id = raw.get("entity_id")
                if self._handlers is not None and isinstance(entity_id, str) and self._handlers.wants_entity(entity_id):
                    logger.warning(f"malformed state of granted entity {render_text(entity_id)} dropped")
        if malformed:
            logger.warning(f"{malformed} malformed state(s) of the main instance dropped")
        unit = self._unit(configuration)
        running = self._is_running(configuration)
        if not running:
            logger.warning("main instance is still starting; the read may lack entities")
        version = configuration.get("version")
        logger.info(
            f"main instance read in {self._monotonic() - started:.1f} s: Home Assistant "
            f"{render_text(version) if isinstance(version, str) else 'unknown version'}, {len(states)} state(s), "
            f"{len(registries.entities)} registry entities, {len(registries.devices)} devices, "
            f"{len(registries.areas)} areas, {len(registries.labels)} labels, temperature unit {unit.value}"
        )
        return MainInstanceData(states=tuple(states), registries=registries, temperature_unit=unit, running=running)

    def _unit(self, configuration: JsonObject) -> TemperatureUnit:
        """Read the temperature unit from the core configuration.

        Args:
            configuration: Result of ``get_config``.

        Returns:
            The unit.

        Raises:
            MainLinkError: If the configuration has no known temperature unit.
        """
        unit_system = configuration.get("unit_system")
        value = unit_system.get("temperature") if isinstance(unit_system, dict) else None
        try:
            return TemperatureUnit(value if isinstance(value, str) else "")
        except ValueError as exc:
            raise MainLinkError("the main instance reports an unsupported temperature unit") from exc

    def load_registries(self) -> Registries:
        """Read the entity, device, area and label registries.

        Returns:
            The registries.

        Raises:
            MainLinkError: If a request fails or any entry is malformed.
        """
        try:
            return Registries(
                entities=self._validated(EntityRegistryItem, self._client.entity_registry()),
                devices=self._validated(DeviceRegistryItem, self._client.device_registry()),
                areas=self._validated(AreaRegistryItem, self._client.area_registry()),
                labels=self._validated(LabelRegistryItem, self._client.label_registry()),
            )
        except HassError as exc:
            raise self._error(exc) from exc

    @staticmethod
    def _validated[M: BaseModel](model: type[M], entries: Iterable[Mapping[str, object]]) -> tuple[M, ...]:
        """Validate every entry of a registry list; one bad entry fails the whole read (fail closed).

        Args:
            model: The model of one entry.
            entries: The list returned by the library.

        Returns:
            The validated entries.

        Raises:
            MainLinkError: If an entry does not validate.
        """
        try:
            return tuple(model.model_validate(entry) for entry in entries)
        except ValidationError as exc:
            raise MainLinkError(f"malformed {model.__name__} entry in a registry answer") from exc

    def call_service(self, call: ServiceCall) -> None:
        """Call a service on the main instance; blocks up to the configured timeout.

        Args:
            call: The fully determined call.

        Raises:
            MainLinkError: If the call fails, is rejected or times out.
        """
        target: JsonObject | None = None if call.entity_id is None else {"entity_id": call.entity_id}
        data = _plain(call.data)
        service_data: JsonObject = data if isinstance(data, dict) else {}
        try:
            self._client.call_service(call.domain, call.service, target=target, service_data=service_data)
        except HassError as exc:
            raise self._error(exc) from exc


def read_main_instance(settings: Settings, *, link_factory: LinkFactory = HaLink) -> MainInstanceData:
    """Read everything a read-only command needs from the main instance: connect, read, close.

    This function never calls a service and subscribes to nothing.

    Args:
        settings: The service settings; the credentials are resolved from them.
        link_factory: Creates the port from the credentials (tests substitute a fake).

    Returns:
        The states, registries and temperature unit.

    Raises:
        SettingsError: If the URL or token is missing (the message names the variables).
        MainLinkError: If connecting or reading fails (the message contains no credentials).
    """
    link = link_factory(settings.ha_credentials())
    try:
        link.connect()
        return link.load()
    finally:
        link.close()
