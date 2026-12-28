import pytest

from mcp_remote_control import roku_bridge as roku
from mcp_remote_control import server

EXPECTED_TOOLS = {
    "press_key", "press_keys", "type_text", "power_on", "launch_app",
    "list_apps", "get_active_app", "get_device_info", "discover_tv", "select_tv",
}


@pytest.mark.anyio
async def test_tools_registered():
    tools = await server.mcp.list_tools()
    assert {t.name for t in tools} == EXPECTED_TOOLS
    for t in tools:
        assert t.description, t.name


@pytest.mark.anyio
async def test_press_key_repeat(fake, monkeypatch):
    monkeypatch.setattr(server.asyncio, "sleep", _no_sleep)
    result = await server.press_key("volume up", repeat=3)
    assert result == "Pressed VolumeUp 3 times."
    assert [p for _, p in fake.posts] == ["/keypress/VolumeUp"] * 3


@pytest.mark.anyio
async def test_press_key_literal_not_double_encoded(fake):
    await server.press_key("Lit_ ")
    assert [p for _, p in fake.posts] == ["/keypress/Lit_%20"]


@pytest.mark.anyio
async def test_press_key_invalid_sends_nothing(fake):
    result = await server.press_key("Jump")
    assert "Unknown key" in result
    assert fake.posts == []


@pytest.mark.anyio
async def test_press_keys_validates_whole_sequence_first(fake):
    result = await server.press_keys(["Down", "Nope", "Select"])
    assert result.startswith("Nothing was pressed.")
    assert fake.posts == []


@pytest.mark.anyio
async def test_press_keys_sequence(fake):
    result = await server.press_keys(["down", "down", "ok"], delay_seconds=0)
    assert result == "Pressed Down, Down, Select."


@pytest.mark.parametrize(
    "query, expected_id",
    [
        ("netflix", "12"),
        ("Disney+", "291097"),
        ("disney", "291097"),
        ("prime video", "13"),
        ("amazon prime video", "13"),  # via the built-in alias list
        ("837", "837"),
    ],
)
@pytest.mark.anyio
async def test_launch_app_matches_installed(fake, query, expected_id):
    result = await server.launch_app(query)
    assert result.startswith("Launched"), result
    assert fake.posts == [("10.0.0.5", f"/launch/{expected_id}")]


@pytest.mark.anyio
async def test_launch_app_ambiguous(fake):
    result = await server.launch_app("o")
    assert "matches several apps" in result
    assert fake.posts == []


@pytest.mark.anyio
async def test_launch_app_unique_partial(fake):
    assert await server.launch_app("roku") == "Launched Roku Media Player (ID 2213)."


@pytest.mark.anyio
async def test_launch_app_not_installed(fake):
    result = await server.launch_app("Peacock")
    assert result.startswith("No installed app matches")
    assert fake.posts == []


@pytest.mark.anyio
async def test_launch_app_falls_back_to_mapping(fake, monkeypatch):
    async def fail():
        raise roku.RokuError("query blocked")

    monkeypatch.setattr(roku, "query_apps", fail)
    result = await server.launch_app("Hulu")
    assert result == "Launched Hulu (ID 2285)."


@pytest.mark.anyio
async def test_list_apps(fake):
    result = await server.list_apps()
    assert "- Netflix (ID 12)" in result
    assert "TV inputs:" in result


@pytest.mark.anyio
async def test_active_app_home(fake):
    assert await server.get_active_app() == "The TV is on the home screen."
    fake.active_app = '<active-app><app id="12" type="appl" version="5.1">Netflix</app></active-app>'
    assert await server.get_active_app() == "Netflix (ID 12) is on screen."


@pytest.mark.anyio
async def test_device_info_summary(fake):
    result = await server.get_device_info()
    assert "Model: Roku Ultra" in result
    assert "Power mode: PowerOn" in result
    assert "IP: 10.0.0.5" in result


@pytest.mark.anyio
async def test_discover_keeps_current_tv(fake, monkeypatch):
    async def found(timeout=3.0):
        return [
            {"ip": "10.0.0.7", "location": "http://10.0.0.7:8060/"},
            {"ip": "10.0.0.5", "location": "http://10.0.0.5:8060/"},
        ]

    monkeypatch.setattr(roku, "discover_roku", found)
    result = await server.discover_tv()
    assert "10.0.0.5 (Living Room, Roku Ultra) (active)" in result
    assert roku.active_tv()[0] == "10.0.0.5"


@pytest.mark.anyio
async def test_select_tv(fake):
    result = await server.select_tv("10.0.0.8")
    assert result == "Now controlling Living Room at 10.0.0.8."
    assert roku.active_tv() == ("10.0.0.8", "manual")


async def _no_sleep(_):
    return None
