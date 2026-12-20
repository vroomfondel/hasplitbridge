[![PyPI](https://img.shields.io/pypi/v/hasplitbridge?logo=pypi&logoColor=white)](https://pypi.org/project/hasplitbridge/)
[![lint, mypy and pytests](https://github.com/vroomfondel/hasplitbridge/actions/workflows/lintnmypyntests.yml/badge.svg)](https://github.com/vroomfondel/hasplitbridge/actions/workflows/lintnmypyntests.yml)
[![BuildAndPushMultiarch](https://github.com/vroomfondel/hasplitbridge/actions/workflows/buildmultiarchandpush.yml/badge.svg)](https://github.com/vroomfondel/hasplitbridge/actions/workflows/buildmultiarchandpush.yml)
![Cumulative Clones](https://img.shields.io/endpoint?logo=github&url=https://gist.githubusercontent.com/vroomfondel/610060000db1a7918f0f11999c77978c/raw/hasplitbridge_clone_count.json)
[![GHCR Pulls](https://img.shields.io/endpoint?url=https://gist.githubusercontent.com/vroomfondel/610060000db1a7918f0f11999c77978c/raw/hasplitbridge_ghcr_downloads.json)](https://github.com/vroomfondel/hasplitbridge/pkgs/container/hasplitbridge)
[![GHCR latest tag](https://ghcr-badge.egpl.dev/vroomfondel/hasplitbridge/latest_tag?label=ghcr.io&color=blue)](https://github.com/vroomfondel/hasplitbridge/pkgs/container/hasplitbridge)
[![GHCR image size](https://ghcr-badge.egpl.dev/vroomfondel/hasplitbridge/size?tag=latest&label=image%20size&color=blue)](https://github.com/vroomfondel/hasplitbridge/pkgs/container/hasplitbridge)

# hasplitbridge

## What it is

Home Assistant has no fine-grained user permissions: whoever can log in can see and control everything. `hasplitbridge` works around this by splitting access across instances. Each household member gets a small Home Assistant instance of their own (a "satellite") that only speaks MQTT and is connected to its own MQTT broker. The bridge reads the entities that were explicitly granted from the main instance over its WebSocket API, creates them in the satellite via MQTT discovery, and translates commands coming from the satellite into service calls on the main instance. Anything that is not explicitly granted is refused.

The bridge is small, strictly typed and well tested on purpose, because its token can do everything on the main instance and the code has to be easy to audit.

## Architecture

```
  +------------------+   WebSocket API   +--------+   MQTT   +---------------+      +-------------------+
  | main Home        | <===============> | bridge | <======> | MQTT broker   | <==> | satellite Home    |
  | Assistant        |                   |        |          | (one per      |      | Assistant (one    |
  |                  |                   |        |          |  satellite)   |      |  per person)      |
  +------------------+                   +--------+          +---------------+      +-------------------+
```

- The bridge is the only component that talks to the main instance.
- Every satellite has its own broker and its own credentials; broker ACLs restrict it to its own topics.
- Satellites never reach the main instance and never reach each other.

## Installation

From PyPI (requires Python 3.14):

```console
$ pip install hasplitbridge
$ hasplitbridge --help
```

As a container image (amd64 and arm64), tagged `latest` and with the version (for example `0.0.3`):

```console
$ docker pull ghcr.io/vroomfondel/hasplitbridge:latest
```

The image runs `python -m hasplitbridge run` by default and expects the grant files under `--config`; see [Configuration](#configuration) for a complete `docker run` example.

## Grant file example

One grant file per satellite lives in the directory passed with `--config`:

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

## Presence return path

If the companion app of a household member knows only the satellite, the main instance no longer learns where that phone is. A satellite file may therefore name trackers whose position the satellite reports back:

```yaml
presence:
  trackers:
    - id: phone
  rate_limit: {count: 30, seconds: 60}   # optional, per tracker; this is the default
```

The satellite publishes a JSON object to `<root>/presence/<id>` (not retained), for example from an automation on its own `device_tracker`:

```yaml
automation:
  - alias: Report phone position
    triggers:
      - trigger: state
        entity_id: device_tracker.example_phone
    conditions:
      - condition: template
        value_template: "{{ state_attr('device_tracker.example_phone', 'latitude') is number }}"
    actions:
      - action: mqtt.publish
        data:
          topic: sat/example/presence/phone
          payload: >-
            {% set keys = ['latitude', 'longitude', 'gps_accuracy', 'altitude', 'vertical_accuracy', 'course', 'speed'] %}
            {% set ns = namespace(d={}) %}
            {% for key in keys if state_attr('device_tracker.example_phone', key) is number %}
              {% set ns.d = dict(ns.d, **{key: state_attr('device_tracker.example_phone', key)}) %}
            {% endfor %}
            {{ ns.d | tojson }}
```

The bridge accepts only configured trackers and only these numeric fields, each inside a fixed range; `latitude` and `longitude` are required. Anything else (a text such as `home`, a zone, an unknown key, a retained message, a value out of range) is discarded and logged without the values. An accepted position is serialised anew by the bridge and published by the main instance itself (`mqtt.publish`, retained) on `<presence_topic_prefix>/<satellite>/<id>`; `presence_topic_prefix` is a key of `global.yaml` and defaults to `hasplitbridge/presence`. The main instance needs the MQTT integration and one tracker per topic:

```yaml
mqtt:
  - device_tracker:
      name: Example phone
      unique_id: hasplitbridge_presence_example_phone
      json_attributes_topic: hasplitbridge/presence/example/phone
      source_type: gps
```

That tracker can be attached to a `person`. The main instance derives `home` and every other zone from the coordinates with its own zones; the satellite never sends a state. A position is forwarded at once or dropped, never queued. `hasplitbridge acl` adds `topic write <root>/presence/#` for the satellite only if its file has a `presence` block. A satellite reports whatever it wants, so a position can be forged: do not let it open anything.

### Showing trackers in a satellite

The opposite direction needs no extra block: a `person` or `device_tracker` of the main instance is granted like a sensor (always display only) and appears in the satellite as an MQTT `device_tracker`:

```yaml
grants:
  - entity: person.example_person
```

The bridge forwards only the numeric position fields listed above. Without valid coordinates it reports the home zone for the state `home`, no zone for `not_home`, and nothing otherwise; no zone name and no other attribute of the main instance reaches the satellite. The satellite derives its own zones from the coordinates.

### Showing an alarm control panel

An `alarm_control_panel` can only be granted for reading. It appears in the satellite as a `sensor` with device class `enum` whose state is the panel's raw state (`disarmed`, `armed_home`, `armed_away`, `armed_night`, `armed_vacation`, `armed_custom_bypass`, `pending`, `arming`, `disarming`, `triggered`), so a satellite can show the alarm but never arm or disarm it.

## Commands

| Command          | Purpose                                                                              |
|------------------|--------------------------------------------------------------------------------------|
| `run`            | Run the bridge: mirror granted entities and translate satellite commands.            |
| `check`          | Check the grants against the main instance (read-only) and report findings.          |
| `acl`            | Print the Mosquitto ACL of each satellite's broker. Writes nothing.                  |
| `suggest`        | Print ready-to-paste `read` grant entries for entity ids or an area (`--area`).      |
| `satellite-yaml` | Print the Universal Media Player package for each satellite. Needs no main instance. |

Every command requires `--config <directory>` pointing to the directory with the grant files. Expected errors (an invalid grant file, an unknown satellite, an unreadable main instance, a missing credential) go to stderr with exit code 1 and no traceback.

### acl

Prints the ACL lines for the two users of each satellite's broker (the satellite and the bridge). With `--satellite <name>` it prints that satellite's plain file, ready to redirect. `--bridge-user` (default `bridge`) and the repeatable `--satellite-user name=user` (default: the satellite name) choose the MQTT user names.

```console
$ hasplitbridge acl --config ./grants --satellite example > example.acl
$ cat example.acl
# Generated by hasplitbridge. Do not edit by hand.

user example
topic read sat/example/discovery/#
topic read sat/example/state/#
topic read sat/example/bridge/status
topic write sat/example/cmd/#
topic write sat/example/status

user bridge
topic readwrite sat/example/#
```

### satellite-yaml

Prints the Home Assistant package that bundles the parts of each granted media player into a Universal Media Player. It needs only the grant files: no main instance, no credentials, and the package contains only references to entities of the satellite. `--satellite <name>` prints exactly one package; without it every package follows a comment line such as `# ==== Satellite: example (save as example_media_players.yaml) ====`.

```console
$ hasplitbridge satellite-yaml --config ./grants --satellite example > packages/example_media_players.yaml
```

### check

Reads the main instance read-only (no service is called, nothing is written) and reports one line per finding, grouped by satellite, with a summary line. A finding is a `problem` (the grant promises something the main instance does not have or cannot do: missing entity, a source, activity, option or mode the entity does not offer, a limit not inside the entity's own range, an action the entity cannot perform) or a `notice` (information: a grant makes a lock, gate or labelled entity controllable, a guarded entity is display-only for lack of an action list, a default action was dropped by a global block, an entity is unavailable, a list cannot be verified). The exit code is 1 if there is a problem; notices exit 0 unless `--strict`. `--json` prints machine-readable output.

```console
$ hasplitbridge check --config ./grants
satellite example: 1 problem, 1 notice
  problem entity_missing           light.example_ceiling: the entity does not exist on the main instance
  notice  guarded_controllable     lock.example_door: guarded entity (reason lock_domain) is made controllable: actions lock
summary: 1 problem, 1 notice in 1 satellite
$ echo $?
1
```

### suggest

Prints grant entries in mode `read` for the given entities and/or all entities of an area (`--area` takes a name or an id). Nothing is changed; the main instance is only read. The friendly name is a trailing comment, never a `name:` key. Entities of unsupported domains and entities already granted in the satellite named by `--satellite` are listed as comments. An entity id that does not exist is a comment and the exit code is 1. `--config` may hold only a `global.yaml` or nothing at all.

```console
$ hasplitbridge suggest --config ./grants --area "Example Room"
# Suggested grants in mode read: paste under 'grants:' and add control deliberately.
- entity: light.example_ceiling  # Example Ceiling
  mode: read
# skipped automation.example_rule: unsupported domain 'automation'
```

## Configuration

Credentials (the Home Assistant token, MQTT passwords) are read only from environment variables or files, never from grant files. Grant files describe what is allowed and where each broker is (host, port, TLS), not how to authenticate. `<NAME>` is the upper-cased satellite name from the grant file (satellite `example` gives `HASPLITBRIDGE_BROKER_EXAMPLE_PASSWORD`).

| Variable                                    | Required                   | Default | Meaning                                                                             |
|---------------------------------------------|----------------------------|---------|-------------------------------------------------------------------------------------|
| `HASPLITBRIDGE_HA_URL`                      | yes                        |         | Base URL of the main instance, for example `http://homeassistant.example.com:8123`. |
| `HASPLITBRIDGE_HA_TOKEN`                    | yes (or `_FILE`)           |         | Long-lived access token of the main instance.                                       |
| `HASPLITBRIDGE_HA_TOKEN_FILE`               |                            |         | File holding the token (first source wins, see below).                              |
| `HASPLITBRIDGE_HA_VERIFY_TLS`               | no                         | `true`  | Verify the TLS certificate of the main instance.                                    |
| `HASPLITBRIDGE_HA_TIMEOUT`                  | no                         | `10`    | Seconds for the handshake and for every request, service calls included.            |
| `HASPLITBRIDGE_BROKER_<NAME>_USERNAME`      | per satellite              |         | The bridge's user on that satellite's broker.                                       |
| `HASPLITBRIDGE_BROKER_<NAME>_PASSWORD`      | per satellite (or `_FILE`) |         | The bridge's password on that satellite's broker.                                   |
| `HASPLITBRIDGE_BROKER_<NAME>_PASSWORD_FILE` |                            |         | File holding that password.                                                         |
| `HASPLITBRIDGE_BROKER_<NAME>_CA_FILE`       | no                         |         | CA bundle (path) for TLS to that broker; the system store otherwise.                |
| `HASPLITBRIDGE_SECRETS_DIR`                 | no                         |         | Directory with one file per variable name (see below).                              |
| `HASPLITBRIDGE_LOG_LEVEL`                   | no                         | `INFO`  | `TRACE`, `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL`.                         |
| `HASPLITBRIDGE_LOG_JSON`                    | no                         | `false` | Write JSON lines instead of text; command fields become structured extras.          |
| `HASPLITBRIDGE_BIRTH_DEBOUNCE_SECONDS`      | no                         | `30`    | Minimum seconds between two full reconciliations after a satellite's birth message. |
| `HASPLITBRIDGE_SATELLITE_QUEUE_BUDGET`      | no                         | `1000`  | Messages of one satellite waiting for the worker; newer ones beyond it are dropped. |
| `HASPLITBRIDGE_STATS_INTERVAL_SECONDS`      | no                         | `300`   | Seconds between two statistics lines of the traffic counters; `0` turns them off.   |
| `HASPLITBRIDGE_CLEANUP_WINDOW_SECONDS`      | no                         | `30`    | Seconds the discovery and state topics stay subscribed after each broker connect.   |
| `HASPLITBRIDGE_HA_STARTUP_TIMEOUT_SECONDS`  | no                         | `600`   | Seconds a connect waits for a starting main instance to finish; `0` does not wait.  |

Every value is looked up in this order: the variable itself, the file named by the variable with the suffix `_FILE`, a file named exactly like the variable inside `HASPLITBRIDGE_SECRETS_DIR` (the way container platforms mount secrets: one file per variable). Surrounding whitespace in a file is stripped. An unreadable or empty file counts as missing.

`HASPLITBRIDGE_HA_URL` must be an `http://` or `https://` URL with a host, otherwise the start is refused (the message names the variable, never the URL, which may carry a password). A token given directly in the environment is stripped of surrounding whitespace and newlines like one read from a file. At start-up the bridge warns once if the URL is `http://` (the token then travels unencrypted) or if `HASPLITBRIDGE_HA_VERIFY_TLS` is `false`.

Proxies: the WebSocket client of the main-instance connection (the `websockets` library behind `somestuff-hassstuff`) picks up the standard proxy environment variables (`HTTP_PROXY`, `HTTPS_PROXY`, `NO_PROXY`, lower case as well) and offers no switch to turn that off. The access token is sent through such a proxy. Set `NO_PROXY` to the host of the main instance if the connection must be direct.

The start is refused, naming the VARIABLE and never a value, if the URL, the token or the user or password of any satellite in the configuration directory is missing, or if a grant file is invalid. All secrets are held as `SecretStr` and are removed from every log line (the token and the passwords are replaced by `***`, tracebacks never show variable values).

Running the container with environment variables (invented values; the grant files are mounted read-only):

```console
$ docker run --rm \
    -v ./grants:/config:ro \
    -e HASPLITBRIDGE_HA_URL=http://homeassistant.example.com:8123 \
    -e HASPLITBRIDGE_HA_TOKEN=example-token \
    -e HASPLITBRIDGE_BROKER_EXAMPLE_USERNAME=bridge \
    -e HASPLITBRIDGE_BROKER_EXAMPLE_PASSWORD=example-password \
    ghcr.io/vroomfondel/hasplitbridge run --config /config
```

With mounted secret files instead of environment variables (`/run/secrets/HASPLITBRIDGE_HA_TOKEN`, `/run/secrets/HASPLITBRIDGE_BROKER_EXAMPLE_PASSWORD`, ...):

```console
$ docker run --rm -v ./grants:/config:ro -v ./secrets:/run/secrets:ro \
    -e HASPLITBRIDGE_HA_URL=http://homeassistant.example.com:8123 \
    -e HASPLITBRIDGE_BROKER_EXAMPLE_USERNAME=bridge \
    -e HASPLITBRIDGE_SECRETS_DIR=/run/secrets \
    ghcr.io/vroomfondel/hasplitbridge run --config /config
```

### run

`run` connects to the main instance and to each satellite's broker and blocks until SIGINT or SIGTERM; on a signal it publishes `offline` on every `<root>/bridge/status` topic, closes all connections and exits. The bridge reports `online` per satellite only while the main instance is connected. If the main instance is lost it publishes `offline` everywhere and reconnects with a growing wait (1 s doubling up to 60 s, with jitter), then reconciles every satellite completely. After each connect the bridge first asks the main instance for its run state and waits (checking every 5 s, up to `HASPLITBRIDGE_HA_STARTUP_TIMEOUT_SECONDS`) until it is `RUNNING`, because a main instance that is still starting only has the entities of the integrations loaded so far; nothing is published to the satellites meanwhile, so they keep the last known states. If the timeout passes, the bridge reads the main instance anyway (a WARNING says so) and reads and reconciles again as soon as the event `core_config_updated` arrives with the run state `RUNNING` (Home Assistant fires it right after the start-up; `homeassistant_started` is refused for users without administrator rights); entities that appear later are published when their first state arrives. Bursts of registry events are coalesced into one registry reload. A broker that is down affects only its own satellite. After each broker connect the bridge subscribes its own discovery and state topics for `HASPLITBRIDGE_CLEANUP_WINDOW_SECONDS` to delete retained leftovers of revoked grants, then unsubscribes them, so it does not receive the echo of every own publish. The retained topics that arrive in this window are collected per satellite (deduplicated, at most 50,000) and checked in batches, outside the queue budget of commands, so a broker holding thousands of retained topics never causes dropped messages. A state change rebuilds the discovery configs of a grant only if the entity's attributes or availability changed. Commands arriving while the main instance is unreachable are logged as `failed` and dropped, never queued; retained command messages are never executed. Each command produces one log line such as `command time=... satellite=example grant=light_example_ceiling action=turn_on value=... result=executed reason=null detail=null`.

What the log shows per level:

- `INFO`: at start the version, the options, the main-instance URL (without user, password and query) and per satellite its file, topic root and number of grants; every connection attempt with its address (main instance, and each broker with host, port, TLS, user and client id); a summary of each read of the main instance (Home Assistant version, number of states and registry entries, duration); the subscribed topic filters; the size of each plan; the counts of each reconciliation; executed commands. Every `HASPLITBRIDGE_STATS_INTERVAL_SECONDS` (and once at shutdown) one statistics line for the main instance (state events read, all and granted, registry events; service calls and registry reloads written) and one per satellite (messages read and dropped; messages published, unconfirmed and skipped as unchanged; commands and presence messages by outcome).
- `DEBUG`: each state change of a granted entity (old and new state), each publish (topic, size) and deletion, each received message (topic, size, where it is routed), registry changes and reloads.
- `TRACE`: the payloads of publishes and of commands. Presence payloads (coordinates) are never logged.

State events of entities that are not granted are counted but never logged. The reason for a lost broker connection is logged by the MQTT library in the line before the bridge's own.

#### Areas and devices

Without a `device:` key, `run` puts an entity on a satellite device named after its area on the main instance (the entity's own area, else the area of its device) and sets `suggested_area` to the area name, so Home Assistant files the device into a matching area when it creates it. The device identifier is `hasplitbridge_<satellite>_area_<area_id>`, so renaming an area renames the device but never creates a second one. Entities without an area stay on `Bridge <satellite>`; an explicit `device:` keeps its own device and gets no `suggested_area`; a media player or remote keeps its own per-grant device and gets `suggested_area` if it has an area. Registry changes (including areas) are applied at runtime by republishing the changed discovery configs. Home Assistant uses `suggested_area` only when it creates a device, so an existing satellite device is not moved to another area afterwards, and a device emptied by an area change has to be removed in the satellite by hand. `acl` and `satellite-yaml` read no main instance and therefore know no areas.

## Security model

- Home Assistant has no scoped tokens. The bridge's token can do everything on the main instance, so the bridge is the trusted component and has to be kept small and auditable.
- Deny by default: anything that is not explicitly granted is refused.
- The service name, the target entity and any fixed service data come only from the grant file, never from an MQTT message.
- Only the value of an action is taken from a message, and it is validated against a fixed type.
- Out-of-range values are rejected, never clamped.
- No template evaluation.
- Locks and gates have no default actions; every allowed action must be listed explicitly.
- The presence return path forwards numbers only, to a topic fixed by the configuration; a reported position is untrusted and never a condition for a grant.

## Status

Early development. Released on [PyPI](https://pypi.org/project/hasplitbridge/) and as a public image on [ghcr.io](https://github.com/vroomfondel/hasplitbridge/pkgs/container/hasplitbridge); interfaces and the grant-file format may still change between versions. All five commands are implemented; the I/O layer (`run`) is tested only against fakes and a loopback imitation of the Home Assistant WebSocket protocol, not yet against a real instance or broker.

## Documentation

- [Requirements](docs/REQUIREMENTS.md)
- [Background](docs/BACKGROUND.md)

The requirements and background documents were originally written in German and translated to English for this repository; grant-file keys are English.

## Development

Requires Python 3.14. Dependencies and tool configuration live in `pyproject.toml`; the linter and formatter is ruff.

| Target                 | Purpose                                                                     |
|------------------------|-----------------------------------------------------------------------------|
| `make install`         | Create `.venv` and run `pip install -e ".[dev]"`.                           |
| `make tests`           | Run pytest.                                                                 |
| `make lint`            | Check formatting and lint with ruff (non-mutating).                         |
| `make format`          | Format with ruff and apply the automatic lint fixes.                        |
| `make isort`           | Alias: only fix the import order with ruff.                                 |
| `make tcheck`          | Static type check with mypy (strict).                                       |
| `make commit-checks`   | Run all pre-commit hooks (gitleaks, check-yaml, ruff, mypy) on all files.   |
| `make prepare`         | Tests and commit checks.                                                    |
| `make distcheck`       | Build the distribution and verify its contents.                             |
| `make pypibuild`       | Build the package for PyPI (includes `distcheck`).                          |
| `make pypipush`        | Upload the built package to PyPI (manual only).                             |
| `make container-local` | Build the container image for the local architecture only, without pushing. |
| `make container`       | Build the multi-arch image (amd64 + arm64) and push it to ghcr.io.          |
| `make build`           | Alias of `make container`.                                                  |

The helper scripts live in `repo_scripts/`. The container image is `ghcr.io/vroomfondel/hasplitbridge`. The image workflow in `.github/workflows/` builds and pushes the image after every successful test run on `main` (and on manual dispatch); there is no PyPI workflow, PyPI releases are manual.

## License

This project is licensed under the LGPL where applicable/possible — see [LICENSE.md](https://github.com/vroomfondel/hasplitbridge/blob/main/LICENSE.md). Some files/parts may be governed by other licenses and/or licensors, such as [MIT](https://github.com/vroomfondel/hasplitbridge/blob/main/LICENSEMIT.md) | [GPL](https://github.com/vroomfondel/hasplitbridge/blob/main/LICENSEGPL.md) | [LGPL](https://github.com/vroomfondel/hasplitbridge/blob/main/LICENSELGPL.md). Please also check file headers/comments.

## Disclaimer

This is a development/experimental project. For production use, review security settings, customize configurations, and test thoroughly in your environment. Provided "as is" without warranty of any kind, express or implied, including but not limited to the warranties of merchantability, fitness for a particular purpose and noninfringement. In no event shall the authors or copyright holders be liable for any claim, damages or other liability, whether in an action of contract, tort or otherwise, arising from, out of or in connection with the software or the use or other dealings in the software. Use at your own risk.
