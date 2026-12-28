import pytest

from mcp_remote_control import roku_bridge as roku
from mcp_remote_control.roku_bridge import RokuError


@pytest.mark.parametrize(
    "given, expected",
    [
        ("VolumeUp", "VolumeUp"),
        ("volumeup", "VolumeUp"),
        ("volume up", "VolumeUp"),
        ("POWER_ON", "PowerOn"),
        ("InstantReplay", "InstantReplay"),
        ("home", "Home"),
        ("Pause", "Play"),
        ("ok", "Select"),
        ("Rewind", "Rev"),
        ("mute", "VolumeMute"),
        ("hdmi 2", "InputHDMI2"),
        ("InputHDMI1", "InputHDMI1"),
        ("Lit_a", "Lit_a"),
        ("lit_A", "Lit_A"),
        ("Lit_ ", "Lit_%20"),
        ("Lit_/", "Lit_%2F"),
    ],
)
def test_normalize_key(given, expected):
    assert roku.normalize_key(given) == expected


@pytest.mark.parametrize("bad", ["", "Jump", "../launch/12", "Home/../x"])
def test_normalize_key_rejects_unknown(bad):
    with pytest.raises(RokuError):
        roku.normalize_key(bad)


def test_ssdp_accepts_roku_response():
    data = (
        b"HTTP/1.1 200 OK\r\nCache-Control: max-age=3600\r\nST: roku:ecp\r\n"
        b"Location: http://192.168.1.134:8060/\r\nUSN: uuid:roku:ecp:P0A070000007\r\n\r\n"
    )
    assert roku._parse_ssdp_response(data) == {
        "ip": "192.168.1.134",
        "location": "http://192.168.1.134:8060/",
    }


def test_ssdp_accepts_roku_notify():
    data = (
        b"NOTIFY * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nNT: roku:ecp\r\n"
        b"NTS: ssdp:alive\r\nLOCATION: http://192.168.1.50:8060/\r\n\r\n"
    )
    assert roku._parse_ssdp_response(data)["ip"] == "192.168.1.50"


@pytest.mark.parametrize(
    "data",
    [
        # A router announcing itself: must not be mistaken for a Roku.
        b"NOTIFY * HTTP/1.1\r\nNT: upnp:rootdevice\r\nNTS: ssdp:alive\r\n"
        b"LOCATION: http://192.168.1.1:5000/rootDesc.xml\r\n\r\n",
        # Another client's M-SEARCH for Rokus (no Location).
        b"M-SEARCH * HTTP/1.1\r\nST: roku:ecp\r\nMan: \"ssdp:discover\"\r\n\r\n",
        b"NOTIFY * HTTP/1.1\r\nNT: roku:ecp\r\nNTS: ssdp:byebye\r\n"
        b"LOCATION: http://192.168.1.50:8060/\r\n\r\n",
        b"garbage",
    ],
)
def test_ssdp_ignores_other_traffic(data):
    assert roku._parse_ssdp_response(data) is None


def test_ssdp_scan_never_raises(monkeypatch):
    def broken(_):
        raise OSError("no network")

    monkeypatch.setattr(roku, "_open_ssdp_socket", broken)
    assert roku._ssdp_scan(timeout=0.1) == []


@pytest.mark.anyio
async def test_keypress_sends_canonical_name(fake):
    assert await roku.keypress("volume up") == "VolumeUp"
    assert fake.posts == [("10.0.0.5", "/keypress/VolumeUp")]


@pytest.mark.anyio
async def test_type_text_encodes_characters(fake):
    await roku.type_text("a B&", delay=0)
    assert [p for _, p in fake.posts] == [
        "/keypress/Lit_a",
        "/keypress/Lit_%20",
        "/keypress/Lit_B",
        "/keypress/Lit_%26",
    ]


@pytest.mark.anyio
async def test_launch_with_deep_link(fake):
    await roku.launch("12", content_id="80057281", media_type="movie")
    assert fake.posts == [("10.0.0.5", "/launch/12?contentId=80057281&mediaType=movie")]


@pytest.mark.anyio
async def test_query_apps_parses(fake):
    apps = await roku.query_apps()
    assert apps[0] == {"id": "12", "name": "Netflix", "type": "appl", "version": "5.1"}
    assert len(apps) == 6


@pytest.mark.anyio
async def test_forbidden_explains_setting(fake):
    fake.status = 403
    with pytest.raises(RokuError, match="Control by mobile apps"):
        await roku.keypress("Home")


@pytest.mark.anyio
async def test_send_ecp_post_returns_false_when_unreachable(fake):
    fake.unreachable.add("10.0.0.5")
    assert await roku.send_ecp_post("keypress/Home") is False


@pytest.mark.anyio
async def test_no_tv_found(fake, monkeypatch):
    monkeypatch.setattr(roku, "_active", roku._ActiveTV())

    async def nothing(timeout=3.0):
        return []

    monkeypatch.setattr(roku, "discover_roku", nothing)
    with pytest.raises(RokuError, match="No Roku TV found"):
        await roku.keypress("Home")


@pytest.mark.anyio
async def test_rediscovers_when_discovered_ip_changes(fake, monkeypatch):
    monkeypatch.setattr(roku, "_active", roku._ActiveTV(ip="10.0.0.5", source="discovered"))
    fake.unreachable.add("10.0.0.5")

    async def found(timeout=3.0):
        return [{"ip": "10.0.0.9", "location": "http://10.0.0.9:8060/"}]

    monkeypatch.setattr(roku, "discover_roku", found)
    await roku.keypress("Home")
    assert fake.posts == [("10.0.0.9", "/keypress/Home")]
    assert roku.active_tv() == ("10.0.0.9", "discovered")


@pytest.mark.anyio
async def test_no_rediscovery_for_configured_ip(fake, monkeypatch):
    fake.unreachable.add("10.0.0.5")
    called = False

    async def found(timeout=3.0):
        nonlocal called
        called = True
        return []

    monkeypatch.setattr(roku, "discover_roku", found)
    with pytest.raises(RokuError, match="Could not reach"):
        await roku.keypress("Home")
    assert not called
