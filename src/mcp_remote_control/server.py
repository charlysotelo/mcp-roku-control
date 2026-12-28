"""MCP server exposing Roku TV controls as tools (stdio transport)."""

from __future__ import annotations

import asyncio
import logging
import sys

# MCP Python SDK 2.x renamed FastMCP to MCPServer. Support both majors so the
# server keeps working whichever one an installer (e.g. uvx) resolves.
try:
    from mcp.server.mcpserver import MCPServer as _Server
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server
from mcp.types import ToolAnnotations

from mcp_remote_control import roku_bridge as roku
from mcp_remote_control.roku_bridge import RokuError

mcp = _Server(
    "tv_control",
    instructions=(
        "Tools for controlling a Roku TV over the local network with Roku's "
        "External Control Protocol. Use list_apps to see what is installed "
        "before launching, get_active_app to see what is on screen, and "
        "press_key for remote buttons. Roku has no separate Pause key: Play "
        "toggles play and pause."
    ),
)

# Fallback app name -> Roku channel ID mapping, used when the TV's own app
# list can't be read. Names must be lowercase.
APP_MAPPING = {
    "netflix": "12",
    "youtube": "837",
    "amazon prime video": "13",
    "prime video": "13",
    "hulu": "2285",
    "disney+": "291097",
    "disney plus": "291097",
    "max": "61322",
    "hbo max": "61322",
    "apple tv+": "551012",
    "apple tv": "551012",
    "peacock": "593099",
    "paramount plus": "31440",
    "paramount+": "31440",
    "espn": "34376",
    "tubi": "41468",
    "sling tv": "46041",
    "starz": "65067",
    "cbs": "619667",
    "cnn": "65978",
    "pluto tv": "74519",
    "showtime": "8838",
}

READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
CONTROL = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)

MAX_REPEAT = 50


def _norm(name: str) -> str:
    """Loose form of an app name for matching: lowercase, letters and digits."""
    return "".join(c for c in name.lower() if c.isalnum() or c == "+")


def _match_app(query: str, apps: list[dict]) -> dict | list[dict] | None:
    """Find an installed app by name. Returns the app, a list of candidates
    when the name is ambiguous, or None."""
    q = _norm(query)
    if not q:
        return None
    exact = [a for a in apps if _norm(a["name"]) == q]
    if exact:
        return exact[0]
    # Fallback mapping alias, e.g. "prime video" -> 13, if that ID is installed.
    alias_id = APP_MAPPING.get(query.lower().strip())
    if alias_id:
        for a in apps:
            if a["id"] == alias_id:
                return a
    prefix = [a for a in apps if _norm(a["name"]).startswith(q)]
    if len(prefix) == 1:
        return prefix[0]
    contains = [a for a in apps if q in _norm(a["name"])]
    if len(contains) == 1:
        return contains[0]
    candidates = prefix or contains
    return candidates or None


# --- Remote buttons -------------------------------------------------------- #


@mcp.tool(annotations=CONTROL)
async def press_key(key_name: str, repeat: int = 1) -> str:
    """Press a button on the TV remote, optionally several times in a row.

    Args:
        key_name: Remote button, case-insensitive. Navigation: Home, Back, Up,
            Down, Left, Right, Select (or OK). Playback: Play (toggles
            play/pause; "Pause" also works), Rev, Fwd, InstantReplay.
            Volume: VolumeUp, VolumeDown, VolumeMute. Power: PowerOn, PowerOff.
            Other: Info, Search, Backspace, Enter, FindRemote, ChannelUp,
            ChannelDown, InputTuner, InputHDMI1-4, InputAV1. Lit_<char>
            types one character.
        repeat: How many times to press it (1-50), e.g. 5 for "volume up 5".
    """
    if not 1 <= repeat <= MAX_REPEAT:
        return f"repeat must be between 1 and {MAX_REPEAT}."
    try:
        key = roku.normalize_key(key_name)  # validate before pressing
        for i in range(repeat):
            await roku.keypress(key_name)
            if i < repeat - 1:
                await asyncio.sleep(0.15)
    except RokuError as e:
        return f"Failed to press '{key_name}': {e}"
    times = "" if repeat == 1 else f" {repeat} times"
    return f"Pressed {key}{times}."


@mcp.tool(annotations=CONTROL)
async def press_keys(keys: list[str], delay_seconds: float = 0.3) -> str:
    """Press a sequence of remote buttons in order, e.g. ["Down", "Down", "Select"].

    Args:
        keys: Button names, as accepted by press_key.
        delay_seconds: Pause between presses (0-5), so menus can keep up.
    """
    if not keys:
        return "No keys given."
    if len(keys) > MAX_REPEAT:
        return f"Too many keys: send at most {MAX_REPEAT} at a time."
    delay = min(max(delay_seconds, 0.0), 5.0)
    try:
        normalized = [roku.normalize_key(k) for k in keys]  # validate first
    except RokuError as e:
        return f"Nothing was pressed. {e}"
    for i, (raw, key) in enumerate(zip(keys, normalized)):
        try:
            await roku.keypress(raw)
        except RokuError as e:
            done = ", ".join(normalized[:i]) or "none"
            return f"Failed at '{key}' (pressed so far: {done}): {e}"
        if i < len(normalized) - 1:
            await asyncio.sleep(delay)
    return f"Pressed {', '.join(normalized)}."


@mcp.tool(annotations=CONTROL)
async def type_text(text: str) -> str:
    """Type text into the text field that has focus on the TV, such as a
    search box. Open the search screen first (e.g. press_key("Search")).

    Args:
        text: The text to type (at most 200 characters).
    """
    if not text:
        return "No text given."
    if len(text) > 200:
        return "Text is too long: type at most 200 characters at a time."
    try:
        await roku.type_text(text)
    except RokuError as e:
        return f"Failed to type the text: {e}"
    return f"Typed {text!r}."


@mcp.tool(annotations=CONTROL)
async def power_on() -> str:
    """Turns the TV on. Same as press_key("PowerOn")."""
    try:
        await roku.keypress("PowerOn")
    except RokuError as e:
        return f"Failed to turn the TV on: {e}"
    return "Sent PowerOn to the TV."


# --- Apps ------------------------------------------------------------------ #


@mcp.tool(annotations=CONTROL)
async def launch_app(
    app_name: str, content_id: str | None = None, media_type: str | None = None
) -> str:
    """Launch an app (channel) on the TV by name or Roku channel ID.

    Names are matched against the apps installed on the TV, case-insensitively
    and allowing partial names ("disney" finds "Disney Plus").

    Args:
        app_name: App name (e.g. "Netflix", "YouTube") or a numeric channel ID.
        content_id: Optional deep-link content ID, for apps that support it.
        media_type: Optional deep-link media type, e.g. "movie", "episode",
            "series". Used together with content_id.
    """
    query = app_name.strip()
    app_id: str | None = None
    label = query

    try:
        installed = await roku.query_apps()
    except RokuError:
        installed = None  # fall back to the built-in mapping

    if query.isdigit():
        app_id = query
        if installed:
            label = next((a["name"] for a in installed if a["id"] == query), query)
    elif installed:
        match = _match_app(query, installed)
        if isinstance(match, list):
            names = ", ".join(a["name"] for a in match[:10])
            return f"'{app_name}' matches several apps: {names}. Which one?"
        if match is None:
            names = ", ".join(sorted(a["name"] for a in installed))
            return f"No installed app matches '{app_name}'. Installed apps: {names}."
        app_id, label = match["id"], match["name"]
    else:
        app_id = APP_MAPPING.get(query.lower())
        if not app_id:
            names = ", ".join(sorted(APP_MAPPING))
            return (
                f"Couldn't read the TV's app list and '{app_name}' isn't in the "
                f"built-in list ({names}). Pass a channel ID instead."
            )

    try:
        await roku.launch(app_id, content_id, media_type)
    except RokuError as e:
        return f"Failed to launch {label} (ID {app_id}): {e}"
    return f"Launched {label} (ID {app_id})."


@mcp.tool(annotations=READ_ONLY)
async def list_apps() -> str:
    """List the apps installed on the TV, with their Roku channel IDs."""
    try:
        apps = await roku.query_apps()
    except RokuError as e:
        by_id: dict[str, list[str]] = {}
        for name, app_id in APP_MAPPING.items():
            by_id.setdefault(app_id, []).append(name)
        lines = [
            f"Couldn't read the TV's app list ({e}). Built-in list, which may "
            "not match what is installed:"
        ]
        for app_id, names in sorted(by_id.items(), key=lambda kv: int(kv[0])):
            lines.append(f"- {', '.join(n.title() for n in names)} (ID {app_id})")
        return "\n".join(lines)

    channels = [a for a in apps if a["type"] != "tvin"]
    inputs = [a for a in apps if a["type"] == "tvin"]
    lines = [f"{len(channels)} apps installed:"]
    lines += [f"- {a['name']} (ID {a['id']})" for a in sorted(channels, key=lambda a: a["name"].lower())]
    if inputs:
        lines.append("TV inputs:")
        lines += [f"- {a['name']} (ID {a['id']})" for a in inputs]
    lines.append("Launch any of these with launch_app, by name or ID.")
    return "\n".join(lines)


@mcp.tool(annotations=READ_ONLY)
async def get_active_app() -> str:
    """Show which app is on screen right now (or whether the TV is on the
    home screen)."""
    try:
        app = await roku.query_active_app()
    except RokuError as e:
        return f"Couldn't read the active app: {e}"
    if not app or not app["id"]:
        return "The TV is on the home screen."
    return f"{app['name']} (ID {app['id']}) is on screen."


# --- Device ---------------------------------------------------------------- #

_DEVICE_FIELDS = [
    ("friendly-device-name", "Name"),
    ("user-device-name", "Name"),
    ("model-name", "Model"),
    ("model-number", "Model number"),
    ("vendor-name", "Vendor"),
    ("is-tv", "Is a Roku TV"),
    ("power-mode", "Power mode"),
    ("software-version", "Software version"),
    ("software-build", "Software build"),
    ("network-type", "Network"),
    ("network-name", "Network name"),
    ("ui-resolution", "UI resolution"),
    ("supports-find-remote", "Supports FindRemote"),
    ("developer-enabled", "Developer mode"),
]


@mcp.tool(annotations=READ_ONLY)
async def get_device_info(raw_xml: bool = False) -> str:
    """Show the TV's model, name, power state, software version and network.

    Args:
        raw_xml: Return Roku's full device-info XML instead of a summary.
    """
    if raw_xml:
        return await roku.get_device_info()
    try:
        info = await roku.query_device_info()
    except RokuError as e:
        return f"Couldn't read device info: {e}"
    ip, _ = roku.active_tv()
    lines = [f"IP: {ip}"]
    shown: set[str] = set()
    for field, label in _DEVICE_FIELDS:
        value = info.get(field)
        if value and label not in shown:
            shown.add(label)
            lines.append(f"{label}: {value}")
    return "\n".join(lines)


async def _describe(device: dict) -> str:
    try:
        info = await roku.query_device_info(ip=device["ip"])
    except RokuError:
        return device["ip"]
    name = info.get("user-device-name") or info.get("friendly-device-name") or ""
    model = info.get("model-name", "")
    details = ", ".join(p for p in (name, model) if p)
    return f"{device['ip']} ({details})" if details else device["ip"]


@mcp.tool(annotations=READ_ONLY)
async def discover_tv() -> str:
    """Scan the local network for Roku TVs and list them.

    The TV currently in use stays selected if it is found again; otherwise the
    first TV found becomes the active one. Use select_tv to pick another.
    """
    devices = await roku.rediscover(keep_current=True)
    if not devices:
        return roku.NO_TV_MESSAGE
    active_ip, _ = roku.active_tv()
    labels = await asyncio.gather(*[_describe(d) for d in devices])
    lines = [f"Found {len(devices)} Roku device(s):"]
    for i, (dev, label) in enumerate(zip(devices, labels), start=1):
        mark = " (active)" if dev["ip"] == active_ip else ""
        lines.append(f"{i}. {label}{mark}")
    return "\n".join(lines)


@mcp.tool(annotations=CONTROL)
async def select_tv(ip_address: str) -> str:
    """Send all further commands to the Roku at this IP address.

    Args:
        ip_address: IP address of the Roku, e.g. one listed by discover_tv.
    """
    ip = ip_address.strip()
    try:
        info = await roku.query_device_info(ip=ip)
    except RokuError as e:
        return f"Couldn't select {ip}: {e}"
    roku.set_active_tv(ip, "manual")
    name = info.get("user-device-name") or info.get("friendly-device-name") or "Roku"
    return f"Now controlling {name} at {ip}."


def main() -> None:
    # stdout carries the MCP protocol, so logs must go to stderr.
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per keypress otherwise
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
