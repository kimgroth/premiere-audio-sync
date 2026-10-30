"""Analyses a sequence (as exported by host.jsx) and proposes clip moves."""
import os

import numpy as np
from scipy import signal

from . import audio, correlate, planner
from .planner import Unit, MATCHED, UNMATCHED, SKIPPED, MASTER, LOCKED

ANALYSIS_SR = 8000           # master and clips are decoded once at this rate
COARSE_DECIMATE = 4          # coarse search runs at ANALYSIS_SR / 4 = 2 kHz
COARSE_SR = ANALYSIS_SR // COARSE_DECIMATE
COARSE_WINDOW_S = 60.0       # long clips are searched in windows of this length
CANDIDATES_PER_WINDOW = 3

# Verification: the clip is cut into short windows and each one is located
# independently near a candidate position. A real match makes most windows
# agree; a coincidental peak doesn't.
VERIFY_WINDOW_S = 4.0
VERIFY_SEARCH_S = 0.25       # each window may sit this far from the candidate
VERIFY_MAX_WINDOWS = 30
AGREE_TOLERANCE_S = 0.015    # allows for people moving relative to the mics
MIN_WINDOW_NCC = 0.15
MIN_AGREEING = 2
MIN_AGREE_FRACTION = 0.4
SINGLE_WINDOW_NCC = 0.4      # clips with only one usable window need a strong one
DRIFT_MIN_SPAN_S = 60.0
AUDIO_SAMPLE_TICKS = 254016000000 // 48000


def _sec(ticks, tps):
    return ticks / tps


def build_units(seq, master_track):
    """Groups linked track items into units and classifies them."""
    items = {it["id"]: it for it in seq["items"]}
    tracks = {t["id"]: t for t in seq["tracks"]}
    parent = {i: i for i in items}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for it in seq["items"]:
        for other in it.get("linked", []):
            if other in items:
                parent[find(it["id"])] = find(other)
    groups = {}
    for it in seq["items"]:
        groups.setdefault(find(it["id"]), []).append(it)

    tpf = seq["sequence"]["ticksPerFrame"]
    units = []
    for members in groups.values():
        members.sort(key=lambda m: (m["track"][0] != "A", m["startTicks"]))
        audio_items = [m for m in members if m["track"].startswith("A")]
        rep = max(audio_items, key=lambda m: m["endTicks"] - m["startTicks"]) if audio_items else members[0]
        has_video = any(m["track"].startswith("V") for m in members)
        u = Unit(id=rep["id"], items=members, anchor_track=rep["track"], status=MATCHED,
                 snap=tpf if has_video else AUDIO_SAMPLE_TICKS)
        u.rep = rep
        u.name = rep["name"]
        u.master_items = [m for m in members if m["track"] == master_track]
        if u.master_items:
            u.status = MASTER
        elif any(tracks[m["track"]]["locked"] for m in members):
            u.status = LOCKED
        else:
            reason = special_reason(members)
            if reason:
                u.status = SKIPPED
                u.notes.append(reason)
        units.append(u)
    units.sort(key=lambda u: (u.anchor_track, u.start))
    return units


def special_reason(members):
    for m in members:
        if m.get("isAdjustment"):
            return "adjustment layer"
        if m.get("isSequence"):
            return "nested sequence"
        if m.get("isMerged"):
            return "merged clip"
        sp = m.get("speed")
        if m.get("reversed") or (sp is not None and abs(sp - 1.0) > 1e-6):
            return "speed changed"
        if not m.get("mediaPath"):
            return "no media file"
        if not os.path.exists(m["mediaPath"]):
            return "media offline"
    return None


def _item_audio(it, tps, t0, t1, sr):
    """Audio of track item `it` for the timeline range [t0, t1) seconds, or None."""
    start = _sec(it["startTicks"], tps)
    end = _sec(it["endTicks"], tps)
    a, b = max(t0, start), min(t1, end)
    if b <= a:
        return None, a
    src = _sec(it["inTicks"], tps) + (a - start)
    return audio.load_segment(it["mediaPath"], src, b - a, sr), a


def timeline_signal(master_items, tps, t0, t1, sr):
    """Master track audio for timeline seconds [t0, t1), zeros where there's no clip."""
    n = int(round((t1 - t0) * sr))
    out = np.zeros(max(n, 0), np.float32)
    for it in master_items:
        seg, a = _item_audio(it, tps, max(t0, 0), t1, sr)
        if seg is None:
            continue
        i = int(round((a - t0) * sr))
        j = min(i + len(seg), n)
        if j > i >= 0:
            out[i:j] = seg[: j - i]
    return out


def _normalise(x):
    x = x - float(x.mean()) if x.size else x
    peak = float(np.abs(x).max()) if x.size else 0.0
    return x / peak if peak > 0 else x


def verify(clip, master, pos, sr):
    """Checks a candidate clip-start position (seconds) window by window.

    Returns a dict with the agreeing window count, usable window count, the
    clip-start position implied by the agreeing windows, mean ncc and drift.
    """
    dur = len(clip) / sr
    w = int(VERIFY_WINDOW_S * sr)
    search = int(VERIFY_SEARCH_S * sr)
    step = max(VERIFY_WINDOW_S / 2, (dur - VERIFY_WINDOW_S) / VERIFY_MAX_WINDOWS)
    starts = np.arange(0.0, max(dur - VERIFY_WINDOW_S, 0.0) + 1e-9, step)
    rms = [float(np.sqrt(np.mean(clip[int(a * sr): int(a * sr) + w] ** 2))) for a in starts]
    loud = max(rms, default=0.0)
    results = []  # (window start in clip seconds, lag, ncc)
    for a, level in zip(starts, rms):
        if level < max(1e-4, 0.05 * loud):
            continue
        c = clip[int(a * sr): int(a * sr) + w]
        m0 = int(round((pos + a) * sr)) - search
        m1 = m0 + len(c) + 2 * search
        if m1 <= 0 or m0 >= len(master):
            continue
        m = np.zeros(m1 - m0, np.float32)
        lo, hi = max(m0, 0), min(m1, len(master))
        m[lo - m0: hi - m0] = master[lo:hi]
        if float(np.sqrt(np.mean(m ** 2))) < 1e-4:
            continue  # master is silent here (gap between files)
        lag, ncc = correlate.window_lag(m, c, sr, VERIFY_SEARCH_S)
        results.append((a, lag, ncc))
    out = {"agree": 0, "total": len(results), "pos": pos, "ncc": 0.0, "drift": None}
    good = [r for r in results if r[2] >= MIN_WINDOW_NCC]
    if not good:
        return out
    # The lag most windows agree with (a median can fall between two clusters).
    lags = np.array([r[1] for r in good])
    support = [(int(np.sum(np.abs(lags - l) <= AGREE_TOLERANCE_S)), r[2]) for l, r in zip(lags, good)]
    center = lags[max(range(len(good)), key=lambda i: support[i])]
    agreeing = [r for r in good if abs(r[1] - center) <= AGREE_TOLERANCE_S]
    out["agree"] = len(agreeing)
    out["ncc"] = float(np.mean([r[2] for r in agreeing]))
    out["pos"] = pos + float(np.median([r[1] for r in agreeing]))
    times = np.array([r[0] + VERIFY_WINDOW_S / 2 for r in agreeing])
    if len(agreeing) >= 3 and times.max() - times.min() >= DRIFT_MIN_SPAN_S:
        lags = np.array([r[1] for r in agreeing])
        slope, intercept = np.polyfit(times, lags, 1)
        out["drift"] = float(slope * dur)
        out["pos"] = pos + float(intercept)  # offset at the clip's first sample
    return out


def accepted(v):
    if v is None:
        return False
    if v["total"] == 1:
        return v["agree"] == 1 and v["ncc"] >= SINGLE_WINDOW_NCC
    return v["agree"] >= MIN_AGREEING and v["agree"] >= MIN_AGREE_FRACTION * v["total"]


def locate(clip, ms, ref):
    """Best verified position (seconds) of `clip` in the reference timeline `ref`.

    `clip` and `ref` are normalised ANALYSIS_SR signals and `ms` is the coarse
    spectrum of `ref`. Returns verify()'s dict for the best candidate, or None.
    """
    coarse = signal.resample_poly(clip, 1, COARSE_DECIMATE).astype(np.float32)
    # Long clips are searched in windows: clock drift smears the peak over a
    # long correlation, and a window also copes with a silent start or end.
    win = int(COARSE_WINDOW_S * COARSE_SR)
    if len(coarse) <= win * 1.5:
        windows = [0]
    else:
        windows = [0, (len(coarse) - win) // 2, len(coarse) - win]
    candidates = []
    for w0 in windows:
        seg = coarse[w0: w0 + win] if len(windows) > 1 else coarse
        if not np.any(seg):
            continue
        for lag, _ in correlate.coarse_candidates(ms, _normalise(seg), COARSE_SR, k=CANDIDATES_PER_WINDOW):
            p = (lag - w0) / COARSE_SR
            if all(abs(p - q) > 0.5 for q in candidates):
                candidates.append(p)
    best = None
    for p in candidates:
        v = verify(clip, ref, p, ANALYSIS_SR)
        if best is None or (v["agree"], v["ncc"]) > (best["agree"], best["ncc"]):
            best = v
    return best


def unit_clip(u, tps):
    """The unit's representative audio at ANALYSIS_SR, normalised; None if it has none."""
    rep = u.rep
    dur = _sec(rep["endTicks"] - rep["startTicks"], tps)
    clip = audio.load_segment(rep["mediaPath"], _sec(rep["inTicks"], tps), dur, ANALYSIS_SR)
    if clip is None or not np.any(clip):
        return None
    return _normalise(clip)


def set_match(u, v, tps, via=None):
    u.status = MATCHED
    u.best = v
    u.via = via
    u.out_of_order = False
    u.confidence = v["agree"] / v["total"]
    u.drift_ms = v["drift"] * 1000.0 if v["drift"] is not None else None
    u.match_pos = v["pos"]
    new_start = int(round(v["pos"] * tps))
    u.delta = planner._round_to(new_start - u.rep["startTicks"], u.snap)


def master_spans(units):
    """(start, end) ticks of each master unit's master-track item, in timeline order."""
    masters = sorted((u for u in units if u.status == MASTER), key=lambda u: u.start)
    return masters, [(min(i["startTicks"] for i in u.master_items), max(i["endTicks"] for i in u.master_items))
                     for u in masters]


def anchor_of(u, spans):
    """Index of the master clip a matched unit was located against (most overlap)."""
    s0, s1 = u.rep["startTicks"] + u.delta, u.rep["endTicks"] + u.delta
    best, best_ov = None, 0
    for k, (m0, m1) in enumerate(spans):
        ov = min(s1, m1) - max(s0, m0)
        if ov > best_ov:
            best, best_ov = k, ov
    if best is None:  # outside all master clips: the last one starting before it
        before = [k for k, (m0, _) in enumerate(spans) if m0 <= s0]
        best = before[-1] if before else 0
    return best


def enforce_chronology(units, tolerance):
    """Clips on a track were recorded in order. Per track, keeps the matched units
    forming the strongest chain that stays in that order without overlapping;
    the rest are matches that can't be right and become unmatched.

    Two matches anchored to different master clips may overlap: opening a gap
    in the master between those clips fixes that (see open_master_gaps)."""
    _, spans = master_spans(units)
    by_track = {}
    for u in units:
        if u.status == MATCHED:
            u.anchor = anchor_of(u, spans)
            by_track.setdefault(u.anchor_track, []).append(u)
    rejected = []
    for us in by_track.values():
        us.sort(key=lambda u: u.rep["startTicks"])
        span = [(u.rep["startTicks"] + u.delta, u.rep["endTicks"] + u.delta) for u in us]
        weight = [u.best["agree"] + u.best["ncc"] for u in us]
        score, prev = list(weight), [-1] * len(us)
        for j in range(len(us)):
            for i in range(j):
                fits = span[i][1] <= span[j][0] + tolerance or us[i].anchor < us[j].anchor
                if fits and score[i] + weight[j] > score[j]:
                    score[j], prev[j] = score[i] + weight[j], i
        keep, k = set(), int(np.argmax(score)) if us else -1
        while k >= 0:
            keep.add(k)
            k = prev[k]
        for idx, u in enumerate(us):
            if idx not in keep:
                u.status = UNMATCHED
                u.out_of_order = True
                rejected.append(u)
    return rejected


def open_master_gaps(units, tolerance, frame):
    """Moves master clips (and everything matched against them) right where
    clips recorded in between need more room than the master's layout allows.

    Earlier master clips never move; each gap is the minimum that keeps every
    track in order. Overlaps up to `tolerance` are measurement noise between
    butted files and are nudged instead. Returns the gaps (ticks) per master clip.
    """
    masters, spans = master_spans(units)
    shift = [0] * len(masters)
    by_track = {}
    for u in units:
        if u.status == MATCHED:
            u.anchor = anchor_of(u, spans)
            by_track.setdefault(u.anchor_track, []).append(u)
    need = {}  # master index -> [(earlier master index, required extra separation)]
    for us in by_track.values():
        us.sort(key=lambda u: u.rep["startTicks"])
        for a, b in zip(us, us[1:]):
            overlap = (a.rep["endTicks"] + a.delta) - (b.rep["startTicks"] + b.delta)
            if overlap > tolerance and a.anchor < b.anchor:
                need.setdefault(b.anchor, []).append((a.anchor, overlap))
    for k in range(1, len(masters)):
        req = max([shift[k - 1]] + [shift[i] + r for i, r in need.get(k, [])])
        shift[k] = -(-req // frame) * frame
    for k, m in enumerate(masters):
        m.delta = shift[k]
        if shift[k] > shift[k - 1] if k else shift[k] > 0:
            m.notes.append(f"moved {(shift[k] - (shift[k - 1] if k else 0)) / 254016000000:+.2f}s "
                           "to make room for clips recorded before it")
    for us in by_track.values():
        for u in us:
            u.delta += shift[u.anchor]
        for a, b in zip(us, us[1:]):
            overlap = (a.rep["endTicks"] + a.delta) - (b.rep["startTicks"] + b.delta)
            if 0 < overlap <= tolerance:
                nudge = -(-overlap // b.snap) * b.snap
                b.delta += nudge
                b.notes.append(f"nudged {nudge / 254016000000 * 1000:.0f} ms to butt against the previous clip")
    return shift


def reference_signal(units, track, tps, end_s):
    """Timeline audio of the matched units on `track`, placed at their synced positions."""
    out = np.zeros(int(end_s * ANALYSIS_SR) + 1, np.float32)
    for u in units:
        if u.status != MATCHED or u.anchor_track != track:
            continue
        clip = unit_clip(u, tps)
        if clip is None:
            continue
        i = int(round(u.match_pos * ANALYSIS_SR))
        lo, hi = max(i, 0), min(i + len(clip), len(out))
        if hi > lo:
            out[lo:hi] = clip[lo - i: hi - i]
    return out


def analyze(seq, master_track, progress=lambda *a: None):
    tps = seq["sequence"]["ticksPerSecond"]
    tpf = seq["sequence"]["ticksPerFrame"]
    units = build_units(seq, master_track)
    master_items = [it for it in seq["items"] if it["track"] == master_track]
    usable_master = [it for it in master_items if not special_reason([it])]
    warnings = []
    if not master_items:
        raise ValueError(f"Master track {master_track} has no clips.")
    if len(usable_master) < len(master_items):
        warnings.append("Some master clips are offline or special clips and were ignored for matching.")

    to_match = [u for u in units if u.status == MATCHED]
    for u in to_match:
        u.status, u.best, u.via, u.out_of_order, u.no_audio = UNMATCHED, None, None, False, False
    progress("Decoding master audio", 0, len(to_match))
    end_s = max(_sec(it["endTicks"], tps) for it in master_items)
    master = _normalise(timeline_signal(usable_master, tps, 0.0, end_s, ANALYSIS_SR))
    max_clip = max((u.rep["endTicks"] - u.rep["startTicks"] for u in to_match), default=0)
    pad = int(min(_sec(max_clip, tps), COARSE_WINDOW_S * 1.5) * COARSE_SR) + 1

    def coarse_spectrum(ref):
        return correlate.MasterSpectrum(_normalise(signal.resample_poly(ref, 1, COARSE_DECIMATE).astype(np.float32)), pad)

    ms = coarse_spectrum(master)
    for k, u in enumerate(to_match):
        progress(f"Matching {u.name}", k, len(to_match))
        try:
            clip = unit_clip(u, tps)
            if clip is None:
                u.no_audio = True
                continue
            v = locate(clip, ms, master)
            u.best = v
            if accepted(v):
                set_match(u, v, tps)
        except Exception as e:  # one bad file shouldn't stop the whole run
            u.notes.append(f"error: {e}")
            u.no_audio = True
    del ms
    enforce_chronology(units, tpf)

    # Clips that didn't match the master get another chance against tracks
    # that are now synced (e.g. a second recorder, or other camera clips).
    tried = set()
    for _ in range(3):
        refs = sorted({u.anchor_track for u in units if u.status == MATCHED and u.anchor_track != master_track},
                      key=lambda t: -sum(1 for u in units if u.status == MATCHED and u.anchor_track == t))
        found = False
        for track in refs:
            todo = [u for u in to_match if u.status == UNMATCHED and not u.no_audio
                    and u.anchor_track != track and (u.id, track) not in tried]
            if not todo:
                continue
            synced_end = max(_sec(u.rep["endTicks"] + u.delta, tps) for u in units if u.status == MATCHED)
            ref = reference_signal(units, track, tps, max(end_s, synced_end))
            rms = coarse_spectrum(ref)
            for k, u in enumerate(todo):
                progress(f"Retrying {u.name} against {track}", k, len(todo))
                tried.add((u.id, track))
                v = locate(unit_clip(u, tps), rms, ref)
                if accepted(v) and (u.best is None or not accepted(u.best) or u.out_of_order):
                    set_match(u, v, tps, via=track)
                    found = True
                elif u.best is None or (v and v["agree"] > u.best["agree"] and not u.out_of_order):
                    u.best = v
        enforce_chronology(units, tpf)
        if not found:
            break
    progress("Planning moves", len(to_match), len(to_match))
    open_master_gaps(units, tpf, tpf)

    for u in to_match:
        if u.status == MATCHED:
            if u.via:
                u.notes.append(f"matched via {u.via}")
            if u.drift_ms is not None and abs(u.drift_ms) > 1000.0 * tpf / tps:
                u.notes.append(f"drift {u.drift_ms:+.0f} ms over the clip (synced at its start)")
        elif u.no_audio:
            u.notes.append("no audio")
        elif u.out_of_order:
            u.notes.append("its best match breaks the clip order on this track")
        else:
            b = u.best
            u.notes.append("no confident match")

    final, plan_warnings, demoted = planner.plan(units, tpf, shift_tolerance=tps // 1000)
    warnings += plan_warnings
    ops = planner.order_ops(units, final)
    return {
        "master": master_track,
        "warnings": warnings,
        "units": [{
            "id": u.id,
            "name": u.name,
            "track": u.anchor_track,
            "tracks": sorted({i["track"] for i in u.items}),
            "items": [i["id"] for i in u.items],
            "status": u.status,
            "demoted": demoted.get(u.id, 0),
            "startTicks": u.start,
            "newStartTicks": u.start + final[u.id],
            "deltaTicks": final[u.id],
            "matchDeltaTicks": u.delta if u.status == MATCHED else None,
            "via": getattr(u, "via", None),
            "confidence": round(float(u.confidence), 3),
            "windows": [u.best["agree"], u.best["total"]] if getattr(u, "best", None) else [0, 0],
            "ncc": round(float(u.best["ncc"]), 3) if getattr(u, "best", None) else 0.0,
            "driftMs": getattr(u, "drift_ms", None) if u.status == MATCHED else None,
            "notes": u.notes,
        } for u in units],
        "ops": [{"unit": u.id, "items": [i["id"] for i in u.items], "deltaTicks": d} for u, d in ops],
    }
