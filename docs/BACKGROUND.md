# Background: Splitting Home Assistant into several instances

As of 2026-12-09. Status: background and design rationale; implementation in progress. The requirements are in
`docs/REQUIREMENTS.md`.

This document was translated from a German original. It explains why the satellite bridge exists and which alternatives
were rejected.

## Goal

Each household member gets their own Home Assistant instance (a "satellite") in which only what that person may operate
exists. The main instance stays the only one that switches real devices.

The yardstick is real enforcement, not hiding things: all satellite users are assumed to be technically skilled. A
reduced dashboard on the main instance is therefore not enough for anyone.

## Why not within one instance

- Home Assistant has no native rights per user, entity or area. In April 2026 the maintainers explicitly rejected
  changes to authentication and authorization
  ([Architecture #1374](https://github.com/home-assistant/architecture/discussions/1374)).
- The policy system in `.storage/auth` can be used by hand
  ([documentation](https://contributors.home-assistant.io/core/internals/permissions/)) but has gaps: according to a
  community analysis (single source, not verified), the logbook, template rendering over WebSocket, the entity registry
  and the camera proxy do not check entity permissions, and there are no deny rules.
- Kiosk mode, visibility conditions and sidebar customisation hide things in the frontend only.
- [`ha-rbac`](https://github.com/FezVrasta/ha-rbac) filters HTTP and WebSocket on the server side, but it is alpha, has
  no audit and is tightly coupled to Home Assistant internals. Worth watching: if it becomes stable, the satellites
  could be dropped.

## Principle of the coupling

A satellite must **not hold a token of the main instance**. The selection of granted entities must be enforced on the
main side or in the broker, not in the satellite.

## Coupling options

| Option                           | Enforcement                         | Effort per entity         | Assessment                                |
|----------------------------------|-------------------------------------|---------------------------|-------------------------------------------|
| MQTT with a broker per satellite | own broker and bridge               | low with a generic bridge | main path; the bridge is custom-built     |
| Matter hub, bridge per person    | main side, filter by label          | low: one label            | rejected, see below                       |
| HomeKit bridge per person        | main side, entity filter            | low                       | rejected: same type limits as Matter      |
| `remote_homeassistant`           | none: the satellite holds the token | low                       | rejected (conclusion from docs, untested) |

### Main path: MQTT with a broker per satellite and a bridge

- Each satellite gets its own small Mosquitto, running as a container (for example in Kubernetes), which only it and the
  bridge can reach. The main instance's broker holds the command topics of real devices, and an ACL mistake there would
  let a satellite switch devices behind the bridge's back. With one broker per satellite, the separation of satellites
  from each other also no longer depends on an ACL.
- Topics per satellite: read on `sat/<name>/state/#`, write only on `sat/<name>/cmd/#`. An ACL secures this as a second
  stage.
- The bridge on the main side is the only place with access to the main instance. It reads one YAML grant file per
  satellite, generates from it discovery configs plus state and command topics, and translates commands into service
  calls. `mqtt_statestream` is not enough for this, because it delivers states only, without a return channel. The
  requirements are in `docs/REQUIREMENTS.md`.
- The bridge decides itself how an entity appears in the satellite. That makes it possible to map everything, including
  what is not a standard device type.
- Limitation: MQTT in Home Assistant has no `media_player` and no `remote` platform (checked on 2026-12-08 against
  `SUPPORTED_COMPONENTS` in `homeassistant/components/mqtt/const.py`, core branch `dev`). Such entities must be
  decomposed, for example into `button` (play, pause, start activity), `number` (volume), `select` (source, activity)
  and `sensor` (title, state). The finished media player card then does not exist in the satellite without an addition,
  for example a universal or template media player that bundles the parts again.
- Available platforms include `button`, `select`, `number`, `text`, `switch`, `light`, `cover`, `climate`, `fan`,
  `lock`, `scene`, `sensor`, `binary_sensor`, `event`, `notify`, `camera`, `image` and `device_tracker`.
- Expectation: nothing happens automatically. Every grant is stated explicitly in the grant file, for media players,
  remotes and custom REST integrations including their mapping.

### Rejected: Matter hub

[`home-assistant-matter-hub`](https://github.com/RiDDiX/home-assistant-matter-hub) (a fork by RiDDiX; the original was
archived in January 2026) would issue one virtual Matter bridge per person with a label filter, which the satellite
pairs through its Matter integration. Rejected because:

- Matter knows only fixed device types (light, switch, shutter, thermostat, lock, sensors). The goal here also includes
  granting media players, custom REST integrations and remotes such as universal remote hubs. Media players work at best
  rudimentarily (on/off, volume); `remote` entities, scripts, selection lists and special attributes do not work at all
  or only in a distorted form.
- Matter needs mDNS and IPv6 multicast, so in a Kubernetes cluster it needs host networking for the satellite's Matter
  server.
- After updates re-pairing is sometimes necessary, and errors are harder to investigate than a readable MQTT topic.
- The project depends on a single person, and Home Assistant to Home Assistant over this path is not documented.

### Rejected: HomeKit bridge and `remote_homeassistant`

- **HomeKit bridge:** the same limits on device types as Matter, plus only one controller per bridge and at most 150
  devices. Home Assistant to Home Assistant is not confirmed.
- **`remote_homeassistant`:** the token has the rights of its user, and Home Assistant has no token scopes. The
  satellite could therefore very probably control all entities of the main instance.

## Return path for presence

Deferred: not part of the first version, only planned as a later addition.

If the companion app knows only the satellite, the phone reports its location only there. The main instance then no
longer knows who is at home, and automations that react to presence run into nothing. The satellite therefore returns
this one piece of information in the opposite direction, through its broker to the bridge:

1. In the satellite, an automation publishes the state (`home` or `not_home`) to an MQTT topic on every location change.
2. The ACL allows the satellite to write exactly this topic.
3. The bridge validates the value and sets one helper per person through the API of the main instance. As with all
   commands, it acts only through the API and does not touch the main instance's broker.

Limitations:

- The satellite reports whatever it wants. Presence can therefore be forged. This is accepted deliberately and is no
  different today when someone switches off location sharing in the app.
- The return path is unnecessary where the main instance sees the phones itself, for example through a WLAN router or
  Bluetooth.

## Operating costs

- Resources are not an issue: a satellite has no device integrations, only MQTT, few entities and few views. The load is
  on the main instance. The satellites run as containers next to it (roughly a few hundred MB of RAM per satellite, not
  a measured figure). Without Matter no host networking is needed; a normal pod with an ingress is enough.
- Every instance needs its own updates, backups, dashboard configuration and its own remote access.
- Companion app: location and phone sensors end up in the satellite, see "Return path for presence".
- Two servers in one app are buggy on iOS: sensor updates go only to the second server
  ([iOS #4681](https://github.com/home-assistant/iOS/issues/4681)). The apps of satellite users should therefore know
  only their own satellite.
- Push notifications from the main instance to these phones also need a path of their own.
- The existing user accounts of the satellite users on the main instance must be removed or locked, otherwise the direct
  path stays open.

## Procedure

1. Define the grant lists: one YAML grant file per person.
2. Define the mapping: which domains does the bridge map directly, which are decomposed (media player, `remote`)?
3. Build the bridge, create the broker and users for the satellite. Pilot with one satellite as a container (for example
   in Kubernetes) and a few entities: state, control, behaviour after a restart of broker, bridge and satellite.
4. Further satellites following the same pattern, then lock the accounts on the main instance.
5. Later, if needed: return paths for presence and push.

## Open questions

- How are media players bundled again into an operable card in the satellite? (The requirements propose a Universal
  Media Player generated by the bridge; see US-013 in `docs/REQUIREMENTS.md`.)
- Remote access per satellite: its own URL behind the existing access, or another way?
- Should satellites be allowed to have their own automations, or are they pure user interfaces?
