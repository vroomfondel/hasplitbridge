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

## Commands

| Command          | Purpose                                                                           |
|------------------|-----------------------------------------------------------------------------------|
| `run`            | Run the bridge: mirror granted entities and translate satellite commands.         |
| `check`          | Validate the grant files and report problems without connecting to anything.      |
| `acl`            | Print the MQTT broker ACL that matches the grant files.                           |
| `suggest`        | Suggest grant entries for given entity ids (arguments) or for an area (`--area`). |
| `satellite-yaml` | Print the Home Assistant configuration for the satellite instance.                |

Every command requires `--config <directory>` pointing to the directory with the grant files. All commands are stubs for now and exit with code 2.

## Configuration

Credentials (the Home Assistant token, MQTT passwords) are read only from environment variables or files, never from grant files. Grant files describe what is allowed, not how to authenticate. The exact variable names and file locations are to be documented as the implementation lands.

## Security model

- Home Assistant has no scoped tokens. The bridge's token can do everything on the main instance, so the bridge is the trusted component and has to be kept small and auditable.
- Deny by default: anything that is not explicitly granted is refused.
- The service name, the target entity and any fixed service data come only from the grant file, never from an MQTT message.
- Only the value of an action is taken from a message, and it is validated against a fixed type.
- Out-of-range values are rejected, never clamped.
- No template evaluation.
- Locks and gates have no default actions; every allowed action must be listed explicitly.

## Status

Early development, not yet released. The command line interface exists, the commands are stubs.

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
| `make container-local` | Build the container image for the local architecture only, without pushing. |
| `make container`       | Build the multi-arch image (amd64 + arm64) and push it to ghcr.io.          |
| `make build`           | Alias of `make container`.                                                  |

The helper scripts live in `repo_scripts/`. The container image is `ghcr.io/vroomfondel/hasplitbridge`. The image workflow in `.github/workflows/` runs only on manual dispatch, and nothing is published automatically.

## License

This project is licensed under the LGPL where applicable/possible — see [LICENSE.md](https://github.com/vroomfondel/hasplitbridge/blob/main/LICENSE.md). Some files/parts may be governed by other licenses and/or licensors, such as [MIT](https://github.com/vroomfondel/hasplitbridge/blob/main/LICENSEMIT.md) | [GPL](https://github.com/vroomfondel/hasplitbridge/blob/main/LICENSEGPL.md) | [LGPL](https://github.com/vroomfondel/hasplitbridge/blob/main/LICENSELGPL.md). Please also check file headers/comments.

## Disclaimer

This is a development/experimental project. For production use, review security settings, customize configurations, and test thoroughly in your environment. Provided "as is" without warranty of any kind, express or implied, including but not limited to the warranties of merchantability, fitness for a particular purpose and noninfringement. In no event shall the authors or copyright holders be liable for any claim, damages or other liability, whether in an action of contract, tort or otherwise, arising from, out of or in connection with the software or the use or other dealings in the software. Use at your own risk.
