"""The web UI as a sidebar item, passed through Home Assistant (an option, off by default).

For set-ups without the Open Parcels HA app (which has its own ingress panel): the server may
stay on the LAN, and the UI still works wherever Home Assistant does, under a sub-path.

The panel (``frontend/panel.js``) asks ``UiSessionView`` (a normal, authenticated Home
Assistant request) for a session. That answer sets a short-lived HttpOnly cookie scoped to the
proxy path, recording the Home Assistant user and whether they are an admin; the panel then
loads the proxy path in a frame and renews the session while it is open. ``UiProxyView`` takes
no Home Assistant login (a frame cannot send one), checks the cookie instead and passes the
request on: never Home Assistant's own headers or cookies. A request that brings an Open Parcels
API token of its own (the API reference's "Try it" with a pasted token) keeps it; otherwise the
server's session cookie goes on for a non-admin's own Open Parcels login, and the integration's
API token for admins only.
Responses are streamed as they arrive, so the live event stream works through it.
"""

from __future__ import annotations

from dataclasses import dataclass
from http import HTTPStatus
import ipaddress
import json
import logging
from pathlib import Path
import re
import secrets
import time

import aiohttp
from aiohttp import web
from homeassistant.components import frontend, panel_custom

# Defined in this module up to 2025.12; later re-exported here without being listed in
# __all__, which strict mypy calls a private import. It is the documented import path.
from homeassistant.components.http import StaticPathConfig  # type: ignore[attr-defined]
from homeassistant.components.http.const import KEY_HASS_USER
from homeassistant.config_entries import SOURCE_HASSIO, ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.http import HomeAssistantView
from yarl import URL

from .const import (
    CONF_API_TOKEN,
    CONF_SIDEBAR_PANEL,
    DEFAULT_SIDEBAR_PANEL,
    DOMAIN,
    STREAM_READ_TIMEOUT_SECONDS,
)
from .device import HUB_NAME

_LOGGER = logging.getLogger(__name__)

UI_PATH = "/api/open_parcels/ui/{entry_id}"
SESSION_PATH = "/api/open_parcels/ui_session/{entry_id}"
PANEL_STATIC_PATH = "/open_parcels_panel"
PANEL_ELEMENT = "open-parcels-panel"
PANEL_ICON = "mdi:package-variant-closed"
UI_COOKIE = "open_parcels_ui"
# The server's own browser login, passed on for non-admins only.
SERVER_SESSION_COOKIE = "op_session"
# The panel renews its session every 5 minutes (frontend/panel.js); three chances to do so.
SESSION_SECONDS = 15 * 60
# Tells the server which prefix to write into <base href>; it accepts only this path's shape.
BASE_HEADER = "X-Open-Parcels-Base"

# Request headers the browser may pass on; everything else (Home Assistant's Authorization and
# cookies, X-Forwarded-*, X-Ingress-Path, ...) stays behind.
_FORWARDED_REQUEST_HEADERS = frozenset(
    {
        "accept",
        "accept-language",
        "cache-control",
        "content-type",
        "if-match",
        "if-modified-since",
        "if-none-match",
        "last-event-id",
        "pragma",
        "range",
        "user-agent",
        "x-csrf-token",
    }
)
# Response headers that describe this one hop (or a body aiohttp already decoded).
_DROPPED_RESPONSE_HEADERS = frozenset(
    {
        "connection",
        "content-encoding",
        "content-length",
        "keep-alive",
        "proxy-authenticate",
        "set-cookie",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)
_COOKIE_PATH = re.compile(r";\s*path=[^;]*", re.IGNORECASE)
# An Open Parcels API token (`opk_` and base64url, the server's auth/store.ts). Home Assistant's
# own access tokens travel in Authorization too; only this shape is ever passed on.
_OWN_BEARER = re.compile(r"Bearer opk_[A-Za-z0-9_-]{16,256}")


def panel_url_path(entry_id: str) -> str:
    """The panel's address in the frontend, one per entry."""
    return f"open-parcels-{entry_id.lower()}"


def protected_address(url: str) -> bool:
    """Whether the server is reached over https:// or on this machine (loopback).

    The proxied pages run on Home Assistant's own origin: script in them can act in Home
    Assistant as whoever opened the panel. Over plain http on the network, anyone who can
    alter that traffic could inject such script, so the option needs one of these (AU-6-2).
    """
    parsed = URL(url)
    if parsed.scheme == "https":
        return True
    host = (parsed.host or "").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def sidebar_offered(entry: ConfigEntry) -> bool:
    """Whether the option exists for this entry.

    Not for the HA app, which brings its own ingress panel, and only for a protected address.
    """
    return entry.source != SOURCE_HASSIO and protected_address(entry.data[CONF_URL])


def _sidebar_wanted(entry: ConfigEntry) -> bool:
    return bool(entry.options.get(CONF_SIDEBAR_PANEL, DEFAULT_SIDEBAR_PANEL))


def sidebar_enabled(entry: ConfigEntry) -> bool:
    """Whether this entry shows the sidebar item."""
    return sidebar_offered(entry) and _sidebar_wanted(entry)


def sidebar_issue_id(entry_id: str) -> str:
    """The repair issue of an entry whose sidebar option cannot take effect."""
    return f"sidebar_unprotected_{entry_id}"


def async_check_sidebar(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Raise a repair issue while the option is on for an address that may not have it.

    The option stays stored but does nothing; saving the options drops it (the form no longer
    has it), and Reconfigure to an https:// address brings the sidebar item back.
    """
    issue_id = sidebar_issue_id(entry.entry_id)
    if (
        entry.source == SOURCE_HASSIO
        or sidebar_offered(entry)
        or not _sidebar_wanted(entry)
    ):
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    _LOGGER.warning(
        "The sidebar item of %s stays off: it needs an https:// or local address",
        entry.title,
    )
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="sidebar_unprotected",
        translation_placeholders={"title": entry.title},
    )


@dataclass(frozen=True, slots=True)
class UiSession:
    """Who opened the panel, for which entry, until when."""

    entry_id: str
    user_id: str
    is_admin: bool
    expires: float


class UiSessions:
    """The live panel sessions, in memory: a restart only makes the panel ask again."""

    def __init__(self) -> None:
        """Start empty."""
        self._sessions: dict[str, UiSession] = {}

    def issue(self, entry_id: str, user_id: str, is_admin: bool) -> str:
        """A new session's cookie value; expired ones are dropped on the way."""
        now = time.monotonic()
        self._sessions = {
            key: value for key, value in self._sessions.items() if value.expires > now
        }
        key = secrets.token_urlsafe(32)
        self._sessions[key] = UiSession(
            entry_id, user_id, is_admin, now + SESSION_SECONDS
        )
        return key

    def get(self, key: str | None, entry_id: str) -> UiSession | None:
        """The live session of this cookie value for this entry, if any."""
        session = None if key is None else self._sessions.get(key)
        if (
            session is None
            or session.entry_id != entry_id
            or session.expires <= time.monotonic()
        ):
            return None
        return session


def _panel_entry(hass: HomeAssistant, entry_id: str) -> ConfigEntry | None:
    """The loaded entry with the sidebar item switched on, or None."""
    entry = hass.config_entries.async_get_entry(entry_id)
    if (
        entry is None
        or entry.domain != DOMAIN
        or entry.state is not ConfigEntryState.LOADED
        or not sidebar_enabled(entry)
    ):
        return None
    return entry


class UiSessionView(HomeAssistantView):
    """POST by the panel (with the Home Assistant login): sets the proxy's session cookie."""

    url = SESSION_PATH
    name = f"api:{DOMAIN}:ui_session"

    def __init__(self, hass: HomeAssistant, sessions: UiSessions) -> None:
        """Share the sessions with the proxy."""
        self._hass = hass
        self._sessions = sessions

    async def post(self, request: web.Request, entry_id: str) -> web.Response:
        """Issue a session for the calling user."""
        if _panel_entry(self._hass, entry_id) is None:
            return web.json_response({}, status=HTTPStatus.NOT_FOUND)
        user = request[KEY_HASS_USER]
        key = self._sessions.issue(entry_id, user.id, user.is_admin)
        response = web.json_response({"expires_in": SESSION_SECONDS})
        response.set_cookie(
            UI_COOKIE,
            key,
            path=UI_PATH.format(entry_id=entry_id),
            max_age=SESSION_SECONDS,
            httponly=True,
            samesite="Strict",
            secure=request.secure,
        )
        return response


class UiProxyView(HomeAssistantView):
    """Everything under the proxy path, passed on to the server."""

    url = UI_PATH + "{tail:(?:/.*)?}"
    name = f"api:{DOMAIN}:ui"
    # A frame cannot send the Home Assistant login: the session cookie stands in for it.
    requires_auth = False

    def __init__(self, hass: HomeAssistant, sessions: UiSessions) -> None:
        """Share the sessions with the session view."""
        self._hass = hass
        self._sessions = sessions

    async def _handle(
        self, request: web.Request, entry_id: str, tail: str = ""
    ) -> web.StreamResponse:
        entry = _panel_entry(self._hass, entry_id)
        if entry is None:
            return web.Response(status=HTTPStatus.NOT_FOUND)
        session = self._sessions.get(request.cookies.get(UI_COOKIE), entry_id)
        user = (
            None
            if session is None
            else await self._hass.auth.async_get_user(session.user_id)
        )
        if session is None or user is None or not user.is_active:
            return web.Response(status=HTTPStatus.UNAUTHORIZED)
        prefix = UI_PATH.format(entry_id=entry_id)
        if not request.raw_path.startswith(prefix):
            return web.Response(status=HTTPStatus.NOT_FOUND)
        rest = request.raw_path.removeprefix(prefix)
        if not rest.startswith("/"):
            rest = "/" + rest
        upstream = URL(entry.data[CONF_URL].rstrip("/") + rest, encoded=True)
        headers = _request_headers(
            request, prefix, entry.data[CONF_API_TOKEN] if user.is_admin else None
        )
        return await _forward(self._hass, request, upstream, headers, prefix)

    get = post = put = patch = delete = _handle


def _request_headers(
    request: web.Request, prefix: str, admin_token: str | None
) -> dict[str, str]:
    headers = {
        name: value
        for name, value in request.headers.items()
        if name.lower() in _FORWARDED_REQUEST_HEADERS
    }
    # The body is passed on as aiohttp decodes it, so ask the server for none to decode.
    headers["Accept-Encoding"] = "identity"
    headers[BASE_HEADER] = prefix
    # The browser's own address, as Home Assistant resolved it (its trusted proxies applied), for
    # the server's login throttle and log; the server believes it only with Home Assistant's
    # address in OPENPARCELS_TRUST_PROXY. Whatever X-Forwarded-For the browser sent stays behind.
    if request.remote is not None:
        headers["X-Forwarded-For"] = request.remote
    own = request.headers.get("Authorization")
    if own is not None and _OWN_BEARER.fullmatch(own) is not None:
        headers["Authorization"] = own
    elif admin_token is not None:
        headers["Authorization"] = f"Bearer {admin_token}"
    elif (login := request.cookies.get(SERVER_SESSION_COOKIE)) is not None:
        headers["Cookie"] = f"{SERVER_SESSION_COOKIE}={login}"
    return headers


def _scoped_cookie(value: str, prefix: str) -> str:
    """The server's cookie, kept to the proxy path instead of all of Home Assistant."""
    return _COOKIE_PATH.sub("", value) + f"; Path={prefix}"


async def _forward(
    hass: HomeAssistant,
    request: web.Request,
    upstream: URL,
    headers: dict[str, str],
    prefix: str,
) -> web.StreamResponse:
    """Send the request on and stream the answer back unbuffered."""
    body = await request.read() if request.can_read_body else None
    timeout = aiohttp.ClientTimeout(
        total=None, sock_connect=10, sock_read=STREAM_READ_TIMEOUT_SECONDS
    )
    try:
        async with async_get_clientsession(hass).request(
            request.method,
            upstream,
            headers=headers,
            data=body,
            allow_redirects=False,
            timeout=timeout,
        ) as answer:
            response = web.StreamResponse(status=answer.status, reason=answer.reason)
            for name, value in answer.headers.items():
                lower = name.lower()
                if lower == "set-cookie":
                    response.headers.add(name, _scoped_cookie(value, prefix))
                elif lower == "location" and value.startswith("/"):
                    response.headers.add(name, prefix + value)
                elif lower not in _DROPPED_RESPONSE_HEADERS:
                    response.headers.add(name, value)
            await response.prepare(request)
            try:
                async for chunk in answer.content.iter_any():
                    await response.write(chunk)
            except (aiohttp.ClientError, TimeoutError) as err:
                # Headers are out already: all that can be done is to end the answer.
                _LOGGER.debug("The server's answer broke off: %s", err)
                return response
            await response.write_eof()
            return response
    except (aiohttp.ClientError, TimeoutError) as err:
        _LOGGER.debug("The Open Parcels server did not answer the sidebar: %s", err)
        return web.Response(status=HTTPStatus.BAD_GATEWAY)


PANEL_VERSION = json.loads(
    (Path(__file__).parent / "manifest.json").read_text(encoding="utf-8")
)["version"]


async def async_setup_views(hass: HomeAssistant) -> None:
    """Register the panel's script and both views once, for every entry."""
    sessions = UiSessions()
    hass.http.register_view(UiSessionView(hass, sessions))
    hass.http.register_view(UiProxyView(hass, sessions))
    await hass.http.async_register_static_paths(
        [
            StaticPathConfig(
                PANEL_STATIC_PATH,
                str(Path(__file__).parent / "frontend"),
                cache_headers=False,
            )
        ]
    )


async def async_register_panel(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Add the entry's sidebar item, removed again when the entry unloads."""
    url_path = panel_url_path(entry.entry_id)
    await panel_custom.async_register_panel(
        hass,
        frontend_url_path=url_path,
        webcomponent_name=PANEL_ELEMENT,
        sidebar_title=HUB_NAME,
        sidebar_icon=PANEL_ICON,
        # The version busts the browser cache when panel.js changes.
        module_url=f"{PANEL_STATIC_PATH}/panel.js?v={PANEL_VERSION}",
        config={
            "entry_id": entry.entry_id,
            # hass.callApi() adds the /api/ itself.
            "session_api": SESSION_PATH.format(entry_id=entry.entry_id).removeprefix(
                "/api/"
            ),
            "ui_path": UI_PATH.format(entry_id=entry.entry_id) + "/",
        },
        require_admin=False,
    )
    entry.async_on_unload(lambda: frontend.async_remove_panel(hass, url_path))
