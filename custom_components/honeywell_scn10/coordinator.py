"""Polling coordinator for the SCN-10."""

from __future__ import annotations

import logging
import time
from datetime import timedelta
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .client import SCN10AuthError, SCN10Client, SCN10Error
from .const import DOMAIN, INFO_INTERVAL, POLL_INTERVAL

_LOGGER = logging.getLogger(__name__)


class SCN10Coordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Data: {"rooms": {name: room}, "hot_water": room|None, "info": {...}, "outside": float|None}."""

    def __init__(self, hass: HomeAssistant, client: SCN10Client) -> None:
        super().__init__(hass, _LOGGER, name=DOMAIN, update_interval=timedelta(seconds=POLL_INTERVAL))
        self.client = client
        self._info: dict[str, Any] = {}
        self._info_at = 0.0

    def force_info_refresh(self) -> None:
        self._info_at = 0.0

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
        if time.monotonic() - self._info_at > INFO_INTERVAL:
            try:
                self._info = self.client.get_info()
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
        return {"rooms": rooms, "hot_water": hot_water, "info": self._info, "outside": outside}

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            return await self.hass.async_add_executor_job(self._fetch)
        except SCN10AuthError as exc:
            raise UpdateFailed(f"SCN-10 login rejected: {exc}") from exc
        except SCN10Error as exc:
            raise UpdateFailed(f"SCN-10 update failed: {exc}") from exc

    def room_info(self, room: str) -> dict[str, Any]:
        return (self.data or {}).get("info", {}).get(room, {})

    def info_of_kind(self, kind: str) -> dict[str, Any]:
        for circuit in (self.data or {}).get("info", {}).values():
            if circuit.get("_kind") == kind:
                return circuit
        return {}
