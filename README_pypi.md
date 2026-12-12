# hasplitbridge

A deny-by-default bridge that exposes granted Home Assistant entities to per-person satellite instances over MQTT.

Home Assistant has no fine-grained user permissions. `hasplitbridge` works around this: each household member gets a
small Home Assistant instance of their own (a "satellite") that only speaks MQTT. The bridge reads the entities that
were explicitly granted from the main instance over its WebSocket API, creates them in the satellite via MQTT
discovery and translates satellite commands into service calls. Anything that is not explicitly granted is refused.

## Installation

Requires Python 3.14.

```bash
pip install hasplitbridge
hasplitbridge --help
```

A multi-arch container image (amd64 and arm64) is available as `ghcr.io/vroomfondel/hasplitbridge`.

## Commands

| Command          | Purpose                                                                              |
|------------------|--------------------------------------------------------------------------------------|
| `run`            | Run the bridge: mirror granted entities and translate satellite commands.            |
| `check`          | Check the grants against the main instance (read-only) and report findings.          |
| `acl`            | Print the Mosquitto ACL of each satellite's broker. Writes nothing.                  |
| `suggest`        | Print ready-to-paste `read` grant entries for entity ids or an area (`--area`).      |
| `satellite-yaml` | Print the Universal Media Player package for each satellite. Needs no main instance. |

Every command requires `--config <directory>` pointing to the directory with the grant files (one YAML file per
satellite). Credentials are read only from environment variables, `_FILE` variables or a secrets directory, never from
grant files. Grant-file format, configuration variables and examples are documented in the
[README on GitHub](https://github.com/vroomfondel/hasplitbridge#readme).

## Security model

- Deny by default: anything that is not explicitly granted is refused.
- The service name, the target entity and any fixed service data come only from the grant file, never from an MQTT
  message. Only the value of an action is taken from a message, validated against a fixed type.
- Out-of-range values are rejected, never clamped. No template evaluation.
- Locks and gates have no default actions; every allowed action must be listed explicitly.

## Status

Early development: interfaces and the grant-file format may still change between versions. The I/O layer is tested
against fakes and a loopback imitation of the Home Assistant WebSocket protocol, not yet against a real instance or
broker.

Project home: <https://github.com/vroomfondel/hasplitbridge>

## License

This project is licensed under the LGPL where applicable/possible, see
[LICENSE.md](https://github.com/vroomfondel/hasplitbridge/blob/main/LICENSE.md). Some files/parts may be governed by
other licenses and/or licensors, such as [MIT](https://github.com/vroomfondel/hasplitbridge/blob/main/LICENSEMIT.md) |
[GPL](https://github.com/vroomfondel/hasplitbridge/blob/main/LICENSEGPL.md) |
[LGPL](https://github.com/vroomfondel/hasplitbridge/blob/main/LICENSELGPL.md). Please also check file headers/comments.

## Disclaimer

This is a development/experimental project. For production use, review security settings, customize configurations,
and test thoroughly in your environment. Provided "as is" without warranty of any kind, express or implied, including
but not limited to the warranties of merchantability, fitness for a particular purpose and noninfringement. In no event
shall the authors or copyright holders be liable for any claim, damages or other liability, whether in an action of
contract, tort or otherwise, arising from, out of or in connection with the software or the use or other dealings in the
software. Use at your own risk.
