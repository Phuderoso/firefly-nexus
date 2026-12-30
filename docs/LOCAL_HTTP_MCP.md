# Local HTTP MCP

`firefly-nexus mcp` stays the default stdio server. Some clients, including
Gemini.app on macOS, only accept an MCP URL. `firefly-nexus mcp-http` is the
opt-in loopback Streamable HTTP transport for that case. It exposes the same
tools as `firefly-nexus mcp` and reuses that handler.

The listener binds to `127.0.0.1` on port 17321 unless `--port` is set.
`--host ::1` binds the IPv6 loopback address. If that port is taken, serve
fails instead of picking another port. Each participant has a random bearer
token in a 0600 file named from the exact participant string. The token
selects the participant identity. Host and Origin are checked, bodies are
capped, sessions expire when idle and are capped per participant, and the
server does not log tokens or message bodies. `initialize` is not rejected
for an unknown `MCP-Protocol-Version` header; later requests may carry
`2025-11-25`. After a 404 for an expired session, the client can
`initialize` again on the same HTTP/1.1 connection. A JSON-RPC batch larger
than 20 items is rejected.

Desktop wake stays gated off.

## Isolated instance

```bash
ISO=$(mktemp -d)
firefly-nexus mcp-http setup --yes --participant agent-a --home "$ISO" --dir "$ISO/mailbox" --port 18787 --no-enable-services
firefly-nexus mcp-http serve --home "$ISO" --dir "$ISO/mailbox" --port 18787
```

In another terminal, print the connector entry (this command is the one that
emits the bearer token):

```bash
firefly-nexus mcp-http connector --participant agent-a --home "$ISO"
```

The printed object matches the Gemini.app shape:

```json
{"mcpServers": {"nexus": {"url": "http://127.0.0.1:18787/mcp", "serverUrl": "http://127.0.0.1:18787/mcp", "headers": {"Authorization": "Bearer ..."}}}}
```

`--home`, `--dir`, and `--port` keep the instance isolated from the default
mailbox and from any user service. A later `mcp-http setup` for another
participant keeps the saved `--port` and `--dir` when those flags are omitted.

## User service

On a normal home (no `--home`), confirmed setup writes a launchd, systemd
`--user`, or Task Scheduler unit and loads it, the same way wake setup does.
Isolated `--home` installs write the unit and skip the OS scheduler.

```bash
firefly-nexus mcp-http setup --yes --participant agent-a
firefly-nexus mcp-http restore --yes
```

Restore unloads the service and removes the HTTP MCP config, tokens, and unit
files. It does not delete the mailbox.
