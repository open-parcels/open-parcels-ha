"""The optional sidebar item: panel, proxy session and the proxy, against a local fake server."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import MagicMock, patch

from aiohttp import web
from aiohttp.test_utils import TestServer
from homeassistant.components import frontend
from homeassistant.config_entries import SOURCE_HASSIO
from homeassistant.const import CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.open_parcels import sidebar
from custom_components.open_parcels.const import CONF_API_TOKEN, DOMAIN

from .conftest import TOKEN


class FakeServer:
    """An Open Parcels server that records what reaches it."""

    def __init__(self) -> None:
        """Start with nothing seen; the event stream waits for `release`."""
        self.seen: list[web.Request] = []
        self.bodies: list[bytes] = []
        self.release = asyncio.Event()
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self.handle)
        self.server = TestServer(app)

    async def handle(self, request: web.Request) -> web.StreamResponse:
        """Answer like the server would, in short."""
        self.seen.append(request)
        self.bodies.append(await request.read())
        if request.path == "/api/v1/events":
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(request)
            await response.write(b"event: ready\ndata: {}\n\n")
            await self.release.wait()
            await response.write(b"event: parcel.updated\ndata: {}\n\n")
            await response.write_eof()
            return response
        if request.path == "/api/v1/session" and request.method == "POST":
            response = web.json_response({"role": "reader"})
            response.headers["Set-Cookie"] = "op_session=s3ss; Path=/; HttpOnly"
            return response
        if request.path == "/go":
            raise web.HTTPFound("/elsewhere")
        return web.Response(
            text=f"base={request.headers.get('X-Open-Parcels-Base')}",
            headers={"Content-Type": "text/html", "Connection": "keep-alive"},
        )

    @property
    def last(self) -> web.Request:
        """The request that came in last."""
        return self.seen[-1]


@pytest.fixture
async def server(socket_enabled: None) -> AsyncIterator[FakeServer]:
    """The fake server, listening on localhost."""
    fake = FakeServer()
    await fake.server.start_server()
    yield fake
    fake.release.set()
    await fake.server.close()


def _entry(url: str, **kwargs: Any) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        version=2,
        title="Open Parcels",
        unique_id=url,
        data={CONF_URL: url, CONF_API_TOKEN: TOKEN},
        **kwargs,
    )


async def _load(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


@pytest.fixture
async def proxied(
    hass: HomeAssistant, client: MagicMock, server: FakeServer
) -> MockConfigEntry:
    """An entry with the sidebar item switched on, pointing at the fake server."""
    entry = _entry(
        str(server.server.make_url("")).rstrip("/"), options={"sidebar_panel": True}
    )
    await _load(hass, entry)
    return entry


def _panels(hass: HomeAssistant) -> dict[str, Any]:
    panels: dict[str, Any] = hass.data.get(frontend.DATA_PANELS, {})
    return panels


async def test_panel_follows_the_option(
    hass: HomeAssistant, proxied: MockConfigEntry
) -> None:
    """The item is there for everyone while loaded, and goes with the entry."""
    url_path = sidebar.panel_url_path(proxied.entry_id)
    panel = _panels(hass)[url_path]
    assert panel.require_admin is False
    assert panel.config["_panel_custom"]["name"] == "open-parcels-panel"
    assert panel.config["entry_id"] == proxied.entry_id
    assert panel.config["session_api"] == (
        f"open_parcels/ui_session/{proxied.entry_id}"
    )
    assert await hass.config_entries.async_unload(proxied.entry_id)
    assert url_path not in _panels(hass)


async def test_no_panel_by_default_or_for_the_app(
    hass: HomeAssistant, client: MagicMock
) -> None:
    """Off by default; the app's entry never gets one, even with the option stored."""
    plain = _entry("http://one.example.test:4000")
    app = _entry(
        "http://two.example.test:4000",
        source=SOURCE_HASSIO,
        options={"sidebar_panel": True},
    )
    await _load(hass, plain)
    await _load(hass, app)
    assert sidebar.panel_url_path(plain.entry_id) not in _panels(hass)
    assert sidebar.panel_url_path(app.entry_id) not in _panels(hass)


async def test_the_panel_script_is_served(
    hass: HomeAssistant, proxied: MockConfigEntry, hass_client: ClientSessionGenerator
) -> None:
    """The panel's module loads from the integration."""
    http = await hass_client()
    response = await http.get("/open_parcels_panel/panel.js")
    assert response.status == 200
    assert "open-parcels-panel" in await response.text()


async def test_admin_is_signed_in(
    hass: HomeAssistant,
    proxied: MockConfigEntry,
    server: FakeServer,
    hass_client: ClientSessionGenerator,
) -> None:
    """An admin's requests carry the integration's token, never Home Assistant's login."""
    http = await hass_client()
    ui = f"/api/open_parcels/ui/{proxied.entry_id}"
    assert (await http.get(f"{ui}/")).status == 401

    session = await http.post(f"/api/open_parcels/ui_session/{proxied.entry_id}")
    assert session.status == 200
    cookie = session.cookies[sidebar.UI_COOKIE]
    assert cookie["httponly"]
    assert cookie["path"] == ui
    assert cookie["samesite"] == "Strict"

    response = await http.get(
        f"{ui}/parcels/x?y=a%26b", headers={"Accept": "text/html"}
    )
    assert response.status == 200
    assert await response.text() == f"base={ui}"
    request = server.last
    assert request.raw_path == "/parcels/x?y=a%26b"
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"
    assert request.headers["Accept"] == "text/html"
    assert "Cookie" not in request.headers

    # The bare prefix works too, as the address the frame starts with.
    assert (await http.get(ui)).status == 200
    assert server.last.raw_path == "/"


async def test_non_admin_passes_through_to_the_login(
    hass: HomeAssistant,
    proxied: MockConfigEntry,
    server: FakeServer,
    hass_client: ClientSessionGenerator,
    hass_read_only_access_token: str,
) -> None:
    """No token for other users; their own Open Parcels login works under the prefix."""
    http = await hass_client(hass_read_only_access_token)
    ui = f"/api/open_parcels/ui/{proxied.entry_id}"
    await http.post(f"/api/open_parcels/ui_session/{proxied.entry_id}")

    login = await http.post(f"{ui}/api/v1/session", json={"password": "x"})
    assert login.status == 200
    # The address Home Assistant resolved, for the server's login throttle.
    assert server.last.headers["X-Forwarded-For"] == "127.0.0.1"
    assert server.last.method == "POST"
    assert server.bodies[-1] == b'{"password": "x"}'
    assert "Authorization" not in server.last.headers
    assert login.cookies["op_session"]["path"] == ui

    await http.get(f"{ui}/api/v1/parcels", headers={"X-CSRF-Token": "c"})
    request = server.last
    assert "Authorization" not in request.headers
    # Only the server's own cookie goes on, not the proxy's session.
    assert request.headers["Cookie"] == "op_session=s3ss"
    assert request.headers["X-CSRF-Token"] == "c"


# Made up, in the server's token shape: `opk_` and base64url.
PASTED = "opk_" + "Q" * 43


async def test_a_pasted_token_passes_through_for_admins(
    hass: HomeAssistant,
    proxied: MockConfigEntry,
    server: FakeServer,
    hass_client: ClientSessionGenerator,
) -> None:
    """The API reference's Try it sends its own token: it reaches the server, not the admin's."""
    http = await hass_client()
    ui = f"/api/open_parcels/ui/{proxied.entry_id}"
    await http.post(f"/api/open_parcels/ui_session/{proxied.entry_id}")
    await http.get(
        f"{ui}/api/v1/parcels", headers={"Authorization": f"Bearer {PASTED}"}
    )
    assert server.last.headers["Authorization"] == f"Bearer {PASTED}"
    assert "Cookie" not in server.last.headers


async def test_a_pasted_token_passes_through_for_other_users(
    hass: HomeAssistant,
    proxied: MockConfigEntry,
    server: FakeServer,
    hass_client: ClientSessionGenerator,
    hass_read_only_access_token: str,
) -> None:
    """A non-admin's pasted token goes on, instead of their Open Parcels login."""
    http = await hass_client(hass_read_only_access_token)
    ui = f"/api/open_parcels/ui/{proxied.entry_id}"
    await http.post(f"/api/open_parcels/ui_session/{proxied.entry_id}")
    await http.post(f"{ui}/api/v1/session", json={"password": "x"})
    await http.get(
        f"{ui}/api/v1/parcels", headers={"Authorization": f"Bearer {PASTED}"}
    )
    assert server.last.headers["Authorization"] == f"Bearer {PASTED}"
    assert "Cookie" not in server.last.headers


@pytest.mark.parametrize(
    "authorization",
    [
        "Bearer opk_short",
        f"Basic {PASTED}",
        f"Bearer {PASTED} extra",
        "Bearer eyJhbGciOiJIUzI1NiJ9.e30.c2lnbmF0dXJl",
    ],
)
async def test_other_authorization_never_passes(
    hass: HomeAssistant,
    proxied: MockConfigEntry,
    server: FakeServer,
    hass_client: ClientSessionGenerator,
    hass_read_only_access_token: str,
    authorization: str,
) -> None:
    """Home Assistant's own bearer, or anything not shaped like a server token, stays behind."""
    http = await hass_client(hass_read_only_access_token)
    ui = f"/api/open_parcels/ui/{proxied.entry_id}"
    await http.post(f"/api/open_parcels/ui_session/{proxied.entry_id}")
    await http.get(f"{ui}/api/v1/parcels", headers={"Authorization": authorization})
    assert "Authorization" not in server.last.headers


async def test_home_assistants_own_token_never_passes(
    hass: HomeAssistant,
    proxied: MockConfigEntry,
    server: FakeServer,
    hass_client: ClientSessionGenerator,
    hass_read_only_access_token: str,
) -> None:
    """The client's Home Assistant login (sent as a bearer token) does not reach the server."""
    http = await hass_client(hass_read_only_access_token)
    ui = f"/api/open_parcels/ui/{proxied.entry_id}"
    await http.post(f"/api/open_parcels/ui_session/{proxied.entry_id}")
    await http.get(f"{ui}/api/v1/parcels")
    assert "Authorization" not in server.last.headers
    assert hass_read_only_access_token not in str(server.last.headers)


async def test_event_stream_is_not_buffered(
    hass: HomeAssistant,
    proxied: MockConfigEntry,
    server: FakeServer,
    hass_client: ClientSessionGenerator,
) -> None:
    """Each event reaches the browser as the server sends it."""
    http = await hass_client()
    await http.post(f"/api/open_parcels/ui_session/{proxied.entry_id}")
    response = await http.get(
        f"/api/open_parcels/ui/{proxied.entry_id}/api/v1/events",
        headers={"Last-Event-ID": "7"},
    )
    assert response.headers["Content-Type"] == "text/event-stream"
    assert server.last.headers["Last-Event-ID"] == "7"
    first = await asyncio.wait_for(response.content.readuntil(b"\n\n"), 5)
    assert first == b"event: ready\ndata: {}\n\n"
    server.release.set()
    rest = await asyncio.wait_for(response.content.read(), 5)
    assert rest == b"event: parcel.updated\ndata: {}\n\n"


async def test_redirects_stay_under_the_prefix(
    hass: HomeAssistant,
    proxied: MockConfigEntry,
    hass_client: ClientSessionGenerator,
) -> None:
    """A redirect to a server path points back into the proxy."""
    http = await hass_client()
    await http.post(f"/api/open_parcels/ui_session/{proxied.entry_id}")
    response = await http.get(
        f"/api/open_parcels/ui/{proxied.entry_id}/go", allow_redirects=False
    )
    assert response.status == 302
    assert response.headers["Location"] == (
        f"/api/open_parcels/ui/{proxied.entry_id}/elsewhere"
    )


async def test_refused_without_a_live_session(
    hass: HomeAssistant,
    proxied: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    hass_admin_user: Any,
) -> None:
    """Other entries, switched-off entries and deactivated users get nothing."""
    http = await hass_client()
    assert (await http.post("/api/open_parcels/ui_session/nope")).status == 404
    assert (await http.get("/api/open_parcels/ui/nope/")).status == 404
    await http.post(f"/api/open_parcels/ui_session/{proxied.entry_id}")

    hass_admin_user.is_active = False
    assert (await http.get(f"/api/open_parcels/ui/{proxied.entry_id}/")).status == 401
    hass_admin_user.is_active = True

    hass.config_entries.async_update_entry(proxied, options={"sidebar_panel": False})
    await hass.async_block_till_done()
    assert (await http.get(f"/api/open_parcels/ui/{proxied.entry_id}/")).status == 404


async def test_server_down_is_a_bad_gateway(
    hass: HomeAssistant,
    proxied: MockConfigEntry,
    server: FakeServer,
    hass_client: ClientSessionGenerator,
) -> None:
    """An unreachable server answers 502."""
    http = await hass_client()
    await http.post(f"/api/open_parcels/ui_session/{proxied.entry_id}")
    server.release.set()
    await server.server.close()
    response = await http.get(f"/api/open_parcels/ui/{proxied.entry_id}/")
    assert response.status == 502


def test_sessions_expire_and_belong_to_one_entry() -> None:
    """A session works for its entry until it runs out."""
    sessions = sidebar.UiSessions()
    with patch.object(sidebar.time, "monotonic", return_value=1000.0):
        key = sessions.issue("a", "user", is_admin=True)
        assert sessions.get(key, "a") is not None
        assert sessions.get(key, "b") is None
        assert sessions.get(None, "a") is None
        assert sessions.get("made-up", "a") is None
    later = 1000.0 + sidebar.SESSION_SECONDS
    with patch.object(sidebar.time, "monotonic", return_value=later):
        assert sessions.get(key, "a") is None
        sessions.issue("a", "user", is_admin=False)
    assert key not in sessions._sessions


def test_server_cookie_is_scoped_to_the_prefix() -> None:
    """Whatever path the server gives, the cookie stays under the proxy."""
    assert (
        sidebar._scoped_cookie(
            "op_session=v; Path=/; HttpOnly; SameSite=Lax", "/api/open_parcels/ui/e"
        )
        == "op_session=v; HttpOnly; SameSite=Lax; Path=/api/open_parcels/ui/e"
    )


@pytest.mark.parametrize(
    ("url", "protected"),
    [
        ("https://parcels.example.test", True),
        ("http://localhost:3000", True),
        ("http://127.0.0.1:3000", True),
        ("http://[::1]:3000", True),
        ("http://192.168.1.10:3000", False),
        ("http://parcels.example.test", False),
        ("http://localhost.example.test", False),
    ],
)
def test_only_protected_addresses_offer_the_sidebar(url: str, protected: bool) -> None:
    """https:// or loopback; plain http on the network is never offered (AU-6-2)."""
    assert sidebar.protected_address(url) is protected
    assert sidebar.sidebar_offered(_entry(url)) is protected


async def test_plain_http_with_the_option_raises_a_repair_issue(
    hass: HomeAssistant, client: MagicMock
) -> None:
    """A stored option for a plain-http server shows nothing and says why (AU-6-2)."""
    entry = _entry("http://one.example.test:3000", options={"sidebar_panel": True})
    await _load(hass, entry)
    issues = ir.async_get(hass)
    issue_id = sidebar.sidebar_issue_id(entry.entry_id)
    assert sidebar.panel_url_path(entry.entry_id) not in _panels(hass)
    assert issues.async_get_issue(DOMAIN, issue_id) is not None
    assert sidebar._panel_entry(hass, entry.entry_id) is None

    # Saving the options drops the setting, and the issue goes with the next load.
    hass.config_entries.async_update_entry(entry, options={})
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, issue_id) is None


async def test_removing_the_entry_removes_its_issue(
    hass: HomeAssistant, client: MagicMock
) -> None:
    """The repair issue does not outlive its entry."""
    entry = _entry("http://one.example.test:3000", options={"sidebar_panel": True})
    await _load(hass, entry)
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    issue_id = sidebar.sidebar_issue_id(entry.entry_id)
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
