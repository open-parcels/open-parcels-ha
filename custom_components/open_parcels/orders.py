"""Orders on the Home Assistant bus: a new one, and anything that changed about one."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .const import DOMAIN, ORDER_CREATED_EVENT, ORDER_UPDATED_EVENT
from .merge import order_summary

if TYPE_CHECKING:
    from .coordinator import OpenParcelsCoordinator


def fire_order_event(
    coordinator: OpenParcelsCoordinator, event: str, payload: dict[str, Any]
) -> None:
    """Fire `order_created`, or `order_updated` with its `changes`.

    An edit made by hand on the server has no `changes` and is no news.
    """
    order_id = str(payload.get("id") or "")
    if not order_id:
        return
    summary = {
        **order_summary(payload),
        "hub_device_id": coordinator.device_id_for_connection(None),
    }
    changes = payload.get("changes")
    if event == ORDER_CREATED_EVENT:
        coordinator.fire_once((f"{DOMAIN}_order_created", order_id), order_id, summary)
    elif event == ORDER_UPDATED_EVENT and changes:
        coordinator.fire_once(
            (f"{DOMAIN}_order_updated", order_id),
            changes,
            {**summary, "changes": changes},
        )
