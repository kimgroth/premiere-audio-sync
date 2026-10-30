"""Synthetic 'same room, different mics' recordings with known offsets."""
import subprocess

import numpy as np
from scipy import signal
from scipy.io import wavfile

SR = 48000
TPS = 254016000000
TPF_25 = TPS // 25


def scene(seconds, seed=0):
    """Speech-like audio: band-limited noise gated by random syllable envelopes."""
    rng = np.random.default_rng(seed)
    n = int(seconds * SR)
    noise = rng.standard_normal(n)
    b, a = signal.butter(4, [150, 4000], btype="band", fs=SR)
    voiced = signal.lfilter(b, a, noise)
    env = np.zeros(n)
    t = 0
    while t < n:
        length = int(rng.uniform(0.08, 0.35) * SR)
        if rng.random() < 0.7:
            env[t:t + length] = np.hanning(length)[: n - t] * rng.uniform(0.3, 1.0)
        t += length + int(rng.uniform(0.02, 0.25) * SR)
    return (voiced * env).astype(np.float32)


def mic(x, seed, gain=0.6, noise=0.02, lowpass=None):
    """Same sound through a different mic: filtered, scaled, with its own noise floor."""
    rng = np.random.default_rng(seed)
    y = x * gain
    if lowpass:
        b, a = signal.butter(2, lowpass, fs=SR)
        y = signal.lfilter(b, a, y)
    # a short room reflection
    d = int(0.012 * SR)
    y = y + 0.3 * np.concatenate([np.zeros(d), y[:-d]])
    return (y + noise * rng.standard_normal(len(y))).astype(np.float32)


def write_wav(path, x):
    peak = float(np.abs(x).max()) or 1.0
    wavfile.write(path, SR, (x / peak * 0.8 * 32767).astype(np.int16))


def write_video(path, audio_x=None, seconds=None):
    """Tiny H.264 video, with the given audio track (or none)."""
    seconds = seconds or len(audio_x) / SR
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c=gray:s=64x36:r=25:d={seconds}"]
    if audio_x is not None:
        wav = str(path) + ".src.wav"
        write_wav(wav, audio_x)
        cmd += ["-i", wav, "-c:a", "aac", "-b:a", "128k", "-shortest"]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", str(path)]
    subprocess.run(cmd, check=True)


def ticks(seconds):
    return int(round(seconds * TPS))


def item(iid, track, path, start_s, dur_s, in_s=0.0, linked=(), **kw):
    d = {
        "id": iid, "track": track, "name": iid, "mediaType": "Video" if track[0] == "V" else "Audio",
        "startTicks": ticks(start_s), "endTicks": ticks(start_s + dur_s),
        "inTicks": ticks(in_s), "outTicks": ticks(in_s + dur_s), "mediaPath": str(path),
        "speed": 1.0, "reversed": False, "isSequence": False, "isMerged": False, "isAdjustment": False,
        "linked": list(linked),
    }
    d.update(kw)
    return d


def sequence(items, tracks, locked=()):
    return {
        "sequence": {"name": "test", "id": "x", "ticksPerFrame": TPF_25, "ticksPerSecond": TPS,
                     "endTicks": max(i["endTicks"] for i in items)},
        "tracks": [{"id": t, "kind": "video" if t[0] == "V" else "audio", "name": t, "locked": t in locked}
                   for t in tracks],
        "items": items,
    }
