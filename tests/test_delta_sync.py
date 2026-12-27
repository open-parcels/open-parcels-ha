"""The resync follows the server's delta sync instead of reading everything (AU-6-9)."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.open_parcels.api import (
    OpenParcelsClient,
    OpenParcelsConnectionError,
    OpenParcelsSyncExpiredError,
)

from . import payloads
from .conftest import TOKEN, URL, FakeStream


def _page(**changes: Any) -> dict[str, Any]:
    return {
        "cursor": "101",
        "more": False,
        "parcels": [],
        "events": [],
        "orders": [],
        "returns": [],
        "connections": [],
        "deleted": [],
        **changes,
    }


def _serve(client: MagicMock, *pages: dict[str, Any], cursor: str = "101") -> None:
    client.async_get_changes = AsyncMock(return_value=(list(pages), cursor))


def _parcel(index: int, **changes: Any) -> dict[str, Any]:
    parcel = {**payloads.parcels()[index], **changes}
    parcel.pop("history", None)
    return parcel


async def test_resync_applies_only_what_changed(
    hass: HomeAssistant, loaded: MockConfigEntry, client: MagicMock
) -> None:
    """A changed parcel is replaced, a deleted one goes; the lists are not read again."""
    coordinator = loaded.runtime_data.coordinator
    lists = client.async_get_parcels.await_count
    _serve(
        client,
        _page(
            parcels=[
                _parcel(1, status="returning", updated_at="2030-01-03T08:00:00.000Z")
            ],
            deleted=[
                {"type": "parcel", "id": payloads.PARCEL_A},
                {"type": "event", "id": "7"},
            ],
        ),
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert client.async_get_changes.await_args.args == ("100",)
    assert client.async_get_parcels.await_count == lists
    assert coordinator.data.parcels[payloads.PARCEL_B]["status"] == "returning"
    assert payloads.PARCEL_A not in coordinator.data.parcels
    assert payloads.PARCEL_A not in coordinator.positions

    # The next one continues where this one ended.
    _serve(client, _page())
    await coordinator.async_refresh()
    assert client.async_get_changes.await_args.args == ("101",)


async def test_what_the_lists_would_not_show_goes(
    hass: HomeAssistant, loaded: MockConfigEntry, client: MagicMock
) -> None:
    """Archived parcels, delivered orders and closed or overdue returns are dropped."""
    coordinator = loaded.runtime_data.coordinator
    data = coordinator.data
    order_id = "00000000-0000-4000-8000-0000000000f1"
    data.orders[order_id] = {"id": order_id, "status": "shipped"}
    data.returns = {
        "closed": {"id": "closed", "status": "requested", "return_by": None},
        "overdue": {
            "id": "overdue",
            "status": "requested",
            "return_by": "2020-01-01",
        },
        "sent": {"id": "sent", "status": "dropped_off", "return_by": "2020-01-01"},
    }
    _serve(
        client,
        _page(
            parcels=[_parcel(1, archived_at="2030-01-03T08:00:00.000Z")],
            orders=[{"id": order_id, "status": "delivered", "archived": False}],
            returns=[{"id": "closed", "status": "refunded"}],
        ),
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert payloads.PARCEL_B not in coordinator.data.parcels
    assert order_id not in coordinator.data.orders
    assert set(coordinator.data.returns) == {"sent"}


async def test_everything_is_read_again_when_following_cannot_work(
    hass: HomeAssistant, loaded: MockConfigEntry, client: MagicMock, stream: FakeStream
) -> None:
    """After an expired cursor, a changed server setting and a server `resync`."""
    coordinator = loaded.runtime_data.coordinator
    lists = client.async_get_parcels.await_count
    client.async_get_changes = AsyncMock(
        side_effect=OpenParcelsSyncExpiredError(410, "sync_expired", "Start over.")
    )
    await coordinator.async_refresh()
    assert client.async_get_parcels.await_count == lists + 1
    assert coordinator.last_update_success

    _serve(client, _page())
    stream.push("resync", '{"seq": 5, "reason": "reset"}', "5")
    await hass.async_block_till_done()
    assert client.async_get_parcels.await_count == lists + 2
    client.async_get_changes.assert_not_awaited()

    stream.push("settings.updated", '{"changed": "parcel_label"}')
    await hass.async_block_till_done()
    assert client.async_get_parcels.await_count == lists + 3
    client.async_get_changes.assert_not_awaited()


async def test_a_failed_full_load_is_not_followed(
    hass: HomeAssistant, loaded: MockConfigEntry, client: MagicMock
) -> None:
    """Its cursor is newer than the data kept: the next resync reads everything too."""
    coordinator = loaded.runtime_data.coordinator
    parcels = client.async_get_parcels.side_effect
    client.async_get_parcels.side_effect = OpenParcelsConnectionError("down")
    await coordinator.async_refresh()
    assert not coordinator.last_update_success
    client.async_get_parcels.side_effect = parcels
    lists = client.async_get_parcels.await_count
    _serve(client, _page())
    await coordinator.async_refresh()
    assert coordinator.last_update_success
    assert client.async_get_parcels.await_count == lists + 1
    client.async_get_changes.assert_not_awaited()


async def test_client_follows_the_pages(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """GET /sync is asked again while there is more; 410 has an error of its own."""
    client = OpenParcelsClient(async_get_clientsession(hass), URL, TOKEN)
    api = f"{URL}/api/v1"
    aioclient_mock.get(f"{api}/sync/cursor", json={"cursor": "3"})
    assert await client.async_get_sync_cursor() == "3"
    first = _page(cursor="5", more=True)
    last = _page(cursor="6")
    aioclient_mock.get(f"{api}/sync?since=3&limit=2", json=first)
    aioclient_mock.get(f"{api}/sync?since=5&limit=2", json=last)
    assert await client.async_get_changes("3", limit=2) == ([first, last], "6")
    aioclient_mock.get(f"{api}/sync?since=1&limit=2", status=410, json={})
    with pytest.raises(OpenParcelsSyncExpiredError):
        await client.async_get_changes("1", limit=2)
