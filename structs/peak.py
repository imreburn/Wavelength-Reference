from dataclasses import dataclass
import numpy as np

@dataclass
class Width:
    l_nm : np.ndarray
    r_nm : np.ndarray
    w_pm : np.ndarray
    w_y  : np.ndarray
    depth: np.ndarray
    base : np.ndarray   # the level the depth is measured from, as plotted (dB or dBm)

@dataclass
class Peak:
    x_idx: np.ndarray
    x_nm : np.ndarray
    l_idx: np.ndarray
    r_idx: np.ndarray
    max  : Width
    avg  : Width
    min  : Width
    # Experimental (#188): the interpolated base, a straight line through the
    # two bases' averaged levels (l_mean at l_idx, r_mean at r_idx, as
    # plotted), read at the peak.
    interp: Width
    l_mean: np.ndarray
    r_mean: np.ndarray
