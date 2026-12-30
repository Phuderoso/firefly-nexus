"""Opt-in loopback Streamable HTTP transport for the local mailbox MCP server."""

from firefly_nexus.mcp_http.server import MCPHttpServer
from firefly_nexus.mcp_http.store import DEFAULT_PORT

__all__ = ["DEFAULT_PORT", "MCPHttpServer"]
