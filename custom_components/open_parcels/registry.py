"""Device and entity registry upkeep: a device per connection, nothing left over.

Runs as a coordinator listener, so on every data change; the registry work itself
only happens when something it depends on changed (AU-6-3): the connections'
devices, the tracked parcels and their owners, and the order sensors.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.helpers import device_registry as dr, entity_registry as er

from .device import (
    connection_device_info,
    connection_identifier,
    find_device,
    hub_identifier,
)
from .parcels import owner_connection_id

if TYPE_CHECKING:
    from .coordinator import OpenParcelsCoordinator


def registry_inputs(coordinator: OpenParcelsCoordinator) -> object:
    """Everything the registry sync depends on, as one comparable value."""
    data = coordinator.data
    entry = coordinator.config_entry
    devices = tuple(
        sorted(
            (
                connection_id,
                tuple(
                    sorted(
                        (key, str(value))
                        for key, value in connection_device_info(
                            entry, connection, data.carriers
                        ).items()
                    )
                ),
            )
            for connection_id, connection in data.connections.items()
        )
    )
    owners = tuple(
        sorted(
            (parcel_id, owner_connection_id(data.parcels.get(parcel_id) or {}))
            for parcel_id in coordinator.tracked_parcel_ids()
        )
    )
    return devices, owners, frozenset(coordinator.order_keys())


def sync_registry(coordinator: OpenParcelsCoordinator) -> None:
    """Create a device per connection and drop devices and entities that are gone."""
    if coordinator.loaded_data is None:
        return
    inputs = registry_inputs(coordinator)
    if inputs == coordinator.registry_inputs:
        return
    coordinator.registry_inputs = inputs
    _sync_devices(coordinator)
    _sync_entities(coordinator)
    _drop_devices(coordinator)


def _sync_devices(coordinator: OpenParcelsCoordinator) -> None:
    entry = coordinator.config_entry
    data = coordinator.data
    devices = dr.async_get(coordinator.hass)
    hub = find_device(coordinator.hass, entry.entry_id, hub_identifier(entry.entry_id))
    for connection in data.connections.values():
        info = connection_device_info(entry, connection, data.carriers)
        device = devices.async_get_or_create(config_entry_id=entry.entry_id, **info)
        if hub is not None and device.via_device_id != hub.id:
            devices.async_update_device(device.id, via_device_id=hub.id)


def _sync_entities(coordinator: OpenParcelsCoordinator) -> None:
    entry = coordinator.config_entry
    tracked = coordinator.tracked_parcel_ids()
    orders = coordinator.order_keys()
    entities = er.async_get(coordinator.hass)
    parcel_prefix = f"{entry.entry_id}_parcel_"
    order_prefix = f"{entry.entry_id}_order_"
    for entity in er.async_entries_for_config_entry(entities, entry.entry_id):
        uid = entity.unique_id
        if uid.startswith(order_prefix):
            # Finished orders, and every order once the option is off.
            if uid[len(order_prefix) :] not in orders:
                entities.async_remove(entity.entity_id)
            continue
        if not uid.startswith(parcel_prefix):
            continue
        parcel_id = uid[len(parcel_prefix) :]
        if parcel_id not in tracked:
            entities.async_remove(entity.entity_id)
            continue
        # A parcel whose owning connection was removed or changed moves to its new
        # owner's device first, so removing the old device does not take it along.
        owner = coordinator.device_id_for_connection(
            owner_connection_id(coordinator.data.parcels.get(parcel_id) or {})
        )
        if owner is not None and entity.device_id != owner:
            entities.async_update_entity(entity.entity_id, device_id=owner)


def _drop_devices(coordinator: OpenParcelsCoordinator) -> None:
    entry = coordinator.config_entry
    devices = dr.async_get(coordinator.hass)
    wanted = {
        connection_identifier(entry.entry_id, connection_id)
        for connection_id in coordinator.data.connections
    } | {hub_identifier(entry.entry_id)}
    # A device belongs to exactly one config entry, so one this entry no longer
    # wants is removed outright (remove_config_entry_id breaks in HA 2027.8).
    for device in dr.async_entries_for_config_entry(devices, entry.entry_id):
        if not device.identifiers & wanted:
            devices.async_remove_device(device.id)
