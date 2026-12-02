from datetime import datetime
import time
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk
import logging

# Set Windows DPI awareness before the first Tk() window is created (import-time
# side effect). Must come before any tkinter window in the process.
import dpi_awareness  # noqa: F401

log = logging.getLogger(__name__)

from constants import APP_VERSION, TLS_SOURCES, DETECTOR, PEAK_BASE_OPTIONS, PEAK_BASE_DEFAULT
from shutdown import IDLE_SECONDS, IDLE_POLL_MS
from structs import Params, Options
from readout_tk import ReadoutSection
from config_helper import (
    FIELD_LABELS, DEFAULTS, SWEEP_SPEED_OPTIONS,
    MAX_RANGES, RANGE_LABELS, NO_VALUE, range_texts,
    EXTRA_LABELS, EXTRA_DEFAULTS, PADDING_LABEL, PM_RANGE_LABEL, DYN_SCAN_LABEL, DECREMENT_LABEL,
    CHANNEL_LABEL, CHANNEL_OPTIONS, CHANNEL_DEFAULT, channels_to_str, parse_channels, padding_nm,
    PASSFAIL_LABELS, PASSFAIL_KEYS, PASSFAIL_BOUNDS, PASSFAIL_DEFAULT, PASSFAIL_COLUMNS, passfail_col, label_text,
    PEAK_BASE_LABEL,
    preset_path, load_presets, save_preset, delete_preset, convert_csv_presets,
    section_header, make_extra_widgets, Dropdown,
    use_ui_font, ui_font,
    validate_inputs, validate_extras, validate_passfail, validation_error,
    LABEL_DIGIT_OPTIONS, LABEL_DIGIT_DEFAULT, LABEL_START_DEFAULT, validate_label, label_counter,
    build_label, validate_sublabel_name, SUBLABEL_NAME_DEFAULT,
    TIME_FORMAT, TIME_PLACEHOLDER,
)
from info_text import PASSFAIL_INFO, REFERENCE_INFO, PARAMETERS_INFO, AUTOSAVE_INFO



_last = {}  # persists raw field values within one execution

# Fixed on-screen position for the window at first launch (top-left x, y).
WINDOW_POS = (0, 0)

# The parameter fields' width, in characters: enough for "XXXX.XX" (Tk counts
# "0" widths, and a dot is narrower). A longer value scrolls in its field. The
# Parameters' and Peak Test Criteria's dropdowns get the same width.
ENTRY_WIDTH = 7
# Load Preset's dropdown fits the longest preset name, at least as wide as
# the other dropdowns and up to this many characters, so a long name can't
# widen the Parameters section. Manage Presets' dropdowns go up to
# PRESET_DIALOG_WIDTH, and its name field is as wide as they can get.
PRESET_MAX_WIDTH = 28
PRESET_DIALOG_WIDTH = 30
# The gap after each range column's fields.
RANGE_PADX = (0, 6)
# The label's and the sublabel's "Starting from" fields, in characters: room
# for the 8 digits a counter can have.
COUNTER_WIDTH = 8
SPEED_LABEL, STEP_LABEL = FIELD_LABELS[2], FIELD_LABELS[3]

# A checkbox's letter key (R, L, A, P) counts only after this many seconds with no
# press of that key. A held key repeats, and each repeat would toggle the box
# (L switches the real laser). Longer than Windows' default delay (~0.5 s)
# before a held key starts repeating.
KEY_QUIET_S = 1.0

# The Status section's box: STATUS_CHARS characters wide ("0" widths, so it
# scales with the font and the display scaling) and STATUS_LINES lines tall.
# The longest message takes 3 lines on Windows; the rest is room for later
# changes.
STATUS_CHARS = 40
STATUS_LINES = 6

# The color of a step size that Save adjusted: the field's text, and the
# "Adjusted" note next to it. The field gets it through its ttk style, while
# it's locked (disabled).
ADJUSTED_FG = "#cc7a00"
ADJUSTED_STYLE = "Adjusted.TEntry"

# How the Reference section shows the time of the sweep its data came from.
REF_TIME_FORMAT = "%Y-%m-%d %H:%M:%S"

# The indent of a line that sits under a checkbox, so it starts under the
# checkbox's text rather than its box.
CHECKBOX_TEXT_INDENT = 24

# The status messages this file shows. The checks' errors come from
# config_helper, and the Power Readout's messages from readout_tk. Each message
# has a fixed length, apart from an error it may include, and those come from a
# short, known set. So the Status box always holds them.
MSG_SAVED          = "Parameters saved. Review values, then click Run or press Enter."
MSG_UNLOCKED       = "Parameters unlocked. Edit and Save again; the reference has been cleared."
MSG_INPUTS_CHANGED = "Inputs changed — please Save again."
MSG_NO_CHANNEL     = "At least one channel must be selected."
MSG_BAD_BASE       = "{where}: " + PEAK_BASE_LABEL + " must be selected from the dropdown list."
MSG_PRESET_LOADED  = "Preset loaded and saved. Click Run or press Enter, or Change to edit."
MSG_PRESET_ERROR   = "Preset error: {error} Fix it, then Save."
MSG_PRESET_SAVED   = "Preset saved."
MSG_PRESET_DELETED = "Preset deleted."
MSG_PRESETS_OFF    = "Error: {error} Manage Presets is off until this is fixed."
MSG_RUNNING        = "Running..."
MSG_LABEL_NOTICE   = ("The new label from the graph window doesn't fit the prefix and counter, "
                      "so the counter wasn't updated. Check the label, then press Run.")

# Persists across get_inputs() calls (the window is recreated each loop):
#   ref_available — a sweep without a reference has finished since startup or
#                   the last Change, so "Use Reference" has data to use
#   ref_time      — when that sweep was Run, as the Reference section shows it
#                   (REF_TIME_FORMAT); None without data
#   reference     — current reference status (True/False)
#   label_n       — the label counter value the last Run used; None when its
#                   label had no number (or there was no label)
#   sub           — the last Run's sublabel: {"name", "prefix", "digits", "n",
#                   "text"}, where n is its counter (None with 0 digits); None
#                   when it had none
#   pos           — last window position (x, y); None until first close, then
#                   tracks wherever the user moved it
#   notice        — why the graph window's label edit wasn't carried over
#                   (see relabel); the next window shows it once
_state = {"ref_available": False, "ref_time": None, "reference": False, "label_n": None,
          "sub": None, "pos": None, "notice": None}


def mark_ref_available(sweep_time):
    """Mark the last sweep's data as usable for "Use Reference". main.py calls
    this once a sweep without a reference has finished, with that sweep's
    params.time (TIME_FORMAT), which the Reference section then shows. A
    cancelled or failed sweep never gets here, so it can't leave stale or
    empty data selectable."""
    _state["ref_available"] = True
    _state["ref_time"] = datetime.strptime(sweep_time, TIME_FORMAT).strftime(REF_TIME_FORMAT)


def advance_label():
    """Move the label and sublabel counters past the numbers the last Run
    used, so the window reopens on the next ones. main.py calls this once a
    sweep has finished; a cancelled or failed sweep never gets here, so its
    numbers are kept for the retry. Past the digit limit, the reopened window
    refuses to Run."""
    _move_counters(1)


def _move_counters(by):
    """Set the label and sublabel counters `by` past the numbers the last Run
    used: 1 for the next ones (advance_label), 0 for the same ones again
    (relabel's Retake). A counter the Run didn't have is left alone."""
    if _state["label_n"] is not None:
        _last["info"]["start"] = str(_state["label_n"] + by)
    sub = _state["sub"]
    if sub and sub["n"] is not None:
        _last["info"]["sub_start"] = str(sub["n"] + by)


def _counter_of(label):
    """The counter in `label`, a label changed in the graph window, when it
    keeps the last Run's prefix and number of digits; else None."""
    info = _last.get("info", {})
    return label_counter(label or "", info.get("prefix", ""), int(info.get("digits", "0")))


def _label_moved(label):
    """How far `label`, a label changed in the graph window, moved the last
    Run's label counter: +1 for SN05 changed to SN06. None when it doesn't
    keep the prefix and the number of digits, or there's no counter."""
    n = _counter_of(label)
    if n is None or _state["label_n"] is None:
        return None
    return n - _state["label_n"]


def relabel(run_label, label, retake=False):
    """Carry a label changed in the graph window over to the counter. main.py
    calls this once the window has closed, with the label Run gave the sweep,
    the one it ended with, and the window's Retake box (#194).

    With "Add Label/SN" off, a change is for that sweep only. A change that keeps
    the prefix and only changes the counter (the same number of digits) moves
    the counter on from it: SN05 changed to SN04 makes the next label SN05.
    The sublabel's counter moves by the same amount, so if SN05 went with
    T05, the next pair is SN05 and T05. Any other change is discarded. Then
    the next window shows why, and this returns that message, so main.py
    doesn't auto-run. Otherwise it returns None. A counter moved past the
    digit limit is refused at Run, as usual.

    With retake, the sweep is to be measured again, so the counters don't
    move on: the next label is the one the window ended with (SN05, or SN04
    after the change above), or the Run's when a change is discarded, and
    the sublabel goes with it.
    """
    info = _last.get("info", {})
    if not info.get("add_label"):
        return None
    step = 0 if retake else 1
    if retake:
        _move_counters(0)    # back on the Run's numbers (advance_label moved them on)
    if label == run_label:
        return None
    n = _counter_of(label)
    if n is not None:
        info["start"] = str(n + step)
        moved, sub = _label_moved(label), _state["sub"]
        if moved is not None and sub and sub["n"] is not None:
            info["sub_start"] = str(sub["n"] + moved + step)
        return None
    _state["notice"] = MSG_LABEL_NOTICE
    return _state["notice"]


def sublabel_for(label):
    """The sublabel that goes with `label`, a label changed in the graph
    window, as Params.sublabel: the last Run's, with its counter moved as far
    as the label's counter moved (SN05 changed to SN04 takes T05 to T04).
    The Run's own sublabel when the label's counter didn't move it, or when
    the move would take it below 0 or past its digit limit. None when the
    Run had no sublabel. display_plot calls this on every change."""
    sub = _state["sub"]
    if not sub:
        return None
    moved = _label_moved(label)
    if moved is None or sub["n"] is None:
        return sub["name"], sub["text"]
    n = sub["n"] + moved
    if not 0 <= n <= 10 ** sub["digits"] - 1:
        return sub["name"], sub["text"]
    return sub["name"], build_label(sub["prefix"], sub["digits"], n)


def preset_names(presets):
    """Preset names in the order the dropdowns show them: alphabetical, case-insensitive."""
    return sorted(presets, key=str.lower)


def _is_disabled(widget):
    """True if `widget` is a disabled Tk widget. False for anything stateless."""
    try:
        return str(widget.cget("state")) == "disabled"
    except (AttributeError, tk.TclError):
        return False


def _fixed_text_box(parent, chars, lines, name, **label_options):
    """A label that holds `lines` lines of text in a box at least `chars`
    characters wide ("0" widths), so no message ever resizes the window
    (#145, #154). Returns (box, label): place the box; it can stretch wider
    with its grid column, and the label wraps its text at the box's width.

    A ttk label has no height in lines, so the box is a ttk frame of that
    size, and the label fills it. Its text can't resize the box, so a new
    wraplength can't set off another <Configure>.
    """
    font = tkfont.nametofont("TkDefaultFont")
    box = ttk.Frame(parent, width=chars * font.measure("0"),
                    height=lines * font.metrics("linespace"))
    label = ttk.Label(box, name=name, text="", justify="left", anchor="nw", padding=0,
                      **label_options)
    label.place(x=0, y=0, relwidth=1, relheight=1)
    label.bind("<Configure>", lambda e: label.config(wraplength=e.width))
    return box, label


def _takes_text(widget):
    """True if `widget` is a field that takes typing: an Entry in state
    "normal". A locked (disabled) field doesn't, and neither does a dropdown,
    a readonly Combobox, which is an Entry too."""
    try:
        return isinstance(widget, tk.Entry) and str(widget.cget("state")) == "normal"
    except tk.TclError:
        return False


def _set_tab_order(widgets):
    """Make Tab visit `widgets`, siblings in one frame, in this order (#136).

    Tk's Tab goes through a frame's widgets in their stacking order, not by
    where they sit on screen. That order is the order they were created in,
    until a widget is raised: raising each one just above the one before it
    puts them in this order. Nothing moves on screen, since grid cells don't
    overlap. Shift+Tab goes back the same way.
    """
    for prev, widget in zip(widgets, widgets[1:]):
        widget.lift(prev)


def _bind_checkbox_key(root, letter, checkbox):
    """Let `letter` (either case) click `checkbox` anywhere in root's window.

    A key typed into a field reaches root's bindings too, so the letter is left
    to fields that take text. Locked (disabled) fields and dropdowns don't, so
    it works there. invoke() does nothing while the checkbox is disabled.
    Holding the key clicks once: its repeats keep restarting the KEY_QUIET_S
    wait.
    """
    last = {"t": float("-inf")}

    def on_key(event):
        if _takes_text(event.widget):
            return
        now, prev = time.monotonic(), last["t"]
        last["t"] = now
        if now - prev < KEY_QUIET_S:
            return
        checkbox.invoke()

    root.bind(f"<KeyPress-{letter.lower()}>", on_key)
    root.bind(f"<KeyPress-{letter.upper()}>", on_key)   # Shift or Caps Lock


def get_inputs(readout=None, auto_run=False, source=None):
    # Returns (params, options) after Run: the sweep's Params, and the Options
    # that only change what the app does (autosave, the peak info reminder).
    # (None, None) when the window closes without Run.
    # readout: the session's readout.PowerReadout, shown live in its own section
    # for as long as this window is up (stopped before Run tears it down). Not
    # started for a Repeat's auto-Run, unless that Run is refused. None runs the
    # window without a readout, e.g. a UI test with no instruments.
    # auto_run: re-run the previous sweep without manual interaction (set by the
    # plot window's Repeat button). It is a control flag only — never stored on
    # Params, which holds run parameters exclusively.
    # source: the laser chosen at startup (a TLS_SOURCES key). Its spec sets the
    # wavelength and power limits, and the name is recorded on Params. Defaults
    # to the first entry so the __main__ UI test below runs without main.py.
    source      = source or next(iter(TLS_SOURCES))
    source_spec = TLS_SOURCES[source]
    # The app never sets an external laser's power, so its TLS Power starts blank.
    field_defaults = DEFAULTS[:4] + [""] if source_spec["external"] else DEFAULTS
    # A fresh window's fields: Range 1's λ Start and λ Stop from the defaults,
    # the other ranges blank (unused), and the shared fields' defaults.
    default_fields = {label: range_texts(text) for label, text in zip(RANGE_LABELS, field_defaults)}
    default_fields.update(zip(FIELD_LABELS[2:], field_defaults[2:]))

    preset_file = preset_path(source)
    # The first window for a source moves its old CSV presets into the TOML
    # file. If that fails, or the file can't be loaded below, Manage Presets
    # stays off (see set_locked), so the app never writes over a file it
    # couldn't read.
    preset_error = convert_csv_presets(preset_file)

    params = Params(version=APP_VERSION)
    params.reference = _state["reference"]
    params.source    = source
    params.detector  = DETECTOR
    options = Options()   # filled at Run
    saved = {"ok": False}
    ran = {"ok": False}
    # The readout section (readout_tk.ReadoutSection), built with the widgets
    # below. Root teardown (Run/Close) stops it first, so its pending `after`
    # tick can't fire against destroyed widgets ("invalid command name ...").
    readout_section = None
    # Pending id of the idle-timeout poll below, so root teardown (Run/Close) can cancel it for the same reason. Without this the poll survives destroy() on Windows and fires against the deleted callback ("invalid command name
    # ..._check_idle"); the exact route has not been pinned down, so the
    # winfo_exists() guard in _check_idle stays as a second line of defence.
    _idle_job = {"id": None}

    def _cancel_idle():
        if _idle_job["id"]:
            root.after_cancel(_idle_job["id"])
            _idle_job["id"] = None

    def _pin_padding():
        """External source: padding stays 0 and its dropdown stays disabled.

        The user enters exactly the range they set on the laser, so nothing is
        added on either side. Called after build, at the end of every
        lock/unlock (unlocking re-enables the extras) and after a preset loads
        (presets carry their own padding). No-op for an app-controlled laser.
        """
        if not source_spec["external"]:
            return
        if extra_vars[PADDING_LABEL].get() != "0":   # skip a no-change write (it would trace)
            extra_vars[PADDING_LABEL].set("0")
        extra_menus[PADDING_LABEL].config(state="disabled")

    def set_locked(locked):
        """Lock/unlock the parameter fields and toggle Save/Change/Run accordingly."""
        field_state = "disabled" if locked else "normal"
        preset_menu.config(state=field_state)
        for w in entry_widgets:
            w.config(state=field_state)
        for w in passfail_widgets:
            w.config(state=field_state)
        for cb in channel_checks:
            cb.config(state=field_state)
        for label in EXTRA_LABELS:
            if label != DECREMENT_LABEL:   # Decrement follows Dynamic Range Scans, below
                extra_menus[label].config(state=field_state)
        if locked:
            extra_menus[DECREMENT_LABEL].config(state="disabled")
        else:
            dec_state = "normal" if extra_vars[DYN_SCAN_LABEL].get() in ("2", "3") else "disabled"
            extra_menus[DECREMENT_LABEL].config(state=dec_state)
        save_btn.config(state="disabled" if locked else "normal")
        change_btn.config(state="normal" if locked else "disabled")
        preset_save_btn.config(state="normal" if locked and not preset_error else "disabled")
        run_btn.config(state="normal" if locked else "disabled")
        if not locked:
            step_note.config(text="")   # it's about the value Save locked in
        _pin_padding()
        # The Power Readout's λ field follows the saved Parameters only, so it
        # opens for editing while they're unlocked (saved["ok"] is already
        # False here). Save locks them again and then calls sweep_saved
        # (on_save).
        if readout_section and not locked:
            readout_section.params_unlocked()

    def on_save():
        """Check every field and, if they all pass, lock them for Run. Returns
        None, or the error it shows (without the "Error: " in front)."""
        def fail(error):
            validation_error(error, result_label, num_data, avg_time, saved, run_btn)
            return error

        extra_strs = {label: extra_vars[label].get() for label in EXTRA_LABELS}
        error = validate_extras(extra_strs)
        if error:
            return fail(error)

        padding = padding_nm(extra_strs[PADDING_LABEL])

        texts = field_texts()
        values, error = validate_inputs(*(texts[label] for label in RANGE_LABELS),
                                        [texts[label] for label in FIELD_LABELS[2:]],
                                        num_data, avg_time, duration, padding, source_spec)
        if error:
            return fail(error)
        n_ranges = len(values['wl_start'])

        pm_range  = int(extra_strs[PM_RANGE_LABEL])
        dyn_scans = int(extra_strs[DYN_SCAN_LABEL])
        # Decrement is unused (and may be unvalidated) when only one scan runs.
        decrement = int(extra_strs[DECREMENT_LABEL]) if dyn_scans in (2, 3) else int(EXTRA_DEFAULTS[DECREMENT_LABEL])

        channels = tuple(ch for ch in CHANNEL_OPTIONS if channel_vars[ch].get())
        if not channels:
            return fail(MSG_NO_CHANNEL)

        # The used ranges' criteria columns. An unused range's are ignored.
        pf_values = []   # one {label: (min, max)} per used range
        for r in range(n_ranges):
            where = f"Peak Test Criteria, Range {r + 1}"
            pf_raw = {label: (cols[r][0].get(), cols[r][1].get())
                      for label, cols in passfail_entries.items()}
            pf_range, error = validate_passfail(pf_raw, where)
            if error:
                return fail(error)
            # The dropdown offers only valid options, but a preset file can hold any text.
            if base_vars[r].get() not in PEAK_BASE_OPTIONS:
                return fail(MSG_BAD_BASE.format(where=where))
            pf_values.append(pf_range)

        params.wl_start   = values['wl_start']
        params.wl_stop    = values['wl_stop']
        params.speed      = values['speed']
        params.step_pm    = values['step_pm']
        params.tls_dbm    = values['tls_dbm']
        params.at_us      = values['at_us']
        params.num_data   = values['num_data']

        params.pm_range   = pm_range
        params.dyn_scans  = dyn_scans
        params.decrement  = decrement
        params.channel    = channels

        # One (min, max) pair per range for each criterion.
        for label, name in PASSFAIL_KEYS.items():
            setattr(params, name, [pf_range[label] for pf_range in pf_values])
        params.crit_base  = [base_vars[r].get() for r in range(n_ranges)]

        params.padding    = padding
        # TODO #95
        params.name       = "unknown" if preset_var.get() == "none" else preset_var.get()

        # An adjusted step size shows in orange, with "Adjusted" next to it
        # until the fields unlock (set_locked).
        entered_step = float(step_entry.get() or 0)
        if params.step_pm != entered_step:
            step_entry.delete(0, tk.END)
            step_entry.insert(0, f"{params.step_pm:.4f}")
            step_entry.config(style=ADJUSTED_STYLE)
            step_note.config(text="Adjusted")
        else:
            # Clear any orange left over from a previous adjustment.
            step_entry.config(style="TEntry")

        # Blank fields become 0 and a 0 max becomes inf, so show what was actually saved.
        for r, pf_range in enumerate(pf_values):
            for label, cols in passfail_entries.items():
                for entry, val in zip(cols[r], pf_range[label]):
                    text = f"{val:g}"
                    if entry.get() != text:
                        entry.delete(0, tk.END)
                        entry.insert(0, text)

        result_label.config(text=MSG_SAVED, foreground="blue")

        saved["ok"] = True
        set_locked(True)
        # Take the keyboard focus away from whichever field had it (Enter does
        # nothing in a field that takes text), so Enter now starts Run.
        root.focus_set()
        # The Power Readout's λ can follow Range 1's λ Start - λ Padding, while
        # the readout is on.
        if readout_section:
            readout_section.sweep_saved()
        return None

    # Set while set_preset_name() writes a name, so on_preset_change leaves
    # the fields alone instead of reloading them (or resetting them to defaults).
    _keep_fields = {"on": False}

    def set_preset_name(name):
        """Show `name` as the preset but keep every field value as it is."""
        _keep_fields["on"] = True
        try:
            preset_var.set(name)
        finally:
            _keep_fields["on"] = False
        params.name = "unknown" if name == "none" else name

    def clear_preset_name():
        """Show "none" as the preset but keep every field value as it is.

        Used once the values may no longer match the preset (Change, a preset
        that failed Save, or the loaded preset being deleted), so a Run never
        reports edited values under the preset's name.
        """
        set_preset_name("none")

    def on_change_params():
        # Re-open the parameter fields for editing; require a fresh Save before Run.
        saved["ok"] = False
        set_locked(False)
        clear_preset_name()
        # Changing parameters invalidates any reference taken against them, and
        # resets the reference section to its pre-first-run state.
        _state["reference"] = False
        _state["ref_available"] = False
        _state["ref_time"] = None
        params.reference = False
        update_ref_ui()
        result_label.config(text=MSG_UNLOCKED, foreground="red")

    def on_entry_change(*args):
        # Enter doesn't modify the field, so it leaves the saved state alone.
        # (Called from bind with an event, from trace_add with 3 args, and
        # directly with none.)
        event = args[0] if args else None
        if getattr(event, "keysym", "") in ("Return", "KP_Enter"):
            return
        # A disabled Entry keeps focus and still receives <Key> events (it just
        # won't insert the character), so keys pressed while locked would
        # otherwise look like an edit and unlock the saved state.
        if _is_disabled(getattr(event, "widget", None)):
            return
        # Invalidate save whenever any field is edited
        if saved["ok"]:
            saved["ok"] = False
            set_locked(False)
            result_label.config(text=MSG_INPUTS_CHANGED, foreground="red")

    def on_preset_change(*_):
        if _keep_fields["on"]:
            return
        name = preset_var.get()
        if name == "none":
            # Selecting "none" resets every field back to its default.
            vals = dict(default_fields)
            vals.update(EXTRA_DEFAULTS)
            vals[CHANNEL_LABEL] = CHANNEL_DEFAULT
            for col in PASSFAIL_COLUMNS:
                vals[col] = range_texts(PASSFAIL_DEFAULT, PASSFAIL_DEFAULT)
            vals[PEAK_BASE_LABEL] = range_texts(PEAK_BASE_DEFAULT, PEAK_BASE_DEFAULT)
            for var in num_data + duration:
                var.set(NO_VALUE)
            avg_time.set("0")
        elif name in presets:
            vals = presets[name]
        else:
            return
        for label in RANGE_LABELS:
            for entry, text in zip(range_entries[label], vals[label]):
                entry.delete(0, tk.END)
                entry.insert(0, text)
        for label, field in shared_fields.items():
            if isinstance(field, tk.StringVar):
                field.set(vals[label])
            else:
                field.delete(0, tk.END)
                field.insert(0, vals[label])
        for label in EXTRA_LABELS:
            extra_vars[label].set(vals[label])
        _pin_padding()
        preset_channels = parse_channels(vals[CHANNEL_LABEL])
        for ch in CHANNEL_OPTIONS:
            channel_vars[ch].set(1 if ch in preset_channels else 0)
        for label, cols in passfail_entries.items():
            for r, (mn, mx) in enumerate(cols):
                for entry, bound in ((mn, "min"), (mx, "max")):
                    entry.delete(0, tk.END)
                    entry.insert(0, vals[passfail_col(label, bound)][r])
        for var, base in zip(base_vars, vals[PEAK_BASE_LABEL]):
            var.set(base)
        on_entry_change()
        if name == "none":
            return
        # A preset goes straight to the Saved (locked) state, so its values
        # can't be edited and then run under its name; Change clears the name.
        # The messages leave the name out: the Load Preset dropdown shows it.
        error = on_save()
        if error is None:
            result_label.config(text=MSG_PRESET_LOADED, foreground="blue")
        else:
            # Invalid preset: keep its values in the fields for the fix, but
            # drop the name so the fixed-up values aren't saved under it.
            clear_preset_name()
            result_label.config(text=MSG_PRESET_ERROR.format(error=error), foreground="red")

    def on_run():
        if not saved["ok"]:
            return
        # More Info is checked here, not in Save: its fields never lock, so a
        # label fix doesn't need Change (which would clear the reference).
        label, label_n, sub = None, None, None
        if add_label_var.get():
            label, label_n, error = validate_label(prefix_var.get(), digits_var.get(), start_var.get())
            if error:
                result_label.config(text=f"Error: {error}", foreground="red")
                return
            # The sublabel goes only with a label.
            if add_sub_var.get():
                text, sub_n, error = validate_label(sub_prefix_var.get(), sub_digits_var.get(),
                                                    sub_start_var.get(), what="Sublabel")
                error = validate_sublabel_name(sub_name_var.get()) or error
                if error:
                    result_label.config(text=f"Error: {error}", foreground="red")
                    return
                sub = {"name": sub_name_var.get().strip(), "prefix": sub_prefix_var.get(),
                       "digits": int(sub_digits_var.get()), "n": sub_n, "text": text}
        params.label = label
        params.sublabel = (sub["name"], sub["text"]) if sub else None
        options.autosave_raw     = bool(autosave_raw_var.get())
        options.remind_save_peak = bool(remind_save_peak_var.get())

        # Stamped at Run, not Save, so the time (and the auto-save filename)
        # matches the sweep even if the window sat saved for a while.
        now = datetime.now()
        params.time = now.strftime(TIME_FORMAT)
        params.date = now.strftime("%m/%d/%Y")

        # The counter moves on only once the sweep finishes (main.py calls
        # advance_label()), so a cancelled or failed sweep keeps its number.
        if label_n is not None:
            digits = int(digits_var.get())
            if label_n == 10 ** digits - 1:
                log.warning("Label %s is the last one for %d digits.", label, digits)
        if sub and sub["n"] is not None and sub["n"] == 10 ** sub["digits"] - 1:
            log.warning("Sublabel %s is the last one for %d digits.", sub["text"], sub["digits"])
        _state["label_n"] = label_n
        _state["sub"] = sub
        _last["info"] = {"add_label": add_label_var.get(), "prefix": prefix_var.get(),
                         "digits": digits_var.get(), "start": start_var.get(),
                         "add_sub": add_sub_var.get(), "sub_name": sub_name_var.get(),
                         "sub_prefix": sub_prefix_var.get(), "sub_digits": sub_digits_var.get(),
                         "sub_start": sub_start_var.get(),
                         "autosave_raw": autosave_raw_var.get(),
                         "remind_save_peak": remind_save_peak_var.get()}

        _last["fields"] = field_texts()
        _last["preset"] = preset_var.get()
        _last["extras"] = {label: extra_vars[label].get() for label in EXTRA_LABELS}
        _last["channels"] = channels_to_str(ch for ch in CHANNEL_OPTIONS if channel_vars[ch].get())
        _last["passfail"] = {label: [(mn.get(), mx.get()) for mn, mx in cols]
                             for label, cols in passfail_entries.items()}
        _last["peak_base"] = [var.get() for var in base_vars]

        ran["ok"] = True
        _state["pos"] = (root.winfo_x(), root.winfo_y())
        log.info("params: %s", params)
        log.info("options: %s", options)
        # Stop the readout (and its tick) first, so no `after` callback fires
        # after root.destroy(), and the meter is free before the sweep arms it.
        if readout_section:
            readout_section.stop()
        _cancel_idle()
        result_label.config(text=MSG_RUNNING, foreground="black")
        root.after(200, root.destroy)

    def on_save_preset():
        # Only reachable once parameters have passed Save's checks.
        if not saved["ok"]:
            return
        # Snapshot the current (validated) field values, keyed by field label.
        preset_vals = field_texts()
        for label in EXTRA_LABELS:
            preset_vals[label] = extra_vars[label].get()
        preset_vals[CHANNEL_LABEL] = channels_to_str(ch for ch in CHANNEL_OPTIONS if channel_vars[ch].get())
        for label, cols in passfail_entries.items():
            preset_vals[passfail_col(label, "min")] = [mn.get() for mn, _ in cols]
            preset_vals[passfail_col(label, "max")] = [mx.get() for _, mx in cols]
        preset_vals[PEAK_BASE_LABEL] = [var.get() for var in base_vars]

        existing, error = load_presets(preset_file)
        if error:
            result_label.config(text=f"Error: {error}", foreground="red")
            return
        names = preset_names(existing)

        top = tk.Toplevel(root)
        top.title("Manage Presets")
        top.resizable(False, False)
        top.transient(root)
        top.grab_set()
        # Everything sits on a ttk frame that fills the dialog, so the
        # window's own (Tk) background never shows.
        dlg = ttk.Frame(top)
        dlg.pack(fill="both", expand=True)

        mode = tk.StringVar(value="replace" if names else "new")

        ttk.Radiobutton(dlg, text="Replace a preset", variable=mode, value="replace",
                        state="normal" if names else "disabled").grid(row=0, column=0, sticky="w", padx=10, pady=(10, 0))
        replace_var = tk.StringVar(value=names[0] if names else "")
        replace_menu = Dropdown(dlg, replace_var, names or [""], max_width=PRESET_DIALOG_WIDTH)
        replace_menu.grid(row=1, column=0, sticky="w", padx=34, pady=(0, 4))

        # Its two lines are left-aligned: ttk's default (Tk 8.6's ttk radio
        # button has no justify option).
        ttk.Radiobutton(dlg, text="Create a new preset — enter a name\n(overwrites any existing preset of the same name)",
                        variable=mode, value="new").grid(row=2, column=0, sticky="w", padx=10, pady=(6, 0))
        new_var = tk.StringVar()
        new_entry = ttk.Entry(dlg, textvariable=new_var, width=PRESET_DIALOG_WIDTH + 2)
        new_entry.grid(row=3, column=0, sticky="w", padx=34, pady=(0, 4))

        ttk.Radiobutton(dlg, text="Delete a preset", variable=mode, value="delete",
                        state="normal" if names else "disabled").grid(row=4, column=0, sticky="w", padx=10, pady=(6, 0))
        delete_var = tk.StringVar(value=names[0] if names else "")
        delete_menu = Dropdown(dlg, delete_var, names or [""], max_width=PRESET_DIALOG_WIDTH)
        delete_menu.grid(row=5, column=0, sticky="w", padx=34, pady=(0, 4))

        # A fixed box, two lines tall and as wide as the dialog, so a message
        # never resizes it. Every message here fits on one line.
        msg_box, msg = _fixed_text_box(dlg, 1, 2, "message", foreground="red")
        msg_box.grid(row=6, column=0, padx=10, sticky="ew")

        def sync_mode(*_):
            replace_menu.config(state="normal" if (mode.get() == "replace" and names) else "disabled")
            new_entry.config(state="normal" if mode.get() == "new" else "disabled")
            delete_menu.config(state="normal" if (mode.get() == "delete" and names) else "disabled")

        mode.trace_add("write", sync_mode)
        sync_mode()

        def remove_from_main_menu(name):
            presets.pop(name, None)   # keep the in-memory copy in sync with disk
            refresh_preset_menu()
            if preset_var.get() == name:
                clear_preset_name()

        def do_action():
            if mode.get() == "delete":
                name = delete_var.get().strip()
                if not name:
                    msg.config(text="No preset selected to delete.")
                    return
                error = delete_preset(preset_file, name)
                if error:
                    msg.config(text=error)
                    return
                remove_from_main_menu(name)
                top.destroy()
                result_label.config(text=MSG_PRESET_DELETED, foreground="black")
                return

            if mode.get() == "replace":
                name = replace_var.get().strip()
                if not name:
                    msg.config(text="No existing preset to replace.")
                    return
            else:
                name = new_var.get().strip()
                if not name:
                    msg.config(text="Please enter a name.")
                    return

            error = save_preset(preset_file, name, preset_vals)
            if error:
                msg.config(text=error)
                return

            # Keep the in-memory copy in sync so it can be loaded without a rebuild.
            presets[name] = dict(preset_vals)

            # Surface a freshly added name in the main preset dropdown too, at its
            # alphabetical position.
            if name not in names:
                refresh_preset_menu()
            # The on-screen values are now exactly this preset, so show its name
            # (and run under it) without reloading the fields.
            set_preset_name(name)
            top.destroy()
            result_label.config(text=MSG_PRESET_SAVED, foreground="black")

        btn_frame = ttk.Frame(dlg)
        btn_frame.grid(row=7, column=0, pady=10)
        ttk.Button(btn_frame, text="Save/Delete", command=do_action, width=12).pack(side="left", padx=5)
        ttk.Button(btn_frame, text="Cancel (Esc)", command=top.destroy, width=12).pack(side="left", padx=5)
        top.bind("<Escape>", lambda _e: top.destroy())

        new_entry.focus_set()

    def update_ref_ui():
        # Also syncs the check mark, since Change turns the reference off.
        # With data, "(measured: <time>)" follows the state on the same line:
        # the time its sweep was Run.
        ref_var.set(1 if _state["reference"] else 0)
        if _state["reference"]:
            status_value.config(text="In Use", foreground="red")
            # A reference in use can always be turned off.
            ref_check.config(state="normal")
        elif _state["ref_available"]:
            status_value.config(text="Data Ready", foreground="blue")
            ref_check.config(state="normal")
        else:
            status_value.config(text="No Data", foreground="black")
            ref_check.config(state="disabled")
        ref_time_value.config(text=f" (measured: {_state['ref_time']})" if _state["ref_time"] else "")

    def on_toggle_ref():
        _state["reference"] = bool(ref_var.get())
        params.reference = _state["reference"]
        update_ref_ui()

    def show_status(text, color):
        """Show a message in the Status section. The Power Readout section
        shows its messages through this."""
        result_label.config(text=text, foreground=color)

    root = tk.Tk()
    use_ui_font(root)   # constants.CONFIG_WINDOW_FONT; None keeps the system font
    root.title("Test Configuration")
    root.resizable(False, False)

    # Exceptions raised inside Tk callbacks (after/event/command handlers) don't
    # propagate out through mainloop(), so main.py's try/except never sees them.
    # Route them through our logger instead of Tk's default stderr-only print.
    def _log_tk_exception(exc, val, tb):
        log.error("Tkinter callback error", exc_info=(exc, val, tb))

    root.report_callback_exception = _log_tk_exception

    # Place the window at its fixed start position, or wherever the user last
    # left it. "+x+y" sets position only, leaving the auto-computed size alone.
    start_x, start_y = _state["pos"] or WINDOW_POS
    root.geometry(f"+{start_x}+{start_y}")

    def on_close():
        # Remember where the user left the window before closing.
        _state["pos"] = (root.winfo_x(), root.winfo_y())
        # Stop the readout tick before destroying the widgets it updates.
        if readout_section:
            readout_section.stop()
        _cancel_idle()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)

    # ---- The window's three columns ----------------------------------------
    # Each column is a frame of its own, at the top of the window, so one
    # column's height never stretches another's rows: the Parameters section
    # (`frame`); Label & Save, Reference, Instruments and Status; then Peak
    # Test Criteria and the Power Readout. Every section in the second and
    # third columns has its own frame, too. Created in this order, so Tab
    # moves through the columns from left to right.
    body = ttk.Frame(root, padding=(20, 15))
    body.pack()
    frame = ttk.Frame(body)
    frame.grid(row=0, column=0, sticky="n")
    mid_col = ttk.Frame(body)
    mid_col.grid(row=0, column=1, sticky="n", padx=(40, 0))
    right_col = ttk.Frame(body)
    right_col.grid(row=0, column=2, sticky="n", padx=(40, 0))

    # ---- The Parameters section's grid rows --------------------------------
    SOURCE_ROW   = 2                     # read-only: the laser chosen at startup
    DETECTOR_ROW = SOURCE_ROW + 1        # read-only: the power meter
    FIELDS_START = DETECTOR_ROW + 1      # preset at FIELDS_START, channel next, fields after
    CHANNEL_ROW  = FIELDS_START + 1      # channel checkboxes sit below Load Preset
    RANGES_ROW   = CHANNEL_ROW + 1       # "Range 1" .. "Range 4" over the range columns
    # The fields and the extra dropdowns, one row each in this order: λ Padding
    # right after λ Stop, and the other extras after TLS Power.
    PARAM_ORDER  = (FIELD_LABELS[:2] + [PADDING_LABEL] + FIELD_LABELS[2:]
                    + [label for label in EXTRA_LABELS if label != PADDING_LABEL])
    PARAM_ROWS   = {label: RANGES_ROW + 1 + j for j, label in enumerate(PARAM_ORDER)}
    LOGCOUNT_ROW = RANGES_ROW + 1 + len(PARAM_ORDER)
    AVGTIME_ROW  = LOGCOUNT_ROW + 1
    DURATION_ROW = AVGTIME_ROW + 1
    SAVEBTN_ROW  = DURATION_ROW + 1
    # Columns: the labels, then one per range (column 1 + r for range r). λ
    # Start, λ Stop, Log Count and Duration have a value per range; every other
    # field sits in Range 1's column and spans the rest. Step Size spans only
    # Range 1's: its "Adjusted" note takes the rest.
    COLS = 1 + MAX_RANGES

    # ---- Set Parameters --------------------------------------------------
    section_header(frame, "Parameters", 0, info=PARAMETERS_INFO, span=COLS)

    # Laser source: chosen in the console at startup and fixed for the session,
    # so this is display only. The range is shown because it is what Save
    # enforces on the wavelength fields.
    source_text = f"{source}  ({source_spec['wl_min']}-{source_spec['wl_max']} nm)"
    if source_spec["external"]:
        source_text += ", external"
    ttk.Label(frame, text="Source", anchor="e").grid(row=SOURCE_ROW, column=0, pady=4, padx=(0, 8), sticky="e")
    ttk.Label(frame, text=source_text, anchor="w").grid(row=SOURCE_ROW, column=1, columnspan=MAX_RANGES, pady=4, sticky="w")
    # The power meter: the same with every source, so display only too.
    ttk.Label(frame, text="Detector", anchor="e").grid(row=DETECTOR_ROW, column=0, pady=4, padx=(0, 8), sticky="e")
    ttk.Label(frame, text=DETECTOR, anchor="w").grid(row=DETECTOR_ROW, column=1, columnspan=MAX_RANGES, pady=4, sticky="w")

    presets, load_error = load_presets(preset_file)
    preset_error = preset_error or load_error
    # Sorted for display only; the preset file keeps its own order.
    preset_options = ["none"] + preset_names(presets)
    preset_var = tk.StringVar(value=_last.get("preset", "none"))
    ttk.Label(frame, text="Load Preset", anchor="e").grid(row=FIELDS_START, column=0, pady=4, padx=(0, 8), sticky="e")
    preset_menu = Dropdown(frame, preset_var, preset_options,
                           min_width=ENTRY_WIDTH, max_width=PRESET_MAX_WIDTH)
    preset_menu.grid(row=FIELDS_START, column=1, columnspan=MAX_RANGES, pady=4, sticky="w")
    preset_var.trace_add("write", on_preset_change)

    def refresh_preset_menu():
        """Show the in-memory presets (Manage Presets changes them) in the dropdown."""
        preset_menu.set_values(["none"] + preset_names(presets))

    # Channel checkboxes (1–4). Default to channel 1; at least one is required.
    init_channels = parse_channels(_last.get("channels", CHANNEL_DEFAULT))
    channel_vars = {ch: tk.IntVar(value=1 if ch in init_channels else 0) for ch in CHANNEL_OPTIONS}
    ttk.Label(frame, text=CHANNEL_LABEL, anchor="e").grid(row=CHANNEL_ROW, column=0, pady=4, padx=(0, 8), sticky="e")
    channel_frame = ttk.Frame(frame)
    channel_frame.grid(row=CHANNEL_ROW, column=1, columnspan=MAX_RANGES, pady=4, sticky="w")
    channel_checks = []
    for ch in CHANNEL_OPTIONS:
        cb = ttk.Checkbutton(channel_frame, text=str(ch), variable=channel_vars[ch], command=on_entry_change)
        cb.pack(side="left")
        channel_checks.append(cb)

    # The range columns' headers. An unused range leaves its λ Start and λ
    # Stop blank; the used ranges come first.
    for r in range(MAX_RANGES):
        ttk.Label(frame, text=f"Range {r + 1}").grid(row=RANGES_ROW, column=1 + r, padx=RANGE_PADX)

    init_fields = _last.get("fields", default_fields)
    range_entries = {label: [] for label in RANGE_LABELS}   # label -> an Entry per range
    shared_fields = {}      # Sweep Speed's StringVar, Step Size's and TLS Power's Entry
    param_widgets = {}      # label -> the widget of each field outside the range columns
    entry_widgets = []      # flat list for lock/unlock
    for label in FIELD_LABELS:
        row = PARAM_ROWS[label]
        ttk.Label(frame, text=label_text(label), anchor="e").grid(row=row, column=0, pady=4, padx=(0, 8), sticky="e")
        if label in RANGE_LABELS:
            for r, text in enumerate(init_fields[label]):
                e = ttk.Entry(frame, width=ENTRY_WIDTH)
                e.insert(0, text)
                e.grid(row=row, column=1 + r, pady=4, padx=RANGE_PADX, sticky="w")
                e.bind("<Key>", on_entry_change)
                range_entries[label].append(e)
                entry_widgets.append(e)
        elif label == SPEED_LABEL:  # dropdown
            default = init_fields[label]
            sv = tk.StringVar(value=default if default in SWEEP_SPEED_OPTIONS else SWEEP_SPEED_OPTIONS[0])
            menu = Dropdown(frame, sv, SWEEP_SPEED_OPTIONS, width=ENTRY_WIDTH)
            menu.grid(row=row, column=1, columnspan=MAX_RANGES, pady=4, sticky="w")
            sv.trace_add("write", on_entry_change)
            shared_fields[label] = sv
            param_widgets[label] = menu
            entry_widgets.append(menu)
        else:
            e = ttk.Entry(frame, width=ENTRY_WIDTH)
            e.insert(0, init_fields[label])
            span = 1 if label == STEP_LABEL else MAX_RANGES
            e.grid(row=row, column=1, columnspan=span, pady=4, padx=RANGE_PADX, sticky="w")
            e.bind("<Key>", on_entry_change)
            shared_fields[label] = e
            param_widgets[label] = e
            entry_widgets.append(e)
    step_entry = shared_fields[STEP_LABEL]
    # "Adjusted" while Save's adjusted step size is locked in (on_save, set_locked).
    # It starts at Range 2's column, which with the ones after it is far wider
    # than the note, so the note never widens a column.
    step_note = ttk.Label(frame, text="", foreground=ADJUSTED_FG)
    step_note.grid(row=PARAM_ROWS[STEP_LABEL], column=2, columnspan=MAX_RANGES - 1, pady=4, sticky="w")

    def field_texts():
        """Every field's text, the way a preset holds it: for λ Start and λ
        Stop, a list of the range columns' texts."""
        texts = {label: [e.get() for e in range_entries[label]] for label in RANGE_LABELS}
        texts.update({label: field.get() for label, field in shared_fields.items()})
        return texts

    # The orange of an adjusted step size: only while it's locked in (disabled).
    ttk.Style(root).map(ADJUSTED_STYLE, foreground=[("disabled", ADJUSTED_FG)])

    init_extras = _last.get("extras", EXTRA_DEFAULTS)
    if source_spec["external"]:
        # Seed 0 here so _pin_padding() below finds nothing to change: a write
        # during build would fire on_entry_change before result_label exists.
        init_extras = {**init_extras, PADDING_LABEL: "0"}
    extra_vars, extra_menus = make_extra_widgets(frame, PARAM_ROWS, init_extras, on_entry_change,
                                                 span=MAX_RANGES, width=ENTRY_WIDTH)
    _pin_padding()
    param_widgets.update(extra_menus)
    # Tab goes down each range's λ Start and λ Stop before the next range, then
    # down the column in screen order: λ Padding, Sweep Speed, and so on.
    _set_tab_order([range_entries[label][r] for r in range(MAX_RANGES) for label in RANGE_LABELS]
                   + [param_widgets[label] for label in PARAM_ORDER[2:]])

    # Save fills these in: Log Count and Duration per range (NO_VALUE for an
    # unused one), Averaging Time for all.
    num_data = [tk.StringVar(value=NO_VALUE) for _ in range(MAX_RANGES)]
    avg_time = tk.StringVar(value="0")
    duration = [tk.StringVar(value=NO_VALUE) for _ in range(MAX_RANGES)]

    ttk.Label(frame, text="Log Count / Sweep", anchor="e").grid(row=LOGCOUNT_ROW, column=0, sticky="e", pady=4, padx=(0, 8))
    for r, var in enumerate(num_data):
        ttk.Label(frame, textvariable=var, anchor="w").grid(row=LOGCOUNT_ROW, column=1 + r, sticky="w", pady=4, padx=RANGE_PADX)

    ttk.Label(frame, text="Averaging Time (μs)", anchor="e").grid(row=AVGTIME_ROW, column=0, sticky="e", pady=4, padx=(0, 8))
    ttk.Label(frame, textvariable=avg_time, anchor="w").grid(row=AVGTIME_ROW, column=1, columnspan=MAX_RANGES, sticky="w", pady=4)

    ttk.Label(frame, text="Duration / Sweep (s)", anchor="e").grid(row=DURATION_ROW, column=0, sticky="e", pady=4, padx=(0, 8))
    for r, var in enumerate(duration):
        ttk.Label(frame, textvariable=var, anchor="w").grid(row=DURATION_ROW, column=1 + r, sticky="w", pady=4, padx=RANGE_PADX)

    # ---- Right column: Peak Test Criteria, then Power Readout --------------
    # Each section fills the column's width and hands the spare width to a
    # grid column whose widgets stay put, so every header line runs the full
    # width of the column, however wide its widest section makes it. Each
    # section lines up only its own fields: its label column fits its own
    # widest label.

    # Peak Test Criteria: a table with a min and a max column per range under
    # two header rows (the range, then min and max), a row of float entries per
    # criterion, then a Base dropdown per range. The values are validated and
    # saved (and stored in presets) alongside the parameters; an unused range's
    # are ignored.
    pf_container = ttk.Frame(right_col)
    pf_container.pack(anchor="w", fill="x")
    # Columns: criterion, then min and max per range (range r's min in column
    # 1 + 2r), and an empty one that takes the spare width, so the min and max
    # columns stay as wide as their entries.
    PF_SPARE_COL = 1 + 2 * MAX_RANGES
    pf_container.columnconfigure(PF_SPARE_COL, weight=1)
    section_header(pf_container, "Peak Test Criteria (Optional)", 0, info=PASSFAIL_INFO, span=PF_SPARE_COL + 1)
    # A small gap between a range's min and max, and a wider one between ranges.
    bound_padx = {"min": (0, 4), "max": (0, 12)}
    for r in range(MAX_RANGES):
        ttk.Label(pf_container, text=f"Range {r + 1}").grid(row=2, column=1 + 2 * r, columnspan=2,
                                                          padx=(0, 12))
        for b, bound in enumerate(PASSFAIL_BOUNDS):
            ttk.Label(pf_container, text=bound).grid(row=3, column=1 + 2 * r + b, padx=bound_padx[bound])
    init_passfail = _last.get("passfail", {})
    passfail_entries = {}   # label -> [(min_entry, max_entry) per range]
    passfail_widgets = []   # flat list for lock/unlock
    for j, label in enumerate(PASSFAIL_LABELS):
        row = j + 4
        ttk.Label(pf_container, text=label_text(label), anchor="e").grid(
            row=row, column=0, pady=4, padx=(0, 8), sticky="e")
        inits = init_passfail.get(label, [(PASSFAIL_DEFAULT, PASSFAIL_DEFAULT)] * MAX_RANGES)
        cols = []
        for r in range(MAX_RANGES):
            pair = []
            for b, (bound, init) in enumerate(zip(PASSFAIL_BOUNDS, inits[r])):
                e = ttk.Entry(pf_container, width=ENTRY_WIDTH)
                e.insert(0, init)
                e.grid(row=row, column=1 + 2 * r + b, pady=4, padx=bound_padx[bound], sticky="w")
                e.bind("<Key>", on_entry_change)
                pair.append(e)
                passfail_widgets.append(e)
            cols.append(tuple(pair))
        passfail_entries[label] = cols

    # Base, per range: which base the depth and width are measured from
    # (PASSFAIL_INFO). Each spans its range's min and max columns, so it can't
    # widen the min column.
    base_row = len(PASSFAIL_LABELS) + 4
    ttk.Label(pf_container, text=PEAK_BASE_LABEL, anchor="e").grid(
        row=base_row, column=0, pady=4, padx=(0, 8), sticky="e")
    init_bases = _last.get("peak_base", range_texts(PEAK_BASE_DEFAULT, PEAK_BASE_DEFAULT))
    base_vars = []
    base_menus = []
    for r in range(MAX_RANGES):
        var = tk.StringVar(value=init_bases[r])
        base_menu = Dropdown(pf_container, var, PEAK_BASE_OPTIONS, width=ENTRY_WIDTH)
        base_menu.grid(row=base_row, column=1 + 2 * r, columnspan=2, pady=4, sticky="w")
        var.trace_add("write", on_entry_change)
        base_vars.append(var)
        base_menus.append(base_menu)
        passfail_widgets.append(base_menu)
    # Tab goes through one range at a time: each criterion's min and max, row
    # by row, then the range's Base, then the next range.
    _set_tab_order([w for r in range(MAX_RANGES)
                    for w in [e for label in PASSFAIL_LABELS for e in passfail_entries[label][r]]
                    + [base_menus[r]]])

    # Power Readout: live meter values plus the laser wavelength/power controls.
    # Started once the window is up (below), except on a Repeat; Run and Close
    # stop it. Its messages show in the Status section.
    if readout is not None:
        # Its follow box reads the saved Parameters: `params` once Save has
        # filled it, None while they're unlocked. A new window starts
        # unlocked; when it reopens with a previous Run's values, the
        # auto-Save below locks them again.
        readout_section = ReadoutSection(right_col, readout, show_status,
                                         lambda: params if saved["ok"] else None)
        readout_section.frame.pack(anchor="w", fill="x", pady=(16, 0))
        _bind_checkbox_key(root, "p", readout_section.enable_cb)
        _bind_checkbox_key(root, "l", readout_section.laser_cb)

    save_frame = ttk.Frame(frame)
    save_frame.grid(row=SAVEBTN_ROW, column=0, columnspan=COLS, pady=10)
    save_btn = ttk.Button(save_frame, text="Save", command=on_save, width=10)
    save_btn.pack(side="left", padx=5)
    change_btn = ttk.Button(save_frame, text="Change", command=on_change_params, width=10, state="disabled")
    change_btn.pack(side="left", padx=5)
    preset_save_btn = ttk.Button(save_frame, text="Manage Presets...", command=on_save_preset, state="disabled")
    preset_save_btn.pack(side="left", padx=5)

    # ---- Middle column: Label & Save, Reference, Instruments, Status -------
    # Stacked at the top of the column, each in its own frame, with its header
    # line across the column's full width. The column is as wide as the Status
    # box, unless a section needs more (Label & Save does). Each one is 16 px
    # below the one before; the first, Label & Save, is built below.
    def column_section(title, info=None):
        sec = ttk.Frame(mid_col)
        sec.pack(anchor="w", fill="x", pady=(16, 0))
        sec.columnconfigure(0, weight=1)
        section_header(sec, title, 0, info=info, span=1)
        return sec

    # ---- Label & Save ------------------------------------------------------
    # An optional label (prefix + zero-padded counter), its sublabel, autosave,
    # and the reminder to save peak info. Session-only (kept in _last, not
    # presets) and never locked by Save; Run validates the label and the
    # sublabel. Not bound to on_entry_change, so edits keep the saved state.
    # The first section in the column. Not a column_section: its grid gives
    # the spare width to column 1.
    info_container = ttk.Frame(mid_col)
    info_container.pack(anchor="w", fill="x")
    section_header(info_container, "Label & Save (Optional)", 0, info=AUTOSAVE_INFO)
    # Column 0 fits its widest item, the "Add Label/SN (A)" checkbox. Column 1
    # takes the spare width, so the fields stay next to their labels and the
    # filename preview (which spans both) gets the column's full width.
    info_container.columnconfigure(1, weight=1)
    init_info = _last.get("info", {})

    add_label_var = tk.IntVar(value=init_info.get("add_label", 0))
    prefix_var    = tk.StringVar(value=init_info.get("prefix", ""))
    digits_var    = tk.StringVar(value=init_info.get("digits", LABEL_DIGIT_DEFAULT))
    start_var     = tk.StringVar(value=init_info.get("start", LABEL_START_DEFAULT))
    # The sublabel, such as a tube number: the name of the Save Peak Info
    # column it goes in, then a prefix and a counter like the label's. Its
    # counter moves with the label's (advance_label, relabel).
    add_sub_var    = tk.IntVar(value=init_info.get("add_sub", 0))
    sub_name_var   = tk.StringVar(value=init_info.get("sub_name", SUBLABEL_NAME_DEFAULT))
    sub_prefix_var = tk.StringVar(value=init_info.get("sub_prefix", ""))
    sub_digits_var = tk.StringVar(value=init_info.get("sub_digits", LABEL_DIGIT_DEFAULT))
    sub_start_var  = tk.StringVar(value=init_info.get("sub_start", LABEL_START_DEFAULT))
    autosave_raw_var     = tk.IntVar(value=init_info.get("autosave_raw", 0))
    remind_save_peak_var = tk.IntVar(value=init_info.get("remind_save_peak", 0))

    def preview_label(row):
        """The preview next to the checkbox at `row`. Fixed width so the row
        doesn't shift as its text changes. Bold, at the other labels' size."""
        preview = ttk.Label(info_container, text="", anchor="w", width=20,
                            font=ui_font(None, "bold"))
        preview.grid(row=row, column=1, pady=4, sticky="w")
        return preview

    def counter_rows(row, prefix, digits, start):
        """The Prefix row at `row` and the Counter row under it, the label's
        or the sublabel's. Returns their fields: (prefix, digits, starting
        from)."""
        # Right-aligned next to its field, like the labels in the other sections.
        ttk.Label(info_container, text="Prefix", anchor="e").grid(
            row=row, column=0, pady=4, padx=(0, 8), sticky="e")
        prefix_entry = ttk.Entry(info_container, textvariable=prefix, width=20)
        prefix_entry.grid(row=row, column=1, pady=4, sticky="w")
        # The counter row: its two fields each carry their own name, like Starting from.
        ttk.Label(info_container, text="Counter", anchor="e").grid(
            row=row + 1, column=0, pady=4, padx=(0, 8), sticky="e")
        digits_frame = ttk.Frame(info_container)
        digits_frame.grid(row=row + 1, column=1, pady=4, sticky="w")
        ttk.Label(digits_frame, text="Digits").pack(side="left", padx=(0, 2))
        digits_menu = Dropdown(digits_frame, digits, LABEL_DIGIT_OPTIONS)
        digits_menu.pack(side="left")
        ttk.Label(digits_frame, text="Starting from").pack(side="left", padx=(12, 2))
        start_entry = ttk.Entry(digits_frame, textvariable=start, width=COUNTER_WIDTH)
        start_entry.pack(side="left")
        return prefix_entry, digits_menu, start_entry

    add_label_cb = ttk.Checkbutton(info_container, text="Add Label/SN (A)", variable=add_label_var)
    add_label_cb.grid(row=2, column=0, pady=4, sticky="w")
    _bind_checkbox_key(root, "a", add_label_cb)
    label_preview = preview_label(2)
    prefix_entry, digits_menu, start_entry = counter_rows(3, prefix_var, digits_var, start_var)

    # The sublabel's rows, under the label's. Its checkbox works only while
    # "Add Label/SN" is checked (update_label_ui).
    add_sub_cb = ttk.Checkbutton(info_container, text="Add Sublabel", variable=add_sub_var)
    add_sub_cb.grid(row=5, column=0, pady=4, sticky="w")
    sub_preview = preview_label(5)
    ttk.Label(info_container, text="Column Name", anchor="e").grid(
        row=6, column=0, pady=4, padx=(0, 8), sticky="e")
    sub_name_entry = ttk.Entry(info_container, textvariable=sub_name_var, width=20)
    sub_name_entry.grid(row=6, column=1, pady=4, sticky="w")
    sub_prefix_entry, sub_digits_menu, sub_start_entry = counter_rows(
        7, sub_prefix_var, sub_digits_var, sub_start_var)

    # Spans both columns so its long text doesn't widen column 0 (which would
    # push the Prefix/Digits fields to the right).
    ttk.Checkbutton(info_container, text="Autosave Raw Data", variable=autosave_raw_var).grid(
        row=9, column=0, columnspan=2, pady=4, sticky="w")
    # The name the file will get, on its own line under the checkbox's text.
    # The time part is only stamped at Run, so it stands in as its format (see
    # save_csv.auto_raw_path), and ".../" stands for the data folder.
    # width=1 with sticky "ew" makes the label as wide as the column, whatever
    # its text. So typing never resizes it (when it sized itself to its text,
    # the text shifted a little on every keystroke), and a name too long for
    # the column is cut off instead of widening the window. The row stays
    # while auto-save is off, so the window's height doesn't change either.
    save_note = ttk.Label(info_container, text="", foreground="gray", anchor="w", width=1)
    save_note.grid(row=10, column=0, columnspan=2, padx=(CHECKBOX_TEXT_INDENT, 0), pady=(0, 4),
                   sticky="ew")

    # When checked, the graph window asks before it closes if no Save Peak
    # Info went through for the sweep (plot.display_plot's remind_save_peak).
    # Under the file name, which stays with its own checkbox. Spans both
    # columns, like Autosave Raw Data.
    ttk.Checkbutton(info_container, text="Remind Me to Save Peak Info",
                    variable=remind_save_peak_var).grid(
        row=11, column=0, columnspan=2, pady=4, sticky="w")

    def show_preview(preview, on, digits, start, text, error):
        """A preview's text: the label (or sublabel), or why Run would refuse
        it, in short: "over 99" past the digit limit, else "invalid". Run
        shows the full message in the status line. Gray while it's off."""
        if error:
            start = start.strip()
            over  = (digits in LABEL_DIGIT_OPTIONS[1:] and start.isascii() and start.isdigit()
                     and int(start) >= 10 ** int(digits))
            preview.config(text=f"over {10 ** int(digits) - 1}" if over else "invalid",
                           foreground="red" if on else "gray")
        else:
            preview.config(text=text, foreground="black" if on else "gray")

    def update_label_ui(*_):
        """Enable the label and sublabel fields to match their checkboxes and
        digits; refresh both previews and the file name."""
        on = bool(add_label_var.get())
        prefix_entry.config(state="normal" if on else "disabled")
        digits_menu.config(state="normal" if on else "disabled")
        start_entry.config(state="normal" if on and digits_var.get() != "0" else "disabled")
        label, _, error = validate_label(prefix_var.get(), digits_var.get(), start_var.get())
        show_preview(label_preview, on, digits_var.get(), start_var.get(), label, error)

        # The sublabel needs the label, so its checkbox is grayed out without
        # it. Its preview also says "invalid" for a column name Run refuses.
        add_sub_cb.config(state="normal" if on else "disabled")
        sub_on = on and bool(add_sub_var.get())
        for field in (sub_name_entry, sub_prefix_entry, sub_digits_menu):
            field.config(state="normal" if sub_on else "disabled")
        sub_start_entry.config(state="normal" if sub_on and sub_digits_var.get() != "0" else "disabled")
        sub, _, sub_error = validate_label(sub_prefix_var.get(), sub_digits_var.get(),
                                           sub_start_var.get(), what="Sublabel")
        sub_error = sub_error or validate_sublabel_name(sub_name_var.get())
        show_preview(sub_preview, sub_on, sub_digits_var.get(), sub_start_var.get(), sub, sub_error)

        # Filename preview: shown only while auto-save is on, and the label is
        # included only when there is a valid one.
        if not autosave_raw_var.get():
            save_note.config(text="")
        elif on and error:
            save_note.config(text=".../Raw Data/")
        elif on:
            save_note.config(text=f".../Raw Data/{label}_{TIME_PLACEHOLDER}.csv")
        else:
            save_note.config(text=f".../Raw Data/{TIME_PLACEHOLDER}.csv")

    for v in (add_label_var, prefix_var, digits_var, start_var, add_sub_var, sub_name_var,
              sub_prefix_var, sub_digits_var, sub_start_var, autosave_raw_var):
        v.trace_add("write", update_label_ui)
    update_label_ui()

    # ---- Reference ---------------------------------------------------------
    # The checkbox, then one line under its text (update_ref_ui): the data's
    # state and, with data, when its sweep was Run, as in "Data Ready
    # (measured: 2026-11-23 10:15:42)". The line always has a state, so a
    # change of text moves nothing below it.
    ref_sec = column_section("Reference", info=REFERENCE_INFO)
    ref_var = tk.IntVar(value=0)
    ref_check = ttk.Checkbutton(ref_sec, text="Use Reference (R)", variable=ref_var,
                                command=on_toggle_ref, state="disabled")
    ref_check.grid(row=2, column=0, sticky="w")
    _bind_checkbox_key(root, "r", ref_check)
    ref_line = ttk.Frame(ref_sec)
    ref_line.grid(row=3, column=0, sticky="w", padx=(CHECKBOX_TEXT_INDENT, 0), pady=(2, 0))
    # The state: bold, at the other labels' size.
    status_value = ttk.Label(ref_line, text="No Data", foreground="black", font=ui_font(None, "bold"), anchor="w")
    status_value.pack(side="left")
    # The time: the dark gray of the Power Readout's PM and Laser values.
    ref_time_value = ttk.Label(ref_line, text="", foreground="gray30", anchor="w")
    ref_time_value.pack(side="left")

    # ---- Instruments -------------------------------------------------------
    inst_sec = column_section("Instruments")
    run_btn = ttk.Button(inst_sec, text="Run (Enter)", command=on_run, width=10, state="disabled")
    run_btn.grid(row=2, column=0, sticky="w", pady=(2, 0))

    # Enter starts Run when it's enabled (on_run is a no-op until saved), but
    # does nothing while the focus is in a field that takes text, so typing a
    # label or a wavelength can't start a sweep (#141). Esc takes the focus
    # out of such a field, to the window, so Enter and the letter keys work
    # again. The dialogs keep their own Esc, which closes them.
    def on_enter(event):
        if not _takes_text(event.widget):
            on_run()

    def on_escape(event):
        if _takes_text(event.widget):
            root.focus_set()

    root.bind("<Return>", on_enter)
    root.bind("<KP_Enter>", on_enter)
    root.bind("<Escape>", on_escape)

    # ---- Status ------------------------------------------------------------
    # Every message, the Power Readout's too. A fixed box, so no message ever
    # resizes the window (#145, #154): STATUS_CHARS wide and STATUS_LINES tall.
    # If a section makes the column wider, the box stretches with it, and the
    # text wraps at whatever width it gets. The text starts at the top left.
    status_sec = column_section("Status")
    status_box, result_label = _fixed_text_box(status_sec, STATUS_CHARS, STATUS_LINES, "status")
    status_box.grid(row=2, column=0, sticky="ew")

    update_ref_ui()

    # Reopening with values from a previous run: auto-save so Run is ready
    # without pressing Save again. This also re-locks the parameter fields,
    # keeping the locked state across loops.
    if "fields" in _last:
        on_save()

    if preset_error:
        result_label.config(text=MSG_PRESETS_OFF.format(error=preset_error), foreground="red")

    # The previous sweep may have pushed the label or sublabel counter past its
    # digit limit. Say so now rather than only when Run is pressed (or a
    # Repeat stalls).
    if add_label_var.get():
        _, _, label_error = validate_label(prefix_var.get(), digits_var.get(), start_var.get())
        if not label_error and add_sub_var.get():
            _, _, label_error = validate_label(sub_prefix_var.get(), sub_digits_var.get(),
                                               sub_start_var.get(), what="Sublabel")
        if label_error:
            result_label.config(text=f"Error: {label_error}", foreground="red")
    # The last graph window's label change that couldn't be carried over.
    if _state["notice"]:
        result_label.config(text=_state["notice"], foreground="red")
        _state["notice"] = None

    # Repeat from the plot window: the values are already saved (above), so just
    # fire Run once the window is up. Only valid when there are prior values to
    # re-run; a fresh session (no _last) can't auto-run.
    auto_running = auto_run and "fields" in _last
    if auto_running:
        def _auto_run():
            on_run()
            # Run refused (e.g. the label counter is past its digit limit): the
            # window stays up for the fix, so the readout starts as usual.
            if not ran["ok"] and readout_section:
                readout_section.start()
        root.after(500, _auto_run)

    # ---- Idle timeout ----------------------------------------------------
    # Close after IDLE_SECONDS with no keyboard/button activity. On expiry reuse
    # on_close(), so get_inputs() returns (None, None) and main.py breaks the
    # loop and runs close_inst (laser off). Reset on key/button (mouse motion
    # alone isn't activity on a form); bind_all also covers the Manage Presets
    # Toplevel.
    _idle_deadline = {"t": time.time() + IDLE_SECONDS}

    def _reset_idle(_e=None):
        _idle_deadline["t"] = time.time() + IDLE_SECONDS

    def _check_idle():
        _idle_job["id"] = None
        if not root.winfo_exists():
            return
        if time.time() >= _idle_deadline["t"]:
            log.info("Idle timeout — closing configuration window.")
            on_close()
            return
        _idle_job["id"] = root.after(IDLE_POLL_MS, _check_idle)

    root.bind_all("<Key>", _reset_idle, add="+")
    root.bind_all("<Button>", _reset_idle, add="+")
    _idle_job["id"] = root.after(IDLE_POLL_MS, _check_idle)

    # Start the live readout. It defers itself one event-loop pass, so the
    # window paints before the instrument check (which sleeps) runs. Not on a
    # Repeat: the window closes again before anyone can read it, and the sweep
    # sets up the meter and laser itself. _auto_run starts it if Run is refused.
    if readout_section and not auto_running:
        readout_section.start()

    # Grab keyboard focus so Enter works without clicking the window first
    # (on reopen, focus tends to stay on the console).
    root.lift()
    root.attributes("-topmost", True)
    root.after(0, lambda: root.attributes("-topmost", False))
    root.after(0, root.focus_force)

    root.mainloop()
    return (params, options) if ran["ok"] else (None, None)


if __name__ == "__main__":
    # UI test without instruments: dummy PM/laser drive the readout section.
    from inst_dummy import dummy_readout
    source  = "N7778C"
    readout = dummy_readout(source)
    while True:
        params, options = get_inputs(readout, source=source)
        if params is None:
            break
        print(params)
        print(options)
