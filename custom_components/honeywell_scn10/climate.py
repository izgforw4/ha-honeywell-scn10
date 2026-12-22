"""Room climate entity.

The SCN-10 room has no temperature sensor of its own: the controller runs a
time programme that switches between the comfort and night temperatures and
derives the heating flow temperature from them and the outside temperature.
So the target shown is the setpoint active right now, and setting a target
changes the level that is active right now (comfort or night). The current
temperature comes from indoor sensors chosen in the integration options.

Modes: "auto" follows the programme, "off" is the controller's Standby scene
(heating off, the controller only guards against frost). Presets are the
controller's timed scenes: boost (Boost), eco (the app's "Economy", API name
Leave) and away (Holiday); their durations are number entities.
"""

from __future__ import annotations

import logging
from statistics import mean
from typing import Any

from homeassistant.components.climate import PRESET_NONE, ClimateEntity, ClimateEntityFeature, HVACAction, HVACMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, STATE_UNAVAILABLE, STATE_UNKNOWN, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_state_change_event

from .client import SCN10Error
from .const import CONF_INDOOR_SENSORS, DOMAIN, PRESET_SCENES
from .coordinator import SCN10Coordinator
from .entity import SCN10Entity

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator: SCN10Coordinator = hass.data[DOMAIN][entry.entry_id]
    sensors = entry.options.get(CONF_INDOOR_SENSORS, [])
    async_add_entities(SCN10Climate(coordinator, name, sensors) for name in coordinator.data["rooms"])


def room_period(room: dict[str, Any]) -> str:
    """'comfort' or 'night', from which level the active setpoint equals."""
    desired, night, day = room.get("desiredTemperature"), room.get("desiredTempNight"), room.get("desiredTempDay")
    if desired is not None and desired == night and night != day:
        return "night"
    return "comfort"


class SCN10Climate(SCN10Entity, ClimateEntity):
    _attr_hvac_modes = [HVACMode.AUTO, HVACMode.OFF]
    _attr_preset_modes = [PRESET_NONE, *PRESET_SCENES]
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.PRESET_MODE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = 0.5
    _attr_precision = 0.1
    _attr_min_temp = 5.0
    _attr_max_temp = 30.0

    def __init__(self, coordinator: SCN10Coordinator, room: str, indoor_sensors: list[str]) -> None:
        super().__init__(coordinator)
        self._room = room
        self._indoor = list(indoor_sensors)
        self._attr_unique_id = f"scn10_climate_{room.lower().replace(' ', '_')}"
        self._attr_name = None if len(coordinator.data["rooms"]) == 1 else room

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self._indoor:
            self.async_on_remove(async_track_state_change_event(self.hass, self._indoor, self._indoor_changed))

    @callback
    def _indoor_changed(self, _event) -> None:
        self.async_write_ha_state()

    @property
    def _r(self) -> dict[str, Any]:
        return self.coordinator.data["rooms"].get(self._room, {})

    @property
    def available(self) -> bool:
        return super().available and self._room in self.coordinator.data["rooms"]

    @property
    def native_current_temperature(self) -> float | None:
        values = []
        for entity_id in self._indoor:
            st = self.hass.states.get(entity_id)
            if st is None or st.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
                continue
            try:
                values.append(float(st.state))
            except ValueError:
                continue
        return round(mean(values), 1) if values else None

    @property
    def hvac_mode(self) -> HVACMode:
        return HVACMode.OFF if self.coordinator.scene_active("Standby") else HVACMode.AUTO

    @property
    def preset_mode(self) -> str:
        for preset, scene in PRESET_SCENES.items():
            if self.coordinator.scene_active(scene):
                return preset
        return PRESET_NONE

    @property
    def native_target_temperature(self) -> float | None:
        if self.hvac_mode == HVACMode.OFF:
            return None
        return self._r.get("desiredTemperature")

    @property
    def hvac_action(self) -> HVACAction:
        if self.hvac_mode == HVACMode.OFF:
            return HVACAction.OFF
        state = self.coordinator.room_info(self._room).get("state")
        if state is not None:
            return HVACAction.HEATING if state.text == "heating" else HVACAction.IDLE
        return HVACAction.HEATING if self._r.get("roomstatus") == 1 else HVACAction.IDLE

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        info = self.coordinator.room_info(self._room)

        def val(key):
            item = info.get(key)
            return None if item is None else (item.value if item.value is not None else item.text)

        active = [name for name, sc in self.coordinator.data.get("scenes", {}).items() if sc.get("isActive")]
        remaining = {name: round(sc["remaining"], 1) for name, sc in self.coordinator.data.get("scenes", {}).items()
                     if sc.get("isActive") and "remaining" in sc}
        return {
            "period": room_period(self._r),
            "active_scenes": active,
            "scene_time_left": remaining,
            "comfort_temperature": self._r.get("desiredTempDay"),
            "comfort_hi_temperature": self._r.get("desiredTempDay2"),
            "night_temperature": self._r.get("desiredTempNight"),
            "outside_temperature": self.coordinator.data.get("outside"),
            "flow_request": val("request"),
            "controller_state": val("state"),
            "operation_mode": val("mode"),
            "indoor_sensors": self._indoor,
        }

    async def async_set_temperature(self, **kwargs: Any) -> None:
        temp = kwargs.get(ATTR_TEMPERATURE)
        if temp is None:
            return
        if self.hvac_mode == HVACMode.OFF:
            raise HomeAssistantError("Heating is off. Switch it to Auto first, or set the comfort temperature.")
        client = self.coordinator.client
        if room_period(self._r) == "night":
            job, what = client.set_room_night, "night"
        else:
            job, what = client.set_room_comfort, "comfort"
        _LOGGER.info("SCN-10 %s: setting %s temperature to %.1f °C", self._room, what, temp)
        try:
            await self.hass.async_add_executor_job(job, self._room, temp)
        except SCN10Error as exc:
            raise HomeAssistantError(str(exc)) from exc
        self.coordinator.force_info_refresh()
        await self.coordinator.async_request_refresh()

    async def _scene(self, scene: str, active: bool, amount: float | None = None) -> None:
        try:
            await self.hass.async_add_executor_job(self.coordinator.client.set_scene, scene, active, amount)
        except SCN10Error as exc:
            raise HomeAssistantError(str(exc)) from exc

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode == HVACMode.OFF:
            # Off wins: clear a running boost / eco / away first so nothing heats on top of Standby.
            for scene in PRESET_SCENES.values():
                if self.coordinator.scene_active(scene):
                    await self._scene(scene, False)
            if not self.coordinator.scene_active("Standby"):
                await self._scene("Standby", True)
        elif hvac_mode == HVACMode.AUTO:
            if self.coordinator.scene_active("Standby"):
                await self._scene("Standby", False)
        else:
            raise HomeAssistantError(f"Unsupported mode {hvac_mode}")
        self.coordinator.force_info_refresh()
        await self.coordinator.async_request_refresh()

    async def async_turn_on(self) -> None:
        await self.async_set_hvac_mode(HVACMode.AUTO)

    async def async_turn_off(self) -> None:
        await self.async_set_hvac_mode(HVACMode.OFF)

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        if preset_mode != PRESET_NONE and preset_mode not in PRESET_SCENES:
            raise HomeAssistantError(f"Unknown preset {preset_mode}")
        # One preset at a time; a preset also brings the heating back on.
        for preset, scene in PRESET_SCENES.items():
            if preset != preset_mode and self.coordinator.scene_active(scene):
                await self._scene(scene, False)
        if preset_mode != PRESET_NONE:
            if self.coordinator.scene_active("Standby"):
                await self._scene("Standby", False)
            scene = PRESET_SCENES[preset_mode]
            await self._scene(scene, True, self.coordinator.durations[scene])
        self.coordinator.force_info_refresh()
        await self.coordinator.async_request_refresh()
