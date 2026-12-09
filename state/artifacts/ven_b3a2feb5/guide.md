# MCP-Index.ai User Playbook

## Getting Started
1. **Search**: Use the top search bar to filter by name or capability (e.g., "Database").
2. **Filter by Domain**: Select a specific category from the dropdown to narrow your results to Cloud, Database, or File System services.
3. **Deployment**: 
   - Find the server matching your requirements.
   - Click "Copy JSON Config" to save the specific MCP manifest snippet to your clipboard.
   - Paste this into your `claude_desktop_config.json` file located in `~/Library/Application Support/Claude/` (macOS) or `%APPDATA%\Claude\` (Windows).
4. **Verification**: Look for the green 'Verified' badge. This indicates the server passed a simulated handshake test with a latency under 500ms.

## Troubleshooting
- **Config not working?** Ensure your `npx` or local path commands are installed in your shell environment.
- **Status 'Offline'?** The registry performs health checks hourly; try refreshing the page or checking if your network allows requests to the server host.
