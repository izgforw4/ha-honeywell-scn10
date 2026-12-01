"""Persistent temperature levels: room comfort / night, hot water day / night."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberEntityDescription, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .client import SCN10Client, SCN10Error
from .const import DOMAIN
from .coordinator import SCN10Coordinator
from .entity import SCN10Entity


@dataclass(frozen=True, kw_only=True)
class LevelDescription(NumberEntityDescription):
    field: str
    setter: Callable[[SCN10Client, str, float], None]


ROOM_LEVELS = (
    LevelDescription(
        key="comfort", name="Comfort temperature", field="desiredTempDay",
        native_min_value=5.5, native_max_value=30.0, icon="mdi:sun-thermometer",
        setter=lambda c, room, v: c.set_room_comfort(room, v),
    ),
    LevelDescription(
        key="night", name="Night temperature", field="desiredTempNight",
        native_min_value=5.0, native_max_value=29.5, icon="mdi:weather-night",
        setter=lambda c, room, v: c.set_room_night(room, v),
    ),
)
WATER_LEVELS = (
    LevelDescription(
        key="hw_day", name="Hot water day temperature", field="desiredTempDay",
        native_min_value=45.5, native_max_value=65.0, icon="mdi:water-thermometer",
        setter=lambda c, _room, v: c.set_hw_day(v),
    ),
    LevelDescription(
        key="hw_night", name="Hot water night temperature", field="desiredTempNight",
        native_min_value=10.0, native_max_value=65.0, icon="mdi:water-thermometer-outline",
        setter=lambda c, _room, v: c.set_hw_night(v),
    ),
)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator: SCN10Coordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[NumberEntity] = []
    for room in coordinator.data["rooms"]:
        entities += [SCN10Level(coordinator, d, room) for d in ROOM_LEVELS]
    if coordinator.data.get("hot_water"):
        entities += [SCN10Level(coordinator, d, None) for d in WATER_LEVELS]
    async_add_entities(entities)


class SCN10Level(SCN10Entity, NumberEntity):
    _attr_device_class = NumberDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_native_step = 0.5
    _attr_mode = NumberMode.BOX
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: SCN10Coordinator, desc: LevelDescription, room: str | None) -> None:
        super().__init__(coordinator)
        self.entity_description = desc
        self._room = room
        slug = (room or "hot_water").lower().replace(" ", "_")
        self._attr_unique_id = f"scn10_{slug}_{desc.key}_level"
        many = len(coordinator.data["rooms"]) > 1
        self._attr_name = f"{room} {desc.name.lower()}" if (room and many) else desc.name

    @property
    def _src(self) -> dict[str, Any]:
        if self._room is None:
            return self.coordinator.data.get("hot_water") or {}
        return self.coordinator.data["rooms"].get(self._room, {})

    @property
    def native_value(self) -> float | None:
        return self._src.get(self.entity_description.field)

    async def async_set_native_value(self, value: float) -> None:
        try:
            await self.hass.async_add_executor_job(
                self.entity_description.setter, self.coordinator.client, self._room or "", value
            )
        except SCN10Error as exc:
            raise HomeAssistantError(str(exc)) from exc
        self.coordinator.force_info_refresh()
        await self.coordinator.async_request_refresh()
