"""Decoding audio segments with ffmpeg, cached on disk."""
import hashlib
import os
import shutil
import subprocess

import numpy as np

CACHE_DIR = os.path.expanduser("~/Library/Caches/premiere-audio-sync")


def find_ffmpeg():
    for cand in (shutil.which("ffmpeg"), "/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg"):
        if cand and os.path.exists(cand):
            return cand
    raise RuntimeError("ffmpeg not found. Install it with `brew install ffmpeg`.")


def _cache_path(path, start, duration, sr):
    st = os.stat(path)
    key = f"{path}|{st.st_size}|{st.st_mtime_ns}|{start:.6f}|{duration:.6f}|{sr}"
    return os.path.join(CACHE_DIR, hashlib.sha1(key.encode()).hexdigest() + ".f32")


_stream_counts = {}


def audio_stream_count(path):
    if path not in _stream_counts:
        probe = find_ffmpeg().replace("ffmpeg", "ffprobe")
        out = subprocess.run([probe, "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                              "-of", "csv=p=0", path], capture_output=True, text=True).stdout
        _stream_counts[path] = len([l for l in out.splitlines() if l.strip()])
    return _stream_counts[path]


def load_segment(path, start, duration, sr, cache=True):
    """Mono float32 samples of `path` from `start` seconds for `duration` seconds.

    The result is always exactly round(duration * sr) samples long, zero padded
    where the media is shorter. Returns None when the file has no audio stream.
    """
    n = int(round(duration * sr))
    if n <= 0:
        return np.zeros(0, np.float32)
    cp = _cache_path(path, start, duration, sr) if cache else None
    if cp and os.path.exists(cp):
        data = np.fromfile(cp, dtype=np.float32)
    else:
        # A fast input seek to near the start, then an exact output seek for the
        # rest. Input-seeking to 0 makes ffmpeg keep AAC encoder priming
        # samples (1024 samples late), so small starts use output seek only.
        start = max(start, 0.0)
        pre = max(start - 2.0, 0.0) if start > 3.0 else 0.0
        cmd = [find_ffmpeg(), "-v", "error", "-nostdin"]
        if pre > 0:
            cmd += ["-ss", f"{pre:.6f}"]
        cmd += ["-i", path]
        streams = audio_stream_count(path)
        if streams == 0:
            return None
        if streams > 1:
            # Cameras often record each channel as its own stream; mix them all
            # so a silent channel 1 doesn't hide the mic on channel 3.
            ins = "".join(f"[0:a:{k}]" for k in range(streams))
            cmd += ["-filter_complex", f"{ins}amix=inputs={streams}:normalize=0[mix]", "-map", "[mix]"]
        cmd += ["-ss", f"{start - pre:.6f}", "-t", f"{duration:.6f}",
                "-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"]
        proc = subprocess.run(cmd, capture_output=True)
        if proc.returncode != 0:
            err = proc.stderr.decode(errors="replace")
            if "does not contain any stream" in err or "Output file #0 does not contain" in err \
                    or "matches no streams" in err:
                return None
            raise RuntimeError(f"ffmpeg failed on {os.path.basename(path)}: {err.strip()[-300:]}")
        data = np.frombuffer(proc.stdout, dtype=np.float32).copy()
        if data.size == 0:
            return None
        if cp:
            os.makedirs(CACHE_DIR, exist_ok=True)
            data.tofile(cp)
    if data.size < n:
        data = np.concatenate([data, np.zeros(n - data.size, np.float32)])
    return data[:n]
