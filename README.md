# Honeywell SCN-10 (Smile Connect) for Home Assistant

Local control of a Honeywell **Smile Connect SCN-10** gateway (in front of an
SDC heating controller on the Smile BUS). The Honeywell cloud and app are gone;
this talks to the gateway's own HTTP API on the LAN. No cloud, no extra Python
packages.

## What you get

| Entity | What it is |
|---|---|
| `climate.<room>` | **Auto** follows the controller's weekly programme; **Off** switches the controller's Standby scene on (heating off, the controller only guards against frost). Presets: **boost** (heat harder for a while), **eco** (the Honeywell app's "Economy": lowered for a few hours), **away** (Holiday: lowered for days). Target = the setpoint active right now; setting it changes the level that is active now (comfort or night). Current temperature = average of the indoor sensors you pick in the options (the SCN-10 has no room sensor). |
| `water_heater` Hot water | Current tank temperature, target = day setpoint (must stay above the night setpoint). Mode **boost** reheats the tank now (the controller's Shower scene), **auto** follows the programme. Shows **off** while the controller blocks hot water because the heating is Off or Away ("room blocking", hot water then only kept from freezing). |
| `switch` Hot water boost | Same as the water heater's boost mode, as a plain switch. |
| `number` Comfort temperature / Night temperature | The two room levels the programme switches between. Persistent controller parameters. |
| `number` Hot water day / night temperature | Hot-water levels. |
| `number` Boost / Eco / Away / Hot water boost duration | How long a preset or hot-water boost runs when switched on from HA (minutes, hours, days, minutes). Kept in HA. |
| `sensor` Mode | One readable line: "Auto - comfort", "Off (frost protection only)", "Boost - 45 min left", ... |
| `sensor` Schedule | The weekly programme, e.g. "Mon-Fri: night 00:00-06:00, comfort 06:00-22:00, ...". Per-day detail in its attributes. Read only. |
| `sensor` Setpoint, Period, State, Flow request | Room circuit as the controller sees it. |
| `sensor` Outside temperature, Boiler temperature / setpoint / burner | From the controller's information pages. |
| `sensor` Hot water temperature / setpoint / state | Hot-water circuit. |

## How the controller works (and why the numbers look low)

The room has **no temperature sensor**. The SDC controller is weather
compensated: from the outside temperature and the room level (comfort or
night) it computes a **flow request** for the radiators. So a room setpoint of
16 °C does not mean the house is at 16 °C; it shifts the heating curve. On the system this was built on, +0.5 °C on the comfort level raised the flow request by about 1 °C, +1 °C
by about 3 °C. Use the indoor temperature on the climate entity to judge the
result.

The time programme lives in the controller. The integration reads it (Schedule
sensor) but does not change it. It switches between three levels: comfort hi,
comfort lo and night; time outside every programme slot runs at night.
The integration keeps comfort hi and lo equal and exposes them as one comfort
temperature. The controller enforces night < comfort lo <= comfort hi; the
integration moves the other level by 0.5 °C when needed and refuses values
the controller would not accept.

## Protocol notes

* Login: challenge / PBKDF2-SHA512 response, AES-256-CBC encrypted device
  token, every request signed. Each client uses its own device id (`udid`);
  HA uses `homeassistant-scn10`, so a browser session does not log HA out.
* Reads: `/api/room/list` every minute; the Expert-menu information pages
  every 5 minutes.
* Modes and presets: the gateway's scenes (`/api/scene/status|set|duration`).
  Standby = Off, Boost, Leave = eco, Holiday = away, Shower = hot water boost.
  Durations are sent as a fraction of the scene's maximum (Holiday: in days).
  The scene list catches up a few seconds after a write; the integration waits
  for it. The gateway reports a hot-water boost as roughly 15 minutes shorter
  than requested.
* Off is not "no heating at all": in Standby the controller keeps the room at
  its frost-protection level (here the night temperature), which on a
  weather-compensated system means a minimal flow temperature.
* Writes of levels: the Expert wizard (`/api/wizard/*`). It has a single cursor on the
  controller, so all calls are serialized and each write is read back.
* Writes are persistent controller parameters: do not drive them from tight
  automation loops.
* Do **not** touch the Expert "config > function" entries (PIDs 41178, 41181,
  41194): they assign controller hardware functions, not quick actions.

## Install

- **HACS:** add this repository as a custom repository (type Integration), install, restart.
- **Manual:** copy `custom_components/honeywell_scn10` into your HA config, restart.

Then add "Honeywell SCN-10" in Settings > Devices & services (URL `http://<gateway-ip>`,
your SCN-10 login), then open its options to pick indoor temperature sensors.
