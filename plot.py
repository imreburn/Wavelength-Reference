import copy
import threading
import os
import sys
from types import SimpleNamespace
import numpy as np
import pandas as pd
import plotly.graph_objects as go
import dash
from dash import dcc, html, Input, Output, State, Patch, ALL, callback_context, set_props
import flask
import webview
from webview import FileDialog

import json
import logging

log = logging.getLogger(__name__)

import shutdown
from constants import GRAPH_WINDOW_ZOOM, FILENAME_BAD_CHARS
from datapath import data_path
from structs import Params, Dataset
from analyze_data import peak_detection, find_bandwidth, exam_peak
from save_csv import save_csv_raw, auto_raw_path,COL_CH, COL_REF, COL_SCAN, RAW_DIR, PEAKS_DIR
from plot_helper import lttb, lttb_multi, lttb_select, pre_process, delta_line
from filters import FILTER_LABELS, FILTER_OFF, FILTER_PARAMS, apply_filter, FilterError
from readout import READOUT_COLUMNS, DASH_REFRESH_MS, format_row, format_actual, format_wl
import plot_tables as pt
from plot_tables import DATA_CSS_FONT, WINDOW_CSS_FONT
import peak_dialog as pdlg
import peak_file as pf

# Remembered across display_plot() calls (i.e. across loop iterations) for the
# "Save Peak Info" dialog: the file saved to last (a full path), where the
# dialog starts, and a new file's columns ([{'item': key}, {'text': name} or
# {'sub': True}]; [] gives peak_file.DEFAULT_COLUMNS) and decimals (item key
# -> decimals), the Temperature box at the last Save (None when it was
# empty), what the boxes of the items in peak_dialog.CARRIED (Item) start
# with: item key -> the text the last Save gave them (peak_dialog.carried),
# and the Earlier Rows dropdown at the last Save (pf.MARK when the program
# starts, so it never starts by deleting rows). Label/SN isn't.
_last_peak_file = ''
_peak_columns   = []
_peak_decimals  = {}
_peak_temperature = None
_peak_carried   = {}
_peak_earlier   = pf.MARK
# The files "Save Peak Info" opened or saved to lately, kept across runs:
# newest first, one path per line (see peak_file.remember). The File menu
# lists them under "Recent Files".
RECENT_PEAK_FILES = data_path('recent_peak_files.txt', mkdir=False)
# Also remembered across display_plot() calls: each table's columns and
# decimals from its Customize dialog, and the peak numbers hidden in each
# range tab's peak table, by tab key (by number, so the third peak stays
# hidden in a later sweep that finds a third peak, whatever its wavelength).
_table_views  = {t: pt.default_view(t) for t in pt.TABLES}
_hidden_peaks = {}
# Also remembered: the Show / hide items left unticked, by key (e.g. 'lbase'),
# kept even through a sweep that doesn't have the item.
_hidden_items = set()
# Also remembered: each range tab's Baseline View height, by tab key like the
# hidden peaks (#129). Its checkbox isn't: every window starts in the normal view.
_ripple_heights = {}

# Page template: Dash's default plus one style block. Buttons and form fields
# don't inherit the page font by default, so they're told to. The pf- rules
# are for the Save peak info table (peak_dialog._label): an option's label
# has a line break where the field splits it. Dropdowns with class pf-dd show
# it on two lines (pre-line), left-aligned, in a narrower field. The list
# opens outside the dropdown's element, and Dash's list doesn't wrap, so it
# shows the label on one line. Dash's field grid puts the text in an
# auto-width first column; 1fr gives the text the free space instead.
# The File menu (class pf-file-dd) always shows its placeholder, "File Menu",
# so the placeholder gets the normal text color.
INDEX_STRING = '''<!DOCTYPE html>
<html>
    <head>
        {%metas%}
        <title>{%title%}</title>
        {%favicon%}
        {%css%}
        <style>
            body { font-family: __FONT__; }
            button, input, select, textarea { font-family: inherit; }
            .pf-dd .dash-dropdown-value {
                white-space: pre-line; line-height: 1.15;
                justify-self: stretch; text-align: left; }
            .pf-dd .dash-dropdown-trigger { padding: 0 6px; gap: 4px; }
            .pf-dd .dash-dropdown-grid-container { grid-template-columns: 1fr auto; }
            .pf-dd .dash-dropdown-grid-container:has(> :nth-child(3)) {
                grid-template-columns: 1fr auto auto; }
            .pf-dd .dash-dropdown-grid-container:has(> :nth-child(4)) {
                grid-template-columns: 1fr auto auto auto; }
            .pf-file-dd .dash-dropdown-placeholder { color: inherit; }
        </style>
    </head>
    <body>
        {%app_entry%}
        <footer>
            {%config%}
            {%scripts%}
            {%renderer%}
        </footer>
    </body>
</html>'''.replace('__FONT__', WINDOW_CSS_FONT)


def _apply_zoom(window):
    """Set GRAPH_WINDOW_ZOOM on a graph window's WebView2 (Windows only).

    Runs on each page load (window.events.loaded), on pywebview's event thread,
    so the change is handed to the window's UI thread with Invoke, the way
    pywebview's own WinForms code does it. A zoom the app sets carries over to
    later page loads, so setting it again is harmless. Never raises: a failure
    only leaves the window at its normal size.
    """
    if GRAPH_WINDOW_ZOOM == 1 or not sys.platform.startswith('win'):
        return
    try:
        from System import Func, Type   # pythonnet, already loaded by pywebview
        form = window.native            # pywebview's WinForms form
        control = form.webview          # its WebView2 control (EdgeChromium)

        def _set():
            control.ZoomFactor = GRAPH_WINDOW_ZOOM

        form.Invoke(Func[Type](_set))
    except Exception:
        log.warning("Could not set the graph window zoom", exc_info=True)


def _status(text, error=False):
    """One message for the status strip under the nav bar; red for errors."""
    return html.Span(text, style={'color': '#c0392b' if error else '#555'})


def _label_error(text):
    """Why `text` can't be the label, or None. The label goes into file names,
    so it follows the config window's rules for its prefix."""
    if any(c in FILENAME_BAD_CHARS for c in text):
        return f"Can't use {' '.join(FILENAME_BAD_CHARS)}."
    if text != text.rstrip(' .'):
        return "Can't end with a space or a dot."
    return None


MAX_DISPLAY  = 10000  # max points rendered at once for the spectrum

# Baseline View (#129, experimental): a range tab's y-axis shows a fixed View
# Height down from the highest point of channel 1, plus a gap of RIPPLE_GAP
# times the height above and below. Its labeled gridlines follow the height:
# RIPPLE_GRIDS lists (the tallest height, the step) in order. Above the last
# height, labels go every RIPPLE_COARSE_GRID dB with unlabeled minor lines
# every RIPPLE_MINOR_GRID dB, so the labels don't overlap.
RIPPLE_HEIGHT = 0.01                              # the View Height to start with (dB)
RIPPLE_HEIGHT_MIN, RIPPLE_HEIGHT_MAX = 0.01, 0.5  # the field's limits (dB)
RIPPLE_HEIGHT_STEP = 0.01
RIPPLE_GAP = 0.05
RIPPLE_GRIDS = ((0.02, 0.005), (0.2, 0.01))       # (up to this height, gridline step), dB
RIPPLE_COARSE_GRID = 0.05
RIPPLE_MINOR_GRID = 0.01
# View Height's label and field, while the Baseline View box is unchecked.
RIPPLE_HEIGHT_HIDDEN = {'display': 'none'}

# Every line is solid; each line (main, reference or scan) gets its own
# color, assigned in draw order from this palette.
LINE_COLORS = [
    '#378ADD', '#D85A30', '#2A9D8F', '#9B59B6', '#E8A020', '#50C878',
    '#E63946', '#457B9D', '#F4A261', '#264653', '#8E44AD', '#16A085',
]
MARKER_BORDER = dict(width=1, color='#333')   # the outline of every marker symbol
# The interpolated base's markers, line and width markers (#188): a color no
# other trace uses.
INTERP_COLOR = '#6D4C41'

# ------------------------------------------------------------------
# Right sidebar styles. The container sets the 14px default font, which
# cascades to labels/checklists/radio items. Form controls (<input>)
# don't inherit font-size, so INPUT_STYLE restates it. Section titles use
# HEADING_STYLE; field labels and notes the smaller NOTE_STYLE (11px).
# ------------------------------------------------------------------
HEADING_STYLE = {'fontWeight': 'bold', 'display': 'block', 'marginBottom': '6px'}
NOTE_STYLE = {'fontSize': '11px', 'color': '#888', 'display': 'block'}
# NOTE: text stays left-aligned — WebKit (pywebview) ignores text-align on
# type='number' inputs, and centering would require dropping the -/+ steppers.
INPUT_STYLE = {'width': '140px', 'boxSizing': 'border-box',
               'fontSize': '14px', 'padding': '2px 5px'}
INPUT_STYLE_FULL = {**INPUT_STYLE, 'width': '100%'}
# The Bandwidth marker's settings, under Click mode. Hidden while Click
# mode is Delta (show_bandwidth_settings), which is also where it starts.
BW_SETTINGS_STYLE = {'marginTop': '10px', 'width': '140px'}
BW_SETTINGS_HIDDEN = {**BW_SETTINGS_STYLE, 'display': 'none'}
# A tab's part of the right sidebar (Plot sampling, Ripple in a range tab,
# and Click mode): spaced like the sidebar's own sections, so it reads as
# more of them. Only the open tab's part shows.
PANEL_STYLE = {'display': 'flex', 'flexDirection': 'column', 'gap': '20px'}
PANEL_HIDDEN = {**PANEL_STYLE, 'display': 'none'}
# The tab bar over the plot, with two or more ranges: tabs as wide as their
# names (Dash stretches them to fill the bar), in the window's font, and the
# menu bar's color on the open one.
TABS_STYLE = {'height': '30px'}
TABS_COLORS = {'border': '#ccc', 'primary': '#2c3e50', 'background': '#ecf0f1'}
TAB_STYLE = {'flex': '0 0 auto', 'padding': '4px 18px', 'lineHeight': '20px', 'fontSize': '13px',
             'fontFamily': WINDOW_CSS_FONT}
TAB_SELECTED_STYLE = {**TAB_STYLE, 'fontWeight': 'bold'}

# The Bandwidth markers' clicked x positions, [B1 (peak), B2 (base)], and
# which of them the next click places or moves (0 = B1, 1 = B2).
BW_EMPTY = {'points': [], 'next': 0}

# Every tab's Delta markers (data[1]) and the pale line joining them (the
# tab's last trace; see _range_tab).
DELTA_MARKERS = dict(x=[], y=[], mode='markers+text', name='Delta',
                     marker=dict(symbol='diamond', size=7, color='#D85A30', line=MARKER_BORDER),
                     text=[], textposition='top center')
DELTA_LINE = dict(x=[], y=[], mode='lines', name='Delta:line', showlegend=False,
                  line=dict(color='rgba(216,90,48,0.35)', width=1.5),
                  hovertemplate='%{x:.12~f}<br>%{y:.5f}')
GRAPH_CONFIG = {'scrollZoom': True, 'displayModeBar': True,  'displaylogo': False}
CLEAR_BTN_STYLE = {'width': '150px', 'fontSize': '13px', 'padding': '5px 12px', 'marginTop': '5px'}


def _style_figure(fig):
    """The layout every tab's plot shares."""
    fig.update_layout(
        font=dict(family=DATA_CSS_FONT),   # same font as the tables
        xaxis_title=dict(text='λ (nm)', font=dict(size=12), standoff=5),
        yaxis_title=dict(text='Power (dB | dBm)', font=dict(size=12), standoff=5),
        hovermode='closest',
        showlegend=True,
        legend=dict(x=1.0, xanchor='left'),
        # No width or height: the dcc.Graph below is responsive, so the plot
        # fills its box, which is as wide as the sidebar leaves and 550px tall.
        margin=dict(l=50, t=30, b=5),
        uirevision='constant',
    )

    fig.update_xaxes(tickformat='.7~f', hoverformat='.12~f')
    fig.update_xaxes(showspikes=True, spikecolor="gray", spikemode="across", spikethickness=1)
    fig.update_yaxes(showspikes=True, spikemode="across", spikecolor="gray", spikethickness=1)


def _label_title(label):
    """A plot's title: the sweep's label (the Label/SN field), centered over
    the plot area in the top margin, so it stays off the lines and doesn't
    move with a zoom. No text without a label."""
    return dict(text=f'Label/SN: {label}' if label else '',
                x=0.5, xref='paper', xanchor='center', y=1, yref='paper', yanchor='bottom',
                pad=dict(b=6), font=dict(size=14, weight='bold'))


def _plot_sampling(input_id):
    """The sidebar's Plot sampling section, with its Max points field."""
    return html.Div([
        html.Label("Plot Sampling", style=HEADING_STYLE),
        html.Label("Max points per curve (x1000)",
                   style={**NOTE_STYLE, 'marginBottom': '4px'}),
        dcc.Input(
            id=input_id,
            type='number', min=0, max=1000, value=MAX_DISPLAY // 1000,
            debounce=True,
            style=INPUT_STYLE,
        ),
        html.Div("0 = no downsampling (may be slow)",
                 style={**NOTE_STYLE, 'marginTop': '2px'}),
    ])


def _max_points(max_display):
    """The real cap from the Max points field's value, which is in
    thousands of points. None/empty -> default; 0 -> downsampling
    disabled (full data)."""
    max_display = MAX_DISPLAY // 1000 if max_display in (None, '') else int(max_display)
    return max_display * 1000


def _zoomed(relayout, view):
    """Note in view['x'] the x-range a zoom message reports: (x0, x1), or
    None for the whole sweep. False for a message that changes nothing to
    redraw. A window resize arrives as {'autosize': True} with no range while
    the view stays zoomed, so it must redraw this range, not the sweep."""
    if not relayout:
        return False
    if relayout.get('xaxis.autorange'):
        view['x'] = None
    elif 'xaxis.range[0]' in relayout:
        view['x'] = (relayout['xaxis.range[0]'], relayout['xaxis.range[1]'])
    elif not relayout.get('autosize'):
        return False
    return True


def _ripple_height_ok(height):
    """Whether the View Height field's value can be used: a number within the
    field's limits. Dash sends None for an empty or rejected entry."""
    return (isinstance(height, (int, float)) and not isinstance(height, bool)
            and RIPPLE_HEIGHT_MIN <= height <= RIPPLE_HEIGHT_MAX)


def _ripple_yaxis(top, height):
    """A range tab's y-axis while Baseline View is on (#129): `height` dB down
    from `top`, the highest point, plus the gap above and below. It's locked
    (fixedrange), so zooming, panning and Autoscale change only x. Its own
    uirevision, new for each view, makes Plotly take this range even after
    the user zoomed y by hand."""
    gap = RIPPLE_GAP * height
    step = next((s for tallest, s in RIPPLE_GRIDS if height <= tallest), None)
    yaxis = dict(range=[top - height - gap, top + gap], autorange=False, fixedrange=True,
                 tickmode='linear', tick0=0, dtick=step, minor=dict(showgrid=False),
                 uirevision=f'ripple {height}')
    if step is None:
        yaxis.update(dtick=RIPPLE_COARSE_GRID,
                     minor=dict(tickmode='linear', tick0=0, dtick=RIPPLE_MINOR_GRID, showgrid=True))
    return yaxis


# A range tab's y-axis with Baseline View off: unlocked, with Plotly's own
# range and gridlines. tickmode must be set, since dtick stays in the figure.
RIPPLE_OFF_YAXIS = dict(autorange=True, fixedrange=False, tickmode='auto',
                        minor=dict(showgrid=False), uirevision='ripple off')

# Everything the "Show / Hide" popup can list, as (value, label) per group,
# in its order. A window lists an item only when one of its tabs has it (see
# _range_tab's sh_keys): peaks found, peak test criteria set (the table
# exam_div shows), a reference (the insertion loss marker). The Peak test
# result table shows even with no peak found, so then it's the Peak group's
# only item.
SH_ALL = {
    'peak': [('peak', 'Peak'), ('lbase', 'Peak:Left base'), ('rbase', 'Peak:Right base'),
             ('ibase', 'Peak:Interp base'),
             # The two tables in their on-screen order: the test result first,
             # without its caption's "(Max base)": this one item hides the table
             # in every tab, and each range has its own base.
             ('passfail', 'Peak test result'),
             # Keeps "table" here, unlike the table's own caption ("Peak").
             ('table', 'Peak table')],
    'width': [('max', 'Width (max base)'), ('avg', 'Width (avg base)'),
              ('min', 'Width (min base)'), ('interp', 'Width (interp base)')],
    'other': [('il', 'Insertion loss')],
}


def _nm(x):
    """A wavelength as text without trailing zeros: 1530, 1567.5, 1531.0005."""
    return f'{x:.7f}'.rstrip('0').rstrip('.')


def _table_absent(params):
    """Columns a table doesn't have in this window. They keep their place (and
    shown/hidden choice) in the remembered column order for later windows."""
    return {'custom': (), 'delta': (), 'passfail': (),
            'peak': () if params.reference else ('IL',)}


def _range_tab(app, key, raw_w: Dataset, params: Params, r):
    """Range r's tab: its plot, the tables under it, its part of the right
    sidebar (Plot sampling, Ripple and Click mode), and the callbacks behind them.
    raw_w is the range's data.

    Every component id ends in "-<key>" (spectrum-1, markers-store-1, ...),
    so each tab's copy has its own. The menu bar, the dialogs and the Label
    field belong to the window (display_plot), which places this tab's parts
    and reaches its data and helpers through what this returns (see the end).
    """
    def rid(name):
        """This tab's id for the component called `name`."""
        return f'{name}-{key}'

    wl, watt_s, dbm_s = pre_process(raw_w, params, r)
    d_x = round(wl[1] - wl[0], 7)
    channels = tuple(params.channel)

    if params.reference:
        mainplots = dbm_s.diff
    else:
        mainplots = dbm_s.data

    dbm = mainplots[0]
    overlays = dbm_s.scans if len(dbm_s.scans) > 1 else []
    peak_df = pd.DataFrame()

    # ------------------------------------------------------------------
    # Initial figure (built once, captures the data)
    # ------------------------------------------------------------------
    _color_state = {'i': 0}
    def _next_color():
        c = LINE_COLORS[_color_state['i'] % len(LINE_COLORS)]
        _color_state['i'] += 1
        return c

    wl_init, dbm_init = lttb(wl, dbm, MAX_DISPLAY)
    initial_fig = go.Figure()
    # data[0] — channel-1 spectrum (the analyzed channel). SVG scatter (not
    # scattergl): WebGL partial Patch updates on this line trace occasionally
    # fail to repaint, leaving a blank/stale curve after a zoom. At
    # <=MAX_DISPLAY points SVG is fine.
    initial_fig.add_scatter(
        x=wl_init, y=dbm_init, mode='lines', name=f'{COL_CH}{channels[0]}_{dbm_s.unit}',
        line=dict(color=_next_color(), width=2),
        hovertemplate='%{x:.12~f}<br>%{y:.5~f}<extra></extra>',
    )
    # Trace-index bookkeeping for the resampler: (trace index, wl-aligned y).
    # data[0] is channel 1; the remaining channels, references and scans are
    # appended AFTER all the fixed-index marker & peak traces below, so those
    # indices (data[1..10]) stay put for the callbacks.
    main_traces    = [(0, dbm)]
    ref_traces     = []
    overlay_traces = []
    # data[1..4] use SVG scatter to match data[0] and the peak traces below —
    # keep the whole figure on one renderer (mixing scattergl draws WebGL
    # traces on a separate layer above the SVG line).
    # data[1] — mode-1 accumulated markers
    initial_fig.add_scatter(**DELTA_MARKERS)
    # data[2] — mode-2 markers B1 (peak) and B2 (base); clicks alternate between them
    initial_fig.add_scatter(
        x=[], y=[], mode='markers+text', name='Bandwidth',
        marker=dict(symbol='x', size=11, color='#E8A020', line=MARKER_BORDER),
        text=[], textposition='bottom right',
    )
    # data[3] — mode-2 left offset marker
    initial_fig.add_scatter(
        x=[], y=[], mode='markers', name='Bandwidth:Left',
        marker=dict(symbol='triangle-right', size=10, color='#50C878', line=MARKER_BORDER),
        text=[], textposition='top center',
    )
    # data[4] — mode-2 right offset marker
    initial_fig.add_scatter(
        x=[], y=[], mode='markers+text', name='Bandwidth:Right',
        marker=dict(symbol='triangle-left', size=10, color='#50C878', line=MARKER_BORDER),
        text=[], textposition='middle right',
    )

    pk = peak_detection(wl, dbm)
    exam = exam_peak(pk, params, r)
    exam_out, exam_idx = exam['verdict'], exam['peak']
    if pk is not None:
        # data[5..12] — peak annotation traces (Peaks, L/R bases, FWHM max/avg/min,
        # then the interpolated base and its FWHM).
        # A peak is labeled with its name (pt.peak_name, its wavelength), and
        # each base with its peak's name, its side and its power, like
        # "1568.0:R(y:−2.257)", so a base two peaks share gets two labels.
        names = [pt.peak_name(x) for x in pk.x_nm]
        initial_fig.add_scatter(x=pk.x_nm, y=dbm[pk.x_idx], mode='markers+text', name='Peak', marker=dict(size=5, color='#E63946', symbol='circle', line=MARKER_BORDER), text=names, textposition='bottom center')

        initial_fig.add_scatter(x=wl[pk.l_idx], y=dbm[pk.l_idx], mode='markers+text', name='Peak:Left base', marker=dict(size=8, color='#2A9D8F', symbol='triangle-up', line=MARKER_BORDER), text=[f"{n}:L(y:{pt.number_text(y, 3)})" for n, y in zip(names, dbm[pk.l_idx])], textposition='top right')

        initial_fig.add_scatter(x=wl[pk.r_idx], y=dbm[pk.r_idx], mode='markers+text', name='Peak:Right base', marker=dict(size=8, color='#2A9D8F', symbol='triangle-down', line=MARKER_BORDER), text=[f"{n}:R(y:{pt.number_text(y, 3)})" for n, y in zip(names, dbm[pk.r_idx])], textposition='top left')

        initial_fig.add_scatter(x=np.concatenate([pk.max.l_nm, pk.max.r_nm]), y=np.concatenate([pk.max.w_y, pk.max.w_y]), mode='markers', name="Width (max base)", visible=True, marker=dict(size=8, color='#F4A261', symbol='square', line=MARKER_BORDER))

        initial_fig.add_scatter(x=np.concatenate([pk.avg.l_nm, pk.avg.r_nm]), y=np.concatenate([pk.avg.w_y, pk.avg.w_y]), mode='markers', name="Width (avg base)", visible=True, marker=dict(size=8, color='#457B9D', symbol='diamond', line=MARKER_BORDER))

        initial_fig.add_scatter(x=np.concatenate([pk.min.l_nm, pk.min.r_nm]), y=np.concatenate([pk.min.w_y, pk.min.w_y]), mode='markers', name="Width (min base)", visible=True, marker=dict(size=8, color='#8E44AD', symbol='hexagon', line=MARKER_BORDER))

        # The interpolated base (#188, experimental): per peak, the left base's
        # averaged level, the level on the line at the peak and the right base's
        # averaged level, joined by that dashed line, with a gap (NaN) before
        # the next peak. Values on hover only, no labels.
        gap = np.full(len(pk.x_nm), np.nan)
        initial_fig.add_scatter(
            x=np.column_stack([wl[pk.l_idx], pk.x_nm, wl[pk.r_idx], gap]).ravel(),
            y=np.column_stack([pk.l_mean, pk.interp.base, pk.r_mean, gap]).ravel(),
            mode='lines+markers', name='Peak:Interp base',
            line=dict(color=INTERP_COLOR, width=1, dash='dash'),
            marker=dict(size=8, color=INTERP_COLOR, symbol='diamond-tall', line=MARKER_BORDER))

        initial_fig.add_scatter(x=np.concatenate([pk.interp.l_nm, pk.interp.r_nm]), y=np.concatenate([pk.interp.w_y, pk.interp.w_y]), mode='markers', name="Width (interp base)", visible=True, marker=dict(size=8, color=INTERP_COLOR, symbol='pentagon', line=MARKER_BORDER))

        peak_dict = {
            "x"           : np.round(pk.x_nm, decimals=7),
            "y"           : np.round(dbm[pk.x_idx], decimals=5),
            "Depth_max"   : np.round(pk.max.depth, decimals=5),
            "FWHM_max"    : np.round(pk.max.w_pm, decimals=3),
            "Depth_avg"   : np.round(pk.avg.depth, decimals=5),
            "FWHM_avg"    : np.round(pk.avg.w_pm, decimals=3),
            "Depth_min"   : np.round(pk.min.depth, decimals=5),
            "FWHM_min"    : np.round(pk.min.w_pm, decimals=3),
            "Depth_interp": np.round(pk.interp.depth, decimals=5),
            "FWHM_interp" : np.round(pk.interp.w_pm, decimals=3),
                     }

        peak_df = pd.DataFrame(peak_dict)
        peak_df.insert(0, "Peak", [i+1 for i in range(len(peak_df))])
        peak_df.insert(0, "Ch", [channels[0] for _ in range(len(peak_df))])
        # peak_df["Category"] = ""
        peak_df.insert(2, "Category", "")
        peak_df.loc[peak_df["Depth_max"].idxmax(), "Category"] += "(deepest)"

    # ------------------------------------------------------------------
    # Remaining channels (channel 1 is data[0] above). Appended AFTER the
    # fixed-index marker/peak traces so data[1..10] stay put. Solid line,
    # one color per channel.
    # ------------------------------------------------------------------
    for k, (ch, d_arr) in enumerate(zip(channels, mainplots)):
        if k == 0:
            continue
        wl_d, d_d = lttb(wl, d_arr, MAX_DISPLAY)
        initial_fig.add_scatter(
            x=wl_d, y=d_d, mode='lines', name=f'{COL_CH}{ch}_{dbm_s.unit
            }',
            line=dict(color=_next_color(), width=2),
            hovertemplate='%{x:.12~f}<br>%{y:.5~f}<extra></extra>',
        )
        main_traces.append((len(initial_fig.data) - 1, d_arr))

    # ------------------------------------------------------------------
    # Reference sweep. Insertion loss is computed
    # on channel 1 only; a dashed reference line is drawn for every channel.
    # ------------------------------------------------------------------
    il_idx = None  # trace index of the IL marker (None when no reference)
    if params.reference:
        # Issue #90
        gmax_idx = int(np.nanargmax(dbm))
        gmax_x, gmax_y = float(wl[gmax_idx]), float(dbm[gmax_idx])
        initial_fig.add_scatter(
            x=[gmax_x], y=[gmax_y], mode='markers+text', name='Insertion loss',
            marker=dict(symbol='star', size=9, color='#C0392B', line=MARKER_BORDER),
            # Negated (not abs) so a negative IL still reads as negative — that
            # means the device came out above the reference, usually a bad ref sweep.
            text=[f"IL: {-gmax_y:.5f} dB"], textposition='bottom center',
            textfont=dict(size=14, color='#C0392B'),
            hovertemplate='%{x:.12~f}<br>%{y:.5f}<extra>IL</extra>',
        )
        il_idx = len(initial_fig.data) - 1
        for k, (ch, r_arr, d_arr) in enumerate(zip(channels, dbm_s.ref, dbm_s.data)):
            wl_d, r_d = lttb(wl, r_arr, MAX_DISPLAY)
            wl_d, d_d = lttb(wl, d_arr, MAX_DISPLAY)
            initial_fig.add_scatter(
                x=wl_d, y=r_d, mode='lines', name=f'{COL_REF}{ch}_dBm',
                line=dict(color=_next_color(), width=2),
                hovertemplate='%{x:.12~f}<br>%{y:.5f}<extra></extra>', visible='legendonly',
            )
            ref_traces.append((len(initial_fig.data) - 1, r_arr))
            initial_fig.add_scatter(
                x=wl_d, y=d_d, mode='lines', name=f'Raw_{COL_CH}{ch}_dBm',
                line=dict(color=_next_color(), width=2),
                hovertemplate='%{x:.12~f}<br>%{y:.5f}<extra></extra>', visible='legendonly',
            )
            ref_traces.append((len(initial_fig.data) - 1, d_arr))

    # ------------------------------------------------------------------
    # Overlay scans (display-only, legend-only by default). One dotted line
    # per (scan, channel). Appended last so the fixed indices above stay put.
    # ------------------------------------------------------------------
    for s, scan in enumerate(overlays, start=1):
        for k, (ch, c_arr) in enumerate(zip(channels, scan)):
            wl_d, o_d = lttb(wl, c_arr, MAX_DISPLAY)
            initial_fig.add_scatter(
                x=wl_d, y=o_d, mode='lines', name=f'{COL_SCAN}{s}_{COL_CH}{ch}_dBm',
                line=dict(color=_next_color(), width=2),
                hovertemplate='%{x:.12~f}<br>%{y:.5f}<extra></extra>',
                visible='legendonly',
            )
            overlay_traces.append((len(initial_fig.data) - 1, c_arr))

    # ------------------------------------------------------------------
    # Smoothed (filtered) channel-1 trace. Added LAST so every fixed trace
    # index above stays put. Starts empty/hidden; the "Apply Filter" modal
    # fills it in. `_smooth['y']` holds the full-resolution filtered array
    # so the zoom/max-points resampler can downsample it like the others.
    # ------------------------------------------------------------------
    initial_fig.add_scatter(
        x=[], y=[], mode='lines', name='Smoothed', visible=False,
        line=dict(color='#111111', width=2),
        hovertemplate='%{x:.12~f}<br>%{y:.5f}<extra>Smoothed</extra>',
    )
    smooth_idx = len(initial_fig.data) - 1
    _smooth = {'y': None}  # full-res filtered channel-1 array (None until applied)

    # Pale line connecting the mode-1 (Delta) markers. A separate trace from the
    # diamonds (data[1]) and appended last (like the smoothed trace) so the fixed
    # marker/peak indices above stay put. It has a point at every step or every
    # few steps (plot_helper.delta_line, redrawn for each zoom) rather than one
    # vertex per marker, so Plotly's closest-point click snaps ONTO the line —
    # letting the user drop a Delta marker anywhere along the connector, not only
    # at an existing marker.
    initial_fig.add_scatter(**DELTA_LINE)
    delta_line_idx = len(initial_fig.data) - 1

    _style_figure(initial_fig)

    # Baseline View (#129, experimental): off in every new window, with the
    # height this range's tab had last (else the starting one). Its top is
    # the highest point of channel 1 over the whole range, where the
    # insertion loss marker sits.
    ripple = {'on': False, 'height': _ripple_heights.get(key, RIPPLE_HEIGHT)}
    ripple_top = float(np.nanmax(dbm))

    # The plot trace behind each "Show / Hide" item: data[5] the peaks,
    # [6]/[7] their left/right bases, [8..10] the max/avg/min-base widths,
    # [11] the interpolated base and [12] its widths (fixed indices). The
    # items this tab has (sh_keys) are those, the Peak table with them, and
    # the Peak test result when the test is on.
    SH_TRACES = ({'peak': 5, 'lbase': 6, 'rbase': 7, 'max': 8, 'avg': 9, 'min': 10,
                  'ibase': 11, 'interp': 12} if pk is not None else {})
    if il_idx is not None:
        SH_TRACES['il'] = il_idx
    sh_keys = (set(SH_TRACES) | ({'table'} if pk is not None else set())
               | ({'passfail'} if exam_out in ('Pass', 'Fail') else set()))
    # Start from the remembered choices. apply_show_hide runs only on a
    # change, so what _hidden_items hides is hidden here from the start (the
    # Pass/Fail table and the Peak table get the same treatment in the layout).
    for item, i in SH_TRACES.items():
        if item in _hidden_items:
            initial_fig.data[i].visible = 'legendonly'

    # ------------------------------------------------------------------
    # This tab's peaks for "Save Peak Info" (the window's dialog). A peak's
    # value names this tab: "<key>:peak:<number>", or "<key>:custom" for the
    # Bandwidth markers. Its label is its name (pt.peak_name, its wavelength)
    # and its notes: "1568.0 (tested) (deepest)", or "1568.0 (custom)" for
    # the custom peak, named by B1. With two or more ranges, the list puts
    # this tab's peaks under a heading.
    # ------------------------------------------------------------------
    heading = f'——— Range {key} ({_nm(params.wl_start[r])}–{_nm(params.wl_stop[r])} nm) ———'
    if pk is not None:
        # The tested peak first, then the deepest (max Depth_max), then the rest.
        max_peak = int(peak_df.loc[peak_df['Depth_max'].idxmax(), 'Peak'])
        if exam_idx is not None:
            ordered_peaks = [exam_idx] + ([max_peak] if max_peak != exam_idx else [] ) + [int(p) for p in peak_df['Peak'] if int(p) not in [exam_idx, max_peak]]
            peak_df.loc[peak_df["Peak"] == exam_idx, "Category"] += "(tested)"
        else:
            ordered_peaks = [max_peak] + [int(p) for p in peak_df['Peak'] if int(p) != max_peak]
        peak_options = []
        for p in ordered_peaks:
            label = pt.peak_name(pk.x_nm[p - 1])
            if exam_idx is not None and p == exam_idx:
                label += " (tested)"
            if p == max_peak:
                label += " (deepest)"
            peak_options.append({'label': label, 'value': f'{key}:peak:{p}'})
    else:
        ordered_peaks, peak_options = [], []

    # What every row of this sweep shares: its date, insertion loss (the IL
    # marker's value) and settings.
    _sweep_values = pf.sweep_values(params, -gmax_y if params.reference else None, r)

    def _has_custom(m2):
        """Whether both Bandwidth markers are set, so "custom" is a peak to save."""
        return bool(m2 and m2.get('base'))

    def _peak_choices(m2):
        """The peak dropdowns' options: the detected peaks, then the custom one."""
        if not _has_custom(m2):
            return peak_options
        return peak_options + [{'label': f"{pt.peak_name(m2['x'])} (custom)", 'value': f'{key}:custom'}]

    def _default_peak(m2):
        """This tab's row in a new dialog: the tested peak, else the deepest,
        else custom, else none."""
        if ordered_peaks:
            return f'{key}:peak:{ordered_peaks[0]}'
        return f'{key}:custom' if _has_custom(m2) else None

    def _peak_name(peak, m2):
        """A peak's name in messages: "1568.0 nm", or "1568.0 nm (custom)"
        for the custom peak (just "custom" once the markers are gone)."""
        _, kind, *number = peak.split(':')
        if kind == 'custom':
            return f"{pt.peak_name(m2['x'])} nm (custom)" if _has_custom(m2) else 'custom'
        return f"{pt.peak_name(pk.x_nm[int(number[0]) - 1])} nm"

    def _row_values(peak, m2):
        """Item key -> value for a row with this peak; a value it doesn't have
        is missing. A detected peak has no custom values, and the custom peak
        (the Bandwidth markers: B1 the peak, B2 the base) has no max, avg, min
        or interp ones. A base value is the level its depth is measured from
        (#185), in dB with a reference and dBm without. Full precision: the
        dialog rounds them for display and Save."""
        values = dict(_sweep_values)
        _, kind, *number = (peak or '::').split(':')
        if kind == 'custom':
            if _has_custom(m2):
                base_y = m2['base']['y']
                values.update(wl=m2['x'], depth_custom=base_y - m2['y'],
                              width_custom=m2.get('width_pm'), base_custom=base_y)
                if params.reference:
                    # Negated like IL, so a base above the reference reads as a gain.
                    values['il_custom'] = -base_y
        elif kind == 'peak' and pk is not None:
            i = int(number[0]) - 1
            values['wl'] = float(pk.x_nm[i])
            for base in ('max', 'avg', 'min', 'interp'):
                widths = getattr(pk, base)
                values[f'depth_{base}'] = float(widths.depth[i])
                values[f'width_{base}'] = float(widths.w_pm[i])
                values[f'base_{base}'] = float(widths.base[i])
        return values

    # ------------------------------------------------------------------
    # This tab's part of the right sidebar: Plot sampling, Ripple and Click
    # mode, each under a bold title. The window puts the Label/SN above them.
    # ------------------------------------------------------------------
    panel = html.Div([
        _plot_sampling(rid('max-display-input')),
        # Ripple (#129, experimental): Baseline View shows only the top View
        # Height of channel 1, to check its flat part for ripple
        # (apply_ripple_view). The box starts unchecked, and View Height shows
        # only while it's checked; the height carries over to this range's tab
        # in the next window. Above Click Mode, which grows in Bandwidth mode.
        html.Div([
            html.Label("Ripple", style=HEADING_STYLE),
            dcc.Checklist(
                id=rid('ripple-view'),
                options=[{'label': ' Baseline View (V)', 'value': 'on'}],
                value=[]),
            html.Div([
                html.Label("View Height (dB)",
                           style={**NOTE_STYLE, 'marginTop': '12px', 'marginBottom': '4px'}),
                dcc.Input(
                    id=rid('ripple-height'),
                    type='number', min=RIPPLE_HEIGHT_MIN, max=RIPPLE_HEIGHT_MAX,
                    step=RIPPLE_HEIGHT_STEP, value=ripple['height'],
                    debounce=True,
                    style=INPUT_STYLE,
                ),
            ], id=rid('ripple-height-box'), style=RIPPLE_HEIGHT_HIDDEN),
        ]),
        html.Div([
            html.Label("Click Mode", style=HEADING_STYLE),
            dcc.RadioItems(
                id=rid('click-mode'),
                options=[{'label': 'Delta', 'value': 1}, {'label': 'Bandwidth', 'value': 2}],
                value=1,
                inline=True,
                labelStyle={'display': 'inline-block', 'marginRight': '16px'},
                style={'display': 'inline-block'},
            ),
            html.Button('Clear all (C)', id=rid('clear-btn'), n_clicks=0, style=CLEAR_BTN_STYLE),
            # The width at the Bandwidth markers' peak, B1. Bandwidth mode picks
            # how its level is set: Automatic measures at a % of the depth
            # from B1 up to B2 (the base), searching as far out as B2 is;
            # Manual takes a fixed amplitude and search range.
            # Shown only while Click mode is Bandwidth.
            html.Div([
                html.Div(id=rid('mode2-marker-info'),
                         style={'display': 'none'}),
                html.Label("Bandwidth mode",
                           style={**NOTE_STYLE, 'marginTop': '12px', 'marginBottom': '4px'}),
                dcc.RadioItems(
                    id=rid('bw-mode'),
                    options=[{'label': 'Automatic', 'value': 'auto'}, {'label': 'Manual', 'value': 'manual'}],
                    value='auto',
                    inline=True,
                    labelStyle={'display': 'inline-block', 'marginRight': '16px'},
                ),
                html.Div([
                    html.Label("Bandwidth amplitude (%)",
                               style={**NOTE_STYLE, 'marginTop': '12px', 'marginBottom': '4px'}),
                    dcc.Input(
                        id=rid('bw-pct-input'),
                        type='number', step=1,
                        min=1, max=99, value=50,
                        debounce=True,
                        style=INPUT_STYLE_FULL,
                    ),
                ], id=rid('bw-auto-fields')),
                html.Div([
                    html.Label("Bandwidth amplitude (dB)",
                               style={**NOTE_STYLE, 'marginTop': '12px', 'marginBottom': '4px'}),
                    dcc.Input(
                        id=rid('mode2-offset-input'),
                        type='number', step=0.001,
                        min=0, max=50, value=0.1,
                        debounce=True,
                        style=INPUT_STYLE_FULL,
                    ),
                ], id=rid('bw-manual-fields'), style={'display': 'none'}),
                html.Div(id=rid('mode2-offset-info'),
                         style={'display': 'none'}),
                # Why there's no width, or why it's cut short (orange).
                html.Div(id=rid('bw-hint'), style={**NOTE_STYLE, **pt.HINT_STYLE, 'marginTop': '6px'}),
            ], id=rid('bw-settings'), style=BW_SETTINGS_HIDDEN),
        ]),
    ], id=rid('panel'), style=PANEL_STYLE)

    # Pass/Fail result, shown just above the Peak table: a table of each check
    # with the overall result in its last column, under a caption that names
    # this range's base ("Peak test result (Max base)") and has a Customize
    # link (the Measured row's decimals). render_passfail_table fills it in.
    # Nothing when the test is off (every criterion 0).
    exam_div = html.Div([pt.caption('passfail', key, base=exam['base']),
                         html.Div(id=rid('passfail-table'))],
                        style={'marginTop': '5px'}) if exam_out else None

    # The plot, and the tables under it.
    content = [
        # A responsive graph sizes the plot to this box and follows the
        # window. The box needs its own height: left to Dash, it's
        # "100%" of a parent with no set height, which collapses to 0
        # and lets the plot cover everything below it.
        dcc.Graph(id=rid('spectrum'), figure=initial_fig,
                  config=GRAPH_CONFIG, responsive=True, style={'height': '550px'}),
        # Top to bottom, one table per row: the Custom peak table (once
        # a Bandwidth marker exists), the Delta table (once a Delta
        # marker exists), the Pass/Fail table, and the Peak table. The
        # render_* callbacks below fill in the marker and Peak tables.
        # The Pass/Fail table sits outside the Peak table's container,
        # so it still shows when no peak was found or the table is
        # hidden. Its wrapper is what Show / hide's "Peak test result"
        # hides.
        html.Div(id=rid('custom-block'), style={'display': 'none', 'marginTop': '5px'}, children=[
            pt.caption('custom', key), html.Div(id=rid('custom-table'))]),
        html.Div(id=rid('delta-block'), style={'display': 'none', 'marginTop': '5px'}, children=[
            pt.caption('delta', key), html.Div(id=rid('delta-table'))]),
        html.Div(exam_div, id=rid('exam-block'),
                 style={'display': 'none'} if 'passfail' in _hidden_items else {}),
        html.Div(id=rid('peak-table-container'), children=[
            pt.caption('peak', key, [html.Span(id=rid('peak-hint'), style=pt.HINT_STYLE)]),
            html.Div(id=rid('peak-table')),
        ], style={'display': 'none'} if 'table' in _hidden_items else {})
        if pk is not None else None,
    ]

    # The peak table's rows, also listed in its Customize dialog. Built after
    # the Save peak section above has tagged the tested peak in Category.
    # With a reference, each row also carries the sweep's insertion loss (the
    # same value the IL marker on the plot shows).
    peak_rows = peak_df.to_dict('records') if pk is not None else []
    if params.reference:
        for r in peak_rows:
            r['IL'] = -gmax_y
    absent = _table_absent(params)

    stores = [
        dcc.Store(id=rid('markers-store'), data=[]),
        dcc.Store(id=rid('bw-anchors-store'), data=BW_EMPTY),
        dcc.Store(id=rid('mode2-info-store'), data=None),
    ]

    # ------------------------------------------------------------------
    # Callbacks
    # ------------------------------------------------------------------
    @app.callback(
        Output(rid('markers-store'), 'data'),
        Output(rid('bw-anchors-store'), 'data', allow_duplicate=True),
        Input(rid('spectrum'), 'clickData'),
        Input(rid('clear-btn'), 'n_clicks'),
        State(rid('markers-store'), 'data'),
        State(rid('click-mode'), 'value'),
        prevent_initial_call=True,
    )
    def update_markers(clickData, n_clicks, markers, click_mode):
        if callback_context.triggered_id == rid('clear-btn'):
            return [], BW_EMPTY
        if clickData and click_mode == 1:
            pt = clickData['points'][0]
            markers.append({'x': pt['x'], 'y': pt['y']})
        return markers, dash.no_update

    @app.callback(
        Output(rid('bw-anchors-store'), 'data'),
        Input(rid('spectrum'), 'clickData'),
        State(rid('click-mode'), 'value'),
        State(rid('bw-anchors-store'), 'data'),
        prevent_initial_call=True,
    )
    def add_bw_marker(clickData, click_mode, anchors):
        if clickData and click_mode == 2:
            # Only the click's x-coordinate matters: Bandwidth is always measured
            # on the first main spectrum (dbm / channels[0]), so the clicked
            # curve's y is intentionally ignored. With several overlapping spectra
            # (multi-channel, reference, scans) this keeps the marker pinned to the
            # first spectrum no matter which line happened to register the click.
            # Clicks alternate between B1 (peak) and B2 (base): the first two
            # place them, then the third moves B1, the fourth B2, and so on.
            points, nxt = list(anchors['points']), anchors['next']
            new = {'x': clickData['points'][0]['x']}
            if nxt < len(points):
                points[nxt] = new
            else:
                points.append(new)
            return {'points': points, 'next': 1 - nxt}
        return dash.no_update

    # The x-range on screen, as the zoom messages last reported it (None = the
    # whole sweep; see _zoomed).
    _view = {'x': None}
    # The Max points field's last value (None until it's changed: the
    # default), for Apply filter, which the window runs.
    _sampling = {'max': None}

    def _patch_delta_line(patched, markers):
        """Add the line between the Delta markers to `patched`, for the view
        on screen: a point every step or every few steps, so a click "snaps"
        onto the line (Plotly reports the nearest of these points). Empty
        until there are at least two markers to join."""
        lx, ly = delta_line([m['x'] for m in markers], [m['y'] for m in markers], d_x, _view['x'])
        patched['data'][delta_line_idx]['x'] = lx
        patched['data'][delta_line_idx]['y'] = ly

    @app.callback(
        Output(rid('spectrum'), 'figure'),
        Input(rid('markers-store'), 'data'),
        prevent_initial_call=True,
    )
    def redraw_markers(markers):
        patched = Patch()
        patched['data'][1]['x']    = [m['x'] for m in markers]
        patched['data'][1]['y']    = [m['y'] for m in markers]
        patched['data'][1]['text'] = [f'D{i+1}' for i in range(len(markers))]
        _patch_delta_line(patched, markers)
        return patched

    # ------------------------------------------------------------------
    # The tables (plot_tables.py builds them). Each re-renders when its
    # data or its Customize choices (table-views) change.
    # ------------------------------------------------------------------
    @app.callback(
        Output(rid('delta-table'), 'children'),
        Output(rid('delta-block'), 'style'),
        Input(rid('markers-store'), 'data'),
        Input('table-views', 'data'),
    )
    def render_delta_table(markers, views):
        # Shown only while Delta markers exist (e.g. not after Clear).
        if not markers:
            return None, {'display': 'none'}
        return (pt.build_table('delta', views['delta'], pt.delta_rows(markers)),
                {'marginTop': '5px'})

    @app.callback(
        Output(rid('custom-table'), 'children'),
        Output(rid('custom-block'), 'style'),
        Input(rid('mode2-info-store'), 'data'),
        Input('table-views', 'data'),
    )
    def render_custom_table(m2, views):
        # Shown once B1 exists; its base columns fill in once B2 does.
        if m2 is None:
            return None, {'display': 'none'}
        return (pt.build_table('custom', views['custom'], [pt.custom_row(channels[0], m2)]),
                {'marginTop': '5px'})

    if pk is not None:
        @app.callback(
            Output(rid('peak-table'), 'children'),
            Output(rid('peak-hint'), 'children'),
            Input('table-views', 'data'),
            Input(rid('peak-show'), 'value'),
        )
        def render_peak_table(views, shown_peaks):
            # Hiding a peak only hides its row here; the plot, the Pass/Fail
            # table and Save peak info still use every peak.
            shown = set(shown_peaks or [])
            rows = [r for r in peak_rows if int(r['Peak']) in shown]
            n_hidden = len(peak_rows) - len(rows)
            hint = f'{n_hidden} of {len(peak_rows)} peaks hidden' if n_hidden else ''
            return pt.build_table('peak', views['peak'], rows, absent=absent['peak']), hint

    if exam_out:
        @app.callback(
            Output(rid('passfail-table'), 'children'),
            Input('table-views', 'data'),
        )
        def render_passfail_table(views):
            # Redrawn when its Customize dialog changes the Measured decimals.
            return pt.passfail_table(exam, views['passfail'])

    # This tab's Peaks list in the Customize dialog (plot_tables._peak_list).
    @app.callback(
        Output(rid('peak-show'), 'value'),
        Input(rid('show-all-peaks'), 'n_clicks'),
        prevent_initial_call=True,
    )
    def show_all_peaks(_n):
        _hidden_peaks.pop(key, None)   # also forgets numbers this sweep doesn't have
        return [int(r['Peak']) for r in peak_rows]

    @app.callback(
        Input(rid('peak-show'), 'value'),
        prevent_initial_call=True,
    )
    def remember_hidden_peaks(shown):
        # Keep remembered numbers this sweep doesn't have (e.g. 3 when it found
        # two peaks), so they stay hidden in a later sweep that has them again.
        ids = {int(r['Peak']) for r in peak_rows}
        kept = {p for p in _hidden_peaks.get(key, []) if p not in ids}
        _hidden_peaks[key] = sorted(kept | (ids - set(shown or [])))

    def _bw_sample(anchor):
        """The spectrum sample a Bandwidth marker sits on: its clicked x
        snapped to the nearest point of `wl`. Returns (idx, x, y)."""
        x_target = anchor['x']
        i = np.searchsorted(wl, x_target)
        i = np.clip(i, 1, len(wl) - 1)
        idx = i if abs(wl[i] - x_target) < abs(wl[i-1] - x_target) else i - 1
        return idx, float(wl[idx]), float(dbm[idx])

    @app.callback(
        Output(rid('bw-auto-fields'), 'style'),
        Output(rid('bw-manual-fields'), 'style'),
        Input(rid('bw-mode'), 'value'),
        prevent_initial_call=True,
    )
    def show_bw_mode_fields(mode):
        hidden = {'display': 'none'}
        return ({}, hidden) if mode == 'auto' else (hidden, {})

    @app.callback(
        Output(rid('bw-settings'), 'style'),
        Input(rid('click-mode'), 'value'),
        prevent_initial_call=True,
    )
    def show_bandwidth_settings(click_mode):
        return BW_SETTINGS_STYLE if click_mode == 2 else BW_SETTINGS_HIDDEN

    @app.callback(
        Output(rid('spectrum'), 'figure', allow_duplicate=True),
        Output(rid('mode2-marker-info'), 'children'),
        Output(rid('mode2-offset-info'), 'children'),
        Output(rid('mode2-info-store'), 'data'),
        Output(rid('bw-hint'), 'children'),
        Input(rid('bw-anchors-store'), 'data'),
        Input(rid('bw-mode'), 'value'),
        Input(rid('bw-pct-input'), 'value'),
        Input(rid('mode2-offset-input'), 'value'),
        prevent_initial_call=True,
    )
    def update_mode2_markers(anchors, mode, pct, manual_offset):
        patched = Patch()
        if not anchors['points']:
            for i in (2, 3, 4):
                patched['data'][i]['x'] = []
                patched['data'][i]['y'] = []
                patched['data'][i]['text'] = []
            return patched, "", "", None, ""
        # B1 is the peak (the dip the width is measured at), B2 the base.
        samples = [_bw_sample(a) for a in anchors['points']]
        idx, x, y = samples[0]
        base = {'x': samples[1][1], 'y': samples[1][2]} if len(samples) > 1 else None
        patched['data'][2]['x'] = [s[1] for s in samples]
        patched['data'][2]['y'] = [s[2] for s in samples]
        patched['data'][2]['text'] = [f'B{i + 1}' for i in range(len(samples))]

        # The level to measure at (y_offset dB above the dip's bottom) and how
        # far out to search on each side, in samples.
        y_offset, search_range, hint = None, None, ""
        if mode == 'auto':
            if base is None:
                hint = "Click again to place B2 (the base)."
            elif base['y'] <= y:
                hint = "B2 (the base) must be above B1 (the peak)."
            elif pct:
                # pct of the depth from B1 up to B2 (the depth the Custom peak
                # table shows), searching out to B2's distance from B1.
                y_offset = (base['y'] - y) * pct / 100
                search_range = max(1, round(abs(base['x'] - x) / d_x))
        elif manual_offset:
            # No search limit: the whole spectrum (about 1-3 ms even for 2M
            # points). If the curve never rises that far on a side, there's
            # no width to show.
            y_offset = manual_offset
            search_range = len(wl)

        width_pm = None
        if y_offset:
            left_nm, right_nm, width_pm, found = find_bandwidth(wl, dbm, idx, y_offset, search_range)
            if not found:
                # A side never reached the level within the search (Manual
                # searches to the spectrum's end). Its edge would sit at the end
                # of the search, off the level, so show no width at all.
                width_pm = None
                hint = ("No width: the amplitude is too large for this dip." if mode == 'manual' else
                        f"No width: an edge wasn't found within B2's distance from B1 "
                        f"(±{search_range * d_x * 1000:g} pm).")

        if width_pm is not None:
            # Both width markers sit on the level, so they always form a
            # horizontal line.
            level = y + y_offset
            patched['data'][3]['x'] = [float(left_nm)]
            patched['data'][3]['y'] = [level]
            patched['data'][3]['text'] = ['L']
            patched['data'][4]['x'] = [float(right_nm)]
            patched['data'][4]['y'] = [level]
            patched['data'][4]['text'] = [f'(width: {width_pm:.3f} pm)']

            width_info = f"width: {width_pm:.3f} pm\n"
        else:
            patched['data'][3]['x'] = []
            patched['data'][3]['y'] = []
            patched['data'][3]['text'] = []
            patched['data'][4]['x'] = []
            patched['data'][4]['y'] = []
            patched['data'][4]['text'] = []
            width_info = ""
        # B1's position, its width and the amplitude it was measured at (None
        # when there's no width), and B2 as the base (None until placed): what
        # the Custom peak table and Save peak info read.
        info = {'x': x, 'y': y, 'width_pm': width_pm,
                'amplitude_db': y_offset if width_pm is not None else None, 'base': base}
        return patched, f"Marker:{x:.7f} nm\n       {y:.5f} dBm\n", width_info, info, hint

    def _resample_curves(max_display, x0=None, x1=None):
        """Patch every spectrum/reference/overlay line to <=max_display points
        over the wavelength window [x0, x1] (full range when x0/x1 are None).

        Every line shares the same `wl` axis (and the same [x0, x1] slice), so
        they are downsampled together in a single lttb_multi pass. The trace
        index + wl-aligned y for each line were recorded during figure build
        (main_traces / ref_traces / overlay_traces), so only the lines that were
        actually drawn are touched."""
        max_display = _max_points(max_display)
        curves = main_traces + ref_traces + overlay_traces
        # Include the filtered line once it has been applied.
        if _smooth['y'] is not None:
            curves = curves + [(smooth_idx, _smooth['y'])]

        if x0 is None or x1 is None:
            i0, i1 = 0, len(wl)
        else:
            i0 = max(0, int(np.searchsorted(wl, x0)) - 1)
            i1 = min(len(wl), int(np.searchsorted(wl, x1)) + 1)
        w_arr = wl[i0:i1]
        if max_display <= 0:
            results = [(w_arr, d[i0:i1]) for _, d in curves]
        else:
            results = lttb_multi(w_arr, [d[i0:i1] for _, d in curves], max_display)

        patched = Patch()
        for (idx, _), (w_d, d_d) in zip(curves, results):
            patched['data'][idx]['x'] = w_d
            patched['data'][idx]['y'] = d_d
        return patched

    # A zoom and a new Max points both resample the visible x-window. One
    # callback for both, so a zoom right after a Max points change (or the
    # other way round) can't be overwritten by the older one's result: Dash
    # drops a callback's unfinished run when it fires again.
    @app.callback(
        Output(rid('spectrum'), 'figure', allow_duplicate=True),
        Input(rid('spectrum'), 'relayoutData'),
        Input(rid('max-display-input'), 'value'),
        State(rid('markers-store'), 'data'),
        prevent_initial_call=True,
    )
    def resample(relayout, max_display, markers):
        if callback_context.triggered_id == rid('max-display-input'):
            _sampling['max'] = max_display
        elif not _zoomed(relayout, _view):
            return dash.no_update
        # The Delta line is redrawn for the view too: zoomed in, it gets a
        # point at every step again.
        patched = _resample_curves(max_display, *(_view['x'] or ()))
        _patch_delta_line(patched, markers or [])
        return patched

    # Baseline View (#129): the checkbox and View Height set this tab's y-axis
    # (_ripple_yaxis), and the box shows or hides View Height. The height is
    # remembered for this range's tab in the next window. A height that can't
    # be used changes nothing, and a new height changes the plot only while
    # the box is checked. Only the y-axis changes, so the curves aren't
    # resampled.
    @app.callback(
        Output(rid('spectrum'), 'figure', allow_duplicate=True),
        Output(rid('ripple-height-box'), 'style'),
        Input(rid('ripple-view'), 'value'),
        Input(rid('ripple-height'), 'value'),
        prevent_initial_call=True,
    )
    def apply_ripple_view(view, height):
        if callback_context.triggered_id == rid('ripple-height'):
            if not _ripple_height_ok(height) or height == ripple['height']:
                return dash.no_update, dash.no_update
            ripple['height'] = _ripple_heights[key] = height
            if not ripple['on']:
                return dash.no_update, dash.no_update
            box = dash.no_update
        else:
            ripple['on'] = bool(view)
            box = {} if ripple['on'] else RIPPLE_HEIGHT_HIDDEN
        yaxis = _ripple_yaxis(ripple_top, ripple['height']) if ripple['on'] else RIPPLE_OFF_YAXIS
        patched = Patch()
        for name, value in yaxis.items():
            patched['layout']['yaxis'][name] = value
        return patched, box

    # Show / hide (the window's popup): this tab's plot items and its Pass/Fail
    # table. The window remembers the choices for the next plot window.
    @app.callback(
        Output(rid('spectrum'), 'figure', allow_duplicate=True),
        Output(rid('exam-block'), 'style'),
        Input('sh-peak', 'value'),
        Input('sh-width', 'value'),
        Input('sh-other', 'value'),
        prevent_initial_call=True,
    )
    def apply_show_hide(peak, width, other):
        shown = set(peak or []) | set(width or []) | set(other or [])
        patched = Patch()
        # A hidden plot item stays in the legend ('legendonly'), where a click
        # still brings it back.
        for item, i in SH_TRACES.items():
            patched['data'][i]['visible'] = True if item in shown else 'legendonly'
        return patched, ({} if 'passfail' in shown else {'display': 'none'})

    if pk is not None:
        @app.callback(
            Output(rid('peak-table-container'), 'style'),
            Input('sh-peak', 'value'),
            prevent_initial_call=True,
        )
        def toggle_peak_table(value):
            return {} if 'table' in (value or []) else {'display': 'none'}

    # ------------------------------------------------------------------
    # For the window's menu: Apply filter and Plot in Watt act on the
    # open tab.
    # ------------------------------------------------------------------
    def _apply_filter(filt, parameter1, parameter2):
        """A Patch for this tab's plot that draws the filtered channel-1
        signal as the "Smoothed" trace, or for "Off" removes it. Raises
        FilterError when the parameters don't suit the filter."""
        patched = Patch()
        if filt == FILTER_OFF:
            # Remove the line, legend entry included; zooming no longer redraws it.
            _smooth['y'] = None
            patched['data'][smooth_idx]['x'] = []
            patched['data'][smooth_idx]['y'] = []
            patched['data'][smooth_idx]['visible'] = False
            return patched

        _smooth['y'] = apply_filter(filt, dbm, parameter1, parameter2)

        # Downsample the new line over the currently visible x-range and show it.
        if _view['x']:
            i0 = max(0, int(np.searchsorted(wl, _view['x'][0])) - 1)
            i1 = min(len(wl), int(np.searchsorted(wl, _view['x'][1])) + 1)
        else:
            i0, i1 = 0, len(wl)
        cap = _max_points(_sampling['max'])
        if cap <= 0:
            w_d, y_d = wl[i0:i1], _smooth['y'][i0:i1]
        else:
            w_d, y_d = lttb(wl[i0:i1], _smooth['y'][i0:i1], cap)

        patched['data'][smooth_idx]['x'] = w_d
        patched['data'][smooth_idx]['y'] = y_d
        patched['data'][smooth_idx]['name'] = FILTER_LABELS.get(filt, 'Smoothed')
        patched['data'][smooth_idx]['visible'] = True
        return patched

    def _watt_figure():
        """This tab's sweep in linear (Watt) units, for Plot in Watt: a
        zoomable viewer only (no Dash callbacks / analysis behind it). Full
        resolution — no lttb — so deep zoom stays faithful (the static
        HTML can't re-downsample on zoom the way the main window does)."""
        _cs = {'i': 0}
        def _color():
            c = LINE_COLORS[_cs['i'] % len(LINE_COLORS)]
            _cs['i'] += 1
            return c

        def _line(y_arr, name, **kw):
            fig.add_scatter(
                x=wl, y=y_arr, mode='lines', name=name,
                line=dict(color=_color(), width=2),
                hovertemplate='%{x:.12~f}<br>%{y:.5e}<extra></extra>', **kw,
            )

        fig = go.Figure()
        if params.reference:
            # Main = data - ref (linear); raw data and reference kept legend-only.
            for ch, d in zip(channels, watt_s.diff):
                _line(d, f'{COL_CH}{ch}_{watt_s.unit}')
            for ch, r in zip(channels, watt_s.ref):
                _line(r, f'{COL_REF}{ch}_{watt_s.unit}', visible='legendonly')
            for ch, d in zip(channels, watt_s.data):
                _line(d, f'Raw_{COL_CH}{ch}_{watt_s.unit}', visible='legendonly')
        else:
            for ch, d in zip(channels, watt_s.data):
                _line(d, f'{COL_CH}{ch}_{watt_s.unit}')

        # Dynamic-range scans (display-only, legend-only); only with >1 scan.
        if len(watt_s.scans) > 1:
            for s, scan in enumerate(watt_s.scans, start=1):
                for ch, c_arr in zip(channels, scan):
                    _line(c_arr, f'{COL_SCAN}{s}_{COL_CH}{ch}_{watt_s.unit}', visible='legendonly')

        fig.update_layout(
            font=dict(family=DATA_CSS_FONT),
            xaxis_title=dict(text='λ (nm)', font=dict(size=12), standoff=5),
            yaxis_title=dict(text=f'Power ({watt_s.unit})', font=dict(size=12)),
            hovermode='closest', showlegend=True,
            legend=dict(x=1.0, xanchor='left'),
            # No width: to_html makes the plot responsive, so it fills the window.
            height=750, margin=dict(l=55, t=30, b=40),
        )
        fig.update_xaxes(tickformat='.8~f', hoverformat='.12~f', showspikes=True,
                         spikecolor='gray', spikemode='across', spikethickness=1)
        fig.update_yaxes(showspikes=True, spikemode='across',
                         spikecolor='gray', spikethickness=1)
        return fig

    # What the window uses: the parts it places (content: the plot and the
    # tables; panel: the sidebar part; stores), what Show / hide and the
    # Customize dialog list, and the helpers for Save peak info, Apply
    # filter and Plot in Watt. The Overview draws from the rest: the range's
    # wavelengths, its plot, and its lines as (trace index, wl-aligned y), in
    # the same order in every range tab.
    return SimpleNamespace(
        key=key, id=rid, content=content, panel=panel, stores=stores,
        sh_keys=sh_keys, peak_rows=peak_rows,
        wl=wl, d_x=d_x, figure=initial_fig, curves=main_traces + ref_traces + overlay_traces,
        heading=heading, peak_choices=_peak_choices, default_peak=_default_peak,
        peak_name=_peak_name, row_values=_row_values,
        apply_filter=_apply_filter, watt_figure=_watt_figure,
    )



def _overview_tab(app, tabs):
    """The Overview tab, first when a sweep has two or more ranges: every
    range's lines on one wavelength axis, Delta markers and their table, its
    part of the right sidebar (Plot sampling and Clear all; clicks always
    place Delta markers), and Plot in Watt for every range at once. No peaks,
    insertion loss, filter or Bandwidth markers. tabs: the range tabs
    (_range_tab), in range order.

    Each line holds every range end to end, from the range tabs' data
    (trimmed, without padding), as the same line in a range tab: the same
    name, color and visibility. A NaN point between ranges ends the line, and
    Plotly starts it again at the next range, so no line crosses a gap. The
    rule between ranges (config_helper.validate_inputs) keeps the wavelengths
    increasing. Ids end in "-ov".
    """
    key = 'ov'

    def rid(name):
        """This tab's id for the component called `name`."""
        return f'{name}-{key}'

    x_all = np.concatenate([t.wl for t in tabs])
    # Each point's range: a line gets a break wherever its next point is in
    # another range.
    range_of = np.concatenate([np.full(len(t.wl), r) for r, t in enumerate(tabs)])
    d_x = tabs[0].d_x
    # The lines in a range tab's order (the channels, then the reference and
    # raw lines, then the scans), each with every range's y end to end, and
    # Range 1's trace for its name, color and visibility.
    lines = [(tabs[0].figure.data[idx], np.concatenate([t.curves[c][1] for t in tabs]))
             for c, (idx, _) in enumerate(tabs[0].curves)]

    def _sampled(max_display, x0=None, x1=None):
        """(x, y) of every line over [x0, x1] (all of it when None), at most
        max_display points each: one LTTB pass over the visible part of every
        range at once, so the ranges share the budget (zoomed into one range,
        it gets all of it), then a NaN wherever a line goes on to another range."""
        cap = _max_points(max_display)
        if x0 is None or x1 is None:
            i0, i1 = 0, len(x_all)
        else:
            i0 = max(0, int(np.searchsorted(x_all, x0)) - 1)
            i1 = min(len(x_all), int(np.searchsorted(x_all, x1)) + 1)
        xs, ranges = x_all[i0:i1], range_of[i0:i1]
        ys = [y[i0:i1] for _, y in lines]
        kept = [np.arange(len(xs))] * len(ys) if cap <= 0 else lttb_select(xs, ys, cap)
        out = []
        for y, k in zip(ys, kept):
            breaks = np.flatnonzero(np.diff(ranges[k])) + 1
            out.append((np.insert(xs[k], breaks, np.nan), np.insert(y[k], breaks, np.nan)))
        return out

    # data[0] — channel 1 and data[1] — the Delta markers, as in a range tab;
    # then the other lines, and the Delta line last.
    fig = go.Figure()
    line_idx = []
    for i, ((trace, _), (x, y)) in enumerate(zip(lines, _sampled(None))):
        fig.add_scatter(x=x, y=y, mode='lines', name=trace.name, line=trace.line,
                        hovertemplate=trace.hovertemplate, visible=trace.visible)
        line_idx.append(len(fig.data) - 1)
        if i == 0:
            fig.add_scatter(**DELTA_MARKERS)
    fig.add_scatter(**DELTA_LINE)
    delta_line_idx = len(fig.data) - 1
    _style_figure(fig)

    # This tab's part of the right sidebar: Plot sampling, and Clear all for
    # the Delta markers. The Bandwidth markers are in the range tabs.
    panel = html.Div([
        _plot_sampling(rid('max-display-input')),
        html.Div([
            html.Label("Click Mode", style=HEADING_STYLE),
            html.Div("Delta"),
            html.Div("Bandwidth markers are in the range tabs.",
                     style={**NOTE_STYLE, 'marginTop': '2px'}),
            html.Button('Clear all (C)', id=rid('clear-btn'), n_clicks=0, style=CLEAR_BTN_STYLE),
        ]),
    ], id=rid('panel'), style=PANEL_STYLE)

    # The plot, and the Delta table under it (once a Delta marker exists).
    content = [
        dcc.Graph(id=rid('spectrum'), figure=fig,
                  config=GRAPH_CONFIG, responsive=True, style={'height': '550px'}),
        html.Div(id=rid('delta-block'), style={'display': 'none', 'marginTop': '5px'}, children=[
            pt.caption('delta', key), html.Div(id=rid('delta-table'))]),
    ]
    stores = [dcc.Store(id=rid('markers-store'), data=[])]

    # ------------------------------------------------------------------
    # Callbacks: the range tab's, for Delta markers only.
    # ------------------------------------------------------------------
    @app.callback(
        Output(rid('markers-store'), 'data'),
        Input(rid('spectrum'), 'clickData'),
        Input(rid('clear-btn'), 'n_clicks'),
        State(rid('markers-store'), 'data'),
        prevent_initial_call=True,
    )
    def update_markers(clickData, n_clicks, markers):
        if callback_context.triggered_id == rid('clear-btn'):
            return []
        if clickData:
            point = clickData['points'][0]
            markers.append({'x': point['x'], 'y': point['y']})
        return markers

    # The x-range on screen (None = all of it; see _zoomed).
    _view = {'x': None}

    def _patch_delta_line(patched, markers):
        """Add the line between the Delta markers to `patched`, for the view
        on screen (see _range_tab). It crosses the gaps between ranges."""
        lx, ly = delta_line([m['x'] for m in markers], [m['y'] for m in markers], d_x, _view['x'])
        patched['data'][delta_line_idx]['x'] = lx
        patched['data'][delta_line_idx]['y'] = ly

    def _resample(max_display):
        """A Patch with every line resampled for the view on screen."""
        patched = Patch()
        for idx, (x, y) in zip(line_idx, _sampled(max_display, *(_view['x'] or ()))):
            patched['data'][idx]['x'] = x
            patched['data'][idx]['y'] = y
        return patched

    @app.callback(
        Output(rid('spectrum'), 'figure'),
        Input(rid('markers-store'), 'data'),
        prevent_initial_call=True,
    )
    def redraw_markers(markers):
        patched = Patch()
        patched['data'][1]['x']    = [m['x'] for m in markers]
        patched['data'][1]['y']    = [m['y'] for m in markers]
        patched['data'][1]['text'] = [f'D{i+1}' for i in range(len(markers))]
        _patch_delta_line(patched, markers)
        return patched

    @app.callback(
        Output(rid('delta-table'), 'children'),
        Output(rid('delta-block'), 'style'),
        Input(rid('markers-store'), 'data'),
        Input('table-views', 'data'),
    )
    def render_delta_table(markers, views):
        # Shown only while Delta markers exist (e.g. not after Clear).
        if not markers:
            return None, {'display': 'none'}
        return (pt.build_table('delta', views['delta'], pt.delta_rows(markers)),
                {'marginTop': '5px'})

    # A zoom or a new Max points, in one callback as in a range tab.
    @app.callback(
        Output(rid('spectrum'), 'figure', allow_duplicate=True),
        Input(rid('spectrum'), 'relayoutData'),
        Input(rid('max-display-input'), 'value'),
        State(rid('markers-store'), 'data'),
        prevent_initial_call=True,
    )
    def resample(relayout, max_display, markers):
        if (callback_context.triggered_id != rid('max-display-input')
                and not _zoomed(relayout, _view)):
            return dash.no_update
        patched = _resample(max_display)
        _patch_delta_line(patched, markers or [])
        return patched

    def _watt_figure():
        """Plot in Watt for the Overview: the range tabs' Watt plots on one
        axis. Each line runs through the ranges end to end, with a NaN at
        each gap, at full resolution like a range tab's."""
        figs = [t.watt_figure() for t in tabs]
        fig = go.Figure(layout=figs[0].layout)
        for i, trace in enumerate(figs[0].data):
            xs, ys = [], []
            for f in figs:
                if xs:
                    xs.append([np.nan])
                    ys.append([np.nan])
                xs.append(np.asarray(f.data[i].x, dtype=float))
                ys.append(np.asarray(f.data[i].y, dtype=float))
            fig.add_scatter(x=np.concatenate(xs), y=np.concatenate(ys), mode=trace.mode,
                            name=trace.name, line=trace.line, visible=trace.visible,
                            hovertemplate=trace.hovertemplate)
        return fig

    # Like a range tab's, for the window; nothing to show or hide here.
    return SimpleNamespace(key=key, id=rid, content=content, panel=panel, stores=stores,
                           sh_keys=set(), peak_rows=[], figure=fig, watt_figure=_watt_figure)


def display_plot(datasets: list[Dataset], params: Params, *, readout=None, title="Absorption Spectrum",
                 autosaved_to=None, autosave_error=None, remind_save_peak=False,
                 sublabel_for=None, offer_retake=False):
    """
    Parameters
    ----------
    datasets : list of Dataset
        The sweep's data, one Dataset per wavelength range. Each range gets
        a tab; with one range there is no tab bar.
    readout : readout.PowerReadout, optional
        The session's live power readout, shown in the "Power Readout" modal.
        None (e.g. plotting a saved CSV) leaves the button disabled.
    remind_save_peak : bool
        The config window's "Remind Me to Save Peak Info" (Options):
        until a Save in Save Peak Info goes through, Close Window and Close &
        Repeat show a warning first. Off for PlotSweep.
    sublabel_for : callable, optional
        label -> the sublabel that goes with it (config_window.sublabel_for),
        so a change to the Label field moves params.sublabel's counter with
        the label's. None (PlotSweep) leaves the sublabel as it is.
    offer_retake : bool
        Show the Retake box under Label/SN (#194), for a sweep the app just
        ran. Off for PlotSweep, which has no next sweep.

    Returns
    -------
    (repeat, retake) : (bool, bool)
        repeat is True for Close & Repeat, which auto-Runs the next sweep.
        retake is True when the window closed with Retake checked, in any
        way (its own X too): main.py then keeps the counters, so the next
        sweep gets the same label (config_window.relabel).

    Notes
    -----
    This call is BLOCKING — control does not return to the caller until
    the user closes the window. It must be called from the main thread
    (a pywebview requirement).
    """
    # ------------------------------------------------------------------
    # Dash app
    # ------------------------------------------------------------------
    # Holder so callbacks (running on the server thread) can reach the
    # pywebview window, which is only created later in this function.
    _window_holder = {}
    # Set by the Repeat button; read after the window closes to tell the caller
    # to auto-Run the next sweep. NOT part of Params (which stays run-only).
    _repeat = {'flag': False}
    # For the Save Peak Info reminder (remind_save_peak): whether a Save has
    # gone through in this window, and whether the reminder's Proceed repeats
    # (it was opened by Close & Repeat) or just closes (Close Window).
    _peak_saved = {'ok': False}
    _reminder = {'repeat': False}
    # The Retake box (offer_retake) as the window closes, for main.py.
    _retake = {'on': False}

    # Dash callbacks run on the Flask server thread; an unhandled exception
    # there is caught by Dash and would otherwise surface only as an HTTP 500 in
    # the browser/console — it never propagates back through webview.start() to
    # main.py's try/except, so it would miss the log file. Route it through our
    # logger, the same fix as config_window's report_callback_exception override.
    def _log_dash_error(err):
        log.error("Dash callback error", exc_info=err)

    app = dash.Dash(__name__, on_error=_log_dash_error)
    app.index_string = INDEX_STRING

    # The range tabs: each builds its plot, tables and sidebar part, and
    # registers its own callbacks (_range_tab). A tab's key is its range
    # number, which ends its components' ids.
    tabs = [_range_tab(app, str(r + 1), raw_w, params, r) for r, raw_w in enumerate(datasets)]
    tab_of = {t.key: t for t in tabs}
    # With two or more ranges, the Overview comes first (_overview_tab).
    # every_tab is the tab bar's order; the first tab opens first.
    overview = _overview_tab(app, tabs) if len(tabs) > 1 else None
    every_tab = ([overview] if overview else []) + tabs
    # Only the open tab's part of the sidebar shows (switch_tab).
    for t in every_tab:
        t.panel.style = PANEL_STYLE if t is every_tab[0] else PANEL_HIDDEN
    # The sweep's label over every tab's plot. update_label keeps it current.
    for t in every_tab:
        t.figure.update_layout(title=_label_title(params.label))

    # The sections, top to bottom: Label/SN, then the tab's Plot sampling,
    # Ripple (range tabs only) and Click mode (its panel), each under a bold
    # title. Show / hide lives in its own popup (menu bar, H).
    right_sidebar = html.Div([
        # The sweep's label, which the user can change here (update_label).
        # Below it, what happened to the last change. That line is always two
        # lines tall, even when empty, so the sections below never move. A
        # longer message (a long label) is cut with "…" at the end of line 2.
        html.Div([
            html.Label("Label/SN", style=HEADING_STYLE),
            # Retake (#194), above the field, so it never sits under an empty
            # status line: this sweep is to be measured again. Its counters
            # stay, so the next sweep gets the same label and sublabel (main.py,
            # config_window.relabel), and Close Window and Close & Repeat skip
            # the Save Peak Info reminder. Every window starts with it off. It's
            # hidden in PlotSweep, which has no next sweep (offer_retake).
            dcc.Checklist(id='retake-box', options=[{'label': ' Retake', 'value': 'on'}], value=[],
                          style={'marginBottom': '6px'} if offer_retake else {'display': 'none'}),
            dcc.Input(id='label-input', type='text', value=params.label or '',
                      placeholder='No label', debounce=False, style=INPUT_STYLE),
            html.Div(id='label-status',
                     style={**NOTE_STYLE, 'marginTop': '4px', 'lineHeight': '1.2', 'height': '2.4em',
                            'display': '-webkit-box', 'WebkitBoxOrient': 'vertical',
                            'WebkitLineClamp': '2', 'overflow': 'hidden'}),
        ]),
        *[t.panel for t in every_tab],
    # A fixed width, so the graph beside it doesn't resize when the Bandwidth
    # settings appear or hide. It fits the widest item, the 150px Clear all button.
    ], style={'padding': '20px 10px', 'display': 'flex', 'flexDirection': 'column',
              'gap': '20px', 'fontSize': '14px', 'fontFamily': WINDOW_CSS_FONT,
              'width': '150px', 'flexShrink': 0})

    # ------------------------------------------------------------------
    # Horizontal menu bar (top of the window). The action buttons live
    # here instead of the sidebar; their ids are unchanged so all the
    # existing callbacks (and the Enter keybind) keep working.
    # ------------------------------------------------------------------
    NAV_BTN_STYLE = {
        'fontSize': '12px', 'padding': '2px 12px', 'border': 'none',
        'background': 'transparent', 'color': '#fff', 'cursor': 'pointer',
        'fontFamily': WINDOW_CSS_FONT,
    }
    NAV_OFF_STYLE = {**NAV_BTN_STYLE, 'opacity': 0.4, 'cursor': 'default'}   # a disabled button
    # Apply filter is off while the Overview is open, which it is first
    # (switch_tab): a filter across a gap would mix two ranges.
    range_open = overview is None

    # What the "Show / Hide" popup lists, as (value, label) per group: the
    # items of SH_ALL that some tab has.
    SH_ITEMS = {group: [(value, label) for value, label in items
                        if any(value in t.sh_keys for t in tabs)]
                for group, items in SH_ALL.items()}
    SH_KEYS = {group: [value for value, _ in items] for group, items in SH_ITEMS.items()}
    has_show_hide = any(SH_KEYS.values())

    top_navbar = html.Nav([
        html.Button('Save Raw Data...(S)', id='save-raw-btn', n_clicks=0, style=NAV_BTN_STYLE),
        html.Button(['Save Peak Info...(K)'], id='save-peak-btn', n_clicks=0, style=NAV_BTN_STYLE),
        html.Button('Apply Filter...(F)', id='apply-filter-btn', n_clicks=0, disabled=not range_open,
                    style=NAV_BTN_STYLE if range_open else NAV_OFF_STYLE),
        # Disabled when there's nothing to show or hide (no peaks, criteria or reference).
        html.Button('Show / Hide...(H)', id='show-hide-btn', n_clicks=0,
                    disabled=not has_show_hide,
                    style=NAV_BTN_STYLE if has_show_hide else NAV_OFF_STYLE),
        html.Button('Plot in Watt...', id='plot-watt-btn', n_clicks=0, style=NAV_BTN_STYLE),
        html.Div(id='plot-watt-dummy', style={'display': 'none'}),
        html.Button('Sweep Info...(I)', id='sweep-info-btn', n_clicks=0, style=NAV_BTN_STYLE),
        # Power Readout: live meter values in a modal (readout.PowerReadout).
        # Disabled when there is no readout, e.g. plotting a saved CSV.
        html.Button('Power Readout...(P)', id='readout-btn', n_clicks=0,
                    disabled=readout is None,
                    style=NAV_BTN_STYLE if readout is not None else NAV_OFF_STYLE),

        # Close & Repeat: close this plot window and auto-Run the next sweep
        # with the same parameters. Also bound to the Enter key (see the
        # clientside callback below). marginLeft: auto pushes it and Close
        # Window to the right edge.
        html.Button('Close & Repeat (Enter)', id='repeat-btn', n_clicks=0,
                    style={**NAV_BTN_STYLE, 'fontWeight': 'bold', 'marginLeft': 'auto'}),
        # Close Window: just close this plot window, like the window's own
        # close button. Both buttons may show the Save Peak Info reminder
        # first (on_close_or_repeat).
        html.Button('Close Window (W)', id='close-btn', n_clicks=0,
                    style={**NAV_BTN_STYLE}),
        # No visible button: the X shortcut clicks this to reset the plot's
        # zoom, like the modebar's Autoscale (see the clientside callback right
        # after KEY_SHORTCUTS).
        html.Button(id='reset-zoom-btn', n_clicks=0, style={'display': 'none'}),
    ], style={'display': 'flex', 'alignItems': 'center', 'gap': '4px',
              'padding': '2px 16px', 'backgroundColor': '#2c3e50'})

    # Status strip under the nav bar: one line, the newest message replaces the
    # last. Fixed height so the graph doesn't shift as messages come and go.
    # Opens with the auto-save result, if main.py auto-saved this sweep.
    if autosave_error:
        initial_status = _status("Autosave failed; use Save Raw Data.", error=True)
    elif autosaved_to:
        initial_status = _status(f"Autosaved: {os.path.basename(autosaved_to)}")
    else:
        initial_status = ""
    nav_status = html.Div(initial_status, id='nav-status', style={
        'height': '20px', 'lineHeight': '20px', 'padding': '0 30px',
        'fontSize': '12px', 'fontFamily': WINDOW_CSS_FONT,
        'backgroundColor': '#ecf0f1', 'overflow': 'hidden', 'whiteSpace': 'nowrap'})

    # ------------------------------------------------------------------
    # "Save Peak Info" dialog (peak_dialog.py): pick a peak file, then the
    # columns and the peaks in a table that previews the rows to save. The
    # peaks and their values come from every range tab (_range_tab), whose
    # Bandwidth markers (M2_STATES, one per tab) make its "custom" peak.
    # ------------------------------------------------------------------
    M2_STATES = [State(t.id('mode2-info-store'), 'data') for t in tabs]

    def _m2_of(m2s):
        """{tab key: its Bandwidth markers}, from the M2_STATES values."""
        return dict(zip((t.key for t in tabs), m2s))

    def _peak_choices(m2_of):
        """The peak dropdowns' options: every range tab's peaks in range order,
        under a heading per range when there are two or more. A range with no
        peak to save gets no heading."""
        options = []
        for t in tabs:
            choices = t.peak_choices(m2_of[t.key])
            if choices and len(tabs) > 1:
                options.append({'label': t.heading, 'value': f'__range{t.key}', 'disabled': True})
            options += choices
        return options

    def _row_values(peak, m2_of):
        """A row's values, from the tab its peak names (_range_tab's row_values)."""
        key = peak.split(':')[0]
        return tab_of[key].row_values(peak, m2_of[key])

    def _peak_name(peak, m2_of):
        """A peak's name in messages, like "1568.0 nm" (_range_tab's peak_name)."""
        key = peak.split(':')[0]
        return tab_of[key].peak_name(peak, m2_of[key])

    def _peak_file_options():
        """The File menu, with the recent files that still exist."""
        return pdlg.file_options([p for p in pf.recent_files(RECENT_PEAK_FILES)
                                  if os.path.isfile(p)])

    def _remember_peak_file(path):
        """Put path at the top of the recent files."""
        try:
            pf.remember(RECENT_PEAK_FILES, path)
        except OSError as e:
            # Nothing else depends on the list; the File menu just misses the file.
            log.warning("Could not update %s: %s", RECENT_PEAK_FILES, e)

    def _first_peak_file():
        """The file the dialog starts with: the file saved to last in this
        run, or a new file ('') when there's none or it's gone."""
        return _last_peak_file if _last_peak_file and os.path.isfile(_last_peak_file) else ''

    def _peak_folder(current):
        """Where the system's Open and Save dialogs start: the folder of the
        dialog's file, else of the newest recent file, else Peaks."""
        for path in [current] + pf.recent_files(RECENT_PEAK_FILES):
            if path and os.path.isdir(os.path.dirname(path)):
                return os.path.dirname(path)
        return os.path.abspath(PEAKS_DIR)

    MODAL_OVERLAY = {
        'position': 'fixed', 'top': 0, 'left': 0, 'right': 0, 'bottom': 0,
        'backgroundColor': 'rgba(0,0,0,0.45)', 'zIndex': 1000,
        'alignItems': 'center', 'justifyContent': 'center',
    }
    MODAL_HIDDEN = {**MODAL_OVERLAY, 'display': 'none'}
    MODAL_SHOWN  = {**MODAL_OVERLAY, 'display': 'flex'}

    # The sweep's sublabel column name (Params.sublabel), or None. It titles
    # the dialog's sublabel box and names the sublabel's column.
    sub_name = params.sublabel[0] if params.sublabel else None
    # Save Peak Info sits near the top of the window, not in the middle, so
    # its column lists have room to open below the table's header.
    PEAK_HIDDEN = {**MODAL_HIDDEN, 'alignItems': 'flex-start', 'paddingTop': f'{pdlg.TOP_GAP}px'}
    PEAK_SHOWN  = {**PEAK_HIDDEN, 'display': 'flex'}
    peak_modal = pdlg.modal(PEAK_HIDDEN, sub_name)

    # ------------------------------------------------------------------
    # "Apply Filter" modal — pick a smoothing filter and its parameters,
    # then draw the filtered channel-1 signal as the "Smoothed" trace, or
    # pick "Off" (last in the list) to remove it.
    # Each filter's parameter controls live in their own block; the dropdown
    # toggles which block is visible, so new filters can be added by dropping
    # in another block + a branch in `apply_filter`.
    # ------------------------------------------------------------------
    LABEL_STYLE = {'fontWeight': 'bold', 'display': 'block', 'marginBottom': '4px'}
    PARAM_LABEL_STYLE = {'fontSize': '13px', 'display': 'block', 'marginBottom': '4px'}
    filter_modal = html.Div(
        id='filter-modal',
        style=MODAL_HIDDEN,
        children=html.Div([
            html.Label('Select filter', style=LABEL_STYLE),
            dcc.Dropdown(
                id='filter-select',
                options=[{'label': name, 'value': val}
                         for val, name in FILTER_LABELS.items()]
                        + [{'label': 'Off', 'value': FILTER_OFF}],
                value=next(iter(FILTER_LABELS)),
                clearable=False, searchable=False,
                # Tall enough for every option so the menu never inner-scrolls
                # (default maxHeight is 200px); optionHeight default is 35px.
                optionHeight=35,
                maxHeight=300,
                style={'marginBottom': '12px'},
            ),
            # Hidden for "Off", which has no parameters.
            html.Div(id='filter-params', children=[
                html.Label('Parameters', style=LABEL_STYLE),
                # Two generic parameter inputs; their labels/visibility are set per
                # filter from FILTER_PARAMS by the `update_filter_params` callback.
                # parameter1 maps to the first param, parameter2 to the second.
                html.Label(id='param1-label', style=PARAM_LABEL_STYLE),
                dcc.Input(id='param1-input', type='number', step=1, value=21, debounce=False,
                          style={'width': '100%', 'boxSizing': 'border-box', 'marginBottom': '8px'}),
                html.Div(id='param2-row', children=[
                    html.Label(id='param2-label', style=PARAM_LABEL_STYLE),
                    dcc.Input(id='param2-input', type='number', step=1, value=3, debounce=False,
                              style={'width': '100%', 'boxSizing': 'border-box', 'marginBottom': '8px'}),
                ]),
            ]),
            html.Div(id='filter-modal-error',
                     style={'color': '#C0392B', 'fontSize': '12px',
                            'minHeight': '16px', 'marginBottom': '8px'}),
            html.Div([
                html.Button('Cancel (Esc)', id='filter-cancel', n_clicks=0),
                html.Button('Apply', id='filter-apply-confirm', n_clicks=0,
                            style={'marginLeft': '8px'}),
            ], style={'textAlign': 'right'}),
        ], style={'backgroundColor': 'white', 'padding': '20px 24px',
                  'borderRadius': '8px', 'width': '320px', 'minHeight': '350px',
                  'fontFamily': WINDOW_CSS_FONT,
                  'boxShadow': '0 4px 20px rgba(0,0,0,0.25)'}),
    )

    # ------------------------------------------------------------------
    # "Sweep Info" modal — read-only table of the sweep parameters, from
    # Params.describe(), so a field added to Params shows up on its own.
    # Rebuilt each time it opens: the label can change while the window is open.
    # ------------------------------------------------------------------
    _info_cell  = {'padding': '1px 12px 1px 0', 'whiteSpace': 'nowrap', 'verticalAlign': 'top'}
    _info_label = {**_info_cell, 'color': '#555'}
    _info_group = {'textAlign': 'left', 'paddingTop': '10px', 'paddingBottom': '2px'}

    def _sweep_info_rows():
        rows, last_group = [], None
        for group, label, text in params.describe():
            if group != last_group:
                style = {**_info_group, 'paddingTop': 0} if not rows else _info_group
                rows.append(html.Tr(html.Th(group, colSpan=2, style=style)))
                last_group = group
            rows.append(html.Tr([html.Td(label, style=_info_label),
                                 html.Td(text,  style=_info_cell)]))
        return rows

    sweep_info_modal = html.Div(
        id='sweep-info-modal',
        style=MODAL_HIDDEN,
        children=html.Div([
            html.H4('Sweep Info', style={'marginTop': 0}),
            html.Table(_sweep_info_rows(), id='sweep-info-table',
                       style={'borderCollapse': 'collapse', 'fontSize': '13px'}),
            html.Div(html.Button('Close (Esc)', id='sweep-info-close', n_clicks=0),
                     style={'textAlign': 'right', 'marginTop': '12px'}),
        ], style={'backgroundColor': 'white', 'padding': '20px 24px',
                  'borderRadius': '8px', 'width': '360px',
                  'maxHeight': '90vh', 'overflowY': 'auto',
                  'fontFamily': WINDOW_CSS_FONT,
                  'boxShadow': '0 4px 20px rgba(0,0,0,0.25)'}),
    )

    # ------------------------------------------------------------------
    # "Show / Hide" popup (menu bar, H): what the plot and the tables show.
    # Centered over a light backdrop like the Customize dialog, so the plot
    # stays in view while boxes are ticked. "All" and each group's "(all)" box
    # tick or clear their items (sync_show_hide). The boxes start from the
    # choices remembered in _hidden_items. Every checklist is always in the
    # layout so the callbacks can name it; a group this window doesn't have
    # is just empty and hidden.
    # ------------------------------------------------------------------
    sh_shown = {g: [k for k in keys if k not in _hidden_items] for g, keys in SH_KEYS.items()}
    sh_full = {g: len(sh_shown[g]) == len(SH_KEYS[g]) for g in SH_KEYS}

    def _sh_box(id_, label, ticked, shown=True):
        """One "(all)" checkbox over a group."""
        return dcc.Checklist(id=id_, options=[{'label': label, 'value': 'all'}],
                             value=['all'] if ticked else [], labelStyle={'display': 'block'},
                             style={'marginTop': '6px'} if shown else {'display': 'none'})

    def _sh_items(group, indent=True):
        return dcc.Checklist(id=f'sh-{group}',
                             options=[{'label': label, 'value': value}
                                      for value, label in SH_ITEMS[group]],
                             value=sh_shown[group], labelStyle={'display': 'block'},
                             style={'marginLeft': '20px'} if indent else {'marginTop': '6px'})

    show_hide_modal = html.Div(id='show-hide-modal', style=pt.DIALOG_HIDDEN, children=html.Div([
        html.Div('Show / Hide', style={'fontWeight': 'bold', 'fontSize': '16px', 'marginBottom': '6px'}),
        _sh_box('sh-all', 'All', all(sh_full.values())),
        _sh_box('sh-peak-all', 'Peak (all)', sh_full['peak'], bool(SH_ITEMS['peak'])),
        _sh_items('peak'),
        _sh_box('sh-width-all', 'Width (all)', sh_full['width'], bool(SH_ITEMS['width'])),
        _sh_items('width'),
        _sh_items('other', indent=False),
        html.Div([
            html.Div('Your choices carry over to the next plot while the program runs.',
                     style={'fontSize': '12px', 'color': '#888', 'maxWidth': '170px'}),
            html.Button('Close (Esc)', id='show-hide-close', n_clicks=0),
        ], style={'display': 'flex', 'justifyContent': 'space-between',
                  'alignItems': 'flex-end', 'gap': '24px', 'marginTop': '16px'}),
    ], style={'backgroundColor': 'white', 'padding': '18px 22px', 'borderRadius': '8px',
              'fontFamily': WINDOW_CSS_FONT, 'fontSize': '14px',
              'maxHeight': '90vh', 'overflowY': 'auto', 'boxSizing': 'border-box',
              'boxShadow': '0 4px 20px rgba(0,0,0,0.25)'}))

    # ------------------------------------------------------------------
    # "Power Readout" modal — the live meter readout (readout.PowerReadout),
    # polled by a dcc.Interval only while the modal is open. Opening starts
    # the readout, unless its Use Power Readout box is off; closing stops it.
    # Without a readout (plotting a saved CSV) the button is disabled and none
    # of this runs.
    # ------------------------------------------------------------------
    _ro_has_laser = readout is not None and readout.has_laser
    # The emission state the Laser On box last showed. refresh_readout pushes
    # the box only when readout.emission moves away from this (front-panel
    # button). Pushing it every tick could undo a click still in flight.
    _ro_shown = {'emission': readout is not None and readout.emission}
    _ro_cell  = {'padding': '2px 10px', 'textAlign': 'right', 'whiteSpace': 'nowrap',
                 'fontSize': '16px', 'fontVariantNumeric': 'tabular-nums'}
    _ro_head  = {**_ro_cell, 'fontSize': '13px', 'color': '#555', 'borderBottom': '1px solid #ccc'}
    # The three power columns are held wide enough for "-888.888 dBm" (99.8px
    # in 16px Tahoma, plus slack), so they don't shift as values gain or lose
    # digits. In an auto-layout table a cell's width is only a minimum:
    # anything wider still widens its column. Ch. (1-4) and Range (10 to
    # -70 dBm, at most 60px) never outgrow their headers, so they need none.
    _ro_head_fixed = {**_ro_head, 'width': '108px'}
    _ro_label = {'fontSize': '13px', 'display': 'inline-block', 'width': '120px'}
    _ro_row   = {'display': 'flex', 'alignItems': 'center', 'marginBottom': '4px'}
    _ro_input = {'width': '90px', 'fontSize': '14px', 'padding': '2px 5px', 'boxSizing': 'border-box'}
    # The read-back beside each field: what the meter and laser report now.
    _ro_actual = {'fontSize': '13px', 'color': '#555', 'marginLeft': '10px', 'whiteSpace': 'nowrap'}

    # A row with nothing to show (an unchecked channel, or every channel while
    # the readout is off): its dashes, and its channel's number, in gray.
    _ro_idle_row = {'color': '#aaa'}
    _ro_follow_text = " Use Range 1's (λ Start - λ Padding)"

    def _readout_actual():
        """Text for the two read-back spans (wavelength row, power row);
        dashes while the readout is off."""
        if readout is None:
            return '', ''
        actual = readout.actual if readout.enabled else dict.fromkeys(readout.actual)
        pm_s, lwl_s, ldbm_s = format_actual(actual, readout.has_laser)
        return f"PM {pm_s}, Laser {lwl_s}", f"Laser {ldbm_s}"

    def _readout_cells(rows):
        """The 16 value cells' text (channel 1's four first) and the 4 rows'
        styles, from read()'s output. None (not read yet, or the readout off)
        leaves dashes. A row with nothing to show is gray."""
        texts, styles = [], []
        for i in range(4):
            row = rows[i] if rows is not None else None
            if row is None:
                texts += ['—'] * 4
                live = (rows is None and readout is not None and readout.enabled
                        and i + 1 in readout.channels)
            else:
                texts += list(format_row(*row, readout.max_w[i]))
                live = True
            styles.append({} if live else _ro_idle_row)
        return texts, styles

    def _readout_disabled():
        """What's disabled now: everything but Use Power Readout while the
        readout is off; the λ field also while it follows the sweep's start
        (readout.following, which needs saved Parameters: here they're the
        Run's `params`, always saved); the power field and Laser On without a
        laser."""
        on = readout is not None and readout.enabled
        return {'laser': not (on and _ro_has_laser),
                'wl':    not on or readout.following(params),
                'other': not on}     # the follow box, Apply, Reset Max, the channel boxes

    def _readout_options(dis):
        """The options of Laser On, the follow box and the four channel boxes,
        with their disabled flags from _readout_disabled()."""
        return ([{'label': ' Laser On (L)', 'value': 'on', 'disabled': dis['laser']}],
                [{'label': _ro_follow_text, 'value': 'on', 'disabled': dis['other']}],
                [[{'label': f' {i}', 'value': i, 'disabled': dis['other']}] for i in range(1, 5)])

    _ro_dis = _readout_disabled()
    _ro_laser_opts, _ro_follow_opts, _ro_ch_opts = _readout_options(_ro_dis)
    _ro_texts, _ro_styles = _readout_cells(None)
    readout_modal = html.Div(
        id='readout-modal',
        style=MODAL_HIDDEN,
        children=html.Div([
            html.H4('Power Readout', style={'marginTop': 0}),
            # Same order as the config window's section: Use Power Readout with
            # Laser On under it, the λ field with the follow box under it, the
            # power field, then Apply / Reset Max.
            html.Div([
                dcc.Checklist(
                    id='readout-enable',
                    options=[{'label': ' Use Power Readout (P)', 'value': 'on'}],
                    value=['on'] if (readout is not None and readout.enabled) else []),
                dcc.Checklist(
                    id='readout-laser', options=_ro_laser_opts,
                    value=['on'] if (readout is not None and readout.emission) else []),
            ], style={'display': 'flex', 'flexDirection': 'column', 'gap': '4px',
                      'fontSize': '13px', 'marginBottom': '6px'}),
            html.Div([
                html.Label('λ (nm)', style=_ro_label),
                dcc.Input(id='readout-wl', type='text', style=_ro_input, disabled=_ro_dis['wl'],
                          value=format_wl(readout.wl_nm) if readout is not None else ''),
                html.Span(_readout_actual()[0], id='readout-wl-actual', style=_ro_actual),
            ], style=_ro_row),
            # Under the λ field, lined up with it.
            dcc.Checklist(
                id='readout-follow', options=_ro_follow_opts,
                value=['on'] if (readout is not None and readout.follow_start) else [],
                style={'fontSize': '13px', 'marginLeft': _ro_label['width'], 'marginBottom': '4px'}),
            html.Div([
                html.Label('TLS Power (dBm)', style=_ro_label),
                dcc.Input(id='readout-dbm', type='text', style=_ro_input, disabled=_ro_dis['laser'],
                          value=f"{readout.dbm:g}" if readout is not None else ''),
                html.Span(_readout_actual()[1], id='readout-dbm-actual', style=_ro_actual),
            ], style=_ro_row),
            html.Div([
                html.Button('Apply', id='readout-apply', n_clicks=0, disabled=_ro_dis['other']),
                html.Button('Reset Max', id='readout-reset', n_clicks=0, disabled=_ro_dis['other'],
                            style={'marginLeft': '8px'}),
            ], style={'marginTop': '6px'}),
            html.Div(id='readout-msg', style={'minHeight': '18px', 'fontSize': '13px', 'marginTop': '4px'}),
            # The rows stay put and only their cells' text changes, so the
            # channel boxes in the Ch. column keep their state between ticks.
            html.Table([
                html.Thead(html.Tr([html.Th(c, style={**_ro_head, 'textAlign': 'left'} if i == 0
                                            else _ro_head if i < 2 else _ro_head_fixed)
                                    for i, c in enumerate(READOUT_COLUMNS)])),
                html.Tbody([
                    html.Tr([html.Td(dcc.Checklist(
                                id={'type': 'readout-ch', 'ch': ch}, options=_ro_ch_opts[ch - 1],
                                value=[ch] if (readout is not None and ch in readout.channels) else []),
                                style={**_ro_cell, 'textAlign': 'left'})]
                            + [html.Td(_ro_texts[(ch - 1) * 4 + k], id=f'readout-c{ch}-{k}', style=_ro_cell)
                               for k in range(4)],
                            id=f'readout-row-{ch}', style=_ro_styles[ch - 1])
                    for ch in range(1, 5)]),
            ], style={'borderCollapse': 'collapse', 'marginTop': '6px'}),
            # Close & Repeat here does the same as the menu bar's button (and
            # Enter): close the window and auto-Run the next sweep.
            html.Div([
                html.Button('Close (Esc)', id='readout-close', n_clicks=0),
                html.Button('Close & Repeat (Enter)', id='readout-repeat-btn', n_clicks=0,
                            style={'marginLeft': '8px'}),
            ], style={'textAlign': 'right', 'marginTop': '12px'}),
            dcc.Interval(id='readout-tick', interval=DASH_REFRESH_MS, n_intervals=0, disabled=True),
        # The table is the widest thing in the box, and its fixed columns
        # (_ro_head_fixed) keep it one width, so the box doesn't resize as
        # readings change. Only a value wider than "-888.888 dBm" widens it.
        ], style={'backgroundColor': 'white', 'padding': '20px 24px',
                  'borderRadius': '8px', 'width': 'fit-content',
                  'fontFamily': WINDOW_CSS_FONT,
                  'boxShadow': '0 4px 20px rgba(0,0,0,0.25)'}),
    )

    # ------------------------------------------------------------------
    # The Save Peak Info reminder. With remind_save_peak (the config window's
    # "Remind Me to Save Peak Info"), Close Window and Close & Repeat
    # show this warning first until a Save in Save Peak Info goes through
    # (on_close_or_repeat). One text for both: each closes the window. It sits
    # above every other dialog, since Power Readout's own Close & Repeat can
    # open it on top of Power Readout. No keys: while it's open, every key is
    # ignored (see the key guard after the keybinds), so no key can proceed
    # out of habit.
    # ------------------------------------------------------------------
    REMINDER_HIDDEN = {**MODAL_HIDDEN, 'zIndex': 1100}
    REMINDER_SHOWN  = {**MODAL_SHOWN, 'zIndex': 1100}
    save_reminder_modal = html.Div(
        id='save-reminder-modal',
        style=REMINDER_HIDDEN,
        children=html.Div([
            html.H4('Peak Info Not Saved', style={'marginTop': 0}),
            html.Div('"Remind Me to Save Peak Info" is checked, but you haven\'t saved any '
                     'peak info for this sweep. Do you want to proceed anyway?',
                     style={'fontSize': '14px', 'lineHeight': '1.4'}),
            html.Div([
                html.Button('Cancel', id='save-reminder-cancel', n_clicks=0),
                html.Button('Proceed', id='save-reminder-proceed', n_clicks=0,
                            style={'marginLeft': '8px'}),
            ], style={'textAlign': 'right', 'marginTop': '16px'}),
        ], style={'backgroundColor': 'white', 'padding': '20px 24px',
                  'borderRadius': '8px', 'width': '360px',
                  'fontFamily': WINDOW_CSS_FONT,
                  'boxShadow': '0 4px 20px rgba(0,0,0,0.25)'}),
    )

    # Columns a table doesn't have in this window (see _table_absent).
    TABLE_ABSENT = _table_absent(params)

    app.layout = html.Div([
        top_navbar,
        nav_status,
        html.Div([
            # Takes all the width the sidebar leaves. Below 900px the page
            # scrolls sideways instead of squeezing the plot. With two or more
            # ranges, a tab bar over the plot picks the Overview or a range;
            # dcc.Tabs puts only the open tab's plot and tables on the page.
            html.Div(tabs[0].content if len(every_tab) == 1 else dcc.Tabs(
                id='range-tabs', value=every_tab[0].key,
                children=[dcc.Tab(label='Overview' if t is overview else f'Range {t.key}',
                                  value=t.key, children=t.content,
                                  style=TAB_STYLE, selected_style=TAB_SELECTED_STYLE)
                          for t in every_tab],
                style=TABS_STYLE, colors=TABS_COLORS),
                style={'flex': '1', 'minWidth': '900px'}),
            right_sidebar,
        ], style={'display': 'flex', 'alignItems': 'flex-start'}),
        *[store for t in every_tab for store in t.stores],
        # The open tab's key, for the menu bar's Apply filter and Plot in Watt.
        dcc.Store(id='open-tab', data=every_tab[0].key),
        dcc.Store(id='idle-store', data=None),
        # Each table's columns/decimals (starts from the remembered ones) and
        # which table (and tab) the Customize dialog is editing.
        dcc.Store(id='table-views', data=copy.deepcopy(_table_views)),
        dcc.Store(id='customize-table', data=None),
        dcc.Interval(id='idle-check', interval=shutdown.IDLE_POLL_MS, n_intervals=0),
        html.Div(id='idle-shutdown-dummy', style={'display': 'none'}),
        peak_modal,
        filter_modal,
        sweep_info_modal,
        readout_modal,
        show_hide_modal,
        pt.customize_modal([(t.key, t.peak_rows, set(_hidden_peaks.get(t.key, []))) for t in tabs]),
        save_reminder_modal,
    ])

    # ------------------------------------------------------------------
    # Callbacks
    # ------------------------------------------------------------------

    @app.callback(
        Output('nav-status', 'children', allow_duplicate=True),
        Input('save-raw-btn', 'n_clicks'),
        prevent_initial_call=True,
    )
    def save_raw(n_clicks):
        window = _window_holder.get('window')
        if window is None:
            return dash.no_update

        stem = f"{params.label}_{params.time}" if params.label else params.time
        result = window.create_file_dialog(
            FileDialog.SAVE,
            directory=os.path.abspath(RAW_DIR),
            save_filename=f"{stem}.csv",
            file_types=('CSV files (*.csv)', 'All files (*.*)'),
        )
        if not result:
            return dash.no_update   # cancelled: keep whatever the strip shows
        # SAVE_DIALOG returns a str on some versions, a tuple/list on others.
        file_path = result[0] if isinstance(result, (list, tuple)) else result
        # data/ref are the full-resolution per-channel lists; save_csv_raw pairs
        # them with params.channel to label columns Ch.<n> / Ch.<n>(Ref).
        save_csv_raw(datasets, params=params, file_path=file_path)
        return _status(f"Raw data saved: {os.path.basename(file_path)}")

    @app.callback(
        Output('plot-watt-dummy', 'children'),
        Input('plot-watt-btn', 'n_clicks'),
        State('open-tab', 'data'),
        prevent_initial_call=True,
    )
    def plot_watt(n_clicks, key):
        # Option A: build a standalone Plotly figure in linear (Watt) units and
        # open it in a SECOND pywebview window as a self-contained HTML file.
        # It's the open tab's range (_range_tab's _watt_figure), or every
        # range on the Overview (_overview_tab's).
        tab = overview if key == 'ov' else tab_of.get(key)
        if tab is None:
            return dash.no_update
        fig = tab.watt_figure()

        # Self-contained HTML (plotly.js inlined) so it opens offline / in the
        # packaged build, served by this window's own Dash server (see
        # watt_plot_page). This callback runs inside a Dash request, so
        # host_url is that server's address.
        _watt_page['html'] = fig.to_html(include_plotlyjs=True, config={'scrollZoom': True})
        watt_window = webview.create_window(
            f'{title} — Watt' + ('' if len(tabs) == 1 else ' (Overview)' if key == 'ov'
                                  else f' (Range {key})'),
            flask.request.host_url + 'watt-plot',
            width=1250, height=700, maximized=True,
        )
        watt_window.events.loaded += _apply_zoom
        return dash.no_update

    # The Watt plot page. It used to be a temp file opened by path, but
    # pywebview (6.2) never loads a local file in a window created after
    # start(): its check for a running file server reads a property off the
    # server class, which is always truthy, so no server starts for the file.
    _watt_page = {'html': ''}

    @app.server.route('/watt-plot')
    def watt_plot_page():
        return _watt_page['html']

    def _close_window(repeat):
        """Close the window. webview.start() returns, the code after it shuts
        the server down, and display_plot() returns `repeat` to the caller
        (main.py): True for Close & Repeat, which auto-Runs the next sweep;
        False for Close Window, like the window's own close button, so the
        config window waits for the user. From the Power Readout modal, the
        readout.stop() after webview.start() stops the readout, as the
        modal's Close would."""
        _repeat['flag'] = repeat
        window = _window_holder.get('window')
        if window is not None:
            window.destroy()

    # The Retake box, noted as it changes, so a window closed with its own X
    # still reports it.
    @app.callback(
        Input('retake-box', 'value'),
        prevent_initial_call=True,
    )
    def note_retake(value):
        _retake['on'] = bool(value)

    # Close & Repeat (the menu bar's, Power Readout's, or Enter) and Close
    # Window (or W). With the reminder on, no Save Peak Info gone through in
    # this window and Retake unchecked, they show the reminder instead, and
    # its Proceed closes the window the way the button would have. They read
    # the Retake box themselves, in case it was clicked just before.
    @app.callback(
        Output('save-reminder-modal', 'style'),
        Input('repeat-btn', 'n_clicks'),
        Input('readout-repeat-btn', 'n_clicks'),
        Input('close-btn', 'n_clicks'),
        State('retake-box', 'value'),
        prevent_initial_call=True,
    )
    def on_close_or_repeat(_menu_repeat, _readout_repeat, _close, retake):
        repeat = callback_context.triggered_id != 'close-btn'
        _retake['on'] = bool(retake)
        if remind_save_peak and not _peak_saved['ok'] and not _retake['on']:
            _reminder['repeat'] = repeat
            return REMINDER_SHOWN
        _close_window(repeat)
        return dash.no_update

    @app.callback(
        Output('save-reminder-modal', 'style', allow_duplicate=True),
        Input('save-reminder-cancel', 'n_clicks'),
        Input('save-reminder-proceed', 'n_clicks'),
        prevent_initial_call=True,
    )
    def answer_save_reminder(_cancel, _proceed):
        if callback_context.triggered_id == 'save-reminder-proceed':
            _close_window(_reminder['repeat'])
            return dash.no_update
        return REMINDER_HIDDEN

    # Opening a tab: note which tab is open, for the menu bar, show its part
    # of the sidebar, and turn Apply filter off on the Overview. In the
    # browser, so the sidebar switches with the tab bar.
    if len(every_tab) > 1:
        app.clientside_callback(
            """
            function(key) {
                var keys = __KEYS__;
                var off = key === 'ov';
                return [key].concat(keys.map(function (k) {
                    return k === key ? __SHOWN__ : __HIDDEN__;
                }), [off, off ? __OFF__ : __ON__]);
            }
            """.replace('__KEYS__', json.dumps([t.key for t in every_tab]))
               .replace('__SHOWN__', json.dumps(PANEL_STYLE))
               .replace('__HIDDEN__', json.dumps(PANEL_HIDDEN))
               .replace('__ON__', json.dumps(NAV_BTN_STYLE))
               .replace('__OFF__', json.dumps(NAV_OFF_STYLE)),
            Output('open-tab', 'data'),
            *[Output(t.id('panel'), 'style') for t in every_tab],
            Output('apply-filter-btn', 'disabled'),
            Output('apply-filter-btn', 'style'),
            Input('range-tabs', 'value'),
        )

    # Each modal overlay -> the button that dismisses it (Esc clicks it). The
    # keybinds below look up which modal, if any, is open.
    MODAL_CLOSE_BTNS = {
        'peak-modal': 'peak-cancel',
        'filter-modal': 'filter-cancel',
        'sweep-info-modal': 'sweep-info-close',
        'readout-modal': 'readout-close',
        'show-hide-modal': 'show-hide-close',
        'customize-modal': 'customize-close',
    }
    MODAL_IDS = list(MODAL_CLOSE_BTNS)
    # Modals where Enter still means Close & Repeat, through the modal's own
    # button. In any other open modal, Enter is left to the modal.
    MODAL_REPEAT_BTNS = {'readout-modal': 'readout-repeat-btn'}

    # Enter triggers Repeat, except while typing in a text/number field (e.g. a
    # label or temperature), in a dcc.Dropdown (Dash 4 renders its trigger as a
    # <button> with class dash-dropdown and its open menu as
    # dash-dropdown-content; it also preventDefaults Enter), or while a modal
    # not in MODAL_REPEAT_BTNS is open (Enter belongs to that modal's own
    # buttons and fields). A focused button or checkbox doesn't block Repeat:
    # WebView2 keeps a clicked button focused, and preventDefault stops that
    # button from also firing. Installed once via a document-level keydown
    # listener.
    app.clientside_callback(
        """
        function(n) {
            if (!window._repeatKeyBound) {
                window._repeatKeyBound = true;
                var modals = __MODALS__;
                var repeatBtns = __REPEAT_BTNS__;
                document.addEventListener('keydown', function(e) {
                    if (e.key !== 'Enter' || e.defaultPrevented) return;
                    var target = 'repeat-btn';
                    for (var i = 0; i < modals.length; i++) {
                        var m = document.getElementById(modals[i]);
                        if (m && m.style.display !== 'none') {
                            target = repeatBtns[modals[i]];
                            if (!target) return;
                            break;
                        }
                    }
                    var t = e.target;
                    var tag = t && t.tagName ? t.tagName.toUpperCase() : '';
                    if (tag === 'TEXTAREA' || tag === 'SELECT') return;
                    if (tag === 'INPUT' && !/^(checkbox|radio)$/i.test(t.type)) return;
                    if (t && t.closest && t.closest('.dash-dropdown, .dash-dropdown-content')) return;
                    e.preventDefault();
                    var btn = document.getElementById(target);
                    if (btn) btn.click();
                });
            }
            return '';
        }
        """.replace('__MODALS__', json.dumps(MODAL_IDS))
           .replace('__REPEAT_BTNS__', json.dumps(MODAL_REPEAT_BTNS)),
        Output('repeat-btn', 'title'),
        Input('repeat-btn', 'n_clicks'),
    )

    # Esc dismisses the open modal by clicking its button in MODAL_CLOSE_BTNS.
    # In a text or number field, the first Esc only leaves the field and keeps
    # what was typed (a debounced field sends its value then); the next Esc
    # closes the modal. An open dcc.Dropdown menu also gets Esc first: Dash 4's
    # menu closes on it and preventDefaults the event, so the modal stays open
    # until the next Esc.
    app.clientside_callback(
        """
        function(n) {
            if (!window._escKeyBound) {
                window._escKeyBound = true;
                var closers = __CLOSERS__;
                document.addEventListener('keydown', function(e) {
                    if (e.key !== 'Escape' || e.defaultPrevented) return;
                    for (var id in closers) {
                        var m = document.getElementById(id);
                        if (m && m.style.display !== 'none') {
                            var t = e.target;
                            var tag = t && t.tagName ? t.tagName.toUpperCase() : '';
                            if (tag === 'TEXTAREA' ||
                                    (tag === 'INPUT' && !/^(checkbox|radio)$/i.test(t.type))) {
                                e.preventDefault();
                                t.blur();
                                return;
                            }
                            var btn = document.getElementById(closers[id]);
                            if (btn) {
                                e.preventDefault();
                                btn.click();
                            }
                            return;
                        }
                    }
                });
            }
            return '';
        }
        """.replace('__CLOSERS__', json.dumps(MODAL_CLOSE_BTNS)),
        Output('sweep-info-close', 'title'),
        Input('sweep-info-close', 'n_clicks'),
    )

    # Letter shortcuts for the menu buttons: the key shown in a button's "(X)"
    # suffix clicks that button. Same focus guard as Enter (skipped while typing
    # in a text/number field or in a dropdown), ignored when a modifier is held
    # so e.g. Cmd/Ctrl+P (print) still works, and ignored while any modal is
    # open so a second one can't stack on top. The exceptions are in the Power
    # Readout modal: P clicks its Use Power Readout (P) box, and L its Laser
    # On (L) box (L does nothing anywhere else).
    # One document-level keydown listener serves every entry; add a key here
    # and a "(X)" to the button label to bind a new one.
    KEY_SHORTCUTS = {
        's': 'save-raw-btn',
        'k': 'save-peak-btn',
        'f': 'apply-filter-btn',
        'h': 'show-hide-btn',
        'i': 'sweep-info-btn',
        'p': 'readout-btn',
        'w': 'close-btn',
        'x': 'reset-zoom-btn',   # hidden; the callback after this listener resets the zoom
    }
    # The same for a button every tab has (id = name-<tab key>): the key
    # clicks the open tab's one, the only one on screen (the other tabs'
    # panels are display: none, so their offsetParent is null). For a
    # checkbox (Baseline View, range tabs only), the key clicks the box itself,
    # and a held key clicks it only once.
    TAB_KEY_SHORTCUTS = {
        'c': 'clear-btn',
        'v': 'ripple-view',
    }
    app.clientside_callback(
        """
        function(n) {
            if (!window._menuKeysBound) {
                window._menuKeysBound = true;
                var keys = __KEYS__;
                var tabKeys = __TAB_KEYS__;
                var modals = __MODALS__;
                var lastP = 0, lastL = 0;
                document.addEventListener('keydown', function(e) {
                    var key = (e.key || '').toLowerCase();
                    var id = keys[key], tabName = tabKeys[key];
                    if (!id && !tabName && key !== 'l') return;
                    if (e.metaKey || e.ctrlKey || e.altKey) return;
                    var t = e.target;
                    var tag = t && t.tagName ? t.tagName.toUpperCase() : '';
                    if (tag === 'TEXTAREA' || tag === 'SELECT') return;
                    if (tag === 'INPUT' && !/^(checkbox|radio)$/i.test(t.type)) return;
                    if (t && t.closest && t.closest('.dash-dropdown, .dash-dropdown-content')) return;
                    var ro = document.getElementById('readout-modal');
                    var roOpen = !!ro && ro.style.display !== 'none';
                    if (key === 'l') {
                        // L clicks Laser On (L), and only while Power Readout
                        // is open (the box is disabled while the readout is
                        // off). Like P below, but timed on its own: a held L,
                        // or an L within a second of the last one, does
                        // nothing, so a double press can't turn the laser on
                        // and back off.
                        if (!roOpen) return;
                        var nowL = Date.now(), quietL = e.repeat || nowL - lastL < 1000;
                        lastL = nowL;
                        if (quietL) return;
                        var laser = document.querySelector('#readout-laser input[type=checkbox]');
                        if (laser && !laser.disabled) laser.click();
                        return;
                    }
                    if (key === 'p') {
                        // P opens Power Readout, and inside it turns the readout
                        // on and off. As with the config window's checkbox keys,
                        // a held P, or a P within a second of the last one, does
                        // nothing, and each press restarts that second, so a
                        // double press can't open the window and then turn the
                        // readout off.
                        var now = Date.now(), quiet = e.repeat || now - lastP < 1000;
                        lastP = now;
                        if (quiet) return;
                        if (roOpen) {
                            var box = document.querySelector('#readout-enable input[type=checkbox]');
                            if (box && !box.disabled) box.click();
                            return;
                        }
                    }
                    for (var i = 0; i < modals.length; i++) {
                        var m = document.getElementById(modals[i]);
                        if (m && m.style.display !== 'none') return;
                    }
                    var btn = id ? document.getElementById(id)
                        : Array.prototype.find.call(
                              document.querySelectorAll('[id^="' + tabName + '-"]'),
                              function(b) { return b.offsetParent !== null; });
                    if (btn && btn.tagName !== 'BUTTON') {
                        if (e.repeat) return;
                        btn = btn.querySelector('input[type=checkbox]');
                    }
                    if (btn) btn.click();
                });
            }
            return '';
        }
        """.replace('__KEYS__', json.dumps(KEY_SHORTCUTS))
           .replace('__TAB_KEYS__', json.dumps(TAB_KEY_SHORTCUTS))
           .replace('__MODALS__', json.dumps(MODAL_IDS)),
        Output('save-peak-btn', 'title'),
        Input('save-peak-btn', 'n_clicks'),
    )

    # Ctrl+S clicks Save in Save Peak Info, while it's open. It works in a
    # field too, since a Ctrl key never types anything (the letter shortcuts
    # above skip fields). It leaves the field first, as a click on Save does:
    # a text column's box sends its text only then. preventDefault keeps the
    # browser from saving the page itself. Ctrl only, the Control key on the
    # Mac too; a held key saves once.
    app.clientside_callback(
        """
        function(n) {
            if (!window._saveKeyBound) {
                window._saveKeyBound = true;
                document.addEventListener('keydown', function(e) {
                    if (!e.ctrlKey || e.altKey || e.metaKey || (e.key || '').toLowerCase() !== 's') return;
                    var m = document.getElementById('peak-modal');
                    if (!m || m.style.display === 'none') return;
                    e.preventDefault();
                    if (e.repeat) return;
                    var f = document.activeElement;
                    if (f && f !== document.body && f.blur) f.blur();
                    setTimeout(function () {
                        var btn = document.getElementById('peak-save-confirm');
                        if (btn) btn.click();
                    }, 150);
                });
            }
            return '';
        }
        """,
        Output('peak-save-confirm', 'title'),
        Input('peak-save-confirm', 'n_clicks'),
    )

    # The key guard: while the Save Peak Info reminder is open, the window
    # ignores every key. That covers Enter, Esc and the letter shortcuts
    # above (P and L too, which act on Power Readout, and Power Readout may
    # be open under the reminder), and Enter or Space on a button that still
    # has the focus behind the reminder (WebView2 keeps a clicked button
    # focused). It listens on the document in the capture phase, which runs
    # before the listeners above and the page, and stops the key there.
    # The idle timeout's own capture listener on the document still runs,
    # so a key still counts as activity.
    app.clientside_callback(
        """
        function(n) {
            if (!window._reminderKeysBound) {
                window._reminderKeysBound = true;
                var swallow = function(e) {
                    var m = document.getElementById('save-reminder-modal');
                    if (m && m.style.display !== 'none') {
                        e.preventDefault();
                        e.stopPropagation();
                    }
                };
                ['keydown', 'keypress', 'keyup'].forEach(function(type) {
                    document.addEventListener(type, swallow, true);
                });
            }
            return '';
        }
        """,
        Output('save-reminder-cancel', 'title'),
        Input('save-reminder-cancel', 'n_clicks'),
    )

    # X (via the hidden reset-zoom-btn): autoscale both axes, the same as the
    # modebar's Autoscale or Reset axes for this plot. It must run in the
    # browser: Plotly then reports the change in relayoutData, and the tab's
    # resample callback redraws the curves for the full sweep. A reset sent from
    # the server wouldn't be reported, leaving the zoomed-in sampling in place.
    # The plot is the open tab's: a tab's graph (spectrum-<key>) is on the page
    # only while its tab is open. A locked y-axis (Baseline View) keeps its
    # range, as it does with Autoscale and a double-click: a call from code
    # isn't stopped by the lock, so this skips it.
    app.clientside_callback(
        """
        function(n) {
            var gd = document.querySelector('[id^="spectrum-"] .js-plotly-plot');
            if (gd) {
                var reset = {'xaxis.autorange': true};
                if (!(gd.layout.yaxis && gd.layout.yaxis.fixedrange)) reset['yaxis.autorange'] = true;
                Plotly.relayout(gd, reset);
            }
            return window.dash_clientside.no_update;
        }
        """,
        Output('reset-zoom-btn', 'title'),
        Input('reset-zoom-btn', 'n_clicks'),
        prevent_initial_call=True,
    )

    # Idle auto-close: track activity browser-side and, after IDLE_MS with none,
    # ask the server to close the window (once, via the _idleFired latch). Unlike
    # the config window (whose close already exits), a normal plot close loops
    # back to config — so the paired server callback sets the shared shutdown
    # flag to break main.py's loop. Capture-phase listeners so typing counts too.
    #
    # prevent_initial_call keeps this off the initial render: on load the store
    # must not be written, or the downstream callback fires immediately (its own
    # prevent_initial_call does NOT protect it from an upstream write during load,
    # e.g. a clientside no_update that serializes to null). Runs from the first
    # Interval tick on, where the init block sets _lastActivity fresh.
    app.clientside_callback(
        """
        function(n) {
            var now = Date.now();
            if (!window._idleActivityBound) {
                window._idleActivityBound = true;
                window._lastActivity = now;
                ['mousemove', 'mousedown', 'keydown', 'click', 'wheel', 'touchstart'].forEach(function(ev) {
                    document.addEventListener(ev, function() {
                        window._lastActivity = Date.now();
                    }, true);
                });
            }
            var idle = now - window._lastActivity;
            if (!window._idleFired && idle > __IDLE_MS__) {
                window._idleFired = true;
                return idle;
            }
            return window.dash_clientside.no_update;
        }
        """.replace('__IDLE_MS__', str(shutdown.IDLE_MS)),
        Output('idle-store', 'data'),
        Input('idle-check', 'n_intervals'),
        prevent_initial_call=True,
    )

    @app.callback(
        Output('idle-shutdown-dummy', 'children'),
        Input('idle-store', 'data'),
        prevent_initial_call=True,
    )
    def on_idle_timeout(idle_ms):
        # Act only on a real measured idle duration. A spurious/empty update (a
        # clientside no_update that serializes as null, or an initial-render
        # write) arrives as falsy and must be ignored — otherwise the window
        # closes the moment it opens.
        if not idle_ms:
            return dash.no_update
        log.info("Idle timeout (%.0f s idle) — closing plot window.", idle_ms / 1000)
        shutdown.request()
        window = _window_holder.get('window')
        if window is not None:
            window.destroy()
        return ''

    # ------------------------------------------------------------------
    # Save peak info: open the dialog, pick its file, keep its state
    # (pf-state) in step with the table's controls, draw the table, and Save
    # or Cancel.
    # ------------------------------------------------------------------
    def _fresh_peak_state(path, m2_of):
        """The dialog's state for the chosen file (its path, or '' for a new
        file), with a row for each range's default peak (_range_tab's
        default_peak; a range with none gets no row)."""
        if path:
            state = pdlg.file_state(path, _peak_decimals, sub_name, _peak_carried)
        else:
            state = pdlg.new_file_state(_peak_columns, _peak_decimals, sub_name, _peak_carried)
        for t in tabs:
            peak = t.default_peak(m2_of[t.key])
            if peak and not state['bad']:
                pdlg.add_row(state, peak)
        return state

    # Opening the dialog starts its state over, with the file saved to last.
    # The state is built here, in one response with the File menu: Dash drops
    # a callback's unfinished run when the callback fires again, so a state
    # left to update_peak_state could be lost to the table's controls firing it.
    @app.callback(
        Output('peak-modal', 'style'),
        Output('peak-file-select', 'options', allow_duplicate=True),
        Output('pf-state', 'data', allow_duplicate=True),
        Output('peak-label', 'value'),
        Output('peak-sublabel', 'value'),
        Output('peak-temperature', 'value'),
        Output('peak-earlier', 'value'),
        Output('peak-modal-error', 'children', allow_duplicate=True),
        Input('save-peak-btn', 'n_clicks'),
        *M2_STATES,
        prevent_initial_call=True,
    )
    def open_peak_modal(n_clicks, *m2s):
        # Label/SN and the sublabel start with the sweep's, and Temperature
        # and Earlier Rows with the ones saved last. An edit in the dialog is
        # for its Saves only: it never changes the sweep's label or sublabel.
        return (PEAK_SHOWN, _peak_file_options(), _fresh_peak_state(_first_peak_file(), _m2_of(m2s)),
                params.label or '', params.sublabel[1] if params.sublabel else '',
                _peak_temperature, _peak_earlier, '')

    # A pick in the File menu. Its value goes back to None, so it shows "File
    # Menu" again. "Open File…" asks the system's Open dialog for the file. A
    # file other than the dialog's own starts the state over, built here (see
    # open_peak_modal), and goes to the top of the recent files if it opens
    # without an error. The dialog's own file, or Cancel in the Open dialog,
    # changes nothing.
    @app.callback(
        Output('peak-file-select', 'value'),
        Output('peak-file-select', 'options'),
        Output('pf-state', 'data', allow_duplicate=True),
        Input('peak-file-select', 'value'),
        State('pf-state', 'data'),
        *M2_STATES,
        prevent_initial_call=True,
    )
    def pick_peak_file(value, state, *m2s):
        if value is None or not state:
            return dash.no_update, dash.no_update, dash.no_update
        path = '' if value == pdlg.NEW_FILE else value
        if value == pdlg.OPEN_FILE:
            window = _window_holder.get('window')
            result = None
            if window is not None:
                result = window.create_file_dialog(
                    FileDialog.OPEN,
                    directory=_peak_folder(state['path']),
                    file_types=('Excel files (*.xlsx)',),
                )
            if not result:
                return None, dash.no_update, dash.no_update
            path = os.path.abspath(result[0] if isinstance(result, (list, tuple)) else result)
        if path == state['path'] or (path and state['path'] and pf.same_file(path, state['path'])):
            return None, dash.no_update, dash.no_update
        new = _fresh_peak_state(path, _m2_of(m2s))
        if not path or new['bad']:
            return None, dash.no_update, new
        _remember_peak_file(path)
        return None, _peak_file_options(), new

    # Any other change is a control in the table: peak_dialog.update works
    # out the change from every control's current value.
    @app.callback(
        Output('pf-state', 'data'),
        Input({'type': 'pf-col', 'col': ALL}, 'value'),
        Input({'type': 'pf-name', 'col': ALL}, 'value'),
        Input({'type': 'pf-dec', 'col': ALL, 'step': ALL}, 'n_clicks'),
        Input({'type': 'pf-row', 'row': ALL}, 'value'),
        Input({'type': 'pf-text', 'row': ALL, 'col': ALL}, 'value'),
        Input({'type': 'pf-add', 'what': ALL}, 'value'),
        State('pf-state', 'data'),
        prevent_initial_call=True,
    )
    def update_peak_state(*rest):
        state = rest[-1]
        if not state:
            return dash.no_update
        current = {}
        for group in callback_context.inputs_list:
            for item in group:
                current.setdefault(item['id']['type'], []).append((item['id'], item.get('value')))
        changes = [(json.loads(t['prop_id'].rsplit('.', 1)[0]), t.get('value'))
                   for t in callback_context.triggered if t['prop_id'].startswith('{')]
        new = pdlg.update(state, changes, current)
        if new is None:
            return dash.no_update
        if new['mode'] == 'new':
            # A new file's columns and decimals carry over to the next one,
            # in this and later plot windows.
            _peak_columns[:] = pdlg.session_columns(new)
            _peak_decimals.clear()
            _peak_decimals.update(new['dec'])
        return new

    @app.callback(
        Output('pf-table', 'children'),
        Output('pf-file-path', 'children'),
        Output('pf-save-hint', 'children'),
        Output('pf-file-msg', 'children'),
        Output('peak-modal-error', 'children', allow_duplicate=True),
        Input('pf-state', 'data'),
        Input('peak-label', 'value'),
        Input('peak-temperature', 'value'),
        Input('peak-sublabel', 'value'),
        Input('peak-earlier', 'value'),
        *M2_STATES,
        prevent_initial_call=True,
    )
    def render_peak_dialog(state, label, temperature, sublabel, earlier, *m2s):
        # Any change also clears the last Save's error message.
        if not state:
            return [], '', '', '', ''
        m2_of = _m2_of(m2s)
        table = pdlg.table(state, _peak_choices(m2_of), lambda peak: _row_values(peak, m2_of),
                           label, temperature, sublabel, earlier or pf.MARK)
        return table, pdlg.file_line(state), pdlg.save_hint(state), pdlg.file_message(state), ''

    # Save goes through the page first. The Temperature box is a number
    # Input, which sends None both when it's empty and when the browser won't
    # take its text ("2e", or 23.25 with its 0.1 step), so only the page can
    # tell them apart: the box's validity, as peak_dialog.problem's entry.
    app.clientside_callback(
        """
        function(n) {
            var box = document.getElementById('peak-temperature');
            var v = box ? box.validity : {valid: true};
            return {n: n, temperature: v.valid ? '' : v.badInput ? 'number'
                                       : v.stepMismatch ? 'step' : 'range'};
        }
        """,
        Output('pf-save-request', 'data'),
        Input('peak-save-confirm', 'n_clicks'),
        prevent_initial_call=True,
    )

    @app.callback(
        Output('peak-modal', 'style', allow_duplicate=True),
        Output('nav-status', 'children', allow_duplicate=True),
        Output('peak-modal-error', 'children'),
        Input('peak-cancel', 'n_clicks'),
        Input('pf-save-request', 'data'),
        State('pf-state', 'data'),
        State('peak-label', 'value'),
        State('peak-temperature', 'value'),
        State('peak-sublabel', 'value'),
        State('peak-earlier', 'value'),
        *M2_STATES,
        prevent_initial_call=True,
    )
    def close_or_save_peak(cancel, request, state, label, temperature, sublabel, earlier, *m2s):
        if callback_context.triggered_id == 'peak-cancel':
            return PEAK_HIDDEN, dash.no_update, ''
        if not state or not request:
            return dash.no_update, dash.no_update, ''
        label = (label or '').strip()
        earlier = earlier or pf.MARK
        m2_of = _m2_of(m2s)
        trouble = pdlg.problem(state, label, lambda peak: _row_values(peak, m2_of),
                               lambda peak: _peak_name(peak, m2_of),
                               temperature, request.get('temperature', ''), earlier)
        if trouble:
            return dash.no_update, dash.no_update, trouble
        rows = [{**_row_values(r['peak'], m2_of), 'label': label, 'temperature': temperature,
                 **pdlg.entered(state, r, sublabel)} for r in state['rows']]

        window = _window_holder.get('window')
        if window is None:
            return dash.no_update, dash.no_update, "Window not ready."
        try:
            if state['mode'] == 'new':
                result = window.create_file_dialog(
                    FileDialog.SAVE,
                    directory=_peak_folder(state['path']),
                    save_filename='.xlsx',
                    file_types=('Excel files (*.xlsx)', 'All files (*.*)'),
                )
                if not result:
                    # User cancelled the file dialog — keep the modal open.
                    return dash.no_update, dash.no_update, ''
                path = result[0] if isinstance(result, (list, tuple)) else result
                if not path.lower().endswith('.xlsx'):
                    path += '.xlsx'
                added, earlier_rows = pf.save(path, rows, columns=pdlg.file_columns(state),
                                              decimals=state['dec'], earlier=earlier)
            else:
                path = state['path']
                added, earlier_rows = pf.save(path, rows, decimals=state['dec'], earlier=earlier)
        except pf.PeakFileError as e:
            return dash.no_update, dash.no_update, str(e)

        global _last_peak_file, _peak_temperature, _peak_earlier
        _last_peak_file = os.path.abspath(path)
        _peak_temperature = temperature
        _peak_carried.update(pdlg.carried(rows))
        _peak_earlier = earlier
        _peak_saved['ok'] = True   # the reminder (remind_save_peak) is satisfied
        _remember_peak_file(path)
        action = 'deleted' if earlier == pf.DELETE else 'marked old'
        log.info(f"Saved peak info: {path} (rows added {added}, earlier rows {action} {earlier_rows})")
        done = [f"{len(added)} new row" + ('s' if len(added) > 1 else '')]
        if earlier_rows:
            done.append(f"{len(earlier_rows)} earlier row{'s' if len(earlier_rows) > 1 else ''} {action}")
        return PEAK_HIDDEN, _status(f"Peak info saved: {os.path.basename(path)} ({', '.join(done)})"), ''

    # ------------------------------------------------------------------
    # Apply-filter modal: open / cancel / apply
    # ------------------------------------------------------------------
    @app.callback(
        Output('filter-modal', 'style'),
        Input('apply-filter-btn', 'n_clicks'),
        prevent_initial_call=True,
    )
    def open_filter_modal(n_clicks):
        return MODAL_SHOWN

    # Relabel the two generic parameter inputs (and their defaults) for the
    # selected filter, hiding the second input for single-parameter filters,
    # and all of them for "Off".
    @app.callback(
        Output('param1-label', 'children'),
        Output('param1-input', 'value'),
        Output('param2-label', 'children'),
        Output('param2-input', 'value'),
        Output('param2-row', 'style'),
        Output('filter-params', 'style'),
        Input('filter-select', 'value'),
    )
    def update_filter_params(filt):
        if filt == FILTER_OFF:
            return (dash.no_update,) * 5 + ({'display': 'none'},)
        specs = FILTER_PARAMS.get(filt, [])
        if not specs:
            return (dash.no_update,) * 6
        label1, default1 = specs[0]
        if len(specs) > 1:
            label2, default2 = specs[1]
            return label1, default1, label2, default2, {}, {}
        return label1, default1, dash.no_update, dash.no_update, {'display': 'none'}, {}

    # Apply draws the filter on the open tab's plot (its apply_filter). The
    # plot isn't an Output: set_props reaches whichever tab is open.
    @app.callback(
        Output('filter-modal', 'style', allow_duplicate=True),
        Output('filter-modal-error', 'children'),
        Input('filter-cancel', 'n_clicks'),
        Input('filter-apply-confirm', 'n_clicks'),
        State('filter-select', 'value'),
        State('param1-input', 'value'),
        State('param2-input', 'value'),
        State('open-tab', 'data'),
        prevent_initial_call=True,
    )
    def close_or_apply_filter(cancel, confirm, filt, parameter1, parameter2, key):
        triggered = callback_context.triggered[0]['prop_id']
        if 'filter-cancel' in triggered or key not in tab_of:   # off on the Overview
            return MODAL_HIDDEN, ""
        tab = tab_of[key]
        try:
            patched = tab.apply_filter(filt, parameter1, parameter2)
        except FilterError as e:
            return dash.no_update, str(e)
        set_props(tab.id('spectrum'), {'figure': patched})
        return MODAL_HIDDEN, ""

    # Sweep-info modal: open / close. Read-only, so there is nothing to apply.
    # Opening rebuilds the table, which picks up a changed label.
    @app.callback(
        Output('sweep-info-modal', 'style'),
        Output('sweep-info-table', 'children'),
        Input('sweep-info-btn', 'n_clicks'),
        Input('sweep-info-close', 'n_clicks'),
        prevent_initial_call=True,
    )
    def toggle_sweep_info(open_clicks, close_clicks):
        triggered = callback_context.triggered[0]['prop_id']
        if 'sweep-info-close' in triggered:
            return MODAL_HIDDEN, dash.no_update
        return MODAL_SHOWN, _sweep_info_rows()

    # The Label field (right panel). Each change is the sweep's label at once,
    # so even closing the window with its own X keeps it. Save raw data, Save
    # peak info and Sweep info read params.label, and so does main.py once the
    # window closes (config_window.relabel). A label that can't go into a file
    # name isn't used: the last good one stays. The sublabel follows it
    # (sublabel_for): a label counter moved back by one moves the sublabel's
    # counter back by one too. Every tab's plot title shows the label in use.
    _run_label = params.label or ''

    @app.callback(
        Output('label-status', 'children'),
        *[Output(t.id('spectrum'), 'figure', allow_duplicate=True) for t in every_tab],
        Input('label-input', 'value'),
        prevent_initial_call=True,
    )
    def update_label(text):
        text = text or ''
        error = _label_error(text)
        if error:
            used = f" Still using {params.label}." if params.label else " Still no label."
            return (html.Span(error + used, style={'color': '#c0392b'}),
                    *[dash.no_update for _ in every_tab])
        params.label = text or None
        if sublabel_for and params.sublabel:
            params.sublabel = sublabel_for(params.label) or params.sublabel
        titles = []
        for _ in every_tab:
            patched = Patch()
            patched['layout']['title']['text'] = _label_title(params.label)['text']
            titles.append(patched)
        if not text:
            status = "Label removed."
        elif text == _run_label:
            status = f"Back to the original label: {text}"
        else:
            status = f"Label updated: {text}"
        return (status, *titles)

    # Power-readout modal. Opening starts the readout (unless Use Power Readout
    # is off) and enables the poll, which runs while the modal is open, also
    # to show the off state; closing stops both. start() blocks for the
    # instrument check (~1 s).
    @app.callback(
        Output('readout-modal', 'style'),
        Output('readout-tick', 'disabled'),
        Input('readout-btn', 'n_clicks'),
        Input('readout-close', 'n_clicks'),
        prevent_initial_call=True,
    )
    def toggle_readout(open_clicks, close_clicks):
        if readout is None:
            return dash.no_update, dash.no_update
        if 'readout-close' in callback_context.triggered[0]['prop_id']:
            readout.stop()
            return MODAL_HIDDEN, True
        if readout.enabled:
            try:
                readout.start()
            except Exception:
                # check_inst now raises; a Dash callback would swallow it silently
                # and the modal would open with no rows and no explanation.
                log.exception("Power readout failed to start")
        return MODAL_SHOWN, False

    @app.callback(
        *[Output(f'readout-c{ch}-{k}', 'children') for ch in range(1, 5) for k in range(4)],
        *[Output(f'readout-row-{ch}', 'style') for ch in range(1, 5)],
        Output('readout-wl-actual', 'children'),
        Output('readout-dbm-actual', 'children'),
        Output('readout-laser', 'value'),
        Input('readout-tick', 'n_intervals'),
        prevent_initial_call=True,
    )
    def refresh_readout(_n):
        skip = (dash.no_update,) * (16 + 4 + 3)
        if readout is None:
            return skip
        if not readout.enabled:
            # Off: nothing is read, so the table shows dashes, all gray.
            texts, styles = _readout_cells(None)
            return (*texts, *styles, *_readout_actual(), dash.no_update)
        # wait=False: skip this tick rather than queue behind a worker thread
        # still mid-query (Dash runs callbacks on a pool, so ticks can overlap).
        rows = readout.read(wait=False)
        if rows is None:
            return skip
        laser = dash.no_update
        if readout.emission != _ro_shown['emission']:
            _ro_shown['emission'] = readout.emission
            laser = ['on'] if readout.emission else []
        texts, styles = _readout_cells(rows)
        return (*texts, *styles, *_readout_actual(), laser)

    # Use Power Readout and Use Range 1's (λ Start - λ Padding): session
    # settings on the readout, shared with the config window. Laser On
    # follows Use Power Readout (readout.set_enabled): turning the readout on
    # checks Laser On, moves the λ to the sweep's start if the follow box is
    # checked (readout.follow), and runs start() (the instrument check, then
    # its setup, which turns the laser on and sends the λ); off turns the
    # laser off and sends nothing else. Checking the follow box moves the
    # readout to the sweep's start too.
    @app.callback(
        Output('readout-laser', 'options'),
        Output('readout-laser', 'value', allow_duplicate=True),
        Output('readout-wl', 'disabled'),
        Output('readout-wl', 'value'),
        Output('readout-dbm', 'disabled'),
        Output('readout-follow', 'options'),
        Output('readout-apply', 'disabled'),
        Output('readout-reset', 'disabled'),
        Output({'type': 'readout-ch', 'ch': ALL}, 'options'),
        Output('readout-msg', 'children', allow_duplicate=True),
        Input('readout-enable', 'value'),
        Input('readout-follow', 'value'),
        prevent_initial_call=True,
    )
    def readout_settings(enable_value, follow_value):
        if readout is None:
            return (dash.no_update,) * 10
        msg = ''
        laser = dash.no_update
        if callback_context.triggered_id == 'readout-enable':
            on = 'on' in (enable_value or [])
            if on and not readout.enabled:
                readout.set_enabled(True)
                readout.follow(params)
                try:
                    readout.start()
                except Exception:
                    log.exception("Power readout failed to start")
                    msg = html.Span('Unavailable. See the log.', style={'color': 'red'})
            elif not on and readout.enabled:
                try:
                    readout.set_enabled(False)
                except Exception:
                    log.exception("Power readout: the laser didn't turn off")
                    msg = html.Span("Couldn't turn the laser off. See the log.", style={'color': 'red'})
            # Laser On shows what set_enabled made of it. Recorded first, so
            # refresh_readout doesn't push the box again; readout_controls,
            # which this box's new value fires, finds nothing to send.
            _ro_shown['emission'] = readout.emission
            laser = ['on'] if readout.emission else []
        else:
            readout.follow_start = 'on' in (follow_value or [])
            readout.follow(params)
        dis = _readout_disabled()
        laser_opts, follow_opts, ch_opts = _readout_options(dis)
        # The λ field shows the setting while it follows (grayed). Otherwise it
        # keeps what was typed, as in the config window.
        wl_value = format_wl(readout.wl_nm) if readout.following(params) else dash.no_update
        return (laser_opts, laser, dis['wl'], wl_value, dis['laser'], follow_opts,
                dis['other'], dis['other'], ch_opts, msg)

    # The channel boxes: which channels are shown and queried. Sends nothing
    # (readout.set_channels); the next tick fills the rows.
    @app.callback(
        *[Output(f'readout-row-{ch}', 'style', allow_duplicate=True) for ch in range(1, 5)],
        Input({'type': 'readout-ch', 'ch': ALL}, 'value'),
        prevent_initial_call=True,
    )
    def readout_channels(values):
        if readout is None:
            return (dash.no_update,) * 4
        readout.set_channels(ch for picked in values for ch in (picked or []))
        return tuple({} if (readout.enabled and ch in readout.channels) else _ro_idle_row
                     for ch in range(1, 5))

    @app.callback(
        Output('readout-msg', 'children'),
        Input('readout-apply', 'n_clicks'),
        Input('readout-laser', 'value'),
        Input('readout-reset', 'n_clicks'),
        State('readout-wl', 'value'),
        State('readout-dbm', 'value'),
        prevent_initial_call=True,
    )
    def readout_controls(_apply, laser_value, _reset, wl_text, dbm_text):
        if readout is None or not readout.enabled:
            return dash.no_update
        triggered = callback_context.triggered[0]['prop_id']
        if 'readout-laser' in triggered:
            on = 'on' in (laser_value or [])
            # Equal when refresh_readout or readout_settings pushed the box
            # itself: nothing to send.
            # Update _ro_shown only after set_emission, so a tick in between
            # can't push the old state back over this click.
            if on != readout.emission:
                readout.set_emission(on)
            _ro_shown['emission'] = on
            return ''
        if 'readout-reset' in triggered:
            readout.reset_max()
            return ''
        # Both fields are checked before anything is sent (readout.apply).
        err = readout.apply(wl_text, dbm_text)
        return html.Span(err or 'Applied.', style={'color': 'red' if err else 'blue'})

    # ------------------------------------------------------------------
    # Customize dialog: one modal for all the tables. The "Customize..."
    # link beside a table's caption opens it for that table (and its tab).
    # ------------------------------------------------------------------
    @app.callback(
        Output('customize-modal', 'style'),
        Output('customize-table', 'data'),
        Output('customize-title', 'children'),
        Output('customize-peaks', 'style'),
        Output('customize-reset', 'children'),
        Input({'type': 'tbl-open', 'table': ALL, 'range': ALL}, 'n_clicks'),
        Input('customize-close', 'n_clicks'),
        prevent_initial_call=True,
    )
    def toggle_customize(_opens, _close):
        trig = callback_context.triggered_id
        if trig == 'customize-close':
            return pt.DIALOG_HIDDEN, *([dash.no_update] * 4)
        if trig is None or not callback_context.triggered[0]['value']:
            return (dash.no_update,) * 5
        table = trig['table']
        if table == 'peak':
            # The Peaks list of the tab whose peak table opened the dialog.
            for t in tabs:
                set_props(f"customize-peaks-{t.key}",
                          {'style': {} if t.key == trig['range'] else {'display': 'none'}})
        # A decimals-only table (Pass/Fail) has no columns to show or move.
        reset = 'Reset decimals' if pt.TABLES[table].get('decimals_only') else 'Reset columns'
        return (pt.DIALOG_SHOWN, {'table': table, 'range': trig['range']}, pt.TABLES[table]['title'],
                {} if table == 'peak' else {'display': 'none'}, reset)

    @app.callback(
        Output('customize-columns', 'children'),
        Input('table-views', 'data'),
        Input('customize-table', 'data'),
    )
    def render_column_list(views, opened):
        if not opened:
            return []
        table = opened['table']
        return pt.column_list(table, views[table], TABLE_ABSENT[table])

    @app.callback(
        Output('table-views', 'data'),
        Input({'type': 'tbl-col-up', 'col': ALL}, 'n_clicks'),
        Input({'type': 'tbl-col-down', 'col': ALL}, 'n_clicks'),
        Input({'type': 'tbl-col-show', 'col': ALL}, 'value'),
        Input({'type': 'tbl-dec-down', 'col': ALL}, 'n_clicks'),
        Input({'type': 'tbl-dec-up', 'col': ALL}, 'n_clicks'),
        Input('customize-reset', 'n_clicks'),
        State('table-views', 'data'),
        State('customize-table', 'data'),
        prevent_initial_call=True,
    )
    def update_table_view(_up, _down, shows, _dec_down, _dec_up, _reset, views, opened):
        trig = callback_context.triggered_id
        if trig is None or opened is None:
            return dash.no_update
        table = opened['table']
        view = copy.deepcopy(views[table])
        if trig == 'customize-reset':
            view = pt.default_view(table)
        elif trig['type'] == 'tbl-col-show':
            cols = [item['id']['col'] for item in callback_context.inputs_list[2]]
            locked = pt.TABLES[table]['locked']
            hidden = {c for c, v in zip(cols, shows) if not v and c != locked}
            # A column this window doesn't list keeps its remembered choice.
            hidden |= {c for c in view['hidden'] if c in TABLE_ABSENT[table]}
            view['hidden'] = [c for c in view['order'] if c in hidden]
        else:
            # The column list is rebuilt after every change, and its fresh
            # buttons (n_clicks=0) fire this callback too: only a click counts.
            if not callback_context.triggered[0]['value']:
                return dash.no_update
            col = trig['col']
            if trig['type'] in ('tbl-col-up', 'tbl-col-down'):
                # Move it past the next column the dialog lists, stepping over
                # any this window doesn't have, so every click moves it. Only
                # this column changes place; the rest keep their order.
                up = trig['type'] == 'tbl-col-up'
                order = view['order']
                listed = [c for c in order if c not in TABLE_ABSENT[table]]
                k = listed.index(col) + (-1 if up else 1)
                if not 0 <= k < len(listed):
                    return dash.no_update
                order.remove(col)
                order.insert(order.index(listed[k]) + (0 if up else 1), col)
                view['hidden'] = [c for c in order if c in set(view['hidden'])]
            else:
                dec = pt.decimals_for(table, col, view)
                dec += 1 if trig['type'] == 'tbl-dec-up' else -1
                if not 0 <= dec <= pt.MAX_DECIMALS:
                    return dash.no_update
                view['decimals'][col] = dec
        if view == views[table]:
            return dash.no_update
        _table_views[table] = copy.deepcopy(view)   # kept for the next plot window
        return {**views, table: view}

    # ------------------------------------------------------------------
    # Show / hide popup (built above as show_hide_modal). Each tab applies
    # the choices to its own plot and tables (_range_tab's apply_show_hide).
    # ------------------------------------------------------------------
    @app.callback(
        Output('show-hide-modal', 'style'),
        Input('show-hide-btn', 'n_clicks'),
        Input('show-hide-close', 'n_clicks'),
        prevent_initial_call=True,
    )
    def toggle_show_hide(_open, _close):
        if callback_context.triggered_id == 'show-hide-close':
            return pt.DIALOG_HIDDEN
        return pt.DIALOG_SHOWN

    @app.callback(
        Output('sh-all', 'value'),
        Output('sh-peak-all', 'value'),
        Output('sh-peak', 'value'),
        Output('sh-width-all', 'value'),
        Output('sh-width', 'value'),
        Output('sh-other', 'value'),
        Input('sh-all', 'value'),
        Input('sh-peak-all', 'value'),
        Input('sh-peak', 'value'),
        Input('sh-width-all', 'value'),
        Input('sh-width', 'value'),
        Input('sh-other', 'value'),
        prevent_initial_call=True,
    )
    def sync_show_hide(all_box, peak_box, peak, width_box, width, other):
        """Ticking "All" or a group's "(all)" box ticks or clears its items,
        and each of those boxes stays ticked only while all its items are."""
        trig = callback_context.triggered_id
        if trig == 'sh-all':
            peak, width, other = (SH_KEYS[g] if all_box else [] for g in ('peak', 'width', 'other'))
        elif trig == 'sh-peak-all':
            peak = SH_KEYS['peak'] if peak_box else []
        elif trig == 'sh-width-all':
            width = SH_KEYS['width'] if width_box else []
        peak, width, other = peak or [], width or [], other or []
        full = {g: set(v) >= set(SH_KEYS[g])
                for g, v in (('peak', peak), ('width', width), ('other', other))}
        box = lambda on: ['all'] if on else []
        return box(all(full.values())), box(full['peak']), peak, box(full['width']), width, other

    @app.callback(
        Input('sh-peak', 'value'),
        Input('sh-width', 'value'),
        Input('sh-other', 'value'),
        prevent_initial_call=True,
    )
    def remember_show_hide(peak, width, other):
        shown = set(peak or []) | set(width or []) | set(other or [])
        # Remembered for the next plot window. An item this window doesn't
        # have keeps whatever was remembered for it.
        listed = {k for keys in SH_KEYS.values() for k in keys}
        _hidden_items.difference_update(listed)
        _hidden_items.update(listed - shown)

    # ------------------------------------------------------------------
    # Launch — Dash in a background thread, webview in main thread
    #
    # Use make_server (instead of app.run) so we hold a server handle and
    # can shut it down when the window closes. Otherwise the daemon thread
    # keeps the previous server alive on `port`, and the next call to
    # plot_plotly connects to that stale server (showing the old data).
    # ------------------------------------------------------------------
    from werkzeug.serving import make_server

    # Bind to port 0 so the OS hands out a *fresh, guaranteed-free* port on
    # every call. Reusing a fixed port (e.g. 8050) across repeated calls in
    # the main_single loop races with the previous server's teardown: the
    # socket can linger in TIME_WAIT and the new window connects to a stale
    # server, leaving the figure unresponsive until the next run.
    server = make_server('127.0.0.1', 0, app.server, threaded=True)
    bound_port = server.server_port
    # poll_interval=0.1 (vs werkzeug's 0.5 default) so thread.join() below
    # notices server.shutdown() ~5x faster on window close.
    thread = threading.Thread(
        target=lambda: server.serve_forever(poll_interval=0.1), daemon=True)
    thread.start()

    window = webview.create_window(
        title,
        f'http://127.0.0.1:{bound_port}',
        width=1200, height=800, maximized=True,
    )
    window.events.loaded += _apply_zoom
    _window_holder['window'] = window
    try:
        webview.start()
    finally:
        server.shutdown()
        thread.join()

    # The readout modal may have been open when the window closed. stop() is
    # idempotent and waits out a tick still in flight on a worker thread.
    if readout is not None:
        readout.stop()

    # repeat: True when the user clicked Repeat (or pressed Enter); the caller
    # uses this to auto-Run the next sweep. False on a normal window close.
    # retake: the Retake box as the window closed.
    return _repeat['flag'], _retake['on']


# ---------------------------------------------------------------------------
# Demo: run this file directly to test
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    from open_csv import plot_raw
    from inst_dummy import dummy_readout
    # csv_path = "Raw Data/hc13n_watt_reference.csv"
    csv_path = "Raw Data/unisearch-8560.csv"
    # Dummy instruments, so the Power Readout modal can be exercised here.
    plot_raw(csv_path, readout=dummy_readout("N7778C"))

