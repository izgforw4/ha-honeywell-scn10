"""Polling coordinator for the SCN-10."""

from __future__ import annotations

import copy
import logging
import time
from datetime import timedelta
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .client import SCN10AuthError, SCN10Client, SCN10Error
from .const import DEFAULT_DURATIONS, DOMAIN, INFO_INTERVAL, POLL_INTERVAL

_LOGGER = logging.getLogger(__name__)


class SCN10Coordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Data: rooms, hot_water, info (expert pages), outside, scenes, schedules."""

    def __init__(self, hass: HomeAssistant, client: SCN10Client) -> None:
        super().__init__(hass, _LOGGER, name=DOMAIN, update_interval=timedelta(seconds=POLL_INTERVAL))
        self.client = client
        self._info: dict[str, Any] = {}
        self._info_at = 0.0
        self._schedules: dict[str, list] = {}
        self.durations: dict[str, float] = dict(DEFAULT_DURATIONS)
        # Levels written from HA, kept over the gateway's stale room list
        # until it catches up: {room or None: (until monotonic, {field: value})}.
        self._pending: dict[str | None, tuple[float, dict[str, float]]] = {}

    def force_info_refresh(self) -> None:
        self._info_at = 0.0

    def _apply_pending(self, rooms: dict[str, Any], hot_water: dict[str, Any] | None) -> None:
        now = time.monotonic()
        for key, (until, levels) in list(self._pending.items()):
            target = hot_water if key is None else rooms.get(key)
            if target is None or now > until or all(target.get(f) == v for f, v in levels.items()):
                self._pending.pop(key, None)
                continue
            was_night = (
                key is not None
                and target.get("desiredTemperature") == target.get("desiredTempNight")
                and target.get("desiredTempNight") != target.get("desiredTempDay")
            )
            target.update(levels)
            if key is not None:
                target["desiredTemperature"] = target["desiredTempNight"] if was_night else target["desiredTempDay"]

    async def async_after_level_write(self, room: str | None, levels: dict[str, float]) -> None:
        """Show a written level at once.

        The gateway's room list only catches up with a wizard write after
        roughly 20 seconds, so a plain refresh would flip the UI back to the
        old value for a while. The write was read back from the controller
        already, so patch the data now and refresh properly a bit later.
        """
        old = self._pending.get(room, (0.0, {}))[1]
        self._pending[room] = (time.monotonic() + 120, {**old, **levels})
        data = copy.deepcopy(self.data)
        self._apply_pending(data["rooms"], data.get("hot_water"))
        self.async_set_updated_data(data)
        self.force_info_refresh()
        async_call_later(self.hass, 30, self._delayed_refresh)

    @callback
    def _delayed_refresh(self, _now) -> None:
        self.hass.async_create_task(self.async_request_refresh())

    def _fetch(self) -> dict[str, Any]:
        data = self.client.get_rooms()
        rooms: dict[str, Any] = {}
        hot_water = None
        for group in data.get("groups", []):
            for room in group.get("rooms", []):
                if group.get("groupid") == -1 or room.get("originalName") == "HoneyWater":
                    hot_water = room
                else:
                    rooms[room["name"]] = room
        self._apply_pending(rooms, hot_water)
        try:
            scenes = self.client.get_scenes()
        except SCN10Error as exc:
            _LOGGER.warning("SCN-10 scenes not read: %s", exc)
            scenes = (self.data or {}).get("scenes", {})
        if time.monotonic() - self._info_at > INFO_INTERVAL:
            try:
                self._info = self.client.get_info()
                for name, room in rooms.items():
                    self._schedules[name] = self.client.get_schedule(room["id"], name)
                self._info_at = time.monotonic()
            except SCN10Error as exc:
                _LOGGER.warning("SCN-10 information pages not read: %s", exc)
        outside = None
        for circuit in self._info.values():
            if "outside" in circuit and circuit["outside"].value is not None:
                outside = circuit["outside"].value
        if outside is None:
            try:
                outside = self.client.get_weather().get("temperature")
            except SCN10Error:
                pass
        return {
            "rooms": rooms,
            "hot_water": hot_water,
            "info": self._info,
            "outside": outside,
            "scenes": scenes,
            "schedules": dict(self._schedules),
        }

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            return await self.hass.async_add_executor_job(self._fetch)
        except SCN10AuthError as exc:
            raise UpdateFailed(f"SCN-10 login rejected: {exc}") from exc
        except SCN10Error as exc:
            raise UpdateFailed(f"SCN-10 update failed: {exc}") from exc

    def scene(self, name: str) -> dict[str, Any]:
        return (self.data or {}).get("scenes", {}).get(name, {})

    def scene_active(self, name: str) -> bool:
        return bool(self.scene(name).get("isActive"))

    def room_info(self, room: str) -> dict[str, Any]:
        return (self.data or {}).get("info", {}).get(room, {})

    def info_of_kind(self, kind: str) -> dict[str, Any]:
        for circuit in (self.data or {}).get("info", {}).values():
            if circuit.get("_kind") == kind:
                return circuit
        return {}
