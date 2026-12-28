# MCP Roku Control


![MCP Roku Control](cover_image.png)

A [Model Context Protocol (MCP)](https://modelcontextprotocol.io) server that enables AI assistants and agentic systems to control TVs on your local network.

**Currently supports:** Roku TVs via the External Control Protocol (ECP).

> **Based on [mcp-remote-control](https://github.com/AaronGoldsmith/mcp-remote-control) by [Aaron Goldsmith](https://github.com/AaronGoldsmith).** This fork adds auto-discovery of Roku TVs via SSDP (with HTTP subnet scan fallback), fixes a connection pool exhaustion bug in the subnet scanner, and includes WSL2 networking guidance.

## What is MCP?

The Model Context Protocol is an open standard that allows AI models to securely interact with external tools and data sources. This server exposes TV controls as MCP tools, enabling LLMs like Claude to control your TV through natural language commands.

## Architecture

This project is designed with future extensibility in mind. The Roku-specific implementation is isolated in `roku_bridge.py`, separating the ECP protocol details from the MCP server layer. While the current implementation is Roku-specific, the structure provides a foundation for supporting additional TV brands and control protocols in the future.

## Why Use This?

- **Natural Language Control**: Tell your AI assistant "turn on Netflix" or "increase the volume" without touching a remote
- **Smart Home Integration**: Integrate TV control into agentic workflows and automation systems
- **Accessibility**: Control your TV through conversational interfaces
- **Development**: Build custom applications that leverage AI-powered TV control

## Prerequisites

### TV Setup

Before using this server, you need to enable external control on your Roku TV:

1. **Enable Network Control**:
   - Go to **Settings** > **System** > **Advanced system settings**
   - Select **Control by mobile apps**
   - Choose **Network access** and set to **Default** or **Permissive**

2. **Find Your TV's IP Address** *(optional — auto-discovery is supported)*:
   - Go to **Settings** > **Network** > **About**
   - Note the IP address (e.g., `192.168.1.100`)

3. **Set Environment Variable** *(optional)*:
   ```bash
   export HOST_IP=192.168.1.100  # Replace with your TV's IP
   ```
   If `HOST_IP` is not set, the server finds a Roku TV on the local network with SSDP the first time a tool needs one. If an auto-discovered TV later stops answering (for example because its DHCP address changed), the server runs discovery again and retries. You can also run discovery at any time with the `discover_tv()` tool, and pick between several TVs with `select_tv()`.

### Environment variables

| Variable | Default | Purpose |
|----------|---------|---------|
| `HOST_IP` | *(unset: auto-discover)* | IP address of the Roku to control |
| `ROKU_TIMEOUT` | `5` | Seconds to wait for each ECP request |

### System Requirements

- **Python**: 3.12 or higher
- **Network**: TV and computer must be on the same local network
- **MCP Client**: An MCP-compatible client like [Claude Desktop](https://claude.ai/download), [Claude Code](https://github.com/anthropics/claude-code), [Goose](https://block.github.io/goose/docs/getting-started/installation) or custom implementations

## Features

- **Remote Control**: Press buttons (navigation, playback, volume, power, inputs), repeat a press, or send a sequence
- **Typing**: Type text into search boxes and other text fields
- **App Launching**: Launch installed apps by name, partial name or channel ID, with optional deep links
- **App Discovery**: List the apps actually installed on the TV, and see which one is on screen
- **Device Info**: Model, name, power state, software version and network
- **Auto-Discovery**: Find Roku TVs on the local network via SSDP, with an HTTP scan fallback, and switch between several TVs
- **SDK Compatibility**: Works with MCP Python SDK 1.x and 2.x


## Getting Started

### Installation

The package is available on [PyPI](https://pypi.org/project/mcp-roku-control/).

The easiest way to use this server is via [uvx](https://docs.astral.sh/uv/guides/tools/), which runs the package directly from PyPI without requiring a separate install step:

```bash
uvx mcp-roku-control
```

Alternatively, install globally with pip:
```bash
pip install mcp-roku-control
```

### Using with Claude Desktop

Add this server to your Claude Desktop configuration file:

**macOS**: `~/Library/Application Support/Claude/claude_desktop_config.json`
**Windows**: `%APPDATA%\Claude\claude_desktop_config.json`

```json
{
  "mcpServers": {
    "tv-control": {
      "command": "uvx",
      "args": ["mcp-roku-control"],
      "env": {
        "HOST_IP": "192.168.1.100"
      }
    }
  }
}
```

Replace `192.168.1.100` with your TV's IP address.

After updating the config, restart Claude Desktop. You can then ask Claude to control your TV:
- "Turn on my TV and launch Netflix"
- "Increase the volume"
- "What apps are available on my Roku?"

### Using with Claude Code

```bash
claude mcp add roku -e HOST_IP=192.168.1.100 -- uvx mcp-roku-control
```

Leave out `-e HOST_IP=...` to use auto-discovery.

### Using with Other MCP Clients

This server uses the standard MCP protocol over stdio. See the [MCP documentation](https://modelcontextprotocol.io/docs/develop/connect-local-servers) for connecting local servers to your MCP client.

### Local Development

If you want to modify the server or contribute to development, clone the repository and install in editable mode:

```bash
git clone https://github.com/charlysotelo/mcp-roku-control.git
cd mcp-roku-control
uv sync            # or: pip install -e .
uv run pytest      # run the tests (no TV needed)
uv run mcp dev src/mcp_remote_control/server.py   # try the tools in the MCP Inspector
```

To use your local development version with Claude Desktop, point to the cloned directory:

```json
{
  "mcpServers": {
    "tv-control": {
      "command": "uv",
      "args": ["--directory", "/absolute/path/to/mcp-roku-control", "run", "mcp-roku-control"],
      "env": {
        "HOST_IP": "192.168.1.100"
      }
    }
  }
}
```

Replace `/absolute/path/to/mcp-roku-control` with the actual path to your cloned repository.


## Available Tools

### `press_key(key_name, repeat=1)`
Presses a remote button, optionally several times (up to 50). Key names are case-insensitive and may contain spaces ("volume up").
- **Navigation**: Home, Back, Up, Down, Left, Right, Select (or OK)
- **Playback**: Play (toggles play/pause; Roku has no separate Pause key, so "Pause" is sent as Play), Rev, Fwd, InstantReplay
- **Volume** *(Roku TVs)*: VolumeUp, VolumeDown, VolumeMute
- **Power** *(Roku TVs)*: PowerOn, PowerOff
- **Inputs** *(Roku TVs)*: InputTuner, InputHDMI1–4, InputAV1, ChannelUp, ChannelDown
- **Other**: Info, Search, Backspace, Enter, FindRemote, `Lit_<char>` for one character

Unknown keys are rejected without sending anything to the TV.

### `press_keys(keys, delay_seconds=0.3)`
Presses a sequence of buttons in order, e.g. `["Down", "Down", "Select"]`. The whole sequence is checked before anything is pressed.

### `type_text(text)`
Types text into the focused text field, such as a search box.

### `launch_app(app_name, content_id=None, media_type=None)`
Launches an installed app by name, partial name or channel ID, matched against the TV's own app list. `content_id` and `media_type` deep-link into apps that support it. If the TV's app list can't be read, a built-in list of popular apps is used instead.

### `list_apps()`
Lists the apps installed on the TV with their channel IDs, plus TV inputs.

### `get_active_app()`
Shows which app is on screen, or that the TV is on the home screen.

### `get_device_info(raw_xml=False)`
Summarizes the TV's model, name, power mode, software version and network. Pass `raw_xml=True` for Roku's full device-info XML.

### `power_on()`
Turns the TV on.

### `discover_tv()`
Scans the local network for Roku devices and lists them with their names and models. The TV in use stays selected if it's found again; otherwise the first one found becomes active.

### `select_tv(ip_address)`
Sends all further commands to the Roku at that address.

## Example Usage

Once connected to an MCP client, you can use natural language to control your TV:

```
User: "Turn on my TV and launch Netflix"
Assistant: *uses power_on() and launch_app("Netflix")*

User: "Show me what apps are available"
Assistant: *uses list_apps() to display all installed apps*

User: "Navigate down 3 times and select"
Assistant: *uses press_keys(["Down", "Down", "Down", "Select"])*

User: "Pause what's playing"
Assistant: *uses press_key("Play")*

User: "Search for The Office"
Assistant: *uses press_key("Search"), then type_text("The Office")*
```

## Learn More

### MCP Resources

- **[Model Context Protocol Documentation](https://modelcontextprotocol.io)** - Official MCP docs and specification
- **[MCP GitHub Repository](https://github.com/modelcontextprotocol)** - Source code and examples
- **[MCP Servers Registry](https://github.com/modelcontextprotocol/servers)** - Collection of community MCP servers
- **[Building MCP Servers Guide](https://modelcontextprotocol.io/docs/build/servers)** - Learn to build your own MCP servers

### Roku Resources

- **[Roku ECP Documentation](https://developer.roku.com/docs/developer-program/dev-tools/external-control-api.md)** - Official External Control Protocol documentation
- **[Roku Developer Portal](https://developer.roku.com)** - Additional Roku development resources

## Troubleshooting

- **Connection Failed**: Ensure your TV and computer are on the same network and the TV's IP address is correct
- **Control Not Working / HTTP 403**: Verify that "Control by mobile apps" > "Network access" is set to Default or Permissive. "Limited" only allows commands from the same device, and "Disabled" blocks everything.
- **App Not Launching**: Check that the app is installed on your TV using `list_apps()`
- **Environment Variable**: `HOST_IP` is optional — if omitted, auto-discovery runs at startup. Set it explicitly if discovery is slow or unreliable on your network.

### WSL2 Users

SSDP discovery requires an inbound Windows Firewall rule to allow UDP responses from your local network to reach the WSL2 process. Run the following in an **elevated PowerShell** (replace the subnet if your home network differs):

```powershell
New-NetFirewallRule -DisplayName "Roku SSDP WSL2" -Direction Inbound -Protocol UDP -RemoteAddress 192.168.1.0/24 -Action Allow
```

Without this rule, SSDP M-SEARCH responses are silently blocked by Windows Firewall. The server will fall back to an HTTP subnet scan, which works but is slower (~5–10 s vs. < 1 s for SSDP).

## License

MIT. See [LICENSE](LICENSE).
