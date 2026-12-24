# Phoenix MCP Setup Reference

How to connect an agent to a running Arize Phoenix server. The Phoenix MCP server is built into
Phoenix — it requires **Phoenix 19.0.0 or later** and is served at `{PHOENIX_ENDPOINT}/mcp`. The
server also serves the Phoenix skills (all public skills except `phoenix-cli`), so it can orient
your agent to its own domain from the same connection.

## Resolve the endpoint

Use the host reachable from your own shell — not the one stamped inside a container:

| Environment | Endpoint |
|-------------|----------|
| Shell (this repo, dev stack) | `http://localhost:6006` |
| Service-to-service inside the stack | `http://phoenix:6006` |

`PHOENIX_HOST` wins, then `PHOENIX_COLLECTOR_ENDPOINT` with any trailing `/v1/traces` stripped, then
`http://localhost:6006`. The app behaves exactly this way in `src/cyberautoagent.py`
(`get_phoenix_host()`).

## Add the MCP server

Pick the snippet for your client. The server URL is
`${PHOENIX_ENDPOINT}/mcp` (environment-interpolated, not hardcoded).

### Claude Code

```bash
claude mcp add --transport http phoenix "${PHOENIX_ENDPOINT}/mcp"
```

With an API key (auth enabled), keep the single quotes so the client expands the variable:

```bash
claude mcp add --transport http phoenix "${PHOENIX_ENDPOINT}/mcp" \
  --header 'Authorization: Bearer ${PHOENIX_API_KEY}'
```

### Codex CLI

Add to `~/.codex/config.toml` (user-scoped):

```toml
[mcp_servers.phoenix]
url = "http://localhost:6006/mcp"
bearer_token_env_var = "PHOENIX_API_KEY"
```

### OpenCode

Add to `~/.config/opencode/opencode.json` or a project `opencode.json`:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "phoenix": {
      "type": "remote",
      "url": "http://localhost:6006/mcp",
      "enabled": true
    }
  }
}
```

### Cursor and VS Code

```json
{
  "mcpServers": {
    "phoenix": {
      "url": "http://localhost:6006/mcp"
    }
  }
}
```

(VS Code uses the same shape under `"servers"` in `.vscode/mcp.json`.)

### Gemini CLI

```bash
gemini mcp add --scope user --transport http phoenix "${PHOENIX_ENDPOINT}/mcp"
```

### Claude Desktop

Claude Desktop connects from Anthropic's cloud, so the Phoenix instance must be reachable on the
public internet (`localhost` will not work). Add a custom connector with the URL
`{PHOENIX_ENDPOINT}/mcp` in the connector settings.

### Antigravity and other clients

Any client with streamable HTTP and OAuth works: set the URL to `{PHOENIX_ENDPOINT}/mcp` and log in
on first use. Clients without OAuth use an API key as a Bearer token:

```json
{
  "mcpServers": {
    "phoenix": {
      "serverUrl": "http://localhost:6006/mcp",
      "headers": { "Authorization": "Bearer <your-api-key>" }
    }
  }
}
```

Omit `headers` when the Phoenix server has no authentication.

After adding: restart the client, then confirm the connection with the client's MCP status command
(`/mcp` in Claude Code, `codex mcp list` in Codex, `/mcp` in OpenCode).

## Authentication

The dev Compose stack pins `arizephoenix/phoenix:22.3.0` and runs with
`PHOENIX_ENABLE_AUTH=false` (see `docker/docker-compose.yml`), so no key is required. When auth is
enabled (`PHOENIX_ENABLE_AUTH=true` + `PHOENIX_SECRET=<secret>`):

- Browser login via the built-in OAuth2 authorization server on first use — the default for the UI and
  for browser-based clients.
- `Authorization: Bearer ${PHOENIX_API_KEY}` for CI, sandboxes, or clients that cannot log in through a browser.

The built-in admin user is `admin@localhost` (default initial password `admin`; set
`PHOENIX_DEFAULT_ADMIN_INITIAL_PASSWORD` to change it). Do not ship that default password in a shared
stack. Treat API keys as secrets: never paste them into docs, skill files, logs, or version control —
keep them in the environment and MCP client config.

## Server configuration (relevant for this repo)

| Variable | Description |
|----------|-------------|
| `PHOENIX_WORKING_DIR` | SQLite working directory (`/phoenix/data` in the dev stack) |
| `PHOENIX_ENABLE_AUTH` | `false` disables auth (dev stack default); `true` requires `PHOENIX_SECRET` |
| `PHOENIX_SECRET` | JWT-signing secret used when auth is enabled |
| `PHOENIX_DEFAULT_ADMIN_INITIAL_PASSWORD` | Optional bootstrap admin password (default `admin`) |
| `PHOENIX_ENABLE_MCP_SERVER` | Set to `false` to remove the `/mcp` endpoint |
| `PHOENIX_ENABLE_MCP_CODE_MODE` | Set to `false` to drop `execute` and expose each operation as its own tool |
| `PHOENIX_SKILLS_PATHS` | Serve additional agent skills from custom paths |

## Troubleshooting

For diagnostic HTTP requests, allow a 15-second connection timeout and a 60-second total timeout:

```bash
curl -fsS --connect-timeout 15 --max-time 60 "${PHOENIX_ENDPOINT}/healthz"
```

Use these timeout options for REST trace queries as well. Phoenix can respond more slowly while an
operation is running. If a sandbox blocks the connection immediately, retry using permitted network
access before concluding that the server is unavailable.

| Symptom | Likely cause |
|---------|--------------|
| `/mcp` answers 405 or serves the Phoenix app page | Phoenix older than 19.0.0, or `PHOENIX_ENABLE_MCP_SERVER=false` |
| Login loops or 401 | Re-run the login (`/mcp`), or use an API key with `Authorization: Bearer <key>` |
| Empty results | Wrong project identifier, or `session_identifier` matching nothing — see workflows |
| Server missing from the client | Restart the client; most clients read MCP config only on startup |
| Code mode unavailable (`execute` missing) | `PHOENIX_ENABLE_MCP_CODE_MODE=false` — use the per-operation tools or REST fallback |
| Health check fails | `GET {PHOENIX_ENDPOINT}/healthz` returns non-200 or errors — check the container logs and the port mapping |
