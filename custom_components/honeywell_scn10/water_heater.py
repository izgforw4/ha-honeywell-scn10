"""Domestic hot water."""

from __future__ import annotations

from typing import Any

from homeassistant.components.water_heater import WaterHeaterEntity, WaterHeaterEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .client import TXT_HOT_WATER, SCN10Error
from .const import DOMAIN
from .coordinator import SCN10Coordinator
from .entity import SCN10Entity


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator: SCN10Coordinator = hass.data[DOMAIN][entry.entry_id]
    if coordinator.data.get("hot_water"):
        async_add_entities([SCN10WaterHeater(coordinator)])


class SCN10WaterHeater(SCN10Entity, WaterHeaterEntity):
    """Target = the day setpoint (the night setpoint is its own number entity)."""

    _attr_supported_features = WaterHeaterEntityFeature.TARGET_TEMPERATURE | WaterHeaterEntityFeature.OPERATION_MODE
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_max_temp = 65.0
    _attr_target_temperature_step = 0.5
    _attr_unique_id = "scn10_water_heater_hot_water"
    _attr_name = "Hot water"

    @property
    def _hw(self) -> dict[str, Any]:
        return self.coordinator.data.get("hot_water") or {}

    @property
    def min_temp(self) -> float:
        """The controller wants the day setpoint above the night setpoint."""
        night = self._hw.get("desiredTempNight")
        return float(night) + 0.5 if night is not None else 30.5

    @property
    def _blocked(self) -> bool:
        """Hot water is switched off while the heating is Off / Away ("room blocking")."""
        mode = self.coordinator.info_of_kind(TXT_HOT_WATER).get("mode")
        return mode is not None and "blocking" in mode.text

    @property
    def operation_list(self) -> list[str]:
        return ["auto", "boost"] if "Shower" in self.coordinator.data.get("scenes", {}) else ["auto"]

    @property
    def current_operation(self) -> str:
        if self.coordinator.scene_active("Shower"):
            return "boost"
        return "off" if self._blocked else "auto"

    async def async_set_operation_mode(self, operation_mode: str) -> None:
        """boost = the controller's Shower scene: reheat the tank now, for the hot water boost duration."""
        if operation_mode not in ("auto", "boost"):
            raise HomeAssistantError(f"Unknown hot water mode {operation_mode}")
        active = operation_mode == "boost"
        try:
            await self.hass.async_add_executor_job(
                self.coordinator.client.set_scene, "Shower", active, self.coordinator.durations["Shower"]
            )
        except SCN10Error as exc:
            raise HomeAssistantError(str(exc)) from exc
        self.coordinator.force_info_refresh()
        await self.coordinator.async_request_refresh()

    @property
    def native_current_temperature(self) -> float | None:
        return self._hw.get("actualTemperature")

    @property
    def native_target_temperature(self) -> float | None:
        return self._hw.get("desiredTempDay")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        info = self.coordinator.info_of_kind(TXT_HOT_WATER)
        sp, st = info.get("setpoint"), info.get("state")
        return {
            "day_setpoint": self._hw.get("desiredTempDay"),
            "night_setpoint": self._hw.get("desiredTempNight"),
            "active_setpoint": sp.value if sp else None,
            "state": st.text if st else None,
            "off_because_heating_is_off_or_away": self._blocked,
            "boost_time_left_min": round(self.coordinator.scene("Shower")["remaining"])
            if self.coordinator.scene_active("Shower") and "remaining" in self.coordinator.scene("Shower")
            else None,
        }

    async def async_set_temperature(self, **kwargs: Any) -> None:
        temp = kwargs.get(ATTR_TEMPERATURE)
        if temp is None:
            return
        try:
            levels = await self.hass.async_add_executor_job(self.coordinator.client.set_hw_day, temp)
        except SCN10Error as exc:
            raise HomeAssistantError(str(exc)) from exc
        await self.coordinator.async_after_level_write(None, levels)
