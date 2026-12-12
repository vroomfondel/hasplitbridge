# Requirements: Satellite Bridge

As of 2026-12-09. Status: requirements for the first version; implementation in progress. Background:
`docs/BACKGROUND.md`.

This document was translated from a German original. Requirement numbers match the original, and grant-file keys are
English here. Gaps in the numbering are intentional: there is no US-012 and no FR-15. The numbers were kept so that
cross-references between the original and this document stay valid.

## Introduction

Each household member gets their own Home Assistant instance (a "satellite") in which only what that person may operate
exists. Satellites have no access to the main instance. They speak MQTT only, each with its own small broker that
nothing except the bridge can reach.

The bridge is the service in between. It is the only component that reaches both the main instance and the topic trees
of the satellites. It publishes the states of granted entities, creates the matching entities in the satellite through
MQTT discovery, and translates commands from the satellites into service calls on the main instance. Everything that is
not explicitly granted is rejected.

## Decisions

- **Source of grants:** one versioned YAML file per satellite. No labels, no automation.
- **Scope of the first version:** standard domains, and from the start decomposed media players, remotes (universal
  remote hubs), scripts and scenes.
- **Fine-grained rights:** per grant read or control, allowed actions and value limits. No time windows.
- **Entities in the satellite:** created through MQTT discovery. The condition was that discovery suffices completely,
  see "Technical notes". The only exception is bundling decomposed media players, which is not an MQTT topic and for
  which the bridge generates YAML.
- **One broker per satellite:** each satellite gets its own MQTT broker, running as a container (for example in
  Kubernetes), which only the satellite and the bridge can reach. The main instance's broker stays unreachable for
  satellites, and satellites cannot see each other.

## Goals

- A satellite can demonstrably read and control only what is in its grant file.
- Granting or revoking access is a change to a YAML file and a restart of the bridge.
- No manual work is needed in the satellite for granted entities.
- Media players, remotes and entities of custom REST integrations can be operated in the satellite.
- Every command from a satellite can be traced in the log, rejected ones included.
- A failure of the bridge or of a satellite broker does not affect the main instance.

## Terms

- **Main instance:** the existing Home Assistant instance that switches real devices.
- **Satellite:** a small Home Assistant instance per person, with only the MQTT integration.
- **Grant:** an entry in a satellite's grant file that makes an entity of the main instance visible or controllable.
- **Grant file:** the YAML file of one satellite that lists its grants. See "Grant file".
- **Mapping:** the rule describing as which entity or entities a grant appears in the satellite.
- **Decomposition:** mapping of one entity to several simple entities, because MQTT in Home Assistant has no
  `media_player` and no `remote` platform.
- **Guarded entity:** a lock or a gate, including any entity that is technically just a switch but moves a gate. Guarded
  entities have no default actions. See "Domain mapping".
- **Rate limit:** a maximum number of commands per time period.
- **Availability:** whether the bridge, and through it the entities of a satellite, can currently be relied on. It is
  published as a retained topic with a last will.
- **Bridge:** the service described in this document.

## Grant file

One grant file per satellite, plus one global file per configuration directory (`global.yaml`) for blocks and
classification. Grant files and deployment are the operator's private configuration. Sketch with invented entities:

```yaml
satellite: example
broker:
  host: broker.example.com
  port: 8883
  tls: true
rate_limit: {count: 60, seconds: 60}
grants:
  - entity: light.example_ceiling
    mode: control
  - entity: climate.example_room
    mode: control
    actions: [set_temperature]
    limits:
      temperature: [18, 23]
    rate_limit: {count: 10, seconds: 60}
  - entity: sensor.example_temperature
  - entity: media_player.example_tv
    mode: control
    parts: [power, playback, volume, source, title]
    limits:
      volume_level: [0, 0.6]
    sources: [HDMI 1, HDMI 2]
  - entity: remote.example_hub
    mode: control
    activities: [Watch TV, Music]
    buttons:
      volume_up: {command: VOLUME_UP}
  - entity: script.example_good_night
    mode: control
  - button: example_rest_action
    name: Example
    service: rest_command.example
    data: {level: 2}
```

The global file:

```yaml
topic_prefix: sat
guarded_label: example_guarded
blocked_domains: [example_domain]
blocked_services: [example_domain.example_service]
```

### Keys of a grant file

| Key            | Level | Meaning                                                                                 |
|----------------|-------|-----------------------------------------------------------------------------------------|
| `satellite`    | file  | Name of the satellite; part of every topic                                              |
| `broker`       | file  | `{host, port, tls}`: address of the satellite's broker. Address only, never credentials |
| `rate_limit`   | file  | `{count, seconds}`: default rate limit for the satellite (FR-19)                        |
| `grants`       | file  | List of grants                                                                          |
| `entity`       | grant | Entity id on the main instance                                                          |
| `mode`         | grant | `read` (default) or `control`                                                           |
| `actions`      | grant | Allowed actions; if missing, the domain default applies (FR-4)                          |
| `limits`       | grant | Numeric value limits only: `key: [min, max]` (FR-5)                                     |
| `options`      | grant | Select only: list of allowed options (strings); needs action `select_option`            |
| `fan_modes`    | grant | Climate only: list of allowed fan modes (strings); needs action `set_fan_mode`          |
| `preset_modes` | grant | Climate only: list of allowed preset modes (strings); needs action `set_preset_mode`    |
| `rate_limit`   | grant | `{count, seconds}`: rate limit for this grant, overriding the satellite's               |
| `device`       | grant | Optional. Name of the satellite-side device the entity is attached to (see below)       |
| `name`         | grant | Optional. Display name in the satellite                                                 |
| `parts`        | grant | Media player only: `power`, `playback`, `volume`, `mute`, `source`, `title`, `state`    |
| `sources`      | grant | Media player only: allowed sources                                                      |
| `activities`   | grant | Remote only: allowed activities                                                         |
| `buttons`      | grant | Remote only: map of button name to `{command, device?}`                                 |
| `button`       | grant | Free button: identifier of a button with a fixed service call                           |
| `service`      | grant | Free button: the fixed service, `domain.service`                                        |
| `data`         | grant | Free button: the fixed service data                                                     |

Notes on the keys:

- Credentials for the main instance and for the brokers are never part of a grant file. They come from environment
  variables or files (US-001).
- `device` defaults to one device per decomposed media player or remote. Any other entity without `device` goes on the
  device of its area on the main instance (the entity's own area, else the area of its device; device `<Area name>`,
  identifier `hasplitbridge_<satellite>_area_<area_id>`, discovery key `suggested_area` set to the area name), and an
  entity without area goes on the default device `Bridge <satellite>`. An explicit `device` keeps its own device and
  gets no `suggested_area`. The device of a media player or remote carries `suggested_area` if the entity has an area.
  Home Assistant applies `suggested_area` only when it creates the device, so a later area change of the main
  instance renames and regroups the satellite device (the bridge republishes the discovery configs on every registry
  change) but does not move an existing device to another area. Without a read of the main instance (`acl`,
  `satellite-yaml`) no area is known.
- The `state` part of a media player is the state sensor; `title` is the title sensor.

### Keys of the global file

| Key                | Meaning                                                                                             |
|--------------------|-----------------------------------------------------------------------------------------------------|
| `topic_prefix`     | Topic prefix, default `sat`                                                                         |
| `guarded_label`    | Name of the label that classifies an entity as a guarded entity (FR-20, FR-21)                      |
| `blocked_domains`  | Domains for which no action is ever executed, for all satellites (FR-12)                            |
| `blocked_services` | Entries `domain.service`, matched against the service an action would call and free-button services |

## Topic schema

Prefix and satellite name are configurable; here `sat/<name>`. On the broker of the respective satellite:

- `sat/<name>/discovery/#`: discovery configs. The bridge writes, the satellite reads. This is the discovery prefix of
  the satellite's MQTT integration.
- `sat/<name>/state/#`: states. The bridge writes, the satellite reads.
- `sat/<name>/cmd/#`: commands. The satellite writes, the bridge reads.
- `sat/<name>/bridge/status`: availability of the bridge. The bridge writes, the satellite reads.
- `sat/<name>/status`: birth and last-will message of the satellite. The satellite writes, the bridge reads.

## Domain mapping

Overview. The action names for `actions` are listed per domain in the next subsection.

| Main-instance domain      | In the satellite       | Default actions               | Additionally allowable               |
|---------------------------|------------------------|-------------------------------|--------------------------------------|
| `light`                   | `light`                | on, off                       | brightness, color, color temperature |
| `switch`, `input_boolean` | `switch`               | on, off                       | none                                 |
| `cover`                   | `cover`                | open, close, stop             | position, tilt position              |
| `climate`                 | `climate`              | set temperature               | fan mode, preset mode                |
| `fan`                     | `fan`                  | on, off                       | speed percentage, direction          |
| `lock`                    | `lock`                 | none                          | lock, unlock                         |
| `number`, `input_number`  | `number`               | set value                     | none                                 |
| `select`, `input_select`  | `select`               | select option                 | none                                 |
| `button`, `input_button`  | `button`               | press                         | none                                 |
| `scene`                   | `scene`                | activate                      | none                                 |
| `script`                  | `button`               | start                         | none                                 |
| `sensor`, `binary_sensor` | same platform          | display only                  | none                                 |
| `media_player`            | decomposed, see US-007 | chosen parts                  | limits, list of sources              |
| `remote`                  | decomposed, see US-008 | listed activities and buttons | none                                 |

Everything that is not in the "Default actions" column must be explicitly allowed in the grant.

### Actions per domain

Each action calls a Home Assistant service on the main instance. The target entity is always the granted entity. Where a
value is involved, the limit key names the entry in `limits`.

`light`:

| Action       | Service          | Default | Limit key               |
|--------------|------------------|---------|-------------------------|
| `turn_on`    | `light.turn_on`  | yes     |                         |
| `turn_off`   | `light.turn_off` | yes     |                         |
| `brightness` | `light.turn_on`  | no      | `brightness` (0 to 255) |
| `color`      | `light.turn_on`  | no      |                         |
| `color_temp` | `light.turn_on`  | no      | `color_temp_kelvin`     |

`switch`, `input_boolean` (service domain equals the entity domain):

| Action     | Service             | Default | Limit key |
|------------|---------------------|---------|-----------|
| `turn_on`  | `<domain>.turn_on`  | yes     |           |
| `turn_off` | `<domain>.turn_off` | yes     |           |

`cover`:

| Action              | Service                         | Default | Limit key       |
|---------------------|---------------------------------|---------|-----------------|
| `open`              | `cover.open_cover`              | yes     |                 |
| `close`             | `cover.close_cover`             | yes     |                 |
| `stop`              | `cover.stop_cover`              | yes     |                 |
| `set_position`      | `cover.set_cover_position`      | no      | `position`      |
| `set_tilt_position` | `cover.set_cover_tilt_position` | no      | `tilt_position` |

`climate`:

| Action            | Service                   | Default | Limit key     |
|-------------------|---------------------------|---------|---------------|
| `set_temperature` | `climate.set_temperature` | yes     | `temperature` |
| `set_fan_mode`    | `climate.set_fan_mode`    | no      |               |
| `set_preset_mode` | `climate.set_preset_mode` | no      |               |

`fan`:

| Action           | Service              | Default | Limit key    |
|------------------|----------------------|---------|--------------|
| `turn_on`        | `fan.turn_on`        | yes     |              |
| `turn_off`       | `fan.turn_off`       | yes     |              |
| `set_percentage` | `fan.set_percentage` | no      | `percentage` |
| `set_direction`  | `fan.set_direction`  | no      |              |

`lock` (no default; every action must be listed):

| Action   | Service       | Default | Limit key |
|----------|---------------|---------|-----------|
| `lock`   | `lock.lock`   | no      |           |
| `unlock` | `lock.unlock` | no      |           |

`number`, `input_number` (service domain equals the entity domain):

| Action      | Service              | Default | Limit key |
|-------------|----------------------|---------|-----------|
| `set_value` | `<domain>.set_value` | yes     | `value`   |

`select`, `input_select` (service domain equals the entity domain):

| Action          | Service                  | Default | Limit key                             |
|-----------------|--------------------------|---------|---------------------------------------|
| `select_option` | `<domain>.select_option` | yes     | top-level `options` list of the grant |

`button`, `input_button` (service domain equals the entity domain):

| Action  | Service          | Default | Limit key |
|---------|------------------|---------|-----------|
| `press` | `<domain>.press` | yes     |           |

`scene`:

| Action     | Service         | Default | Limit key |
|------------|-----------------|---------|-----------|
| `activate` | `scene.turn_on` | yes     |           |

`script`:

| Action  | Service          | Default | Limit key |
|---------|------------------|---------|-----------|
| `start` | `script.turn_on` | yes     |           |

For `script`, the fixed `data` from the grant is passed as variables. Variables never come from the satellite.

`sensor`, `binary_sensor`: display only, no actions.

`media_player` (decomposed, US-007). The parts are chosen with `parts`; parts that are not chosen do not exist in the
satellite:

| Part       | Satellite entity (suffix)                                    | Command channel                             | Service on the main instance                                                                                      | Limit key      |
|------------|--------------------------------------------------------------|---------------------------------------------|-------------------------------------------------------------------------------------------------------------------|----------------|
| `power`    | `switch` (`power`)                                           | `set_power`                                 | `media_player.turn_on` for `ON`, `media_player.turn_off` for `OFF`                                                |                |
| `playback` | five `button`s (`play`, `pause`, `stop`, `next`, `previous`) | `play`, `pause`, `stop`, `next`, `previous` | `media_player.media_play`, `media_pause`, `media_stop`, `media_next_track`, `media_previous_track` for `PRESS`    |                |
| `volume`   | `number` (`volume`)                                          | `set_volume`                                | `media_player.volume_set` with `volume_level`                                                                     | `volume_level` |
| `mute`     | `switch` (`mute`)                                            | `set_mute`                                  | `media_player.volume_mute` with `is_volume_muted`: `ON` is true, `OFF` is false                                   |                |
| `source`   | `select` (`source`)                                          | `set_source`                                | `media_player.select_source` with `source`; allowed values from `sources`, narrowed to the entity's `source_list` |                |
| `title`    | `sensor` (`title`)                                           | none                                        | display only (attribute `media_title`)                                                                            |                |
| `state`    | `sensor` (`state`)                                           | none                                        | display only (the state text)                                                                                     |                |

All entities of one grant hang on ONE satellite device (named by `device`, else `name`, else the friendly name of the
entity, else the entity id; the identifier derives from the grant id, so two media players never merge; `suggested_area` is the area name of the
entity if it has an area). The entity name
is the part label (`Power`, `Play`, ..., `State`). Topics are `<root>/state/<grant_id>/<channel>` (state channels
`power`, `volume`, `mute`, `source`, `title`, `state`) and `<root>/cmd/<grant_id>/<channel>`. Command payloads: `ON` or
`OFF` (power, mute), `PRESS` (buttons), a plain decimal (volume: grant limit within 0 to 1, rejected outside, never
clamped), an exact source string. The power switch shows `OFF` for the main states `off` and `standby`, else `ON`
(`unknown` resets it). The volume number is reset instead of clamped if the main level lies outside the grant limit. The
`source` options are the grant's `sources` (grant order) intersected with the entity's `source_list`; without a state
snapshot they are the grant's list. A media route carries no entry of the `Action` set, so the log shows no action name
for a media command.

The limit `volume_level` is a number from 0 to 1.

`remote` (decomposed, US-008). One grant yields one satellite device (named by `device`, else `name`, else the friendly
name of the entity, else the entity id; its identifier derives from the grant, so two hubs never merge unless the grant
names the same `device`):

| Element      | Entity in the satellite                          | Suffix             | Service on the main instance                                        |
|--------------|--------------------------------------------------|--------------------|---------------------------------------------------------------------|
| `activities` | `select` named `Activity`, options in file order | `activity`         | `remote.turn_on` with the chosen activity; allowed values from list |
| `buttons`    | one `button` per entry, named from the key       | `button_<key>`     | `remote.send_command` with `command` and, if given, `device`        |
| display      | `binary_sensor` `Power` (device class `power`)   | `power`            | display only: `on` is `ON`, `off` is `OFF`, anything else unknown   |
| display      | `sensor` `Current activity`                      | `current_activity` | display only: the `current_activity` attribute                      |

- The power sensor always exists, so a remote grant is never invisible and shows unavailability. The activity sensor
  exists only where there is no activity select (read mode, or nothing listed); the select shows the running activity
  itself: its state is the `current_activity` attribute if it is one of the offered options, else unknown.
- Read mode, and control mode with nothing listed, have no command topic at all.
- Commands: the select takes one option string that must equal a listed activity byte for byte (no case folding, no
  trimming, no normalisation); a string that is not listed is `value_out_of_range`, as for `select`, and a payload that
  is not printable text is `invalid_payload`. A button takes exactly `PRESS`; the `command` and `device` are the
  grant's, never the message's. Each button has its own command topic `<root>/cmd/<grant_id>/button_<key>`; the activity
  select listens on `set_activity`.
- The grant's activity list is authoritative for what is offered and accepted; the `activity_list` attribute of the
  entity is not consulted at command time (a call for an activity the entity lacks fails on the main instance).
- There is no way to switch the hub off: the grant file has no key for it. An operator who needs it grants a free
  button with a fixed service.

Free button (`button:` entry): calls the fixed `service` with the fixed `data` from the entry. Both come from the grant
file only (FR-7). The service is matched against `blocked_services` (FR-12).

### Guarded entities

Locks and gates can be granted in principle, but never silently. An entity is a guarded entity if any of these applies:

- domain `lock`
- domain `cover` with device class gate, garage or door
- the entity or its device carries the label configured as `guarded_label` on the main instance, regardless of domain

The third case covers entities whose role is not visible from the outside, for example a dual switch integrated through
MQTT whose relay moves a gate. For all three cases there are no default actions: every action must be listed
individually in the grant.

## User Stories

### US-001: Package skeleton and command line

**Description:** As a developer I need an installable package with a command line so that all further parts have a
place.

**Acceptance criteria:**

- [ ] Subpackage with typer commands `run`, `check`, `acl`, `suggest` and `satellite-yaml`, each with `--help`
- [ ] Every command takes `--config <directory>` for the grant files
- [ ] Credentials for the main instance and the brokers come from environment variables or files, never from the grant
      file
- [ ] `mypy --strict` and the tests run without errors

### US-002: Load and validate the grant file

**Description:** As an operator I want to describe grants in YAML and see errors immediately, so that no unintended
grant arises.

**Acceptance criteria:**

- [ ] The schema from "Grant file" above is loaded into typed objects
- [ ] Unknown keys, unknown actions, duplicate entities and invalid limits abort with file, entry and reason
- [ ] An entry without `mode` is `read`
- [ ] Globally blocked domains and services (FR-12) cannot be lifted by any grant file
- [ ] Tests cover every error case
- [ ] `mypy --strict` runs without errors

### US-003: Connection to the main instance

**Description:** As the bridge I must read the states of granted entities and learn about changes.

**Acceptance criteria:**

- [ ] Connection through the WebSocket API with a token; the initial state of all granted entities is loaded
- [ ] State changes are processed only for granted entities
- [ ] On connection loss: reconnect with growing wait time, followed by a full reconciliation
- [ ] Tests run against a simulated WebSocket counterpart, not against a real instance

### US-004: Connection to the satellite brokers and topic schema

**Description:** As the bridge I need fixed topics per satellite so that the ACL stays simple and verifiable.

**Acceptance criteria:**

- [ ] Topics follow the schema in "Topic schema"
- [ ] The bridge reports its availability per satellite through a retained topic with a last will (`online`, `offline`)
- [ ] If the main instance is unreachable, availability is `offline`
- [ ] The bridge keeps one connection per satellite to its broker; the address comes from the `broker` block of the
      grant
      file, the credentials from environment variables or files
- [ ] On connection loss to a broker: reconnect and full reconciliation for that satellite. The other satellites keep
      running undisturbed

### US-005: Display standard domains

**Description:** As a satellite user I want to see granted entities with their current state.

**Acceptance criteria:**

- [ ] For every domain in the table "Domain mapping" the bridge publishes a discovery config and the state
- [ ] Only the state and the attributes needed for the mapping are passed on, no other attributes
- [ ] Every entity is attached in the satellite to a device taken from the grant file (`device`), else to the device of its area or the default device
- [ ] An entity in mode `read` has no command topic in the satellite
- [ ] Test: for every domain, an example state yields the expected discovery config and the expected state

### US-006: Control standard domains with fine-grained rights

**Description:** As an operator I want to define which actions and values a satellite may trigger.

**Acceptance criteria:**

- [ ] A command is executed only if topic, action and value match the grant
- [ ] Values outside the limits are rejected, not clamped to the limit
- [ ] In the satellite, the discovery config shows only the allowed capabilities and limits (for example `min_temp`,
      `max_temp`)
- [ ] The service and the target entity always come from the grant, never from the content of the message
- [ ] Tests: per domain one allowed command, one action that is not allowed, one value outside the limits, and one
      command to an unknown topic

### US-007: Decompose media players

**Description:** As a satellite user I want to operate a granted media player although MQTT has no media player.

**Acceptance criteria:**

- [ ] A media player appears as a device with selectable parts: power (`switch`), playback buttons (`button`), volume
      (`number`), mute (`switch`), source (`select`), state and title (`sensor`)
- [ ] The grant file determines which parts exist. Parts that are not chosen do not exist in the satellite
- [ ] Volume limits and a list of allowed sources can be set
- [ ] Tests for every part in both directions

### US-008: Remotes, scripts and scenes

**Description:** As a satellite user I want to start activities of a universal remote hub and trigger granted scripts
and scenes.

**Acceptance criteria:**

- [ ] A `remote` entity appears as a device with a `select` for the activity and named `button` entities for buttons.
      The list of activities and buttons is in the grant file
- [ ] A script appears as a `button`, a scene as a `scene`. Parameters for scripts are fixed in the grant file and never
      come from the satellite
- [ ] A freely defined button can trigger a fixed service call with fixed data. This covers entities of custom REST
      integrations
- [ ] Tests for each of the three forms

### US-009: Revocation, cleanup and reconciliation

**Description:** As an operator I want a revoked grant to disappear from the satellite and not remain as a leftover.

**Acceptance criteria:**

- [ ] At startup the bridge compares the retained discovery topics of each satellite with the grant file and deletes
      surplus ones together with their state topics
- [ ] When a satellite reports in after a restart, the bridge publishes discovery and states again
- [ ] If a granted entity disappears on the main instance, it is shown as unavailable in the satellite and reported in
      the log
- [ ] Tests for revocation, renaming and restart of the satellite

### US-010: Generate broker configuration

**Description:** As an operator I want to generate the configuration of each satellite broker from the same source so
that it does not drift by hand.

**Acceptance criteria:**

- [ ] `acl` prints, per satellite, the Mosquitto ACL lines for its broker: one user for the satellite, one for the
      bridge
- [ ] The satellite may write only command and status topics. This is a second safeguard: the separation of satellites
      from each other is already provided by the separate brokers
- [ ] The command writes to no broker; it only prints text
- [ ] Test: the output for two example satellites matches the expected files

### US-011: Check grants against the main instance

**Description:** As an operator I want to know before startup whether all grants fit the main instance.

**Acceptance criteria:**

- [ ] `check` reports entities that do not exist, unsupported domains, sources and activities that the entity does not
      have, and limits outside what the entity itself allows
- [ ] `check` only reads and calls no service
- [ ] Non-zero exit code on every finding

### US-013: Generate YAML for bundled media players

**Description:** As a satellite user I want the familiar media player card, not five single entities.

**Acceptance criteria:**

- [ ] `satellite-yaml` generates, per satellite, a package for `configuration.yaml` that bundles the parts of each
      decomposed media player into a Universal Media Player
- [ ] The package contains only references to entities of the satellite, no credentials
- [ ] Test: the output for an example media player matches the expected file

### US-014: Log

**Description:** As an operator I want to trace who triggered or attempted what, and when.

**Acceptance criteria:**

- [ ] Every command produces a structured line with time, satellite, grant, action, value and result
- [ ] Rejected commands state the reason, one of `unknown_topic`, `action_not_allowed`, `value_out_of_range`,
      `invalid_payload`, `rate_limited`
- [ ] Credentials never appear in the log

### US-015: Suggest grants

**Description:** As an operator I do not want to write YAML entries by hand for every light.

**Acceptance criteria:**

- [ ] `suggest` prints ready-made YAML entries in mode `read` for given entities or an area
- [ ] The command changes no file and only reads the main instance

### US-016: Rate-limit commands

**Description:** As an operator I want to catch loops and nonsense before they load devices.

**Acceptance criteria:**

- [ ] A maximum number of commands per time period can be set per satellite and per grant
- [ ] Commands over the limit are rejected, not delayed and replayed later
- [ ] The rejection is in the log with the reason `rate_limited`
- [ ] Tests: under the limit, over the limit, allowed again after the period has passed

### US-017: Locks and gates only explicitly

**Description:** As an operator I want to be able to grant locks and gates without a forgotten entry opening them. This
also applies to entities that are technically only a switch but move a gate.

**Acceptance criteria:**

- [ ] The name of the label is in the global configuration (`guarded_label`)
- [ ] The bridge reads labels of entity and device from the main instance, at startup and on changes
- [ ] A guarded entity in mode `control` without a list of actions is display-only in the satellite. This applies to
      `lock`, gate `cover` and every entity with the label, whatever its domain
- [ ] `check` points out every grant that makes a guarded entity controllable and states the reason for the
      classification
- [ ] Tests: `switch` with label without a list is rejected, with a list only the named actions, `switch` without label
      with the default, label set afterwards

## Functional Requirements

- FR-1: The bridge passes on only entities that are in the grant file of the respective satellite. Without an entry
  there is no state, no discovery and no command.
- FR-2: The bridge holds one connection to the main instance and one per satellite to its broker. It never connects to
  the main instance's broker. A satellite connects only to its own broker, never to the bridge, the main instance, its
  broker or the broker of another satellite.
- FR-3: Every grant has a mode, `read` or `control`. The default is `read`.
- FR-4: In mode `control` a list of allowed actions applies. If it is missing, the domain default from the table
  "Domain mapping" applies.
- FR-5: For numeric values a lower and an upper limit can be set, for choice values a list of allowed options.
- FR-6: A command outside the grant is rejected and logged. It is never clamped, reinterpreted or partially executed.
- FR-7: Service name, target entity and fixed service data come exclusively from the grant file. From the MQTT message
  only the value of the respective action is taken, and it is checked against a fixed type.
- FR-8: The bridge does not evaluate templates from messages of the satellites.
- FR-9: The bridge publishes discovery configs and states as retained messages and cleans them up on revocation.
- FR-10: The bridge reports its availability per satellite. All entities of the satellite depend on it.
- FR-11: After every connection to the main instance or to a broker, the bridge reconciles all states completely.
- FR-12: A global configuration blocks domains and services for all satellites. `blocked_domains` blocks every action of
  the listed domains. `blocked_services` lists `domain.service` entries, matched against the Home Assistant service an
  action would call and against the `service` of free buttons. No grant file can lift a block. Example:
  `blocked_domains: [example_domain]`, `blocked_services: [example_domain.example_service]`. Design fact of this
  version: the HVAC mode of a `climate` entity is display-only, because `set_hvac_mode` is not among the actions the
  climate mapping offers.
- FR-13: From the grant files, the bridge generates the user and ACL lines for each satellite's broker as text.
- FR-14: From the grant files, the bridge generates the YAML package for bundled media players.
- FR-16: The bridge keeps a log of all commands with their result.
- FR-17: Changes to the grant files take effect on restart. A faulty file prevents startup.
- FR-18: If the bridge fails, the main instance keeps running unchanged, and the satellites show their entities as
  unavailable.
- FR-19: Commands can be rate-limited: a maximum number per time period per satellite and, if given, differently per
  grant. A command over the limit is rejected and logged with the reason `rate_limited`. Without a setting there is no
  rate limit.
- FR-20: Guarded entities have no default actions. Without an explicit list they are display-only, even in mode
  `control`. Guarded entities are `lock`, `cover` with the device class gate, garage or door, and every entity that
  carries, itself or through its device, the label named in the global configuration.
- FR-21: The label only tightens. It grants nothing and lifts no block. The bridge reads the labels at startup and on
  every change of the entity or device list of the main instance. If an already controllable entity newly gets the
  label and has no list of actions, it immediately becomes display-only, and this is reported in the log.

## Hardening rules

These rules were added after an independent security review of the first implementation. They tighten the requirements
above and never loosen them.

Configuration files:

- The global file must be named exactly `global.yaml`. A differently spelled name (`global.yml`, `Global.yaml`) is
  rejected as a misnamed global file, and a `global.yaml` that is not a readable regular file is an error. Satellite
  files end in `.yaml` or `.yml` (case-insensitive). Entries whose name starts with a dot and plain sub-directories are
  ignored, so that mounted configuration volumes work. Every other entry in the directory is an error.
- A file larger than 1 MiB, anchors, aliases, merge keys (`<<`), explicit tags, duplicate keys and nesting deeper than
  32 levels are rejected.
- Plain scalars follow the YAML 1.2 core schema: only `true` and `false` are booleans, and `yes`, `no`, `on`, `off`,
  `010`, `0x1f`, `1_0` and `1:30` stay strings. Fields are not coerced: `tls` must be a real boolean, and a number is
  never accepted where a name is expected.
- The topic root, every grant id and every remote button key must yield valid topics within the length limits. Two
  grants that would produce the same discovery topic, unique id, suggested entity id, state topic or command topic are
  an error that names both grants. All of this is checked when the configuration is loaded, for every command.
- `guarded_label` is compared with label id and label name, ignoring case and surrounding white space. `check` reports
  a problem when it matches no label of the main instance, and the bridge logs a warning.
- `blocked_services` entries are not checked against a list of known services, because a free button may call any
  service. `check` reports entries that match nothing the configuration could call, so that a typing error is noticed.

Guard classification:

- The device class of a cover is taken from its state and from the entity registry. The classification is repeated
  when a granted entity reports its first state or changes its device class.
- A guard that was recognised stays in force until the bridge restarts, even if the label or device class disappears.
- While the labels cannot be read again after a change, every command is rejected until the read succeeds.
- `check` also inspects free buttons: a fixed target that is a guarded entity is pointed out, as is a target that
  cannot be resolved to entities.

Command decision:

- A numeric value is accepted only if its range is bounded on both sides by the grant's limit or by a bound the entity
  itself reports. This concerns `number` values, the climate target temperature and the light colour temperature. When
  the entity is absent, unavailable or reports no bounds and the grant sets no limit, the value is rejected.
- A cover grant with `set_position` or `set_tilt_position` can send 0 or 100 and so close or open the cover fully
  without `close` or `open` being granted. `limits` narrow this. `check` points it out for guarded covers.
- A retained command message is never executed. A command that arrives while the main instance is not connected is
  logged as failed and dropped.

Operation:

- The connection to every satellite broker is started at start-up. Until the main instance has been read, and whenever
  the plan of a satellite cannot be built, the bridge status of that satellite is `offline`.
- A satellite cannot slow down the others: its messages have their own bounded budget, oversized payloads are cut off
  before they are queued, and repeated birth messages lead to at most one full reconciliation per interval.
- Warnings for rejected commands are rate-limited per satellite. Above that rate the full record is written at debug
  level, and a summary line states how many were suppressed.
- While a main entity is unavailable, its last known capabilities stay in the discovery config and only its
  availability changes.
- The expected state topics follow the grant, so a narrowed grant loses its surplus retained topics.

## Non-Goals

- The return path for presence was not part of the first version; it is described under "Return path for presence".
- No time windows, time-dependent or state-dependent rules in the first version, see "Later additions".
- No grants through labels and no automatic grant of new entities.
- No access of satellites to history, logbook or statistics of the main instance.
- No camera images and no media browser function in the first version.
- No push notifications from the main instance to the phones of satellite users.
- No user interface for the grants. The YAML file is the interface.
- No setup of the broker, the satellites or the container platform. For this the bridge only delivers ACL and YAML as
  text.
- No reloading of the configuration during operation.

## Later additions

Not part of the first version and not built. The design must merely not block them.

### Return path for presence

Built after the first version. If the companion app knows only the satellite, the main instance no longer learns the
location of the phone. The satellite returns it:

- A satellite file may carry a `presence` block that names trackers (`id`, `[a-z0-9_]+`) and an optional rate limit per
  tracker. Without the block the satellite may report nothing, and the generated ACL gives it no write access.
- The satellite publishes a JSON object to `<root>/presence/<id>` on its broker. Accepted fields, all numeric:
  `latitude` and `longitude` (required), `gps_accuracy`, `altitude`, `vertical_accuracy`, `course`, `speed`. Every
  field has a fixed range; a value outside it is rejected, never clamped.
- Any other key, any text (a state such as `home`, a zone name), a duplicate key, a non-finite number, an over-long
  payload, an unknown tracker and a retained message are discarded. Every rejection has a reason from a fixed set and
  is logged without the values of the message.
- The bridge serialises an accepted position anew and calls `mqtt.publish` through the API of the main instance,
  retained, on `<presence_topic_prefix>/<satellite>/<id>`. The prefix comes from `global.yaml`, the rest from the
  satellite file; no part of the topic comes from a message. If `mqtt.publish` is globally blocked, a satellite file
  with a `presence` block is refused.
- The main instance feeds an MQTT `device_tracker` from that topic (`json_attributes_topic`), which a `person` accepts.
  It derives the zones from the coordinates itself; the satellite's own notion of `home` is never transferred.
- A position is forwarded at once or dropped (main instance unreachable, rate limit), never queued.
- The satellite reports whatever it wants. Presence can therefore be forged.

### Conditional grants

A grant, or single actions of a grant, may only be used while a condition holds. Examples: a script may only be started
while a certain person is not at home, or a media player may only be switched on between 08:00 and 14:00.

- A grant gets an optional `conditions` block. All listed conditions must hold (logical and). A list of alternatives
  (logical or) is possible where needed. Sketch with invented entities:

  ```yaml
  - entity: script.example_good_night
    mode: control
    conditions:
      - state: {entity: person.example_person, is_not: home}
      - time: {after: "08:00", before: "14:00"}
  ```

- Condition kinds: the state of an entity of the main instance (equal, not equal, one of a list) and a time window
  (start and end as local time of the main instance, optionally restricted to weekdays, windows across midnight allowed).
- The bridge evaluates every condition itself, at the moment the command arrives, against the state it holds from the
  main instance and against its own clock. Nothing a satellite sends is used as input for a condition. In particular the
  return path for presence above is not a valid source, because it can be forged.
- An entity used in a condition is read by the bridge but not passed on to the satellite unless it is granted itself.
- If a condition does not hold, the command is rejected with a new reason `condition_not_met` and logged like every
  other rejection. If the state needed for a condition is unknown or the entity is missing, the condition does not hold.
- A condition restricts only commands. The state of the entity stays visible in the satellite. Whether the satellite
  additionally shows the entity as not controllable while the condition does not hold is left open.
- Conditions only tighten. They never grant anything and never lift a global block or the rules for guarded entities.
- Time zone and daylight saving time follow the configuration of the main instance. A wrong clock on the bridge host
  shifts every window, so the container needs a reliable time source.
- `check` reports conditions that refer to entities missing on the main instance and time windows that can never hold.

### Time budgets

Instead of a time window, a grant gets a maximum duration of use per day, for example two hours of television.

- The budget belongs to a grant or to a named group of grants that share it.
- The bridge measures the time from the state of the main instance (for example the media player being on), not from
  the commands of the satellite. Use that was started on the main instance counts as well. Whether that is wanted is to
  be decided per budget.
- While the budget is used up, commands that would start or continue the use are rejected with a new reason
  `budget_exhausted`. Switching off stays allowed. Whether the bridge also switches the device off when the budget runs
  out is left open, because that would be the first action the bridge takes on its own.
- The counters must survive a restart of the bridge. That needs persistent storage, which the first version does not
  have. Decided for later additions: the bridge may keep state in an SQLite database on a local or block-device volume
  mounted by exactly one bridge instance. A network file system (NFS and similar) is not suitable, because file locking
  and the write-ahead log are unreliable there. The database holds counters and pending requests, never credentials.
  What applies when the database is lost (budget counted as fresh or as used up) is to be fixed per feature.
- The day boundary follows the time zone of the main instance.
- The satellite can show the remaining time as a sensor.

### Grants with an expiry date

A grant gets an optional `valid_until` (and optionally `valid_from`), for example for guests or for an exception.

- Outside the period the grant is treated as if it were not in the file: no discovery, no state, no command.
- The bridge removes the entities from the satellite when the period ends, without a restart.
- `check` reports grants that have already expired.

### Approval on request

A command is not executed at once but waits for the approval of another person.

- A grant marks actions as `requires_approval` and names who approves.
- The bridge raises the request on the main instance, for example as an actionable notification, and executes the
  service call only after an approval arrives through the API of the main instance. Without an answer the request
  expires after a fixed time and is logged as rejected.
- The approval never comes over a broker of a satellite. Each request is bound to exactly one command with its checked
  value and can be used once.
- Pending requests are limited in number, so that a satellite cannot flood the approver.

### Notifying the operator

The bridge reports conspicuous behaviour to the operator on the main instance.

- Triggers: many rejections of one satellite within a short time, commands for guarded entities, a satellite or a
  broker that stays unreachable, and a guarded label that turns a controllable entity into a display.
- The notification goes out through a notify service of the main instance that is named in the global configuration.
  The notifications themselves are rate-limited.
- The message contains satellite, grant, action and reason, and no credentials.

### Health and metrics of the bridge

An endpoint for monitoring by the container platform.

- A liveness and a readiness check: ready means connected to the main instance and to every satellite broker.
- Counters for commands by result and rejection reason, for reconnects and for the time of the last reconciliation, for
  example in Prometheus format.
- The endpoint only reads, needs no credentials of the main instance and exposes no entity names unless that is switched
  on.

### Dry run

A mode in which the bridge checks and logs every command but calls no service.

- Discovery and states are published as usual, so the satellite looks complete.
- Every command that would have been executed is logged with the result `dry_run` and the exact service call.
- The mode is switched on for the whole bridge or per satellite and is clearly visible in the log at start-up and in the
  bridge status. It suits the pilot, in which nothing real is to be switched.

## Technical notes

- **Location:** The code lives in this public repository and contains no private data; grant files and deployment are
  the operator's private configuration. Rules for the code: see `AGENTS.md`.
- **Discovery suffices:** A discovery config takes the same options as an MQTT entry in `configuration.yaml` and can in
  addition group entities into devices and remove them again. For MQTT entities there is therefore no reason for YAML in
  the satellite. This was verified on 2026-12-09, see "Verified against Home Assistant".
- **Exception, media player:** Bundling the parts into one card needs a Universal Media Player. It is not an MQTT entity
  and can only be set up through YAML (see "Verified against Home Assistant", item 6), hence US-013.
- **Token of the bridge:** Home Assistant has no restricted tokens. The bridge's token can do everything on the main
  instance. The bridge is therefore the trusted point of the whole construction: little code, no evaluation of foreign
  content, the token kept as a secret.
- **One broker per satellite:** one additional Mosquitto per satellite, running as a container (for example in
  Kubernetes), only for this satellite and the bridge. Reasons:
  - The main instance's broker holds the command topics of real devices, for example relays integrated through MQTT. An
    ACL mistake there would let a satellite switch devices behind the bridge's back. A separate broker does not have
    these topics.
  - The separation of satellites from each other no longer depends on an ACL. On its broker a satellite finds only its
    own data, and a mistake there affects only itself.
  - A satellite is a self-contained unit of Home Assistant, broker and grant file. Another satellite changes nothing for
    the existing ones.
  - ACL changes and restarts affect no devices and need no intervention on the main instance.
  - The brokers need no address outside the container network. A network rule can additionally ensure that only the
    matching satellite and the bridge reach a broker.
- **Price:** one more small service per satellite and one more connection of the bridge. Both are small.
- **Login remains necessary:** every broker requires user and password, different for each satellite.
- **User of the bridge:** full access on every satellite broker. On the main instance's broker the bridge has no user.
- **All effect through the API:** The bridge acts on the main instance only through its WebSocket API. It never writes
  device topics itself. Whether an entity there is connected through MQTT, KNX or a custom integration, it neither sees
  nor needs to know.
- **Own service, no integration:** The bridge runs next to Home Assistant as a container, not as a custom integration
  inside it. An error or crash of the bridge therefore does not hit the main instance, the bridge is independent of core
  updates and needs no installation on the Home Assistant host. The price is the token (see above).
- **A satellite can only deceive itself on its broker:** The bridge trusts only command and status topics and validates
  every content.
- **Own discovery prefix per satellite:** The satellite may neither read nor write the `homeassistant/` prefix of the
  main instance. Its birth message is changed to `sat/<name>/status`.
- **Label is no grant:** Grants stay in YAML only. The label on the main instance merely classifies an entity as a
  guarded entity and thereby makes the rules stricter.
- **Verify without switching:** Tests run against simulated counterparts. On a real system the bridge only reads. A
  pilot switches only helpers created for the purpose, no lights, shutters, valves, pumps or gates.
- **Changes to the brokers and the main instance** (applying ACLs, creating users and tokens) are done by hand and only
  after approval.

## Verified against Home Assistant

Two statements that the first draft marked as unverified were checked on 2026-12-09 against the official documentation
(https://www.home-assistant.io/integrations/mqtt/ and the per-platform pages
`https://www.home-assistant.io/integrations/<platform>.mqtt/`) and the core source (`homeassistant/components/mqtt/` and
`homeassistant/components/universal/` on the `dev` branch).

1. **Discovery payloads are validated like configuration entries (confirmed).** The documentation says:
   "The payload must be a serialized JSON dictionary and will be checked like an entry in your configuration.yaml file
   if a new device is added, with the exception that unknown configuration keys are allowed but ignored." This applies
   to every platform the mapping uses: `light` (the bridge uses `schema: json`), `switch`, `cover`, `climate`, `fan`,
   `lock`, `number`, `select`, `button`, `scene`, `sensor` and `binary_sensor`. Consequences for the implementation:
   - Unknown keys are silently ignored in discovery, so a typo is not reported by the satellite. Tests must pin the
     exact keys.
   - The `device` block is only used when the entity has a `unique_id`, and at least one of `identifiers` or
     `connections` is required.
   - `origin` is recommended for single-component discovery.
   - An empty retained payload on the config topic removes the entity.
   - The satellite's birth message must be configured to `<prefix>/<name>/status` (`online` and `offline`).
   - The discovery topic format is `<discovery_prefix>/<component>/[<node_id>/]<object_id>/config`. The `<object_id>`
     in the topic does not influence the entity id.
2. **`default_entity_id` instead of `object_id`.** The config option `object_id` was deprecated in Home Assistant
   2025.10 in favour of `default_entity_id` and is no longer handled on the current `dev` branch. The bridge uses
   `default_entity_id`.
3. **Availability.** The `availability` list (entries `topic`, `payload_available` default `online`,
   `payload_not_available` default `offline`) with `availability_mode: all|any|latest` (default `latest`) is valid
   on all MQTT platforms and cannot be combined with `availability_topic`. The bridge uses two topics with
   `availability_mode: all`: the bridge status topic (last will) and a per-entity availability topic, for entities
   that disappeared on the main instance (US-009).
4. **`light` with `schema: json`.** State and command are JSON with `state` (`ON` or `OFF`), `brightness`, `color_mode`,
   `color_temp` and `color` (`r`, `g`, `b` or `h`, `s` or `x`, `y`). Colour temperature is in mireds unless
   `color_temp_kelvin: true` is set; the bridge sets it. `supported_color_modes` must contain only `onoff` or only
   `brightness` if either of those is used.
5. **No MQTT `media_player` and no MQTT `remote` platform (confirmed).** Both are absent from `SUPPORTED_COMPONENTS` in
   `homeassistant/components/mqtt/const.py`, hence the decomposition.
6. **Universal Media Player (US-013), partially confirmed.** The integration has no config flow in core
   (`homeassistant/components/universal/` contains no `config_flow.py`; it only defines a platform schema and
   `async_setup_platform`), so it is configured through YAML (`media_player: - platform: universal`). The documentation
   page (https://www.home-assistant.io/integrations/universal/) describes only the YAML way but does not literally say
   "only". Its `attributes` mapping accepts `entity_id|attribute` or a bare entity id (state), from any entity, and
   `commands` take normal action calls, so the decomposed MQTT parts (switch, number, select, button, sensor) can back
   it. A third-party custom integration offering a UI exists but is not used.
7. **Not verified by running a system.** Per-platform behaviour was confirmed from documentation and source reading, not
   by running a Home Assistant instance. This must be covered by tests and by the pilot.
8. **Per-platform facts the mapping relies on.** Read from the platform pages
   `https://www.home-assistant.io/integrations/<platform>.mqtt/` (source: `home-assistant.io`, `current` branch,
   `source/_integrations/<platform>.mqtt.markdown`) on 2026-12-09. This is documentation reading, not a running
   instance. The `unique_id` of two configs for one grant (before and after a guard change) is the same, so the old
   config must be removed before the new one is published.

   | Platform      | Required keys          | Command options the bridge emits                                             | Surprising or relied-on facts                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
   |---------------|------------------------|------------------------------------------------------------------------------|-------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
   | light (json)  | command_topic          | command_topic                                                                | schema: json; color_temp_kelvin: true; brightness is a flag for rgb modes (default false); flash and transition default to true and are sent as false; supported_color_modes is only [onoff] or only [brightness] if used                                                                                                                                                                                                                                                                                                                                                                                                                 |
   | switch        | command_topic          | command_topic                                                                | payloads ON/OFF cannot be disabled; state None resets to unknown                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
   | cover         | none                   | command_topic, set_position_topic, tilt_command_topic                        | command_topic is optional; payload_open, payload_close and payload_stop may be null in discovery; payload_stop_tilt cannot be disabled; tilt open/close publish tilt_max/tilt_min to tilt_command_topic; state topic: None resets; position_topic and tilt_status_topic document no reset, so nothing is published when the value is missing                                                                                                                                                                                                                                                                                              |
   | climate       | none                   | temperature_command_topic, fan_mode_command_topic, preset_mode_command_topic | all command topics optional; modes must be a subset of auto, off, cool, heat, dry, fan_only (an empty list is not documented, so a single off is sent when none maps); mode_state_topic always sent (without it the mode is optimistic); without mode_command_topic the mode is display only; min_temp and max_temp default to 7 and 35 C (44.6 and 95 F), so they are sent only together with temperature_command_topic and only for a range bounded on both sides; None resets mode, action, current temperature, target temperature, fan mode and preset mode; target temperature, fan and preset need their command topic to be shown |
   | fan           | command_topic          | command_topic, percentage_command_topic, direction_command_topic             | retain defaults to true (the bridge sends false); percentage 0 means off in Home Assistant; None resets the state and (payload_reset_percentage, default None) the percentage; no reset documented for direction (nothing is published when missing)                                                                                                                                                                                                                                                                                                                                                                                      |
   | lock          | command_topic          | command_topic                                                                | payload_open and code_format are not sent, so no open and no code; payloads LOCK/UNLOCK cannot be disabled; state None resets to unknown                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
   | number        | command_topic          | command_topic                                                                | min defaults to 1 and max to 100 (min below max is assumed, the page does not say), so both are sent, from a range bounded on both sides (else a placeholder 0 to 1 and the grant is offline); step: smallest value 0.001, default 1, omitted below; payload_reset defaults to None; empty state payload is ignored; mode is auto, box or slider                                                                                                                                                                                                                                                                                          |
   | select        | command_topic, options | command_topic                                                                | options may be empty; payload is the option text; state None resets to unknown; empty payload is ignored                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
   | button        | command_topic          | command_topic                                                                | payload_press defaults to PRESS; no state topic                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
   | scene         | none                   | command_topic                                                                | command_topic optional (a scene without it does nothing, so it is created only when activatable); payload_on defaults to ON; no state topic                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
   | sensor        | state_topic            | none                                                                         | options requires device_class enum, may not be empty and excludes unit and state_class; None resets to unknown only where a numeric value is expected (device_class, state_class, unit_of_measurement or suggested_display_precision set), a plain text sensor would show the text None and an enum sensor rejects a payload outside options, so those get the placeholder unknown (added to options for enum); empty payload is ignored                                                                                                                                                                                                  |
   | binary_sensor | state_topic            | none                                                                         | payloads ON/OFF; device_class lock means ON is unlocked; no reset payload documented (None is sent for unknown, unverified)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |

9. **Universal Media Player options (US-013).** Read from https://www.home-assistant.io/integrations/universal/ (source:
   `home-assistant.io`, `current` branch, `source/_integrations/universal.markdown`) on 2026-12-09; documentation
   reading, not a running instance.
   - `commands` take action calls: `action`, `target`, `data` (or a list of actions); command names include `turn_on`,
     `turn_off`, `select_source`, `volume_set`, `volume_up`, `volume_down`, `volume_mute`, `media_play`, `media_pause`,
     `media_stop`, `media_previous_track`, `media_next_track`, `play_media`. The page's examples use the variables
     `{{ source }}` (`select_source`) and `{{ volume_level }}` (`volume_set`).
   - `volume_mute`: the page says it "should toggle the mute setting" and lists no variable for it. The variable name
     `is_volume_muted` that the generated package tests is NOT on the page; it is assumed from the attribute name and
     must be checked in the pilot.
   - `attributes` map a name to a bare entity id (its state) or `entity_id|attribute`, for example `is_volume_muted`,
     `state`, `source`, `source_list` and `volume_level`; "most, if not all" media player attributes can be overridden.
     `media_title` is not among the examples, so overriding it is assumed.
   - `state` should be given together with `turn_on` and `turn_off`; `is_volume_muted` with `volume_mute`; `source` and
     `source_list` with `select_source`. `is_volume_muted` should be true or the on state when muted.
   - `name` is required; `unique_id`, `device_class`, `children`, `state_template` and `active_child_template` are
     optional. A player without `children` is allowed by the schema description; this was not run.

## Success criteria

- With the credentials of one satellite, neither the main instance's broker nor the broker of another satellite can be
  read or written.
- Every command outside the grant is rejected and appears in the log. The tests cover every rejection reason.
- A state change on the main instance is visible in the satellite in under one second, and a command takes effect in
  under one second.
- After a restart of the bridge, a broker, a satellite or the main instance, all states are correct again without
  intervention.
- A revoked grant has disappeared from the satellite after the bridge restarts.
- A new satellite arises from a grant file, its own broker with the generated ACL and the generated YAML package,
  without a change to the code.

## Open questions

- Does the broker run in the same pod as its satellite, or as a separate service next to it?
- Is a way needed for notifications from the main instance to the satellites (as `notify` or `event`)?
- Should satellites be allowed to have their own automations on granted entities? The bridge cannot prevent it, but the
  fine-grained rights apply in that case as well.
- Is a restart enough for configuration changes, or will reloading be needed later after all?
