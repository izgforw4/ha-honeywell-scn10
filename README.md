# Honeywell SCN-10 (Smile Connect) for Home Assistant

Local control of a Honeywell **Smile Connect SCN-10** gateway (in front of an
SDC heating controller on the Smile BUS). The Honeywell cloud and app are gone;
this talks to the gateway's own HTTP API on the LAN. No cloud, no extra Python
packages.

## What you get

| Entity | What it is |
|---|---|
| `climate.<room>` | Target = the setpoint active right now. Setting it changes the level that is active now (comfort or night). Current temperature = average of the indoor sensors you pick in the options (the SCN-10 has no room sensor). Attributes: period, comfort / night levels, outside temperature, flow request, controller state. |
| `number` Comfort temperature / Night temperature | The two room levels the time programme switches between. Persistent controller parameters. |
| `water_heater` Hot water | Current tank temperature, target = day setpoint. |
| `number` Hot water day / night temperature | Hot-water levels. |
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

The time programme lives in the controller (it cannot be read or changed over
this API). It switches between three levels: comfort hi, comfort lo and night.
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
* Writes: the Expert wizard (`/api/wizard/*`). It has a single cursor on the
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
