"""Shared entity base."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import SCN10Coordinator


class SCN10Entity(CoordinatorEntity[SCN10Coordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: SCN10Coordinator) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="Heating",
            manufacturer="Honeywell",
            model="Smile Connect SCN-10",
            configuration_url=entry.data.get("host"),
        )
