"""Constants for the Honeywell SCN-10 (Smile Connect) integration."""

DOMAIN = "honeywell_scn10"

CONF_HOST = "host"
CONF_INDOOR_SENSORS = "indoor_sensors"
DEFAULT_HOST = "http://"

# Room list (setpoints) every minute; the expert-menu "information" pages
# (outside / flow / boiler / hot-water temperatures, states) every 5 minutes,
# because each read walks the controller's single-cursor wizard.
POLL_INTERVAL = 60
INFO_INTERVAL = 300

# Each HA instance logs in with its own device id so that a browser or CLI
# session on the controller (which uses "web") does not invalidate HA's token.
UDID = "homeassistant-scn10"
