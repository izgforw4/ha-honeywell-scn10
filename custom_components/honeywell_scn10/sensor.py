"""Sensors: what the controller measures and decides."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .client import TXT_GENERATOR, TXT_HOT_WATER
from .climate import room_period
from .const import DOMAIN, PRESET_SCENES
from .coordinator import SCN10Coordinator
from .entity import SCN10Entity
from .schedule import summarize


@dataclass(frozen=True, kw_only=True)
class SCN10SensorDescription(SensorEntityDescription):
    value: Callable[[SCN10Coordinator, str | None], Any]
    unique: str  # unique-id suffix; kept stable from v1.0 where an entity already existed


def _info(kind_or_room: str, key: str, *, by_kind: bool = False, text: bool = False):
    def get(coord: SCN10Coordinator, room: str | None):
        circuit = coord.info_of_kind(kind_or_room) if by_kind else coord.room_info(room or "")
        item = circuit.get(key)
        if item is None:
            return None
        return item.text if text else item.value

    return get


SCENE_LABELS = {"Boost": "Boost", "Leave": "Eco", "Holiday": "Away", "Party": "Party"}
SCENE_UNITS = {"Boost": "min", "Leave": "h", "Party": "h", "Holiday": "days", "Shower": "min"}


def heating_mode(coord: SCN10Coordinator, room: str | None) -> str | None:
    """One readable line: Off / Auto - comfort / Boost - 45 min left / ..."""
    if not coord.data.get("scenes"):
        return None
    hw = coord.info_of_kind(TXT_HOT_WATER).get("mode")
    hw_off = ", hot water off" if hw is not None and "blocking" in hw.text else ""
    if coord.scene_active("Standby"):
        return "Off (frost protection only)" + hw_off
    for scene in (*PRESET_SCENES.values(), "Party"):
        sc = coord.scene(scene)
        if sc.get("isActive"):
            left = sc.get("remaining")
            text = SCENE_LABELS[scene] if left is None else f"{SCENE_LABELS[scene]} - {left:.0f} {SCENE_UNITS[scene]} left"
            return text + hw_off
    period = room_period(coord.data["rooms"].get(room or "", {}))
    return f"Auto - {period}"


def schedule_text(coord: SCN10Coordinator, room: str | None) -> str | None:
    text, _ = summarize(coord.data.get("schedules", {}).get(room or "", []))
    return text[:255] if text else None


TEMP = {
    "device_class": SensorDeviceClass.TEMPERATURE,
    "state_class": SensorStateClass.MEASUREMENT,
    "native_unit_of_measurement": UnitOfTemperature.CELSIUS,
}

ROOM_SENSORS = (
    SCN10SensorDescription(
        key="mode", name="Mode", unique="mode", icon="mdi:radiator", value=heating_mode,
    ),
    SCN10SensorDescription(
        key="schedule", name="Schedule", unique="schedule", icon="mdi:calendar-clock", value=schedule_text,
    ),
    SCN10SensorDescription(
        key="setpoint", name="Setpoint", unique="setpoint", icon="mdi:thermometer", **TEMP,
        value=lambda c, r: c.data["rooms"].get(r, {}).get("desiredTemperature"),
    ),
    SCN10SensorDescription(
        key="period", name="Period", unique="period", icon="mdi:clock-outline",
        device_class=SensorDeviceClass.ENUM, options=["comfort", "night"],
        value=lambda c, r: room_period(c.data["rooms"].get(r, {})) if r in c.data["rooms"] else None,
    ),
    SCN10SensorDescription(
        key="state", name="State", unique="state", icon="mdi:radiator",
        value=lambda c, r: _info(r, "state", text=True)(c, r),
    ),
    SCN10SensorDescription(
        key="request", name="Flow request", unique="flow_request", icon="mdi:thermometer-chevron-up", **TEMP,
        value=lambda c, r: _info(r, "request")(c, r),
    ),
)

SYSTEM_SENSORS = (
    SCN10SensorDescription(
        key="outside", name="Outside temperature", unique="outside_temperature", icon="mdi:home-thermometer-outline",
        **TEMP, value=lambda c, _r: c.data.get("outside"),
    ),
    SCN10SensorDescription(
        key="boiler", name="Boiler temperature", unique="boiler_temperature", icon="mdi:water-boiler", **TEMP,
        value=_info(TXT_GENERATOR, "current", by_kind=True),
    ),
    SCN10SensorDescription(
        key="boiler_setpoint", name="Boiler setpoint", unique="boiler_setpoint", icon="mdi:water-boiler", **TEMP,
        value=_info(TXT_GENERATOR, "setpoint", by_kind=True),
    ),
    SCN10SensorDescription(
        key="boiler_burner", name="Boiler burner", unique="boiler_burner", icon="mdi:fire",
        value=_info(TXT_GENERATOR, "generator_state", by_kind=True, text=True),
    ),
    SCN10SensorDescription(
        key="hw_temp", name="Hot water temperature", unique="hot_water_actual_temp", icon="mdi:thermometer-water",
        **TEMP, value=lambda c, _r: (c.data.get("hot_water") or {}).get("actualTemperature"),
    ),
    SCN10SensorDescription(
        key="hw_setpoint", name="Hot water setpoint", unique="hot_water_setpoint", icon="mdi:thermometer", **TEMP,
        value=_info(TXT_HOT_WATER, "setpoint", by_kind=True),
    ),
    SCN10SensorDescription(
        key="hw_state", name="Hot water state", unique="hot_water_state", icon="mdi:water-boiler",
        value=_info(TXT_HOT_WATER, "state", by_kind=True, text=True),
    ),
)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator: SCN10Coordinator = hass.data[DOMAIN][entry.entry_id]
    entities = [SCN10Sensor(coordinator, d, room) for room in coordinator.data["rooms"] for d in ROOM_SENSORS]
    entities += [SCN10Sensor(coordinator, d, None) for d in SYSTEM_SENSORS]
    async_add_entities(entities)


class SCN10Sensor(SCN10Entity, SensorEntity):
    entity_description: SCN10SensorDescription

    def __init__(self, coordinator: SCN10Coordinator, desc: SCN10SensorDescription, room: str | None) -> None:
        super().__init__(coordinator)
        self.entity_description = desc
        self._room = room
        if room:
            slug = room.lower().replace(" ", "_")
            self._attr_unique_id = f"scn10_{slug}_{desc.unique}"
            many = len(coordinator.data["rooms"]) > 1
            self._attr_name = f"{room} {desc.name.lower()}" if many else desc.name
        else:
            self._attr_unique_id = f"scn10_{desc.unique}"
            self._attr_name = desc.name

    @property
    def native_value(self):
        return self.entity_description.value(self.coordinator, self._room)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.key == "schedule":
            _, detail = summarize(self.coordinator.data.get("schedules", {}).get(self._room or "", []))
            return detail or None
        return None
