"""Hot water boost as a plain on/off switch (the controller's Shower scene)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .client import SCN10Error
from .const import DOMAIN
from .coordinator import SCN10Coordinator
from .entity import SCN10Entity


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator: SCN10Coordinator = hass.data[DOMAIN][entry.entry_id]
    if "Shower" in coordinator.data.get("scenes", {}):
        async_add_entities([SCN10HotWaterBoost(coordinator)])


class SCN10HotWaterBoost(SCN10Entity, SwitchEntity):
    """On = reheat the tank now for the hot water boost duration."""

    _attr_unique_id = "scn10_hot_water_boost"
    _attr_name = "Hot water boost"
    _attr_icon = "mdi:shower-head"

    @property
    def is_on(self) -> bool:
        return self.coordinator.scene_active("Shower")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        left = self.coordinator.scene("Shower").get("remaining") if self.is_on else None
        return {"time_left_min": round(left) if left is not None else None}

    async def _set(self, on: bool) -> None:
        try:
            await self.hass.async_add_executor_job(
                self.coordinator.client.set_scene, "Shower", on, self.coordinator.durations["Shower"]
            )
        except SCN10Error as exc:
            raise HomeAssistantError(str(exc)) from exc
        await self.coordinator.async_request_refresh()

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set(False)
