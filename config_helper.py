import csv
import math
import os
import re
import sys
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk
import tomlkit
from tomlkit.exceptions import TOMLKitError
from constants import CONFIG_WINDOW_FONT, PEAK_BASE_DEFAULT, FILENAME_BAD_CHARS
from datapath import data_path
import peak_file as pf

import logging
log = logging.getLogger(__name__)

FIELD_LABELS = ["Start Wavelength (nm)", "Stop Wavelength (nm)", "Sweep Speed (nm/s)", "Step Size (pm)", "TLS Power (dBm)"]
DEFAULTS = ["0", "0", "0.5", "0.0125", "0.1"]

# Wavelength ranges: a sweep has up to MAX_RANGES, each a column in the config
# window. λ Start and λ Stop are per range (RANGE_LABELS); the other fields
# are shared. An unused range's λ Start and λ Stop are blank, and the used
# ranges come first.
MAX_RANGES   = 4
RANGE_LABELS = FIELD_LABELS[:2]
SWEEP_SPEED_OPTIONS = ["0.5", "1.0", "2.0", "5.0", "10.0", "20.0", "40.0", "50.0", "80.0", "100.0", "150.0", "160.0", "200.0"]

# Extra dropdown-only fields (sweep padding, powermeter range + dynamic-range scanning).
PADDING_LABEL   = "Wavelength Padding (pm)"
PM_RANGE_LABEL  = "Initial Power Meter Range (dBm)"
DYN_SCAN_LABEL  = "Dynamic Range Scans"
DECREMENT_LABEL = "Decrement (dB)"

PADDING_OPTIONS   = ["0", "10", "20", "30", "40", "50"]
PM_RANGE_OPTIONS  = ["10", "0", "-10", "-20", "-30", "-40", "-50", "-60", "-70"]
DYN_SCAN_OPTIONS  = ["1", "2", "3"]
DECREMENT_OPTIONS = ["10", "20", "30", "40"]

EXTRA_LABELS   = [PADDING_LABEL, PM_RANGE_LABEL, DYN_SCAN_LABEL, DECREMENT_LABEL]
EXTRA_OPTIONS  = {PADDING_LABEL: PADDING_OPTIONS, PM_RANGE_LABEL: PM_RANGE_OPTIONS, DYN_SCAN_LABEL: DYN_SCAN_OPTIONS, DECREMENT_LABEL: DECREMENT_OPTIONS}
EXTRA_DEFAULTS = {PADDING_LABEL: "50", PM_RANGE_LABEL: "10", DYN_SCAN_LABEL: "1", DECREMENT_LABEL: "10"}


def padding_nm(s):
    """Convert a padding dropdown value (picometer string) to nm."""
    return int(s) / 1000.0

# Acquisition channel selection (checkboxes 1–4); at least one must be chosen.
CHANNEL_LABEL   = "Input Channel"
CHANNEL_OPTIONS = (1, 2, 3, 4)
CHANNEL_DEFAULT = "1"  # space-separated channel list, as the config window holds it

# Pass/Fail criteria: each label has a min and a max float field per range,
# defaulting to 0; negative values are rejected. Each label maps to its Params
# attribute, which holds one (min, max) pair per range.
PASSFAIL_LABELS  = ["Peak Wavelength (nm)", "Peak Depth (dB)", "Peak Width (pm)"]
PASSFAIL_KEYS    = {
    "Peak Wavelength (nm)": "crit_wl",
    "Peak Depth (dB)"     : "crit_depth",
    "Peak Width (pm)"     : "crit_width",
}
PASSFAIL_BOUNDS  = ("min", "max")
PASSFAIL_DEFAULT = "0"

# The base the peak test measures depth and width from. Its options are
# constants.PEAK_BASE_OPTIONS.
PEAK_BASE_LABEL = "Base"


def passfail_col(label, bound):
    """Key of a Pass/Fail criterion's min or max field in a preset's values
    (and its column in the old preset CSVs)."""
    return f"{label} {bound}"


# Flat list of Pass/Fail preset columns, in (label, bound) order.
PASSFAIL_COLUMNS = [passfail_col(label, b) for label in PASSFAIL_LABELS for b in PASSFAIL_BOUNDS]

# What the config window shows for a label, where the two differ. The labels
# above stay as they are because they are also the column names of the old
# preset CSVs, which convert_csv_presets() still reads.
LABEL_TEXT = {
    "Start Wavelength (nm)": "λ Start (nm)",
    "Stop Wavelength (nm)" : "λ Stop (nm)",
    PADDING_LABEL          : "λ Padding (pm)",
    PM_RANGE_LABEL         : "Initial Power Range (dBm)",
    "Peak Wavelength (nm)" : "λ (nm)",
    "Peak Depth (dB)"      : "Depth (dB)",
    "Peak Width (pm)"      : "Width (pm)",
}


def label_text(label):
    """The text the config window shows for `label`."""
    return LABEL_TEXT.get(label, label)


# More Info: an optional per-run label (prefix + zero-padded counter) and the
# auto-save switch. Session-only UI state — never written to presets. The
# sublabel's prefix and counter use the same options and checks.
LABEL_DIGIT_OPTIONS = [str(d) for d in range(9)]   # "0" to "8"
LABEL_DIGIT_DEFAULT = "0"
LABEL_START_DEFAULT = "1"
SUBLABEL_NAME_DEFAULT = "Tube"   # the sublabel's Column Name in a fresh window
# The auto-save filename's time part: the strftime format Run stamps onto
# params.time, and how the config window spells it out before a time exists.
TIME_FORMAT      = "%Y-%m-%d_%H-%M-%S"
TIME_PLACEHOLDER = "YYYY-MM-DD_hh-mm-ss"

# What a per-range read-out (Log Count, Duration) shows for an unused range,
# or before Save works it out.
NO_VALUE = "—"


def build_label(prefix, digits, n):
    """prefix followed by n zero-padded to `digits` places; just prefix for 0 digits."""
    return prefix + (f"{n:0{digits}d}" if digits else "")


def validate_label(prefix, digits_s, start_s, what="Label"):
    """Validate the More Info label fields, or the sublabel's with what
    "Sublabel" (the word the messages start with). Both follow the same
    rules, so the sublabel's prefix can't have FILENAME_BAD_CHARS either.

    Returns (label, n, None) on success or (None, None, error_msg) on failure,
    where n is the counter value (None when digits is 0). The prefix is kept as
    text, so leading zeros survive.
    """
    if digits_s not in LABEL_DIGIT_OPTIONS:
        return None, None, f"{what} digits must be selected from the dropdown list."
    digits = int(digits_s)
    if any(c in FILENAME_BAD_CHARS for c in prefix):
        return None, None, f"{what} prefix must not contain any of {FILENAME_BAD_CHARS}"
    if prefix != prefix.rstrip(" ."):
        return None, None, f"{what} prefix must not end with a space or a dot."
    n = None
    if digits:
        start_s = start_s.strip()
        if not (start_s.isascii() and start_s.isdigit()):   # isdigit alone accepts "²"
            return None, None, f"{what} 'starting from' must be a whole number."
        n = int(start_s)
        limit = 10 ** digits - 1
        if n > limit:
            return None, None, f"{what} counter is over {limit}, the {digits}-digit limit."
    label = build_label(prefix, digits, n)
    if not label:
        return None, None, f"{what} is empty. Enter a prefix or choose 1 or more digits."
    return label, n, None


def validate_sublabel_name(name):
    """The sublabel's Column Name: the header of the Save Peak Info column it
    goes in, so it can't be empty or one of the peak file's own headers, in
    any case. Returns an error message, or None."""
    name = name.strip()
    if not name:
        return "Sublabel column name is empty. Enter a name, like Tube."
    if pf.is_builtin(name):
        return f'Sublabel column name "{name}" is a built-in Save Peak Info column. Enter another name.'
    return None


def label_counter(label, prefix, digits):
    """The counter in `label` when it's `prefix` followed by exactly `digits`
    digits, such as 4 for "SN04" with prefix "SN" and 2 digits. None when it
    doesn't fit, or with 0 digits (no counter)."""
    if not digits or not label.startswith(prefix):
        return None
    counter = label[len(prefix):]
    if len(counter) != digits or not (counter.isascii() and counter.isdigit()):
        return None
    return int(counter)


# SI prefixes from 10^-24 to 10^24; index 8 is the blank (10^0) slot, which keeps
# an unprefixed unit in the same column as a prefixed one in right-aligned labels.
SI_PREFIXES = "yzafpnµm kMGTPEZY"


def eng_format(x, unit="", digits=3):
    """Format x in engineering notation with an SI prefix, e.g. 1.234 µW.

    Never raises: magnitudes outside 10^±24 clamp to y/Y, and nan/inf pass
    through. Live readouts call this from a Tk `after` loop, where an exception
    would kill the loop rather than just garble one label.
    """
    if not math.isfinite(x):
        return f"{x} {unit}"
    exp = 0 if x == 0 else math.floor(math.log10(abs(x)) / 3) * 3
    exp = max(-24, min(24, exp))
    mant = round(x / 10.0**exp, digits) + 0.0  # + 0.0 folds -0.0 into 0.0
    if abs(mant) >= 1000 and exp < 24:         # rounding pushed us up a decade
        exp += 3
        mant = round(x / 10.0**exp, digits)
    return f"{mant:.{digits}f} {SI_PREFIXES[exp // 3 + 8]}{unit}"


def channels_to_str(channels):
    """Serialize a channel tuple/list to the space-separated form the config window uses."""
    return " ".join(str(c) for c in channels)


def parse_channels(s):
    """Parse a space-separated channel string into a tuple of ints (skips junk)."""
    out = []
    for tok in str(s).split():
        try:
            out.append(int(tok))
        except ValueError:
            continue
    return tuple(out)


# Preset files: one TOML file per laser source, preset_<source>.toml in the
# data folder, with one [section] per preset, named after it. The config window
# handles a preset as a dict of field label -> text, the way its fields hold
# it: a per-range field (λ Start, λ Stop, each criterion bound and Base) has a
# list of MAX_RANGES texts, Range 1 first. These map each label to its key in
# the file, in the order the window shows the fields. Keys carry their units,
# and "lambda" stands for λ. A per-range key lists the used ranges' values.
PRESET_KEYS = {
    CHANNEL_LABEL          : "channels",
    "Start Wavelength (nm)": "lambda_start_nm",
    "Stop Wavelength (nm)" : "lambda_stop_nm",
    PADDING_LABEL          : "lambda_padding_pm",
    "Sweep Speed (nm/s)"   : "speed_nm_s",
    "Step Size (pm)"       : "step_pm",
    "TLS Power (dBm)"      : "tls_power_dbm",
    PM_RANGE_LABEL         : "pm_range_dbm",
    DYN_SCAN_LABEL         : "dynamic_scans",
    DECREMENT_LABEL        : "decrement_db",
}
# Pass/Fail criteria: each label's min and max are one [min, max] pair per range.
PASSFAIL_PRESET_KEYS = {
    "Peak Wavelength (nm)": "peak_lambda_nm",
    "Peak Depth (dB)"     : "peak_depth_db",
    "Peak Width (pm)"     : "peak_width_pm",
}
# The peak test's base, per range. It goes after the pairs, as in the window.
PEAK_BASE_PRESET_KEY = "peak_base"
# A key missing from a preset gets its field's default (per-range fields:
# see range_texts).
PRESET_DEFAULTS = {**dict(zip(FIELD_LABELS, DEFAULTS)), **EXTRA_DEFAULTS, CHANNEL_LABEL: CHANNEL_DEFAULT}
# Dropdowns: a number read from a file shows as the option it equals, so a
# padding of 10.0 still picks "10" and a speed of 1 picks "1.0".
PRESET_OPTIONS = {"Sweep Speed (nm/s)": SWEEP_SPEED_OPTIONS, **EXTRA_OPTIONS}

# The comment at the top of a new preset file.
PRESET_FILE_HEADER = """\
Sweep presets for the source in this file's name, one [section] per preset.
The config window writes this file (Manage Presets). Change values only,
never the keys. Units are part of the keys; "lambda" is the wavelength.
lambda_start_nm and lambda_stop_nm list one value per wavelength range.
The peak test keys list one [min, max] pair per range. 0 means "not set".
peak_base lists "max", "avg", "min", or "interp" (experimental) per range."""


def preset_path(source):
    return data_path(f"preset_{source}.toml", mkdir=False)


def _preset_value(text):
    """A field's text as a TOML value: an int for a whole number, else a float.

    Text that isn't a number (a blank TLS Power, say) stays text, so loading
    it gives back exactly what was saved.
    """
    text = text.strip()
    for number in (int, float):
        try:
            return number(text)
        except ValueError:
            pass
    return text


def _preset_text(value, options=None):
    """The text a field shows for `value`, read from a preset file.

    With dropdown `options`, a number becomes the option it equals. Anything
    else is passed through as text, even if it isn't valid, so Save can show
    it and reject it.
    """
    if options and isinstance(value, (int, float)) and not isinstance(value, bool):
        for option in options:
            if float(option) == value:
                return option
    return str(value)


def range_texts(first, rest=""):
    """A per-range field's texts: `first` for Range 1 and `rest` for the
    others, such as a blank λ Start in an unused range."""
    return [first] + [rest] * (MAX_RANGES - 1)


def used_ranges(vals):
    """How many ranges a {label: text} uses: up to the last one with a λ
    Start or a λ Stop. Save makes sure no range before it is blank."""
    return max([r + 1 for r in range(MAX_RANGES)
                if any(vals[label][r].strip() for label in RANGE_LABELS)], default=0)


def _per_range(value):
    """A per-range key's value from a file as a list, one item per range.
    A single value (a preset saved before ranges existed) is one range."""
    return value if isinstance(value, list) else [value]


def _is_pair(value):
    return (isinstance(value, list) and len(value) == 2
            and not any(isinstance(v, list) for v in value))


def _preset_items(vals):
    """{key: value} for one preset in a file, from the config window's {label: text}."""
    used = used_ranges(vals)
    items = {}
    for label, key in PRESET_KEYS.items():
        if label in RANGE_LABELS:
            items[key] = [_preset_value(text) for text in vals[label][:used]]
            continue
        text = vals.get(label, "")
        items[key] = list(parse_channels(text)) if label == CHANNEL_LABEL else _preset_value(text)
    for label, key in PASSFAIL_PRESET_KEYS.items():
        items[key] = [[_preset_value(vals[passfail_col(label, b)][r]) for b in PASSFAIL_BOUNDS]
                      for r in range(used)]
    items[PEAK_BASE_PRESET_KEY] = vals[PEAK_BASE_LABEL][:used]
    return items


def _preset_vals(table, where):
    """The config window's {label: text} for one preset's table from a file.

    `where` names the preset in log messages.
    """
    vals = {}
    for label, key in PRESET_KEYS.items():
        if label in RANGE_LABELS:
            texts = [_preset_text(v) for v in _per_range(table.get(key, []))]
            if not texts:
                texts = [PRESET_DEFAULTS[label]]
            vals[label] = texts[:MAX_RANGES] + [""] * (MAX_RANGES - len(texts))
        elif key not in table:
            vals[label] = PRESET_DEFAULTS[label]
        elif label == CHANNEL_LABEL and isinstance(table[key], list):
            vals[label] = channels_to_str(table[key])
        else:
            vals[label] = _preset_text(table[key], PRESET_OPTIONS.get(label))
    for label, key in PASSFAIL_PRESET_KEYS.items():
        pairs = table.get(key, [])
        if _is_pair(pairs):
            pairs = [pairs]   # one range's [min, max], saved before ranges existed
        for bound in PASSFAIL_BOUNDS:
            vals[passfail_col(label, bound)] = range_texts(PASSFAIL_DEFAULT, PASSFAIL_DEFAULT)
        for r, pair in enumerate(pairs[:MAX_RANGES] if isinstance(pairs, list) else [pairs]):
            if not _is_pair(pair):
                log.warning("%s: %s for Range %d is not a [min, max] pair; using 0 and 0.",
                            where, key, r + 1)
                continue
            for bound, value in zip(PASSFAIL_BOUNDS, pair):
                vals[passfail_col(label, bound)][r] = _preset_text(value)
    bases = [_preset_text(b) for b in _per_range(table.get(PEAK_BASE_PRESET_KEY, []))]
    vals[PEAK_BASE_LABEL] = bases[:MAX_RANGES] + [PEAK_BASE_DEFAULT] * (MAX_RANGES - len(bases))
    unknown = (set(table) - set(PRESET_KEYS.values()) - set(PASSFAIL_PRESET_KEYS.values())
               - {PEAK_BASE_PRESET_KEY})
    if unknown:
        log.warning("%s: unknown keys ignored: %s", where, ", ".join(sorted(unknown)))
    return vals


# What the config window shows when the preset file can't be used. The
# details (the file and the system's error) go to the log instead, so each
# message keeps a fixed length.
PRESET_READ_ERROR    = "Could not read the preset file. See the log."
PRESET_WRITE_ERROR   = "Could not write the preset file. See the log."
PRESET_CONVERT_ERROR = "Could not convert the old preset CSV file. See the log."
PRESET_NOT_FOUND     = "Preset not found in the preset file."


def _read_preset_doc(path):
    """Return (document, None) for the preset file at `path`, or (None,
    PRESET_READ_ERROR) if it can't be read or parsed, with the reason logged.
    A missing file gives (None, None)."""
    try:
        text = path.read_text(encoding="utf-8-sig")   # -sig skips a byte-order mark
    except FileNotFoundError:
        return None, None
    except (OSError, UnicodeError) as e:
        log.error("Could not read %s: %s", path, e)
        return None, PRESET_READ_ERROR
    try:
        return tomlkit.parse(text), None
    except TOMLKitError as e:
        log.error("Could not read %s: %s", path, e)
        return None, PRESET_READ_ERROR


def _write_preset_doc(path, doc):
    """Write `doc` to `path`. It goes to a temporary file first, which then
    replaces the old file in one step, so a failed write can't leave a cut-off
    preset file behind."""
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(tomlkit.dumps(doc), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)   # already gone after a successful replace


def _new_preset_doc():
    """A preset file with no presets yet: just the header comment."""
    doc = tomlkit.document()
    for line in PRESET_FILE_HEADER.splitlines():
        doc.add(tomlkit.comment(line))
    doc.add(tomlkit.nl())
    return doc


def _add_preset(doc, name, vals):
    """Add preset `name` at the end of `doc`, from the config window's {label: text}."""
    table = tomlkit.table()
    table.update(_preset_items(vals))
    doc[name] = table


def load_presets(path):
    """Read the preset file at `path`.

    Returns ({name: {label: text}}, None), or ({}, PRESET_READ_ERROR) if the
    file can't be read. A missing file just means no presets yet. The texts
    are what the config window's fields show (see _preset_vals).
    """
    doc, error = _read_preset_doc(path)
    if error:
        return {}, error
    presets = {}
    for name, table in (doc.unwrap() if doc is not None else {}).items():
        where = f"{path.name} [{name}]"
        if isinstance(table, dict):
            presets[name] = _preset_vals(table, where)
        else:
            log.warning("%s is not a preset; ignored.", where)
    return presets, None


def save_preset(path, name, vals):
    """Save preset `name` to the file at `path`, from the config window's
    {label: text}. Returns None on success, or PRESET_READ_ERROR or
    PRESET_WRITE_ERROR, with the reason logged.

    A preset that already exists is updated where it is, so comments next to
    its values stay. A new one goes at the end. A file that can't be read is
    never written over.
    """
    doc, error = _read_preset_doc(path)
    if error:
        return error
    if doc is None:
        doc = _new_preset_doc()
    try:
        if isinstance(doc.get(name), dict):
            for key, value in _preset_items(vals).items():
                doc[name][key] = value
        else:
            _add_preset(doc, name, vals)
        _write_preset_doc(path, doc)
    except Exception:
        log.exception("Could not write %s", path)
        return PRESET_WRITE_ERROR
    return None


def delete_preset(path, name):
    """Remove preset `name` from the file at `path`. Returns None on success,
    or PRESET_READ_ERROR, PRESET_NOT_FOUND or PRESET_WRITE_ERROR, with the
    reason logged. A file that can't be read is never written over."""
    doc, error = _read_preset_doc(path)
    if error:
        return error
    if doc is None or name not in doc:
        log.warning("Preset %r not found in %s", name, path)
        return PRESET_NOT_FOUND
    try:
        del doc[name]
        _write_preset_doc(path, doc)
    except Exception:
        log.exception("Could not write %s", path)
        return PRESET_WRITE_ERROR
    return None


# One-time move from the old preset CSVs.
# TODO: remove convert_csv_presets() and _read_csv_presets() once every PC
# has run a version with TOML presets.

def convert_csv_presets(path):
    """Move the presets of the old CSV next to `path` (preset_<source>.csv)
    into `path`, the TOML preset file, then rename the CSV to .csv.bak.

    Does nothing once `path` exists, or if there is no CSV. Returns None, or
    PRESET_CONVERT_ERROR if the CSV can't be read or `path` can't be written,
    with the reason logged. The CSV is left as it is then.
    """
    csv_path = path.with_suffix(".csv")
    if path.exists() or not csv_path.exists():
        return None
    try:
        presets = _read_csv_presets(csv_path)
        doc = _new_preset_doc()
        for name, vals in presets.items():
            _add_preset(doc, name, vals)
        _write_preset_doc(path, doc)
    except Exception:
        log.exception("Could not convert %s to %s", csv_path, path.name)
        return PRESET_CONVERT_ERROR
    log.info("Moved %d preset(s) from %s to %s.", len(presets), csv_path, path.name)
    bak_path = csv_path.with_name(csv_path.name + ".bak")
    try:
        os.replace(csv_path, bak_path)
    except OSError as e:
        log.warning("Could not rename %s to %s: %s", csv_path.name, bak_path.name, e)
    return None


def _read_csv_presets(path):
    """{name: {label: text}} from an old preset CSV. Raises if it can't be read.

    The Name column and the five main fields are required. Any other column
    may be missing; a missing or blank cell there gets the field's default.
    """
    with open(path, newline="") as f:
        reader = csv.DictReader(f)
        columns = reader.fieldnames or []   # [] for an empty file
        missing = [col for col in ["Name"] + FIELD_LABELS if col not in columns]
        if columns and missing:
            raise ValueError(f"missing column(s): {', '.join(missing)}")
        presets = {}
        for row in reader:
            name = (row.get("Name") or "").strip()
            if not name:
                continue
            vals = {label: (row.get(label) or "").strip() for label in FIELD_LABELS}
            for label in EXTRA_LABELS + [CHANNEL_LABEL] + PASSFAIL_COLUMNS:
                cell = (row.get(label) or "").strip()
                vals[label] = cell or PRESET_DEFAULTS.get(label, PASSFAIL_DEFAULT)
            # One range. Old preset CSVs have no base; their presets were
            # tested with the default.
            for label in RANGE_LABELS:
                vals[label] = range_texts(vals[label])
            for col in PASSFAIL_COLUMNS:
                vals[col] = range_texts(vals[col], PASSFAIL_DEFAULT)
            vals[PEAK_BASE_LABEL] = range_texts(PEAK_BASE_DEFAULT, PEAK_BASE_DEFAULT)
            presets[name] = vals
    return presets


# Tk's named interface fonts. use_ui_font() points them all at
# CONFIG_WINDOW_FONT, which covers almost every widget. TkFixedFont stays
# monospaced. An explicit tuple like ("TkDefaultFont", 10, "bold") names a font
# *family* called "TkDefaultFont" (Tk falls back to some default for it), not
# the named font, so it wouldn't follow; build tuples with ui_font() instead.
_UI_NAMED_FONTS = ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont",
                   "TkCaptionFont", "TkSmallCaptionFont", "TkIconFont", "TkTooltipFont")


def use_ui_font(root):
    """Switch Tk's interface fonts to CONFIG_WINDOW_FONT, keeping their sizes.
    None leaves the system font."""
    if CONFIG_WINDOW_FONT is None:
        return
    for name in _UI_NAMED_FONTS:
        tkfont.nametofont(name, root=root).configure(family=CONFIG_WINDOW_FONT)


def ui_font(size, *style):
    """Font tuple in the config window's family, e.g. ui_font(10, "bold").
    A size of None takes TkDefaultFont's size, the one the other labels use,
    so ui_font(None, "bold") matches them on any platform. Call it once the Tk
    root exists; it reads TkDefaultFont."""
    default = tkfont.nametofont("TkDefaultFont")
    return (default.actual("family"), default.cget("size") if size is None else size, *style)


class Dropdown(ttk.Combobox):
    """A field that picks from a list: a readonly ttk.Combobox, in place of
    tk.OptionMenu (#155).

    It never takes typing: state "normal", which the window uses to enable a
    field, becomes "readonly" here. Unless `width` is given, it fits its
    longest value, from `min_width` up to `max_width` characters. The mouse
    wheel and the touchpad don't step its value, as they do in a plain
    Combobox, where a scroll over Load Preset would load (and lock) a preset.
    Its list shows up to LIST_ROWS items before it scrolls.
    """

    # The most items a list shows before it scrolls: Windows' own default for
    # its dropdowns. On Windows, each time a list opens, Tk makes it as tall
    # as its items, up to the Combobox's height (10 rows unless set, so Sweep
    # Speed's 13 items scrolled). The Mac ignores it: there the list is a
    # native menu that shows every item.
    LIST_ROWS = 30

    # The events Tk's Combobox class steps the value on. Tk 8.6 has no
    # <TouchpadScroll>, so each one is bound only where Tk knows it.
    _WHEEL_EVENTS = ("<MouseWheel>", "<Shift-MouseWheel>", "<Mod2-MouseWheel>",
                     "<TouchpadScroll>", "<Button-4>", "<Button-5>")

    def __init__(self, master, variable, values, width=None, min_width=None, max_width=None):
        self._fit = width is None
        self._min_width, self._max_width = min_width, max_width
        super().__init__(master, textvariable=variable, state="readonly", height=self.LIST_ROWS)
        self.set_values(values, width)
        for seq in self._WHEEL_EVENTS:
            try:
                self.bind(seq, lambda _e: "break")
            except tk.TclError:
                pass

    def set_values(self, values, width=None):
        """Replace the list. A fitted width follows its longest value."""
        values = [str(v) for v in values]
        if width is None and self._fit:
            width = max((len(v) for v in values), default=1) + 2
            if self._min_width:
                width = max(width, self._min_width)
            if self._max_width:
                width = min(width, self._max_width)
        options = {"values": values}
        if width is not None:
            options["width"] = width
        super().configure(**options)

    def configure(self, cnf=None, **kw):
        if isinstance(cnf, dict) and cnf.get("state") == "normal":
            cnf = {**cnf, "state": "readonly"}
        if kw.get("state") == "normal":
            kw["state"] = "readonly"
        return super().configure(cnf, **kw)

    config = configure


def section_header(frame, text, row, info=None, span=2):
    """Place a bold section title plus a horizontal separator line below it.

    `info`  optional help text; adds an ⓘ icon after the title that shows it
            in a popup.
    `span`  grid columns the title and line cover. The line stretches across
            them, so pass every column the section uses.
    """
    title = ttk.Frame(frame)
    title.grid(row=row, column=0, columnspan=span, sticky="w", pady=(10, 0))
    ttk.Label(title, text=text, font=ui_font(10, "bold"), anchor="w").pack(side="left")
    if info:
        info_icon(title, text, info).pack(side="left", padx=(4, 0))
    ttk.Separator(frame, orient="horizontal").grid(
        row=row + 1, column=0, columnspan=span, sticky="ew", pady=(0, 6))


INFO_FG       = "gray40"
INFO_HOVER_FG = "blue"
INFO_WRAP_CHARS = 80     # popup lines wrap after about this many characters
INFO_POS      = (100, 100)   # popup's top-left corner on screen (x, y)
INFO_BOTTOM_MARGIN = 80  # px kept free at the screen's bottom for the taskbar or Dock
INFO_BOLD     = re.compile(r"\*\*(.+?)\*\*")   # **bold** in the help text
INFO_BULLET   = "• "         # shown in place of a line's leading "- "

# Windows' interface font (Segoe UI) has no ⓘ, so Tk borrows one from another
# font and it looks off. Windows' own icon font has an Info glyph instead: the
# circled "i" used in Windows Settings. It ships with Windows 10 and 11.
WIN_ICON_FONT  = "Segoe MDL2 Assets"
WIN_INFO_GLYPH = "\ue946"   # Segoe MDL2 "Info"


def _info_glyph(widget):
    """The circled "i" character and font for this platform."""
    if sys.platform.startswith("win") and WIN_ICON_FONT in tkfont.families(widget):
        return WIN_INFO_GLYPH, (WIN_ICON_FONT, 12)
    return "ⓘ", ("TkDefaultFont", 13)


def info_icon(parent, title, text):
    """Return a clickable ⓘ label (for the caller to place) that opens `text` in a popup."""
    glyph, font = _info_glyph(parent)
    # No padding/border, so it is no taller than the header text next to it and
    # doesn't push that header lower than the others.
    icon = ttk.Label(parent, text=glyph, font=font, foreground=INFO_FG, cursor="hand2",
                     padding=0)
    icon.bind("<Button-1>", lambda _e: show_info(icon, title, text))
    icon.bind("<Enter>", lambda _e: icon.config(foreground=INFO_HOVER_FG))
    icon.bind("<Leave>", lambda _e: icon.config(foreground=INFO_FG))
    return icon


def show_info(widget, title, text):
    """Show `text` in a small modal popup over the window that holds `widget`.

    It always opens at INFO_POS on screen and is never taller than the screen:
    a text too long to fit scrolls, and the Close button stays visible. Close
    or Escape closes it. Enter does nothing here: the config window's
    Enter→Run binding belongs to that window, so it never fires in this one.
    """
    top = tk.Toplevel(widget.winfo_toplevel())
    top.title(title)
    top.resizable(False, False)
    top.transient(widget.winfo_toplevel())
    top.geometry(f"+{INFO_POS[0]}+{INFO_POS[1]}")

    text = text.strip()
    base = tkfont.nametofont("TkDefaultFont")
    spec = base.actual()
    # Wrap after about INFO_WRAP_CHARS characters, so lines break near where an
    # 80-column editor would. The font is proportional, so use this text's own
    # average character width rather than a fixed character unit.
    flat = INFO_BOLD.sub(r"\1", text).replace("\n", "")
    text_w = round(base.measure(flat) / max(len(flat), 1) * INFO_WRAP_CHARS)

    # Everything sits on a ttk frame that fills the popup, so the window's
    # own (Tk) background never shows.
    content = ttk.Frame(top)
    content.pack(fill="both", expand=True)
    # Packed first, at the bottom, so a long text can never push it off.
    text_pady, close_pady = (14, 10), (0, 12)
    close = ttk.Button(content, text="Close (Esc)", command=top.destroy, width=10)
    close.pack(side="bottom", pady=close_pady)
    row = ttk.Frame(content)
    row.pack(side="top", anchor="w", padx=16, pady=text_pady)
    # The text sits in a box sized in pixels by fit() below. The scrollbar
    # beside it only shows when the text is taller than the screen allows.
    box = ttk.Frame(row, width=text_w, height=1)
    box.pack_propagate(False)
    box.pack(side="left")
    bar = ttk.Scrollbar(row, orient="vertical")

    # A read-only Text rather than a Label: a Label has one font for all its
    # text, while a Text can bold parts of it and hang-indent bullets. Tk's
    # Text has no ttk version, so it takes the ttk frames' background.
    body = tk.Text(box, font=base, wrap="word", bg=ttk.Style(top).lookup("TFrame", "background"),
                   cursor="arrow",
                   bd=0, highlightthickness=0, padx=0, pady=0, takefocus=0,
                   yscrollcommand=bar.set)
    body.pack(fill="both", expand=True)
    bar.config(command=body.yview)
    body.tag_configure("bold", font=(spec["family"], spec["size"], "bold"))
    # A blank line shows at about half height: paragraphs stay apart, but a
    # long text takes less room.
    body.tag_configure("gap", font=(spec["family"], round(spec["size"] / 2)))
    # A "- " bullet shows as INFO_BULLET, and its wrapped lines line up under
    # its text, not under the bullet.
    body.tag_configure("bullet", lmargin2=base.measure(INFO_BULLET))
    lines = text.split("\n")
    for i, line in enumerate(lines):
        blank = not line.strip()
        start = body.index("end-1c")
        is_bullet = line.startswith("- ")
        if is_bullet:
            line = INFO_BULLET + line[2:]
        # re.split with a group puts the **bold** parts at the odd indexes.
        for j, part in enumerate(INFO_BOLD.split("" if blank else line)):
            body.insert("end", part, ("bold",) if j % 2 else ())
        if is_bullet:
            body.tag_add("bullet", start, "end-1c")
        if i < len(lines) - 1:
            # A line is as tall as its fonts. A blank line holds only its
            # newline, so the small font on that makes the line short.
            body.insert("end", "\n", ("gap",) if blank else ())

    # Size the box to the text's height in pixels, capped at the room left on
    # the screen below it. The height is only right once the Text has its full
    # width: macOS gives it that width by update_idletasks() below, Windows
    # only once the popup is on screen. A count taken earlier wraps at the
    # narrower width and makes the popup far too tall. So skip counts until
    # the width is full, and refit whenever the Text or the popup changes;
    # the popup's own <Configure> also comes once its screen position is set.
    def fit():
        if body.winfo_width() < text_w:
            return
        need = body.count("1.0", "end", "update", "ypixels")
        need = int(need[0] if isinstance(need, tuple) else need or 0)
        room = (top.winfo_screenheight() - INFO_BOTTOM_MARGIN - box.winfo_rooty()
                - text_pady[1] - close.winfo_reqheight() - close_pady[1])
        height = max(min(need, room), 3 * base.metrics("linespace"))
        if height != int(str(box.cget("height"))):
            box.config(height=height)
        if need > height and not bar.winfo_manager():
            bar.pack(side="left", fill="y")
        elif need <= height and bar.winfo_manager():
            bar.pack_forget()

    top.bind("<Configure>", lambda e: fit() if e.widget in (top, body) else None)
    top.update_idletasks()
    fit()
    body.config(state="disabled")
    top.bind("<Escape>", lambda _e: top.destroy())

    # The mouse wheel scrolls the text from anywhere in the popup. Over the
    # text, Tk's own Text binding already does it. Elsewhere (and on Windows,
    # which may send the wheel to the focused popup instead), pass the event
    # on to the Text, so that binding scrolls it: its step size differs
    # between platforms and Tk versions.
    def wheel(e):
        if e.widget is not body:
            body.event_generate("<MouseWheel>", delta=e.delta)
    top.bind("<MouseWheel>", wheel)

    top.grab_set()
    # Focus the popup itself so Escape reaches it. Focusing the Close button
    # would draw a focus ring around it that the other buttons don't have.
    top.focus_set()


def make_extra_widgets(frame, rows, init, on_change, enable_dynamic=True, span=1, width=None):
    """Build the extra dropdowns, one per EXTRA_LABELS entry.

    `rows`         dict of label -> grid row; each dropdown goes on its label's row,
                   in column 1 and the `span` - 1 columns after it.
    `width`        the dropdowns' width in characters; None fits each to its values.
    `init`         dict of label -> initial value (falls back to EXTRA_DEFAULTS).
    `on_change`    callback fired on any selection change.
    `enable_dynamic`  when False, Dynamic Range Scans and Decrement are permanently
                   disabled (reference mode); when True, Decrement is enabled only
                   while Dynamic Range Scans is 2 or 3.

    Returns (vars, menus) — each a dict keyed by label.
    """
    vars_, menus = {}, {}
    for label in EXTRA_LABELS:
        ttk.Label(frame, text=label_text(label), anchor="e").grid(row=rows[label], column=0, pady=4, padx=(0, 8), sticky="e")
        v = tk.StringVar(value=init.get(label, EXTRA_DEFAULTS[label]))
        m = Dropdown(frame, v, EXTRA_OPTIONS[label], width=width)
        m.grid(row=rows[label], column=1, columnspan=span, pady=4, sticky="w")
        v.trace_add("write", on_change)
        vars_[label] = v
        menus[label] = m

    def sync_decrement(*_):
        state = "normal" if vars_[DYN_SCAN_LABEL].get() in ("2", "3") else "disabled"
        menus[DECREMENT_LABEL].config(state=state)

    if enable_dynamic:
        vars_[DYN_SCAN_LABEL].trace_add("write", sync_decrement)
        sync_decrement()
    else:
        menus[DYN_SCAN_LABEL].config(state="disabled")
        menus[DECREMENT_LABEL].config(state="disabled")

    return vars_, menus


def validate_inputs(start_strs, stop_strs, raw_strings, num_data, avg_time, duration, padding, source_spec):
    """Return (values, None) on success or (None, error_msg) on failure.

    `start_strs` and `stop_strs` are the range columns' λ Start and λ Stop
    texts, Range 1 first. A range with both blank is unused, and the used
    ranges must come first. `raw_strings` are the shared Sweep Speed, Step Size
    and TLS Power texts. The Log Count and Duration rows show one value per
    range column: `num_data` and `duration` hold a StringVar per column (NO_VALUE
    for an unused range), and `avg_time` one for all.

    `padding` is the extra sweep range added on each side, in nm (0 for none).
    It widens the range the log count is computed over, but the returned
    starts/stops stay as entered — inst_run/plot_helper re-apply it from
    Params.padding. The gap between ranges doesn't count it.

    `source_spec` is the selected laser's TLS_SOURCES entry: its wl_min/wl_max
    bound the wavelengths and its power_rules bound the TLS power. For an
    external source the TLS power may be blank and comes back as None: the app
    never sets that laser's power.

    `values` is {'wl_start', 'wl_stop', 'speed', 'step_pm', 'tls_dbm', 'at_us',
    'num_data'}, where wl_start, wl_stop and num_data list one value per used
    range.
    """
    values = []
    for i, s in enumerate(raw_strings):
        if i == 1 and s.strip() == "":  # step_size defaults to 0 when empty
            values.append(0.0)
            continue
        if i == 2 and s.strip() == "" and source_spec["external"]:  # TLS power optional for an external laser
            values.append(None)
            continue
        try:
            values.append(float(s))
        except ValueError:
            return None, "All fields must be numbers."
    sweep_speed, step_size, power_dbm = values

    # The used ranges: from Range 1 on, with no blank range in between.
    used = [bool(a.strip() or b.strip()) for a, b in zip(start_strs, stop_strs)]
    n = used.index(False) if False in used else len(used)
    if n == 0:
        return None, "Enter λ Start and λ Stop for Range 1."
    if any(used[n:]):
        return None, (f"Range {n + 1} is blank, but Range {n + 1 + used[n:].index(True)} isn't. "
                      "Fill in the ranges in order, from Range 1.")
    for r in range(n):
        if not (start_strs[r].strip() and stop_strs[r].strip()):
            return None, f"Range {r + 1}: Enter both λ Start and λ Stop, or leave both blank."
    try:
        wav_starts = [float(s) for s in start_strs[:n]]
        wav_stops  = [float(s) for s in stop_strs[:n]]
    except ValueError:
        return None, "All fields must be numbers."

    wl_min, wl_max = source_spec["wl_min"], source_spec["wl_max"]
    for r, (wav_start, wav_stop) in enumerate(zip(wav_starts, wav_stops)):
        if not (wl_min <= wav_start <= wl_max) or not (wl_min <= wav_stop <= wl_max):
            return None, f"Range {r + 1}: λ Start and λ Stop must be between {wl_min:g} and {wl_max:g} nm."
        if wav_start >= wav_stop:
            return None, f"Range {r + 1}: λ Start must be less than λ Stop."
    if step_size < 0:
        return None, "Step size must not be less than 0."
    if f"{sweep_speed}" not in SWEEP_SPEED_OPTIONS:
        return None, "Sweep speed must be selected from the dropdown list."
    # Maximum input power for N7748A: 16 dBm
    # TLS power, for each range: of the source's bands that contain the whole
    # range, the one with the highest limit applies (nested bands: tightest =
    # highest). The old if/elif chain fell through to a tighter band's *lower*
    # limit when the power was under the wider band's limit, rejecting 9-11 dBm
    # in 1515-1620.
    for r, (wav_start, wav_stop) in enumerate(zip(wav_starts, wav_stops)):
        applicable = [(lo, hi, lim) for lo, hi, lim in source_spec["power_rules"]
                      if lo <= wav_start and wav_stop <= hi]
        if applicable and power_dbm is not None:
            lo, hi, lim = max(applicable, key=lambda rule: rule[2])
            if power_dbm > lim:
                return None, f"TLS power exceeds the maximum ({lim:g} dBm) in {lo:g}-{hi:g} nm, for Range {r + 1}."
    
    avg_t         = int(step_size/sweep_speed*1e3)  # us
    # 25 us <= avg_t <= 10s
    avg_t         = min(max(avg_t, 25), 10000000)
    step_new      = round((sweep_speed/1e3) * avg_t, 4)
    num_data_logs = []
    for wav_start, wav_stop in zip(wav_starts, wav_stops):
        wav_range = ((wav_stop + padding) - (wav_start - padding)) * 1000   # pm
        pp        = int(wav_range // step_new)
        qq        = wav_range % step_new
        num_data_logs.append(pp if qq == 0 else pp+1)
    
    avg_time.set(f"{avg_t:,d}")
    for r in range(len(num_data)):
        if r < n:
            num_data[r].set(f"{num_data_logs[r]:,d}")
            # Logging time of one sweep (padding included); excludes setup and readback.
            duration[r].set(f"{num_data_logs[r] * avg_t / 1e6:,.2f}")
        else:
            num_data[r].set(NO_VALUE)
            duration[r].set(NO_VALUE)

    # Each range starts more than two steps after the one before it ends:
    # gen_xaxis keeps one step beyond λ Start and λ Stop, so the plotted data
    # of neighbouring ranges can't overlap. Padding isn't counted, and the
    # ranges aren't sorted for the user. The message leaves out the lowest
    # λ Start that works, so it keeps a fixed length.
    step_nm = step_new / 1000
    for r in range(1, n):
        if round(wav_starts[r] - step_nm, 7) <= round(wav_stops[r - 1] + step_nm, 7):
            return None, f"Range {r + 1}: λ Start must be more than two steps above Range {r}'s λ Stop."

    for r, num_data_log in enumerate(num_data_logs):
        if num_data_log > 1000000:
            return None, f"Range {r + 1}: Log Count exceeds the maximum of 1,000,000."
    
    return {'wl_start': wav_starts, 'wl_stop': wav_stops, 'speed': sweep_speed, 'step_pm': step_new,
            'tls_dbm': power_dbm, 'at_us': avg_t, 'num_data': num_data_logs}, None


def validate_extras(extra_strs):
    """Return None if every extra dropdown holds a valid option, else an error message.

    `extra_strs`: dict label -> raw string. Decrement is only checked when Dynamic
    Range Scans is 2 or 3 (otherwise the field is unused/disabled). Run before any
    int() conversion so a bad preset value is reported instead of crashing — that
    includes padding_nm(), which validate_inputs depends on.
    """
    for label in (PADDING_LABEL, PM_RANGE_LABEL, DYN_SCAN_LABEL):
        if extra_strs[label] not in EXTRA_OPTIONS[label]:
            return f"{label_text(label)} must be selected from the dropdown list."
    if extra_strs[DYN_SCAN_LABEL] in ("2", "3") and extra_strs[DECREMENT_LABEL] not in DECREMENT_OPTIONS:
        return f"{label_text(DECREMENT_LABEL)} must be selected from the dropdown list."
    if int(extra_strs[PM_RANGE_LABEL]) - (int(extra_strs[DYN_SCAN_LABEL]) - 1) * int(extra_strs[DECREMENT_LABEL]) < int(PM_RANGE_OPTIONS[-1]):
        return f"The range cannot be set lower than {PM_RANGE_OPTIONS[-1]} dBm."
    return None


def validate_passfail(raw, where="Peak Test Criteria"):
    """Validate one range's Peak Test Criteria fields.

    `raw`: dict label -> (min_str, max_str). Returns (values, None) on success or
    (None, error_msg) on failure, where `values` is dict label -> (min_float, max_float).
    Every field must be a number, none may be negative, min must not exceed max,
    and depth or width can't be set without a wavelength range. `where` starts
    the error messages, such as "Peak Test Criteria, Range 2".
    """
    values = {}
    for label, (lo_s, hi_s) in raw.items():
        lo_s = lo_s.strip() or "0" if lo_s.strip() != "inf" else "0"
        hi_s = hi_s.strip() or "0" if hi_s.strip() != "inf" else "0"
        try:
            lo, hi = float(lo_s), float(hi_s)
        except ValueError:
            return None, f"{where}: All fields must be numbers."
        if lo < 0 or hi < 0:
            return None, f"{where}: Values must not be negative."
        if lo > 0 and hi == 0:
            hi = float("inf")
        if lo > hi:
            return None, f"{where}: {label_text(label)} min must not exceed max."
        values[label] = (lo, hi)
    # Depth and width are checked on the peak the wavelength range picks. With
    # no range (0 to 0) no peak is picked, so the test could only fail.
    wl_label, depth_label, width_label = PASSFAIL_LABELS
    if values[wl_label] == (0, 0) and (values[depth_label] != (0, 0) or values[width_label] != (0, 0)):
        return None, f"{where}: Depth and Width need a λ range."
    return values, None


def validation_error(msg, result_label, num_data, avg_time, saved, run_btn):
    result_label.config(text=f"Error: {msg}", foreground="red")
    saved["ok"] = False
    run_btn.config(state="disabled")
