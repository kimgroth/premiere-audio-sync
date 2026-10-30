"""Cross-correlation used to locate a clip's audio inside the master timeline."""
import numpy as np
from scipy import fft as sfft

# Exponent of the partial PHAT weighting. 0 is plain cross-correlation, 1 is
# full phase transform. Partial whitening sharpens the peak on room audio
# without amplifying the noise floor as much as full PHAT does.
PHAT_ALPHA = 0.75


class MasterSpectrum:
    """Caches the FFT of the master timeline so each clip costs one FFT pair."""

    def __init__(self, master, max_clip_len):
        self.master = master.astype(np.float32, copy=False)
        self.n = sfft.next_fast_len(len(master) + max_clip_len, real=True)
        self.spec = sfft.rfft(self.master, self.n, workers=-1)
        self.mag = np.abs(self.spec)


def coarse_candidates(ms, clip, sr, k=3, min_overlap_s=2.0, separation_s=1.0):
    """Top-k positions (in samples, may be negative) of `clip`'s first sample in the master.

    Returns [(lag, psr)] best first, where psr is the peak-to-sidelobe ratio of
    the whitened correlation. These are only hypotheses; verification decides.
    """
    m_len, c_len = len(ms.master), len(clip)
    if c_len == 0 or not np.any(clip):
        return []
    cspec = sfft.rfft(clip.astype(np.float32, copy=False), ms.n, workers=-1)
    cross = ms.spec * np.conj(cspec)
    w = ms.mag * np.abs(cspec)
    cross /= np.power(w + 1e-6 * float(w.max()) + 1e-20, PHAT_ALPHA)
    r = sfft.irfft(cross, ms.n, workers=-1)

    # Lag k >= 0 sits at r[k]; negative lag -k sits at r[n - k].
    min_ov = int(min(min_overlap_s * sr, c_len * 0.5, max(m_len * 0.5, 1)))
    pos = r[: max(m_len - min_ov, 1)]
    neg_count = max(c_len - min_ov, 0)
    neg = r[ms.n - neg_count:] if neg_count else r[:0]
    valid = np.concatenate([neg, pos])
    mad = float(np.median(np.abs(valid - np.median(valid)))) * 1.4826 + 1e-12

    out = []
    guard = int(separation_s * sr)
    for _ in range(k):
        i = int(np.argmax(valid))
        if not np.isfinite(valid[i]):
            break
        out.append((i - neg_count, float(valid[i]) / mad))
        valid[max(i - guard, 0): i + guard + 1] = -np.inf
    return out


def window_lag(master_seg, clip_seg, sr, search_s):
    """Sub-sample lag of `clip_seg` inside `master_seg`, which starts `search_s`
    before the expected position. Returns (lag in seconds relative to the
    expected position, normalised correlation at the peak)."""
    n = sfft.next_fast_len(len(master_seg) + len(clip_seg), real=True)
    r = sfft.irfft(sfft.rfft(master_seg, n) * np.conj(sfft.rfft(clip_seg, n)), n)
    window = r[: len(master_seg) - len(clip_seg) + 1]
    i = int(np.argmax(window))
    frac = 0.0
    if 0 < i < len(window) - 1:
        y0, y1, y2 = window[i - 1], window[i], window[i + 1]
        denom = y0 - 2 * y1 + y2
        if denom < 0:
            frac = 0.5 * (y0 - y2) / denom
    seg = master_seg[i: i + len(clip_seg)]
    denom = np.sqrt(float(np.dot(seg, seg)) * float(np.dot(clip_seg, clip_seg))) + 1e-12
    ncc = float(np.dot(seg, clip_seg)) / denom
    return float((i + frac) / sr - search_s), ncc
