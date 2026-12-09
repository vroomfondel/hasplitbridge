"""Small seeded fuzz of the command decision and of discovery and state generation (well under a second).

The large run (hundreds of thousands of inputs) is a scratch script, not part of the suite; this version keeps the
invariants under test: ``decide`` never raises, a value command is accepted only inside a range bounded on both sides
by the grant or the entity, and every payload is valid, non-empty where required, and encodes as UTF-8.
"""

import json
import math
import random

from hasplitbridge.commands import Accepted
from hasplitbridge.commands import decide
from hasplitbridge.grants import Mode
from hasplitbridge.hamodel import EntitySnapshot
from hasplitbridge.mapping import SatellitePlan
from tests.mapping_fixtures import RawJson
from tests.mapping_fixtures import button
from tests.mapping_fixtures import grant
from tests.mapping_fixtures import plan_of

type Bounds = tuple[float, float]

LIMITS: dict[str, Bounds] = {"number.limited": (5, 15), "climate.limited": (10, 25), "light.limited": (2200, 4000)}
COLOUR_ACTIONS = ["turn_on", "turn_off", "brightness", "color", "color_temp"]
PLAN = plan_of(
    grant("number.free"),
    grant("number.limited", limits={"value": [5, 15]}),
    grant("climate.free", actions=["set_temperature", "set_fan_mode", "set_preset_mode"]),
    grant("climate.limited", limits={"temperature": [10, 25]}),
    grant("light.free", actions=COLOUR_ACTIONS),
    grant("light.limited", actions=COLOUR_ACTIONS, limits={"color_temp_kelvin": [2200, 4000]}),
    grant("cover.blind", actions=["open", "set_position", "set_tilt_position"]),
    grant("fan.pct", actions=["set_percentage", "set_direction"]),
    grant("select.mode", options=["a", "b"]),
    grant("sensor.s", Mode.read),
    grant("media_player.tv", parts=["power", "volume", "source", "title", "state"], sources=["A", "B"]),
    grant("remote.hub", activities=["Watch"], buttons={"mute": {"command": "MUTE"}}),
    button(),
)
ENTITIES = [item for item in (plan.main_entity_id for plan in PLAN.grants) if item is not None]
TOPICS = [
    plan.command_topic(route.channel) for plan in PLAN.grants for entity in plan.entities for route in entity.routes
]
VALUES: list[RawJson] = [
    None,
    True,
    0,
    5,
    21,
    1e9,
    "x",
    "",
    "\ud800",
    [],
    [1],
    {},
    {"a": 1},
    "x" * 300,
    2**70,
    0.5,
    "A\tB",
]
GOOD: dict[str, RawJson] = {
    "min": 0,
    "max": 10,
    "min_temp": 7,
    "max_temp": 30,
    "min_color_temp_kelvin": 2000,
    "max_color_temp_kelvin": 6500,
    "options": ["a", "b"],
    "hvac_modes": ["heat", "off"],
    "fan_modes": ["auto"],
    "source_list": ["A", "B"],
    "device_class": "enum",
    "step": 0.0001,
}
PAYLOADS = ["ON", "OFF", "OPEN", "PRESS", "a", "Watch", "0", "5", "21.5", "999999", "-1", "7", "2700", "100", "forward"]


def snapshot_of(rng: random.Random, entity: str) -> EntitySnapshot | None:
    """Build a random state of an entity: absent, unavailable, partial or garbage.

    Args:
        rng: The random source.
        entity: The entity id.

    Returns:
        The snapshot, or None for absent.
    """
    if rng.random() < 0.2:
        return None
    attributes: dict[str, RawJson] = {}
    for key in rng.sample(sorted(GOOD) * 2, rng.randint(0, 10)):
        attributes[key] = GOOD[key] if rng.random() < 0.7 else rng.choice(VALUES)
    state = rng.choice(["unavailable", "unknown", "on", "heat", "", "\ud800", "x" * 400, "a"])
    return EntitySnapshot.model_validate({"entity_id": entity, "state": state, "attributes": attributes})


def payload_of(rng: random.Random) -> bytes:
    """Build a random command payload: a token, a number, a light object or noise.

    Args:
        rng: The random source.

    Returns:
        The bytes.
    """
    roll = rng.random()
    if roll < 0.1:
        return bytes(rng.randrange(256) for _ in range(rng.randint(0, 20)))
    if roll < 0.7:
        return rng.choice(PAYLOADS).encode()
    body: dict[str, RawJson] = {"state": rng.choice(["ON", "OFF", 1])}
    for key in rng.sample(["brightness", "color", "color_temp"], rng.randint(0, 3)):
        body[key] = rng.choice(
            [0, 255, 256, 2700, 3000, 99999, "x", {"r": 1, "g": 2, "b": 300}, {"r": 1, "g": 2, "b": 3}]
        )
    return json.dumps(body).encode()


def number_of(value: RawJson) -> float | None:
    """Read a finite number the way the model does.

    Args:
        value: An attribute value.

    Returns:
        The number, or None.
    """
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    return float(value)


def real_bounds(snapshot: EntitySnapshot | None, keys: tuple[str, str], limit: Bounds | None) -> Bounds | None:
    """Compute the bounds that are real (grant limit, reported by an available entity), independent of the mapping.

    Args:
        snapshot: The state, if present.
        keys: The attribute names of the lower and upper bound.
        limit: The grant's limit, if any.

    Returns:
        The intersection of the real bounds, or None if a side has none.
    """
    lows: list[float] = [] if limit is None else [limit[0]]
    highs: list[float] = [] if limit is None else [limit[1]]
    if snapshot is not None and snapshot.state != "unavailable":
        low, high = number_of(snapshot.attributes.get(keys[0])), number_of(snapshot.attributes.get(keys[1]))
        lows += [] if low is None else [low]
        highs += [] if high is None else [high]
    return (max(lows), min(highs)) if lows and highs else None


CHECKS: dict[str, tuple[str, tuple[str, str]]] = {
    "number": ("value", ("min", "max")),
    "climate": ("temperature", ("min_temp", "max_temp")),
    "light": ("color_temp_kelvin", ("min_color_temp_kelvin", "max_color_temp_kelvin")),
}


def test_decide_never_raises_and_accepts_a_value_only_inside_a_range_bounded_on_both_sides() -> None:
    rng = random.Random(20261209)
    accepted = 0
    for _ in range(4000):
        entity = rng.choice(ENTITIES)
        snapshots = {entity: shot} if (shot := snapshot_of(rng, entity)) is not None else {}
        wanted = [topic for topic in TOPICS if f"/cmd/{entity.replace('.', '_')}/" in topic]
        topic = rng.choice(wanted if wanted and rng.random() < 0.9 else TOPICS)
        decision = decide(PLAN, topic, payload_of(rng), snapshots)
        if not isinstance(decision, Accepted) or decision.call.entity_id is None:
            continue
        target = decision.call.entity_id
        check = CHECKS.get(target.partition(".")[0])
        if check is None or check[0] not in decision.call.data:
            continue
        accepted += 1
        bounds = real_bounds(snapshots.get(target), check[1], LIMITS.get(target))
        value = decision.call.data[check[0]]
        assert bounds is not None and isinstance(value, int | float) and bounds[0] <= value <= bounds[1], target
    assert accepted > 0


def test_discovery_and_state_for_garbage_snapshots_are_valid_and_encodable() -> None:
    rng = random.Random(7)
    for _ in range(300):
        snapshots = {entity: shot for entity in ENTITIES if (shot := snapshot_of(rng, entity)) is not None}
        check_payloads(PLAN, snapshots)


def check_payloads(plan: SatellitePlan, snapshots: dict[str, EntitySnapshot]) -> None:
    """Assert the invariants of all discovery and state messages for one set of states.

    Args:
        plan: The plan.
        snapshots: The states.
    """
    configs: dict[str, dict[str, RawJson]] = {}
    for message in plan.discovery_messages(snapshots):
        message.payload.encode("utf-8")
        config: dict[str, RawJson] = json.loads(message.payload)
        configs[message.topic] = config
        step, low, high = config.get("step"), config.get("min"), config.get("max")
        if isinstance(step, int | float):
            assert step >= 0.001
        if isinstance(low, int | float) and isinstance(high, int | float):
            assert low < high
        if "temperature_command_topic" in config:
            assert isinstance(config["min_temp"], int | float) and isinstance(config["max_temp"], int | float)
            assert config["min_temp"] < config["max_temp"]
        assert "modes" not in config or config["modes"]
        if config.get("device_class") == "enum":
            assert config["options"]
    states = {message.topic: message.payload for message in plan.state_messages(snapshots)}
    for payload in states.values():
        payload.encode("utf-8")
        assert payload != ""
    for config in configs.values():
        options = config.get("options")
        if config.get("device_class") == "enum" and isinstance(options, list) and config["state_topic"] in states:
            assert states[str(config["state_topic"])] in options
