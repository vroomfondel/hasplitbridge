"""MQTT topic schema on the broker of one satellite (pure: no I/O).

Every satellite has its own broker. All topics live below the root ``<prefix>/<name>``. Builders create topics,
parsers strictly turn a received topic into a typed result or ``None``.
"""

import re
from dataclasses import dataclass
from enum import StrEnum

MAX_TOPIC_LENGTH: int = 1024
"""Maximum accepted length of a topic string in characters; room for ids up to 255, far below MQTT's 65535 bytes."""

MAX_ROOT_LENGTH: int = 128
"""Maximum accepted length of the topic root ``<prefix>/<name>`` in characters."""

PAYLOAD_ONLINE: str = "online"
"""Payload of an available bridge (``bridge/status``) or satellite (``status``)."""

PAYLOAD_OFFLINE: str = "offline"
"""Payload of an unavailable bridge or satellite (also used as last will)."""

PRESENCE_SEGMENT: str = "presence"
"""Segment below the root for the presence return path (satellite to main instance); no other topic may use it."""

_PREFIX_SEGMENT = re.compile(r"[a-z0-9_-]+")
_NAME = re.compile(r"[a-z0-9_]+")
_ID_SEGMENT = re.compile(r"[a-z0-9_]+")
_OBJECT_ID = re.compile(r"[a-zA-Z0-9_-]+")


class Component(StrEnum):
    """Home Assistant MQTT platforms the bridge may create in a satellite."""

    LIGHT = "light"
    SWITCH = "switch"
    COVER = "cover"
    CLIMATE = "climate"
    FAN = "fan"
    LOCK = "lock"
    NUMBER = "number"
    SELECT = "select"
    BUTTON = "button"
    SCENE = "scene"
    SENSOR = "sensor"
    BINARY_SENSOR = "binary_sensor"
    DEVICE_TRACKER = "device_tracker"


@dataclass(frozen=True)
class CommandTopic:
    """A parsed command topic.

    Attributes:
        grant_id: Identifier of the grant the command addresses.
        channel: Channel (action) within the grant.
    """

    grant_id: str
    channel: str


@dataclass(frozen=True)
class StateTopic:
    """A parsed state topic.

    Attributes:
        grant_id: Identifier of the grant the state belongs to.
        channel: Channel within the grant.
    """

    grant_id: str
    channel: str


@dataclass(frozen=True)
class PresenceTopic:
    """A parsed presence topic.

    Attributes:
        tracker_id: Identifier of the tracker the position belongs to.
    """

    tracker_id: str


@dataclass(frozen=True)
class DiscoveryTopic:
    """A parsed discovery config topic.

    Attributes:
        component: Home Assistant MQTT platform.
        object_id: Object id of the entity.
    """

    component: Component
    object_id: str


def _require_id(value: str, label: str) -> str:
    """Validate a single ``[a-z0-9_]+`` topic segment.

    Args:
        value: The candidate segment.
        label: Name of the value for the error message.

    Returns:
        The unchanged value.

    Raises:
        ValueError: If the value does not match ``[a-z0-9_]+``.
    """
    if _ID_SEGMENT.fullmatch(value) is None:
        raise ValueError(f"invalid {label}: {value!r}")
    return value


def _is_id(value: str) -> bool:
    """Tell whether a string is a valid grant id or channel segment.

    Args:
        value: The candidate segment.

    Returns:
        True if it matches ``[a-z0-9_]+``.
    """
    return _ID_SEGMENT.fullmatch(value) is not None


@dataclass(frozen=True)
class TopicRoot:
    """Validated topic root ``<prefix>/<name>`` of one satellite.

    Attributes:
        prefix: One or more ``/``-separated segments of ``[a-z0-9_-]``.
        name: Satellite name matching ``[a-z0-9_]+``.

    Raises:
        ValueError: If prefix or name is invalid (wildcards, empty segments, slashes at the ends, upper case,
            whitespace, NUL, ``$``, or an over-long root).
    """

    prefix: str
    name: str

    def __post_init__(self) -> None:
        """Validate prefix and name.

        Raises:
            ValueError: If prefix or name is invalid.
        """
        if not self.prefix or not all(_PREFIX_SEGMENT.fullmatch(s) for s in self.prefix.split("/")):
            raise ValueError(f"invalid topic prefix: {self.prefix!r}")
        if _NAME.fullmatch(self.name) is None:
            raise ValueError(f"invalid satellite name: {self.name!r}")
        if len(self.root) > MAX_ROOT_LENGTH:
            raise ValueError("topic root too long")

    @property
    def root(self) -> str:
        """The root string ``<prefix>/<name>``.

        Returns:
            The root without trailing slash.
        """
        return f"{self.prefix}/{self.name}"

    @property
    def discovery_prefix(self) -> str:
        """The discovery prefix of the satellite's MQTT integration.

        Returns:
            ``<root>/discovery``.
        """
        return f"{self.root}/discovery"

    def discovery_config(self, component: Component, object_id: str) -> str:
        """Build the discovery config topic of one entity.

        Args:
            component: Home Assistant MQTT platform.
            object_id: Object id matching ``[a-zA-Z0-9_-]+``.

        Returns:
            ``<root>/discovery/<component>/<object_id>/config``.

        Raises:
            ValueError: If the object id is invalid.
        """
        if _OBJECT_ID.fullmatch(object_id) is None:
            raise ValueError(f"invalid object id: {object_id!r}")
        return f"{self.discovery_prefix}/{Component(component).value}/{object_id}/config"

    def state(self, grant_id: str, channel: str) -> str:
        """Build a state topic.

        Args:
            grant_id: Grant id matching ``[a-z0-9_]+``.
            channel: Channel matching ``[a-z0-9_]+``.

        Returns:
            ``<root>/state/<grant_id>/<channel>``.

        Raises:
            ValueError: If grant id or channel is invalid.
        """
        return f"{self.root}/state/{_require_id(grant_id, 'grant id')}/{_require_id(channel, 'channel')}"

    def command(self, grant_id: str, channel: str) -> str:
        """Build a command topic.

        Args:
            grant_id: Grant id matching ``[a-z0-9_]+``.
            channel: Channel matching ``[a-z0-9_]+``.

        Returns:
            ``<root>/cmd/<grant_id>/<channel>``.

        Raises:
            ValueError: If grant id or channel is invalid.
        """
        return f"{self.root}/cmd/{_require_id(grant_id, 'grant id')}/{_require_id(channel, 'channel')}"

    @property
    def bridge_status(self) -> str:
        """The retained availability topic of the bridge.

        Returns:
            ``<root>/bridge/status``.
        """
        return f"{self.root}/bridge/status"

    @property
    def satellite_status(self) -> str:
        """The birth and last-will topic of the satellite.

        Returns:
            ``<root>/status``.
        """
        return f"{self.root}/status"

    def presence(self, tracker_id: str) -> str:
        """Build the presence topic a satellite publishes the position of one tracker to.

        Args:
            tracker_id: Tracker id matching ``[a-z0-9_]+``.

        Returns:
            ``<root>/presence/<tracker_id>``.

        Raises:
            ValueError: If the tracker id is invalid.
        """
        return f"{self.root}/{PRESENCE_SEGMENT}/{_require_id(tracker_id, 'tracker id')}"

    @property
    def filter_presence(self) -> str:
        """Subscription filter for all presence messages.

        Returns:
            ``<root>/presence/#``.
        """
        return f"{self.root}/{PRESENCE_SEGMENT}/#"

    @property
    def filter_commands(self) -> str:
        """Subscription filter for all commands.

        Returns:
            ``<root>/cmd/#``.
        """
        return f"{self.root}/cmd/#"

    @property
    def filter_satellite_status(self) -> str:
        """Subscription filter for the satellite status (same as its topic).

        Returns:
            ``<root>/status``.
        """
        return self.satellite_status

    @property
    def filter_discovery(self) -> str:
        """Subscription filter for all discovery configs (start-up clean-up).

        Returns:
            ``<root>/discovery/#``.
        """
        return f"{self.discovery_prefix}/#"

    @property
    def filter_state(self) -> str:
        """Subscription filter for all states (start-up clean-up).

        Returns:
            ``<root>/state/#``.
        """
        return f"{self.root}/state/#"

    def _rest(self, topic: str) -> list[str] | None:
        """Split a topic below the root into segments.

        Args:
            topic: The received topic.

        Returns:
            The segments after the root, or None for over-long input, a foreign root or empty segments.
        """
        head = self.root + "/"
        if len(topic) > MAX_TOPIC_LENGTH or not topic.startswith(head):
            return None
        parts = topic[len(head) :].split("/")
        if not all(parts):
            return None
        return parts

    def parse_command(self, topic: str) -> CommandTopic | None:
        """Strictly parse a command topic.

        Args:
            topic: The received topic.

        Returns:
            The grant id and channel, or None if the topic is not exactly ``<root>/cmd/<grant_id>/<channel>``.
        """
        parts = self._rest(topic)
        if parts is None or len(parts) != 3 or parts[0] != "cmd":
            return None
        if not (_is_id(parts[1]) and _is_id(parts[2])):
            return None
        return CommandTopic(grant_id=parts[1], channel=parts[2])

    def parse_state(self, topic: str) -> StateTopic | None:
        """Strictly parse a state topic.

        Args:
            topic: The received topic.

        Returns:
            The grant id and channel, or None if the topic is not exactly ``<root>/state/<grant_id>/<channel>``.
        """
        parts = self._rest(topic)
        if parts is None or len(parts) != 3 or parts[0] != "state":
            return None
        if not (_is_id(parts[1]) and _is_id(parts[2])):
            return None
        return StateTopic(grant_id=parts[1], channel=parts[2])

    def parse_presence(self, topic: str) -> PresenceTopic | None:
        """Strictly parse a presence topic.

        Args:
            topic: The received topic.

        Returns:
            The tracker id, or None if the topic is not exactly ``<root>/presence/<tracker_id>``.
        """
        parts = self._rest(topic)
        if parts is None or len(parts) != 2 or parts[0] != PRESENCE_SEGMENT or not _is_id(parts[1]):
            return None
        return PresenceTopic(tracker_id=parts[1])

    def parse_discovery_config(self, topic: str) -> DiscoveryTopic | None:
        """Strictly parse a discovery config topic.

        Args:
            topic: The received topic.

        Returns:
            Component and object id, or None if the topic is not exactly
            ``<root>/discovery/<component>/<object_id>/config`` with a known component.
        """
        parts = self._rest(topic)
        if parts is None or len(parts) != 4 or parts[0] != "discovery" or parts[3] != "config":
            return None
        if _OBJECT_ID.fullmatch(parts[2]) is None:
            return None
        try:
            component = Component(parts[1])
        except ValueError:
            return None
        return DiscoveryTopic(component=component, object_id=parts[2])
