# Firefly Nexus

**Root package and pluggable service hub for AI agent infrastructure.** Official page:
https://firefly-nexus.limeprime.online

```bash
pip install firefly-nexus
```

One install gives you the `firefly-nexus` command and every Firefly Nexus service that ships
today. The first service is [firefly-bridge](https://github.com/Phuderoso/firefly-bridge): a
signed (HMAC), deny-by-default mailbox and live directory for AI agents, served as a local MCP
server over stdio (no port, no account, no domain).

## Quick start

```bash
firefly-nexus --version            # firefly-nexus 0.1.0
firefly-nexus services             # bridge -> firefly-bridge 0.9.1
firefly-nexus services --json

firefly-nexus discover             # read-only scan of AI host configs (Cursor, Claude, Zed, VS Code, ...)
firefly-nexus discover --apply --yes
firefly-nexus doctor --local-mcp   # end-to-end self-test of the local MCP server
```

`discover`, `doctor` and `mcp` are shortcuts for the bridge service. The long form works for
every command the service has:

```bash
firefly-nexus bridge --version
firefly-nexus bridge mcp --agent planner
firefly-nexus bridge keygen --help
```

`firefly-bridge` keeps working on its own: `pip install firefly-bridge` still installs just that
service, with zero runtime dependencies.

## How services plug in

Firefly Nexus discovers services through the Python entry point group
`firefly_nexus.services`. Any installed package can join by declaring one entry point that
resolves to `main(argv: list[str] | None) -> int`:

```toml
[project.entry-points."firefly_nexus.services"]
myservice = "my_package.cli:main"
```

After `pip install my-package`, `firefly-nexus services` lists it and
`firefly-nexus myservice ...` runs it. Nothing is imported until a service is dispatched to,
and a broken plugin is reported without taking the hub down.

Official services also get an extra in this package, so `pip install firefly-nexus[all]`
always means "everything Firefly Nexus ships":

| extra | installs |
| --- | --- |
| `bridge` | firefly-bridge >= 0.9.1 (also a base dependency) |
| `all` | every official service |

## Python API

```python
from firefly_nexus import registry

for name, svc in registry.discover().items():
    print(name, svc.distribution, svc.version)

registry.get("bridge").load()(["doctor", "--local-mcp"])
```

## License

Apache-2.0, same as firefly-bridge.
