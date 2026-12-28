import httpx
import pytest

from mcp_remote_control import roku_bridge as roku

DEVICE_INFO = """<?xml version="1.0" encoding="UTF-8" ?>
<device-info>
  <model-name>Roku Ultra</model-name>
  <user-device-name>Living Room</user-device-name>
  <power-mode>PowerOn</power-mode>
  <software-version>14.0.0</software-version>
  <is-tv>false</is-tv>
</device-info>"""

APPS = """<?xml version="1.0" encoding="UTF-8" ?>
<apps>
  <app id="12" type="appl" version="5.1">Netflix</app>
  <app id="837" type="appl" version="2.0">YouTube</app>
  <app id="291097" type="appl" version="1.0">Disney Plus</app>
  <app id="13" type="appl" version="1.0">Prime Video</app>
  <app id="2213" type="appl" version="1.0">Roku Media Player</app>
  <app id="tvinput.hdmi1" type="tvin" version="1.0">HDMI 1</app>
</apps>"""


@pytest.fixture
def anyio_backend():
    return "asyncio"


class FakeRoku:
    """Records ECP requests and answers like a Roku would."""

    def __init__(self):
        self.requests: list[tuple[str, str, str]] = []  # (method, host, path+query)
        self.active_app = '<active-app><app>Roku</app></active-app>'
        self.unreachable: set[str] = set()
        self.status = 200

    def handler(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if host in self.unreachable:
            raise httpx.ConnectError("unreachable", request=request)
        target = request.url.raw_path.decode()
        self.requests.append((request.method, host, target))
        if self.status != 200:
            return httpx.Response(self.status)
        path = request.url.path
        if path == "/query/device-info":
            return httpx.Response(200, text=DEVICE_INFO)
        if path == "/query/apps":
            return httpx.Response(200, text=APPS)
        if path == "/query/active-app":
            return httpx.Response(200, text=self.active_app)
        return httpx.Response(200)

    @property
    def posts(self):
        return [(h, p) for m, h, p in self.requests if m == "POST"]


@pytest.fixture
def fake(monkeypatch):
    fake = FakeRoku()

    def make_client(**kwargs):
        kwargs.pop("limits", None)
        return httpx.AsyncClient(transport=httpx.MockTransport(fake.handler), **kwargs)

    monkeypatch.setattr(roku, "_make_client", make_client)
    monkeypatch.setattr(roku, "_active", roku._ActiveTV(ip="10.0.0.5", source="env"))
    return fake
