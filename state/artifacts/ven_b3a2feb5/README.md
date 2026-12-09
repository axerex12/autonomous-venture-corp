# MCP-Index.ai

The verified registry for Model Context Protocol (MCP) servers. 

## Verification Methodology
Every server listed in the directory undergoes an automated background audit. We use the `api_proxy.js` layer to simulate a handshake test against the standardized `/health` capability. Only servers that return a successful capability discovery payload and maintain latency < 500ms receive the 'Verified' status badge.

## Architecture
- **Data Layer**: Cached in `data.js` for zero-latency UI rendering.
- **Filtering Engine**: Fully client-side to ensure privacy and offline-readiness.
- **Compliance**: All generated snippets strictly follow the Claude Desktop MCP configuration schema.

## Contributing
To add a server, ensure it exposes the `mcp-server-health` capability and submit a PR updating `data.js` with your configuration object.
