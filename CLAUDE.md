# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

An MCP (Model Context Protocol) server that lets AI assistants control Roku TVs on the local network with Roku's External Control Protocol (ECP). It runs over stdio and is published to PyPI as `mcp-roku-control` (run with `uvx mcp-roku-control`).

The Roku-specific code lives in `roku_bridge.py`; `server.py` only defines MCP tools and formats results. Keep that split.

## Development

```bash
uv sync                 # install deps, including the dev group (pytest, mcp[cli])
uv run pytest           # unit tests; no TV needed (HTTP is mocked)
uv run mcp-roku-control # run the server on stdio
uv run mcp dev src/mcp_remote_control/server.py  # MCP Inspector
```

CI (`.github/workflows/tests.yml`) runs the tests on Python 3.12 and 3.13 against both MCP SDK 1.x and 2.x. To check 2.x locally: `uv run --isolated --with "mcp>=2,<3" --with pytest pytest -q`.

Configuration: `HOST_IP` (optional; TV address, otherwise auto-discovered) and `ROKU_TIMEOUT` (seconds per request, default 5).

## Architecture

**server.py**
- Imports `MCPServer` (SDK 2.x) and falls back to `FastMCP` (SDK 1.x). Keep tool code compatible with both: `@mcp.tool(annotations=...)` and `mcp.run(transport="stdio")` work in both.
- Tools: `press_key`, `press_keys`, `type_text`, `power_on`, `launch_app`, `list_apps`, `get_active_app`, `get_device_info`, `discover_tv`, `select_tv`.
- Tools return strings and never raise: catch `RokuError` and turn it into a message.
- `APP_MAPPING` is only a fallback for when `query/apps` can't be read; `launch_app` matches against the TV's installed apps first.
- Never write to stdout: it carries the MCP protocol. Logging goes to stderr.

**roku_bridge.py**
- `normalize_key()` maps user key names and aliases to canonical ECP names and rejects unknown keys. Never send a raw user key name (don't use `str.title()`: it turns `VolumeUp` into `Volumeup`). Roku has no Pause key; `Play` toggles.
- Discovery: `_ssdp_scan()` (M-SEARCH for `roku:ecp`, filters out non-Roku SSDP traffic, overall deadline, never raises) then `_http_scan_subnet()` over the local /24 and common home subnets.
- Active TV state: `_active` with a source of `env` (HOST_IP), `manual` (select_tv) or `discovered`. `_request()` re-runs discovery and retries once when a *discovered* TV is unreachable.
- All HTTP goes through `_make_client()`, which the tests monkeypatch with `httpx.MockTransport`.

## Roku ECP

All requests go to `http://{TV_IP}:8060/`:
- `POST /keypress/{Key}`, `POST /keypress/Lit_{urlencoded char}`
- `POST /launch/{channelId}[?contentId=...&mediaType=...]`
- `GET /query/apps`, `GET /query/active-app`, `GET /query/device-info`

HTTP 403 means "Control by mobile apps" > "Network access" is Limited or Disabled on the TV.
