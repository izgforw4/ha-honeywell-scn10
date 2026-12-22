"""Local client for the Honeywell SCN-10 "Smile Connect" gateway.

The cloud service is gone, so this talks to the gateway's own HTTP API, as its
web UI and the old mobile app did.

* ``/api/room/list`` gives the configured rooms and the hot-water circuit with
  their comfort / night setpoints and the setpoint that is active right now.
* ``/api/scene/*`` switches the controller's scenes: Standby (heating off,
  frost protection only), Boost, Leave ("Economy"), Party, Holiday and
  Shower (hot water now). ``/api/room/switchingtimes/get2`` reads the weekly
  programme.
* Everything else (outside temperature, flow request, boiler and hot-water
  temperatures, states) and every write goes through the "Expert" wizard API
  (``/api/wizard/*``). The wizard is stateful with a single cursor on the
  controller, so every call here is serialized with a lock and each operation
  starts from the root menu.

Temperature parameters are list selections whose key is ``int(°C * 10)``. The
controller recomputes each list from the current constraints (night <
comfort lo <= comfort hi), so a value is only saved if it is in the list the
controller offers at that moment.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import threading
import time
from dataclasses import dataclass
from typing import Any

import requests
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

_LOGGER = logging.getLogger(__name__)

AES_IV = base64.b64decode("D3GC5NQEFH13is04KD2tOg==")

# Wizard menu / parameter ids (PIDs). Leaf PIDs are SDC parameter numbers.
PID_HOT_WATER = "45089"
PID_ROOM_SETTINGS = "40975"  # under the room menu
PID_HW_TEMPS = "41055"  # under the hot-water menu
PID_COMFORT_HI = "272"
PID_COMFORT_LO = "286"
PID_NIGHT = "273"
PID_HW_DAY = "1720"
PID_HW_NIGHT = "1721"

# Scenes ("/api/scene/*"). Standby = heating off (frost protection only),
# Leave = the app's "Economy", Shower = hot water now. Timed scenes take a
# duration; Holiday counts in days, the others in minutes or hours.
TIMED_SCENES = frozenset({"Boost", "Party", "Leave", "Holiday", "Shower"})
DAY_SCENES = frozenset({"Holiday"})

# Heatcom text ids used to recognise menus and information values.
TXT_INFORMATION = "190"
TXT_ROOM = "299"
TXT_HOT_WATER = "444"
TXT_GENERATOR = "135"
INFO_KEYS = {
    "98": "mode",
    "381": "state",
    "350": "setpoint",
    "77": "outside",
    "71": "request",
    "408": "generator",
    "68": "current",
    "135": "generator_state",
}


class SCN10Error(Exception):
    """Communication or protocol error."""


class SCN10AuthError(SCN10Error):
    """Login rejected (wrong credentials or token revoked)."""


class SCN10ValueError(SCN10Error):
    """The controller does not accept this value right now."""


def _s2c(s: str) -> str:
    return "".join(str(ord(c)).zfill(3) for c in s)


def _pbkdf2(password: str, salt: str) -> str:
    raw = hashlib.pbkdf2_hmac("sha512", password.encode(), salt.encode(), 1, 64)
    return base64.b64encode(raw).decode()


def _aes_dec(password: str, enc: str) -> str:
    key = hashlib.sha256(password.encode()).digest()
    dec = Cipher(algorithms.AES(key), modes.CBC(AES_IV)).decryptor()
    padded = dec.update(base64.b64decode(enc)) + dec.finalize()
    unpad = padding.PKCS7(128).unpadder()
    return (unpad.update(padded) + unpad.finalize()).decode()


def _sign(token: str, params: dict[str, Any]) -> str:
    payload = "".join(
        f"{k}={params[k]}|" for k in sorted(params) if params[k] not in (None, "undefined")
    )
    return _pbkdf2(_s2c(payload), _s2c(token))


def _render(value: Any) -> Any:
    """Values as the gateway's own JavaScript sends them (and signs them)."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple)):
        return str(value[0]) if len(value) == 1 else "[" + ",".join(str(v) for v in value) + "]"
    return value


def temp_key(celsius: float) -> str:
    """Wizard list key for a temperature: 0.5 °C steps, tenths of a degree."""
    return str(int(round(float(celsius) * 2) * 5))


_NUM_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)")


@dataclass
class InfoValue:
    label: str
    text: str
    value: float | None
    unit: str


class SCN10Client:
    """Blocking client; call from an executor."""

    def __init__(self, host: str, username: str, password: str, udid: str = "web") -> None:
        self.host = host.rstrip("/")
        self.username = username
        self.password = password
        self._udid = udid
        self._token: str | None = None
        self._userid = 1
        self._req_c = 0
        self._ereq_c = 0
        self._texts: dict[str, Any] | None = None
        self._lock = threading.RLock()
        self._sess = requests.Session()
        self._sess.headers.update({"X-Requested-With": "XMLHttpRequest", "cache-control": "no-cache"})

    # ------------------------------------------------------------------ transport
    def _post(self, path: str, data: dict[str, Any]) -> dict[str, Any]:
        try:
            r = self._sess.post(f"{self.host}{path}", data=data, timeout=15)
            r.raise_for_status()
            out = r.json()
        except (requests.RequestException, ValueError) as exc:
            raise SCN10Error(f"{path}: {exc}") from exc
        if isinstance(out, dict) and out.get("loginRejected"):
            self._token = None
            raise SCN10AuthError(f"{path}: login rejected")
        return out

    def _req(self, path: str, extra: dict[str, Any] | None = None, wiz: bool = False) -> dict[str, Any]:
        if self._token is None:
            self.login()
        p = {k: _render(v) for k, v in (extra or {}).items() if v is not None}
        counter = "ereqcount" if wiz else "reqcount"
        p.update(
            {
                "product": "honeywell-smile",
                "udid": self._udid,
                "userid": self._userid,
                counter: self._ereq_c if wiz else self._req_c,
            }
        )
        p["request_signature"] = _sign(self._token, p)
        if wiz:
            self._ereq_c += 1
        else:
            self._req_c += 1
        return self._post(path, p)

    def login(self) -> None:
        with self._lock:
            r1 = self._post("/api/user/token/challenge", {"udid": self._udid})
            challenge = r1["devicetoken"]
            hashed = _pbkdf2(_s2c(self.password), _s2c(challenge))
            r2 = self._post(
                "/api/user/token/response",
                {
                    "udid": self._udid,
                    "login": self.username,
                    "devicename": "HomeAssistant",
                    "token": challenge,
                    "hashed": hashed,
                },
            )
            if "devicetoken_encrypted" not in r2:
                raise SCN10AuthError("Login failed: wrong username or password")
            self._token = _aes_dec(self.password, r2["devicetoken_encrypted"])
            self._userid = int(r2.get("userid", 1))
            self._req_c = int(r2.get("reqcount", 0))
            self._ereq_c = int(r2.get("ereqcount", 0))

    def _call(self, fn, *args):
        """Run an operation; on a dropped session log in again and retry once."""
        with self._lock:
            try:
                return fn(*args)
            except SCN10ValueError:
                raise
            except SCN10Error as exc:
                _LOGGER.debug("SCN-10 call failed (%s), logging in again", exc)
                self._token = None
                self.login()
                return fn(*args)

    # ------------------------------------------------------------------ texts
    def _load_texts(self) -> dict[str, Any]:
        if self._texts is None:
            try:
                r = self._sess.get(f"{self.host}/shared/lang/en.js", timeout=15)
                r.raise_for_status()
                s = r.text
                i = s.index("var heatcom=") + len("var heatcom=")
                self._texts, _ = json.JSONDecoder().raw_decode(s[i:])
            except (requests.RequestException, ValueError) as exc:
                _LOGGER.warning("Could not load SCN-10 text table: %s", exc)
                self._texts = {}
        return self._texts

    def text(self, code: str) -> str:
        """Translate a heatcom string (":1literal", ":2<id>[:param...]")."""
        code = code or ""
        if code.startswith(":1"):
            return code[2:]
        if code.startswith(":2"):
            parts = code[2:].split(":")
            title = self._load_texts().get(parts[0], {}).get("title", parts[0])
            for arg in parts[1:]:
                title = title.replace("?", arg, 1)
            return title.replace(" ?", "").strip()
        return code

    @staticmethod
    def text_id(code: str) -> str:
        return code[2:].split(":")[0] if (code or "").startswith(":2") else ""

    # ------------------------------------------------------------------ reads
    def get_rooms(self) -> dict[str, Any]:
        return self._call(self._req, "/api/room/list")

    def get_weather(self) -> dict[str, Any]:
        return self._call(self._req, "/api/weather")

    def get_info(self) -> dict[str, dict[str, InfoValue]]:
        """Read every "information" page: {circuit name: {key: InfoValue}}."""
        return self._call(self._get_info)

    def _get_info(self) -> dict[str, dict[str, InfoValue]]:
        out: dict[str, dict[str, InfoValue]] = {}
        root = self._wiz_start()
        menus = [e for e in root.get("Eintraege", []) if e.get("FormatNext") == "Liste Menue"]
        for menu in menus:
            kind = self.text_id(menu.get("Text2", ""))
            if kind not in (TXT_ROOM, TXT_HOT_WATER, TXT_GENERATOR):
                continue
            node = self._goto([menu["PID"]])
            info = next(
                (e for e in node.get("Eintraege", []) if self.text_id(e.get("Text2", "")) == TXT_INFORMATION),
                None,
            )
            if info is None:
                continue
            page = self._wiz_next(info["Servercode"])
            values: dict[str, InfoValue] = {}
            for e in page.get("Eintraege", []):
                if e.get("FormatNext") != "Informationswert":
                    continue
                key = INFO_KEYS.get(self.text_id(e.get("Text2", "")))
                if key is None or key in values:
                    continue
                raw = e.get("Text3", "")
                text = self.text(raw)
                m = _NUM_RE.match(text) if raw.startswith(":1") else None
                values[key] = InfoValue(
                    label=self.text(e.get("Text2", "")),
                    text=text,
                    value=float(m.group(1)) if m else None,
                    unit=text[m.end():].strip() if m else "",
                )
            name = self.text(menu.get("Text3", "")) or self.text(menu.get("Text2", ""))
            out[name] = values
            out[name]["_kind"] = kind  # type: ignore[assignment]
        return out

    def get_room_levels(self, room: str) -> dict[str, float]:
        """Comfort hi / comfort lo / night as the controller holds them."""
        return self._call(self._room_levels, room)

    def _room_levels(self, room: str) -> dict[str, float]:
        out = {}
        for key, pid in (("comfort_hi", PID_COMFORT_HI), ("comfort_lo", PID_COMFORT_LO), ("night", PID_NIGHT)):
            leaf = self._open_leaf([self._room_pid(room), PID_ROOM_SETTINGS], pid)
            out[key] = int(leaf["Wert"]) / 10
        return out

    def get_scenes(self) -> dict[str, dict[str, Any]]:
        """Scenes by name: {"Standby": {"isActive": bool, "max": .., "remaining": ..}, ...}.

        ``remaining`` is the time left in the scene's own unit (minutes for
        Boost and Shower, hours for Party and Leave, days for Holiday).
        """
        return self._call(self._get_scenes)

    def _get_scenes(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for sc in self._req("/api/scene/status").get("scenes", []):
            out[sc["name"]] = dict(sc)
            if sc.get("isActive") and sc["name"] in TIMED_SCENES:
                try:
                    raw = float(self._req("/api/scene/duration", {"scene": sc["name"]}).get("duration") or 0)
                except (SCN10Error, TypeError, ValueError):
                    continue
                out[sc["name"]]["remaining"] = raw if sc["name"] in DAY_SCENES else raw * float(sc.get("max") or 1)
        return out

    def get_schedule(self, room_id: int, room: str) -> list[dict[str, str] | None]:
        """Weekly programme: day-major list (Monday first), N slots per day, None = empty."""
        r = self._call(self._req, "/api/room/switchingtimes/get2", {"roomid": room_id, "roomname": room})
        return r.get("switchingtimes") or []

    def set_scene(self, scene: str, active: bool, amount: float | None = None) -> None:
        """Switch a scene on or off.

        ``amount`` is the duration in the scene's own unit (see get_scenes).
        The gateway wants it as a fraction of the scene's maximum, except for
        Holiday, which takes days; a zero duration is ignored by the gateway.
        """
        self._call(self._set_scene, scene, active, amount)

    def _set_scene(self, scene: str, active: bool, amount: float | None) -> None:
        scenes = self._get_scenes()
        if scene not in scenes:
            raise SCN10Error(f"The controller has no {scene} scene")
        duration: float = 1
        if active and scene in TIMED_SCENES:
            if not amount or amount <= 0:
                raise SCN10ValueError(f"{scene} needs a duration")
            if scene in DAY_SCENES:
                duration = float(amount)
            else:
                top = float(scenes[scene].get("max") or 1)
                duration = min(float(amount), top) / top
        if active and not self._req("/api/scene/getrooms", {"scene": scene}).get("rooms"):
            raise SCN10Error(f"No room is assigned to the {scene} scene on the controller")
        _LOGGER.info("SCN-10: %s scene %s", scene, "on" if active else "off")
        params: dict[str, Any] = {"scene": scene, "active": active}
        if active:
            params["duration"] = round(duration, 6)
        self._req("/api/scene/set", params)
        # The scene list catches up a few seconds after the write.
        for _ in range(8):
            if bool(self._get_scenes().get(scene, {}).get("isActive")) == active:
                return
            time.sleep(1.5)
        raise SCN10Error(f"The controller did not switch the {scene} scene {'on' if active else 'off'}")

    # ------------------------------------------------------------------ writes
    def set_room_comfort(self, room: str, celsius: float) -> dict[str, float]:
        """Set the comfort temperature (comfort hi and lo kept equal).

        If the new comfort is not above the night temperature, night is lowered
        to 0.5 °C below it, because the controller requires night < comfort.
        """
        self._call(self._set_room_comfort, room, float(celsius))
        return self.room_list_fields(self.get_room_levels(room))

    def _set_room_comfort(self, room: str, c: float) -> None:
        lv = self._room_levels(room)
        menu = [self._room_pid(room), PID_ROOM_SETTINGS]
        if c <= lv["night"]:
            self._save(menu, PID_NIGHT, c - 0.5)
        if c >= lv["comfort_hi"]:
            self._save(menu, PID_COMFORT_HI, c)
            self._save(menu, PID_COMFORT_LO, c)
        else:
            self._save(menu, PID_COMFORT_LO, c)
            self._save(menu, PID_COMFORT_HI, c)

    def set_room_night(self, room: str, celsius: float) -> dict[str, float]:
        """Set the night (reduced) temperature.

        If it is not below comfort, comfort is raised to 0.5 °C above it.
        """
        self._call(self._set_room_night, room, float(celsius))
        return self.room_list_fields(self.get_room_levels(room))

    def _set_room_night(self, room: str, n: float) -> None:
        lv = self._room_levels(room)
        menu = [self._room_pid(room), PID_ROOM_SETTINGS]
        if n >= lv["comfort_lo"]:
            if n + 0.5 > lv["comfort_hi"]:
                self._save(menu, PID_COMFORT_HI, n + 0.5)
            self._save(menu, PID_COMFORT_LO, n + 0.5)
        self._save(menu, PID_NIGHT, n)

    @staticmethod
    def room_list_fields(levels: dict[str, float]) -> dict[str, float]:
        """Wizard levels under the names /api/room/list uses."""
        return {
            "desiredTempDay": levels["comfort_hi"],
            "desiredTempDay2": levels["comfort_lo"],
            "desiredTempNight": levels["night"],
        }

    def set_hw_day(self, celsius: float) -> dict[str, float]:
        self._call(self._save, [PID_HOT_WATER, PID_HW_TEMPS], PID_HW_DAY, float(celsius))
        return {"desiredTempDay": float(celsius)}

    def set_hw_night(self, celsius: float) -> dict[str, float]:
        self._call(self._save, [PID_HOT_WATER, PID_HW_TEMPS], PID_HW_NIGHT, float(celsius))
        return {"desiredTempNight": float(celsius)}

    # ------------------------------------------------------------------ wizard
    def _wiz(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        params["code"] = ""
        r = self._req(path, params, wiz=True)
        if not r.get("success"):
            raise SCN10Error(f"{path}: {r.get('message') or r}")
        return r

    def _wiz_start(self) -> dict[str, Any]:
        return self._wiz("/api/wizard/start", {"modus": "XpertOnly"})["heatcom"]

    def _wiz_next(self, servercode: str) -> dict[str, Any]:
        return self._wiz("/api/wizard/next", {"servercode": servercode})["heatcom"]

    @staticmethod
    def _find(node: dict[str, Any], pid: str) -> dict[str, Any]:
        for e in node.get("Eintraege", []):
            if str(e.get("PID", "")) == str(pid):
                return e
        raise SCN10Error(f"Menu entry {pid} not found")

    def _goto(self, path: list[str]) -> dict[str, Any]:
        node = self._wiz_start()
        for pid in path:
            node = self._wiz_next(self._find(node, pid)["Servercode"])
        return node

    def _open_leaf(self, path: list[str], leaf_pid: str) -> dict[str, Any]:
        node = self._goto(path)
        leaf = self._wiz_next(self._find(node, leaf_pid)["Servercode"])
        if "Wert" not in leaf:
            raise SCN10Error(f"Parameter {leaf_pid} has no value")
        return leaf

    def _room_pid(self, room: str) -> str:
        root = self._wiz_start()
        for e in root.get("Eintraege", []):
            if self.text_id(e.get("Text2", "")) == TXT_ROOM and self.text(e.get("Text3", "")) == room:
                return str(e["PID"])
        raise SCN10Error(f"Room {room!r} not found in the controller menu")

    def _save(self, path: list[str], leaf_pid: str, celsius: float) -> None:
        key = temp_key(celsius)
        leaf = self._open_leaf(path, leaf_pid)
        if leaf.get("Wert") == key:
            return
        allowed = [o["Key"] for o in leaf.get("Wertebereich", {}).get("Werteliste", [])]
        if key not in allowed:
            lo, hi = (int(allowed[0]) / 10, int(allowed[-1]) / 10) if allowed else (None, None)
            raise SCN10ValueError(
                f"{self.text(leaf.get('Label', ''))} {celsius:.1f} °C is not allowed right now "
                f"(controller accepts {lo}-{hi} °C)"
            )
        label = self.text(leaf.get("Label", ""))
        _LOGGER.info("SCN-10: setting %s to %.1f °C", label, celsius)
        r = self._wiz(
            "/api/wizard/save",
            {"servercode": leaf["Servercode"], "value": key, "type": "parameter", "optiontext": label},
        )
        _ = r
        check = self._open_leaf(path, leaf_pid)
        if check.get("Wert") != key:
            raise SCN10Error(f"{label}: controller kept {int(check.get('Wert', 0)) / 10} °C after the write")
