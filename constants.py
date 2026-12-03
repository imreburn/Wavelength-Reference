"""
constants.py - Project-wide constants (pure data, no imports of project modules).

Keep this module a leaf in the dependency graph: it must not import hardware
libraries (e.g. pyvisa) or other project modules, so that analysis/plotting code
can import these values without any instrument backend present.
"""

# Application version (keep in sync with CHANGELOG.md)
APP_VERSION = "3.0.4"

# Font families. None = the system's interface font (Segoe UI on Windows,
# San Francisco on macOS). Tahoma ships with Windows and macOS.
CONFIG_WINDOW_FONT = None       # every widget in the config window
GRAPH_WINDOW_FONT  = "Tahoma"       # graph window: buttons, sidebar, dialogs
DATA_FONT          = "Tahoma"   # graph window: tables and plot text

# Page zoom for the graph windows on Windows, on top of the display scale, like
# Ctrl+minus in a browser. 0.8 at 125% scaling draws them as they'd look at
# 100% (1.25 x 0.8 = 1). 1.0 = no change. Ignored on macOS.
GRAPH_WINDOW_ZOOM = 1.0

# The most points the line between Delta markers draws at once. The line has
# a point at every step, or at every 2nd, 3rd, ... step when more of it is in
# view than this allows. More points mean finer clicks on the line, but a
# slower plot.
DELTA_LINE_MAX_POINTS = 50000

# Instrument VISA addresses
PM  = "POWER METER"
LAS = "LASER"

VISA_ADDR_POWER_METER_N7748A    = 'USB0::0x0957::0x3718::DE53500131::0::INSTR'
VISA_ADDR_TLS_N7778C            = 'TCPIP0::100.65.2.45::inst0::INSTR'

VISA_ADDRS = {
        PM : VISA_ADDR_POWER_METER_N7748A,
        LAS: VISA_ADDR_TLS_N7778C
}

# The bases a peak's depth and width can be measured from: the Width
# attributes of structs.Peak, in the order the dropdown lists them. Used by the
# config window's peak test. "interp" is experimental (#188).
PEAK_BASE_OPTIONS = ["max", "avg", "min", "interp"]
PEAK_BASE_DEFAULT = "max"

# The power meter, the same with every laser source. The config window shows
# it as "Detector", and Params.detector records it.
DETECTOR = "N7748A"

# A label goes into file names (auto-save, Save raw data), so it can't contain
# what Windows forbids there. Checked in the config window and the graph
# window's label field.
FILENAME_BAD_CHARS = '\\/:*?"<>|'

# "Save Peak Info" won't save while its Temperature (°C) box holds a number
# outside this range (both ends allowed). An empty box is fine.
PEAK_TEMPERATURE_RANGE = (18, 29)


# Laser sources offered at startup. "external": the app never talks to it —
# the user sets it up by hand and its trigger starts the power meter's log.
# "power_rules": (band_min, band_max, max_dbm). Of the bands that contain the
# whole sweep, the one with the highest limit applies; an empty list disables
# the check.
TLS_SOURCES = {
    "N7778C": {"wl_min": 1450, "wl_max": 1650, "external": False,
               "power_rules": [(1515, 1620, 11), (1480, 1630, 9), (1450, 1650, 5)]},
    "81600B": {"wl_min": 1259, "wl_max": 1378, "external": True,
               "power_rules": []},   # TODO: max output (dBm) from the 81600B datasheet
}

TLS_PASSWORD = 1234

# Power meter full-scale limit (Watt) per range setting (dBm, as string)
POWER_LIMIT = {"10" : 10e-3,
             "0"  : 1.9999e-3,
             "-10": 199.99e-6,
             "-20": 19.999e-6,
             "-30": 1.9999e-6,
             "-40": 199.99e-9,
             "-50": 19.999e-9,
             "-60": 1.9999e-9,
             "-70": 199.99e-12}

