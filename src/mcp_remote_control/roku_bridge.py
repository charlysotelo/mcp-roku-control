"""Low-level Roku External Control Protocol (ECP) client.

Everything Roku-specific lives here: device discovery (SSDP with an HTTP
subnet-scan fallback), key-name normalization and the ECP HTTP calls. The MCP
layer in ``server.py`` only turns these results into tool responses.

ECP reference:
https://developer.roku.com/docs/developer-program/dev-tools/external-control-api.md
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import re
import socket
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlencode, urlparse

import httpx

logger = logging.getLogger(__name__)

ECP_PORT = 8060
REQUEST_TIMEOUT = float(os.getenv("ROKU_TIMEOUT", "5"))

# Common home network subnets to scan when SSDP (UDP multicast) is unavailable
# (e.g. WSL2 NAT mode blocks multicast but allows TCP through the host).
COMMON_HOME_SUBNETS = [
    "192.168.0.0/24",
    "192.168.1.0/24",
    "10.0.0.0/24",
    "10.0.1.0/24",
]

SSDP_ADDRESS = "239.255.255.250"
SSDP_PORT = 1900
SSDP_REQUEST = (
    "M-SEARCH * HTTP/1.1\r\n"
    "Host: 239.255.255.250:1900\r\n"
    'Man: "ssdp:discover"\r\n'
    "ST: roku:ecp\r\n"
    "MX: 3\r\n"
    "\r\n"
)


class RokuError(Exception):
    """A Roku command failed. The message is meant to be shown to the user."""


# --------------------------------------------------------------------------- #
# Key names
# --------------------------------------------------------------------------- #

# Canonical ECP key names. Never send a raw, user-typed key name to the TV:
# always map it through normalize_key() first.
KEYS = [
    "Home", "Rev", "Fwd", "Play", "Select", "Left", "Right", "Down", "Up",
    "Back", "InstantReplay", "Info", "Backspace", "Search", "Enter",
    "FindRemote",
    # Roku TV only
    "VolumeDown", "VolumeMute", "VolumeUp", "PowerOff", "PowerOn",
    "ChannelUp", "ChannelDown", "InputTuner",
    "InputHDMI1", "InputHDMI2", "InputHDMI3", "InputHDMI4", "InputAV1",
]

# Friendly names people (and LLMs) actually use, mapped to ECP keys.
# Roku has no separate Pause key: Play toggles play/pause.
KEY_ALIASES = {
    "pause": "Play",
    "playpause": "Play",
    "resume": "Play",
    "ok": "Select",
    "rewind": "Rev",
    "fastforward": "Fwd",
    "forward": "Fwd",
    "ff": "Fwd",
    "replay": "InstantReplay",
    "mute": "VolumeMute",
    "unmute": "VolumeMute",
    "volup": "VolumeUp",
    "voldown": "VolumeDown",
    "on": "PowerOn",
    "off": "PowerOff",
    "delete": "Backspace",
    "star": "Info",
    "options": "Info",
    "chup": "ChannelUp",
    "chdown": "ChannelDown",
    "tuner": "InputTuner",
    "antenna": "InputTuner",
    "hdmi1": "InputHDMI1",
    "hdmi2": "InputHDMI2",
    "hdmi3": "InputHDMI3",
    "hdmi4": "InputHDMI4",
    "av": "InputAV1",
    "av1": "InputAV1",
}

_KEY_LOOKUP = {k.lower(): k for k in KEYS} | KEY_ALIASES


def _squash(name: str) -> str:
    return re.sub(r"[\s_\-+]", "", name).lower()


def normalize_key(key_name: str) -> str:
    """Map a user-supplied key name to the ECP path segment to send.

    Accepts canonical names in any case ("volumeup", "VOLUMEUP"), spaced or
    snake_case names ("volume up", "power_on"), common aliases ("pause",
    "mute", "ok") and literal characters ("Lit_a"). Literal characters keep
    their case and are URL-encoded.

    Raises RokuError for unknown keys so nothing invalid is sent to the TV.
    """
    raw = key_name.lstrip()  # keep trailing text: "Lit_ " types a space
    if raw[:4].lower() == "lit_" and len(raw) > 4:
        return "Lit_" + quote(raw[4:], safe="")
    squashed = _squash(raw)
    if squashed in _KEY_LOOKUP:
        return _KEY_LOOKUP[squashed]
    raise RokuError(
        f"Unknown key '{key_name}'. Valid keys: {', '.join(KEYS)}. "
        "Aliases such as Pause, OK, Mute and Rewind also work."
    )


# --------------------------------------------------------------------------- #
# Discovery
# --------------------------------------------------------------------------- #


def _get_local_ip() -> str | None:
    """Best-effort IP of the interface that routes to the internet."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))  # UDP connect sends no packets
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()


def _parse_ssdp_response(data: bytes) -> dict | None:
    """Return {"ip", "location"} if the datagram is from a Roku ECP device."""
    text = data.decode(errors="ignore")
    headers: dict[str, str] = {}
    for line in text.split("\r\n")[1:]:
        name, sep, value = line.partition(":")
        if sep:
            headers[name.strip().lower()] = value.strip()

    # Only accept responses/announcements for the roku:ecp service. Other
    # UPnP devices (routers, Chromecasts, printers) also talk on port 1900.
    service = headers.get("st", "") + " " + headers.get("nt", "")
    if "roku:ecp" not in service.lower():
        return None
    if headers.get("nts", "").lower() == "ssdp:byebye":
        return None

    location = headers.get("location", "")
    host = urlparse(location).hostname
    if not host:
        return None
    return {"ip": host, "location": location}


def _open_ssdp_socket(local_ip: str | None) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 4)
        if local_ip:
            # Send the M-SEARCH out of the interface that faces the LAN.
            sock.setsockopt(
                socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(local_ip)
            )
        # Prefer port 1900: on WSL2 a firewall rule for it lets responses in.
        # It is often taken (Windows SSDP service, minissdpd, avahi), so fall
        # back to an ephemeral port, which is what most SSDP clients use.
        try:
            sock.bind(("", SSDP_PORT))
        except OSError:
            sock.bind(("", 0))
    except OSError:
        sock.close()
        raise
    return sock


def _ssdp_scan(timeout: float = 3.0) -> list[dict]:
    """Blocking SSDP scan. Run it in an executor. Never raises."""
    local_ip = _get_local_ip()
    try:
        sock = _open_ssdp_socket(local_ip)
    except OSError as e:
        logger.warning("SSDP unavailable: %s", e)
        return []

    devices: list[dict] = []
    seen: set[str] = set()
    deadline = time.monotonic() + timeout
    try:
        # Send twice: UDP multicast is lossy on Wi-Fi.
        for _ in range(2):
            sock.sendto(SSDP_REQUEST.encode(), (SSDP_ADDRESS, SSDP_PORT))
        # Stop at the overall deadline, even if unrelated SSDP chatter keeps
        # arriving (each recv would otherwise restart a per-socket timeout).
        while (remaining := deadline - time.monotonic()) > 0:
            sock.settimeout(remaining)
            try:
                data, _ = sock.recvfrom(4096)
            except (socket.timeout, TimeoutError):
                break
            device = _parse_ssdp_response(data)
            if device and device["ip"] not in seen:
                seen.add(device["ip"])
                devices.append(device)
    except OSError as e:
        logger.warning("SSDP scan failed: %s", e)
    finally:
        sock.close()
    return devices


async def _http_scan_subnet(subnet: str, timeout: float = 0.5) -> list[dict]:
    """Probe every host in a subnet for a Roku ECP endpoint over HTTP."""
    network = ipaddress.ip_network(subnet, strict=False)
    semaphore = asyncio.Semaphore(128)

    async def probe(client: httpx.AsyncClient, ip: str) -> dict | None:
        async with semaphore:
            try:
                resp = await client.get(f"http://{ip}:{ECP_PORT}/query/device-info")
            except Exception:
                return None
        if resp.status_code == 200 and "<device-info" in resp.text:
            return {"ip": ip, "location": f"http://{ip}:{ECP_PORT}/"}
        return None

    limits = httpx.Limits(max_connections=128, max_keepalive_connections=0)
    async with _make_client(timeout=timeout, limits=limits) as client:
        results = await asyncio.gather(
            *[probe(client, str(ip)) for ip in network.hosts()]
        )
    return [r for r in results if r is not None]


def _fallback_subnets() -> list[str]:
    subnets = list(COMMON_HOME_SUBNETS)
    local_ip = _get_local_ip()
    if local_ip:
        local_subnet = str(ipaddress.ip_network(f"{local_ip}/24", strict=False))
        if local_subnet in subnets:
            subnets.remove(local_subnet)
        subnets.insert(0, local_subnet)
    return subnets


async def discover_roku(timeout: float = 3.0) -> list[dict]:
    """Return Roku devices found via SSDP, falling back to an HTTP scan."""
    loop = asyncio.get_running_loop()
    devices = await loop.run_in_executor(None, _ssdp_scan, timeout)
    if devices:
        return devices

    # SSDP found nothing (common in WSL2, where multicast is blocked at the
    # NAT boundary). Probe likely home subnets over TCP instead.
    for subnet in _fallback_subnets():
        found = await _http_scan_subnet(subnet)
        if found:
            return found
    return []


# --------------------------------------------------------------------------- #
# Active TV selection
# --------------------------------------------------------------------------- #


@dataclass
class _ActiveTV:
    ip: str | None = None
    # "env" (HOST_IP), "manual" (select_tv) or "discovered"
    source: str | None = None


_env_ip = (os.getenv("HOST_IP") or "").strip()
_active = _ActiveTV(ip=_env_ip, source="env") if _env_ip else _ActiveTV()
_discovery_lock = asyncio.Lock()

NO_TV_MESSAGE = (
    "No Roku TV found on the local network. Make sure the TV is on, on the "
    "same network, and that Settings > System > Advanced system settings > "
    "Control by mobile apps > Network access is set to Default or Permissive. "
    "You can also set the HOST_IP environment variable to the TV's IP address."
)


def active_tv() -> tuple[str | None, str | None]:
    """Return (ip, source) of the TV that commands currently go to."""
    return _active.ip, _active.source


def set_active_tv(ip: str, source: str = "manual") -> None:
    global _active
    _active = _ActiveTV(ip=ip, source=source)


async def rediscover(keep_current: bool = False) -> list[dict]:
    """Run discovery (one scan at a time) and update the active TV.

    With ``keep_current``, the active TV stays selected if it was found again,
    so a second Roku on the network doesn't silently take over.
    """
    async with _discovery_lock:
        devices = await discover_roku()
        ips = [d["ip"] for d in devices]
        if devices and not (keep_current and _active.ip in ips):
            set_active_tv(devices[0]["ip"], "discovered")
        return devices


async def get_tv_ip() -> str | None:
    """Return the configured or auto-discovered TV IP, caching the result."""
    if _active.ip is None:
        async with _discovery_lock:
            if _active.ip is None:  # another caller may have finished first
                devices = await discover_roku()
                if devices:
                    set_active_tv(devices[0]["ip"], "discovered")
    return _active.ip


# --------------------------------------------------------------------------- #
# ECP requests
# --------------------------------------------------------------------------- #


def _make_client(**kwargs: Any) -> httpx.AsyncClient:
    """Factory for the HTTP client; tests replace it with a mock transport."""
    kwargs.setdefault("timeout", REQUEST_TIMEOUT)
    return httpx.AsyncClient(**kwargs)


async def _send(method: str, host: str, path: str) -> httpx.Response:
    async with _make_client() as client:
        return await client.request(method, f"http://{host}:{ECP_PORT}/{path}")


async def _request(method: str, path: str, ip: str | None = None) -> httpx.Response:
    """Send one ECP request to the active TV (or to ``ip``).

    If the active TV was auto-discovered and can't be reached, its DHCP
    address may have changed, so discovery runs again and the request is
    retried once on the new address.
    """
    target = ip or await get_tv_ip()
    if not target:
        raise RokuError(NO_TV_MESSAGE)

    try:
        return _check(await _send(method, target, path), target)
    except (httpx.ConnectError, httpx.ConnectTimeout) as e:
        if ip is None and _active.source == "discovered":
            logger.info("Roku at %s unreachable (%s); rediscovering", target, e)
            await rediscover()
            new_ip = _active.ip
            if new_ip and new_ip != target:
                try:
                    return _check(await _send(method, new_ip, path), new_ip)
                except httpx.HTTPError as e2:
                    raise RokuError(
                        f"Could not reach the Roku TV at {new_ip}: {e2}"
                    ) from e2
        raise RokuError(
            f"Could not reach the Roku TV at {target}: {e}. Check that it's on "
            "and on the same network."
        ) from e
    except httpx.HTTPError as e:
        raise RokuError(f"Request to the Roku TV at {target} failed: {e}") from e


def _check(response: httpx.Response, ip: str) -> httpx.Response:
    if response.status_code == 403:
        raise RokuError(
            f"The Roku TV at {ip} refused the command (HTTP 403). Set Settings > "
            "System > Advanced system settings > Control by mobile apps > "
            "Network access to Default or Permissive."
        )
    if response.is_error:
        raise RokuError(
            f"The Roku TV at {ip} returned HTTP {response.status_code} for "
            f"{response.request.method} {response.request.url.path}."
        )
    return response


async def send_ecp_post(command: str) -> bool:
    """Send a POST ECP command (e.g. ``keypress/Home``). Kept for compatibility."""
    try:
        await _request("POST", command)
        return True
    except RokuError:
        return False


async def keypress(key_name: str) -> str:
    """Press one key. Returns the ECP key name that was sent."""
    key = normalize_key(key_name)
    await _request("POST", f"keypress/{key}")
    return key


async def type_text(text: str, delay: float = 0.05) -> None:
    """Type text into the focused text field, one Lit_ keypress per character."""
    for char in text:
        await _request("POST", f"keypress/Lit_{quote(char, safe='')}")
        if delay:
            await asyncio.sleep(delay)


async def launch(
    app_id: str, content_id: str | None = None, media_type: str | None = None
) -> None:
    """Launch an installed channel, optionally deep-linking into content."""
    params = {k: v for k, v in (("contentId", content_id), ("mediaType", media_type)) if v}
    path = f"launch/{quote(app_id, safe='')}"
    if params:
        path += "?" + urlencode(params)
    await _request("POST", path)


def _parse_xml(text: str) -> ET.Element:
    try:
        return ET.fromstring(text)
    except ET.ParseError as e:
        raise RokuError(f"The TV sent a response that isn't valid XML: {e}") from e


def parse_apps(xml_text: str) -> list[dict]:
    root = _parse_xml(xml_text)
    return [
        {
            "id": app.get("id", ""),
            "name": (app.text or "").strip(),
            "type": app.get("type", ""),
            "version": app.get("version", ""),
        }
        for app in root.iter("app")
    ]


async def query_apps() -> list[dict]:
    """Channels installed on the TV: [{"id", "name", "type", "version"}]."""
    response = await _request("GET", "query/apps")
    return parse_apps(response.text)


async def query_active_app() -> dict | None:
    """The app in the foreground, or None on the home screen."""
    response = await _request("GET", "query/active-app")
    apps = parse_apps(response.text)
    return apps[0] if apps else None


def parse_device_info(xml_text: str) -> dict[str, str]:
    root = _parse_xml(xml_text)
    return {child.tag: (child.text or "").strip() for child in root}


async def query_device_info(ip: str | None = None) -> dict[str, str]:
    response = await _request("GET", "query/device-info", ip=ip)
    return parse_device_info(response.text)


async def get_device_info() -> str:
    """Raw device-info XML. Kept for compatibility; never raises."""
    try:
        response = await _request("GET", "query/device-info")
    except RokuError as e:
        return str(e)
    return response.text
