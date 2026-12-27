"""Reading the server's data over REST: the lists, and what its delta sync leaves out."""

from __future__ import annotations

import asyncio
from typing import Any

from homeassistant.core import HomeAssistant

from .api import OpenParcelsClient, OpenParcelsScopeError
from .const import ORDER_LIST_LIMIT, PARCEL_LIST_LIMIT, RETURN_LIST_LIMIT
from .jobs import actions_by_provider, newest_jobs
from .merge import loaded_backup
from .texts import async_texts


async def async_load_lists(
    client: OpenParcelsClient, *, include_history: bool
) -> dict[str, Any]:
    """Everything the delta sync can follow afterwards, by id."""
    connections, parcels, returns, orders = await asyncio.gather(
        client.async_get_connections(),
        client.async_get_parcels(
            include_history=include_history, limit=PARCEL_LIST_LIMIT
        ),
        client.async_get_returns(limit=RETURN_LIST_LIMIT),
        client.async_get_orders(limit=ORDER_LIST_LIMIT),
    )
    return {
        "connections": {str(s["id"]): s for s in connections if s.get("id")},
        "parcels": {str(p["id"]): p for p in parcels if p.get("id")},
        "returns": {str(r["id"]): r for r in returns if r.get("id")},
        "orders": {
            str(o["id"]): {k: v for k, v in o.items() if k != "parcels"}
            for o in orders
            if o.get("id")
        },
    }


async def async_load_rest(
    hass: HomeAssistant, client: OpenParcelsClient
) -> tuple[dict[str, Any], bool]:
    """What the delta sync does not carry (small, read on every resync).

    Also returns whether the token may back the server up.
    """
    carriers, status, backups, jobs, (inbox_form, texts) = await asyncio.gather(
        client.async_get_carriers(),
        client.async_get_status(),
        _async_backups(client),
        client.async_get_jobs(),
        asyncio.gather(client.async_get_inbox_form(), async_texts(hass)),
    )
    return {
        "carriers": {
            str(c["id"]): str(c.get("name") or c["id"]) for c in carriers if c.get("id")
        },
        "status": status,
        "last_backup": loaded_backup(backups, status),
        "actions": actions_by_provider(carriers, inbox_form),
        "jobs": newest_jobs(jobs),
        "texts": texts,
    }, backups is not None


async def _async_backups(client: OpenParcelsClient) -> dict[str, Any] | None:
    """GET /data/backups when the token may (admin scope); None when it may not."""
    try:
        return await client.async_get_backups()
    except OpenParcelsScopeError:
        return None
