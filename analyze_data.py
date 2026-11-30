"""
analyze_data.py - Helper functions for data processing

Functions:
    combine_scans(scans)    Combine multiple scans for dynamic range scans
    peak_detection(data)    Find peaks and their bases and FWHMs
    find_bandwidth(wl, dbm, idx, y_offset, search_range)    Find the full width of the dip at idx, measured y_offset dB above its bottom, and whether both edges were found
"""
import numpy as np
from scipy.signal import find_peaks, peak_widths
import logging

from structs import Peak, Width, Params

log = logging.getLogger(__name__)

# Samples on each side of a base that the interpolated base averages (#188).
INTERP_HALF = 10

def combine_scans(scans):
    """Combines multiple scans. If scans has one scan, it just return the scan as a combined data.
    - Unit is Watt
    
       scans: list of list, [[Ch.1, ...] <- 1st scan, [Ch.1, ...]]
 
    Return:
        combined: [Ch.1, ...]
    """
    def combine(series):
        result = series[0].copy()
        for arr in series[1:]:
            mask = ~np.isnan(arr)
            result[mask] = arr[mask]
        return result

    return [combine(col) for col in zip(*scans)]


def _side_level(y, i):
    """Base i's level for the interpolated base (#188, experimental): the mean
    of the INTERP_HALF samples on each side of it, leaving out the base itself,
    which find_peaks picked for being the highest. Near an end of the range it
    uses the samples that exist: a slice stops at the end by itself, but the
    start needs max(0, ...), since a negative start counts from the end."""
    return np.concatenate([y[max(0, i - INTERP_HALF):i], y[i + 1:i + 1 + INTERP_HALF]]).mean()


def peak_detection(x: np.ndarray, tmp_y: np.ndarray, tune=None):
    # scipy's peak_widths requires float64 buffers; PM data is read as float32
    # y = np.asarray(data[1], dtype=np.float64)

    # increment on x-axis, assume the increment is constant between samples
    d_x = round(x[1] - x[0], 7) # nm
    
    # Find peaks
    # tunable parameters: prominence, distance, etc.
    # Absorption dips point down in dBm, but find_peaks/peak_widths only locate
    # maxima, so run them on a flipped copy (#90). Everything that comes back as
    # a y-value is negated again on the way out; depths/widths are unaffected.
    y = -tmp_y
    # Assume a peak should be deeper than 3/4 of global max-min
    simple_prominence = (np.max(y) - np.min(y)) * 0.5
    simple_distance = int(len(y)/4)
    peak_indices, peak_properties = find_peaks(y, width=1,rel_height=0.5, prominence=simple_prominence, distance=simple_distance)

    log.info(f"Peak(s) found: {len(peak_indices)}")
    if len(peak_indices) == 0:
        return None

    left_bases_is   = peak_properties['left_bases']
    right_bases_is  = peak_properties['right_bases']
    
    # left_ips, right_ips are fractional indices (interpolated positions)
    # Find peak depths - Max
    max_peak_depths = np.array([max(p-l, p-r) for p, l, r in zip(y[peak_indices], y[left_bases_is], y[right_bases_is])])
    
    max_widths, max_fwhm_dbm, max_l_ips, max_r_ips = peak_widths(y, peak_indices, rel_height=0.5, prominence_data=(max_peak_depths, left_bases_is, right_bases_is))
    
    # Find peak depths - Averaged
    avg_peak_depths = np.array([round(p-(l+r)/2, 7) for p, l, r in zip(y[peak_indices], y[left_bases_is], y[right_bases_is])])
    
    avg_widths, avg_fwhm_dbm, avg_l_ips, avg_r_ips = peak_widths(y, peak_indices, rel_height=0.5, prominence_data=(avg_peak_depths, left_bases_is, right_bases_is))

    # Find peak depths - Interpolated (#188, experimental): from the straight
    # line through the two bases' averaged levels, read at the peak. The
    # samples are evenly spaced, so the line can run on sample indices. A base
    # is always on its side of the peak, never at it, so frac can't divide by 0.
    l_mean = np.array([_side_level(y, i) for i in left_bases_is])
    r_mean = np.array([_side_level(y, i) for i in right_bases_is])
    frac = (peak_indices - left_bases_is) / (right_bases_is - left_bases_is)
    interp_peak_depths = y[peak_indices] - (l_mean + (r_mean - l_mean) * frac)

    interp_widths, interp_fwhm_dbm, interp_l_ips, interp_r_ips = peak_widths(y, peak_indices, rel_height=0.5, prominence_data=(interp_peak_depths, left_bases_is, right_bases_is))

    # Each base's level as plotted: the dip's bottom plus the depth.
    bottom = tmp_y[peak_indices]

    return Peak(
        x_idx = peak_indices,
        x_nm  = x[peak_indices],
        l_idx = left_bases_is,
        r_idx = right_bases_is,
        max   = Width(
            l_nm  = np.array([x[int(ip)] + (ip % 1.0) * d_x for ip in max_l_ips]),
            r_nm  = np.array([x[int(ip)] + (ip % 1.0) * d_x for ip in max_r_ips]),
            w_pm  = np.array([(w * d_x) * 1000 for w in max_widths]),
            w_y   = -max_fwhm_dbm,
            depth = max_peak_depths,
            base  = bottom + max_peak_depths,
        ),
        avg = Width(
            l_nm  = np.array([x[int(ip)] + (ip % 1.0) * d_x for ip in avg_l_ips]),
            r_nm  = np.array([x[int(ip)] + (ip % 1.0) * d_x for ip in avg_r_ips]),
            w_pm  = np.array([(w * d_x) * 1000 for w in avg_widths]),
            w_y   = -avg_fwhm_dbm,
            depth = avg_peak_depths,
            base  = bottom + avg_peak_depths,
        ),
        min = Width(
            l_nm  = np.array([x[int(ip)] + (ip % 1.0) * d_x for ip in peak_properties['left_ips']]),
            r_nm  = np.array([x[int(ip)] + (ip % 1.0) * d_x for ip in peak_properties['right_ips']]),
            w_pm  = [(w * d_x) * 1000 for w in peak_properties['widths']],
            w_y   = -peak_properties['width_heights'],
            depth = peak_properties['prominences'],
            base  = bottom + peak_properties['prominences'],
        ),
        interp = Width(
            l_nm  = np.array([x[int(ip)] + (ip % 1.0) * d_x for ip in interp_l_ips]),
            r_nm  = np.array([x[int(ip)] + (ip % 1.0) * d_x for ip in interp_r_ips]),
            w_pm  = np.array([(w * d_x) * 1000 for w in interp_widths]),
            w_y   = -interp_fwhm_dbm,
            depth = interp_peak_depths,
            base  = bottom + interp_peak_depths,
        ),
        # Flipped back to the plot's sign, like w_y.
        l_mean = -l_mean,
        r_mean = -r_mean,
    )

def find_bandwidth(wl, tmp_dbm, idx, y_offset, search_range):
    """Full width of the dip at idx, measured y_offset dB above its bottom.

    Each side looks outward from idx, at most search_range samples, for the
    first sample at or above that level. Returns (left_nm, right_nm, width_pm,
    found). found is False when a side reached the end of its search without
    getting there: that edge then sits at the end of the search, so the width
    is cut short. Only x-positions are returned, so the flipped sign used
    below never reaches the caller.
    """
    # The search below is written for an upward peak; dips point down in dBm,
    # so work on a flipped copy (#90). Note this makes the local `dbm` the
    # opposite sign from the caller's — see the marker clamp in plot.py.
    dbm = -tmp_dbm
    height = float(dbm[idx]) - y_offset
    # The searches compare in float64, as float(dbm[i]) <= height does, even on
    # float32 data: a numpy float64 isn't narrowed to the array's type.
    level = np.float64(height)
    i_min = max(0, idx - search_range)
    # len(wl) - 1 (not len(wl)): the right side reads dbm[i] at i == i_max, so i_max must stay a valid index or it raises IndexError at the spectrum's end.
    i_max = min(len(wl) - 1, idx + search_range)

    # Left side: the nearest sample at or below height in (i_min, idx], else
    # i_min. Vectorized (rather than a sample-by-sample walk) so a wide search
    # stays fast; the result is the same.
    hits = np.flatnonzero(dbm[i_min + 1:idx + 1] <= level)
    i = i_min + 1 + int(hits[-1]) if hits.size else i_min
    left_found = float(dbm[i]) <= height
    left_ip = i
    if dbm[i] < height:
        if dbm[i + 1] != dbm[i]:
            left_ip += (height - dbm[i]) / (dbm[i + 1] - dbm[i])

    # Right side: the nearest sample at or below height in [idx, i_max), else i_max.
    hits = np.flatnonzero(dbm[idx:i_max] <= level)
    i = idx + int(hits[0]) if hits.size else i_max
    right_found = float(dbm[i]) <= height
    right_ip = i
    if dbm[i] < height:
        if dbm[i - 1] != dbm[i]:
            right_ip -= (height - dbm[i]) / (dbm[i - 1] - dbm[i])

    width_ip = right_ip - left_ip
    d_x      = round(wl[1] - wl[0], 7)

    left_nm  = wl[int(left_ip)]  + (left_ip  % 1.0) * d_x
    right_nm = wl[int(right_ip)] + (right_ip % 1.0) * d_x
    width_pm = width_ip * d_x * 1000

    return left_nm, right_nm, width_pm, left_found and right_found


def exam_peak(pk: Peak, params: Params, r):
    """Check one peak of range r against that range's Pass/Fail criteria.

    The wavelength range picks the peak: of the peaks inside it (both ends
    included), the one with the largest Depth_max, whatever the base. That
    peak's depth and width, measured from params.crit_base[r] ('max', 'avg',
    'min' or 'interp': Depth_avg and FWHM_avg in the peak table for 'avg', and so on),
    are then checked against the depth and width ranges. A depth or width
    range left at 0 to 0 isn't checked.

    Returns a dict:
      verdict  'Pass', 'Fail', or None when every criterion is 0 (test off)
      base     which base the depth and width are measured from
      peak     the tested peak's number (1-based), or None when none was picked
      note     why no peak was tested, or '' when one was
      checks   [wavelength, depth, width], each {'range': (lo, hi), or None
               when not set; 'value': the tested peak's value or None;
               'result': 'Pass', 'Fail', or None when not checked}
    """
    def in_between(x, crit):
        return crit[0] <= x <= crit[1]

    base = params.crit_base[r]
    crit_loc, crit_dep, crit_wid = params.crit_wl[r], params.crit_depth[r], params.crit_width[r]

    # No criteria is given
    if sum(map(sum, [crit_loc, crit_dep, crit_wid])) == 0:
        return {'verdict': None, 'base': base, 'peak': None, 'note': '', 'checks': []}

    # The wavelength range always counts once the test is on; it's what
    # picks the peak, so without a peak in it the test fails.
    checks = [{'range': crit_loc, 'value': None, 'result': 'Fail'},
              {'range': crit_dep if sum(crit_dep) != 0 else None, 'value': None, 'result': None},
              {'range': crit_wid if sum(crit_wid) != 0 else None, 'value': None, 'result': None}]
    if pk is None:
        return {'verdict': 'Fail', 'base': base, 'peak': None, 'note': 'No peak detected',
                'checks': checks}

    # If there are multiple peaks in the crit_loc range, the deepest by max
    # base is chosen (the first of equally deep ones), as the peak table's
    # "(deepest)" tag is. So the base never changes which peak is tested.
    inside = [i for i in range(len(pk.x_nm)) if in_between(pk.x_nm[i], crit_loc)]
    if not inside:
        return {'verdict': 'Fail', 'base': base, 'peak': None,
                'note': 'No peak in the wavelength range', 'checks': checks}
    i = max(inside, key=lambda j: pk.max.depth[j])
    widths = getattr(pk, base)

    for check, value in zip(checks, (pk.x_nm[i], widths.depth[i], widths.w_pm[i])):
        check['value'] = float(value)
        if check['range'] is not None:
            check['result'] = 'Pass' if in_between(value, check['range']) else 'Fail'
    verdict = 'Fail' if any(c['result'] == 'Fail' for c in checks) else 'Pass'
    return {'verdict': verdict, 'base': base, 'peak': i + 1, 'note': '', 'checks': checks}


if __name__ == "__main__":
    data = np.loadtxt("test_2026-05-11_14-44_converted.csv", skiprows=2, delimiter=',')
    print(peak_detection(data[:,0], data[:, 1]))