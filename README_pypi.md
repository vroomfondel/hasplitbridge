# hasplitbridge

A deny-by-default bridge that exposes granted Home Assistant entities to per-person satellite instances over MQTT.

Home Assistant has no fine-grained user permissions. `hasplitbridge` works around this: each household member gets a
small Home Assistant instance of their own (a "satellite") that only speaks MQTT. The bridge reads the entities that
were explicitly granted from the main instance over its WebSocket API, creates them in the satellite via MQTT
discovery and translates satellite commands into service calls. Anything that is not explicitly granted is refused.

```bash
pip install hasplitbridge
hasplitbridge --help
```

Status: early development, the command line interface exists but the commands are still stubs.

Project home: <https://github.com/vroomfondel/hasplitbridge>

## License

Licensed under the LGPL where applicable, see `LICENSE.md` in the repository. Provided "as is" without warranty of
any kind. Use at your own risk.
