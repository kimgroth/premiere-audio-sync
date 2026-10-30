import json
import subprocess
import sys

import numpy as np
import pytest
from scipy import signal

from avsync import audio
from avsync.engine import analyze
from synth import SR, TPS, TPF_25, scene, mic, write_wav, write_video, item, sequence, ticks


@pytest.fixture(autouse=True)
def no_cache(monkeypatch, tmp_path):
    monkeypatch.setattr(audio, "CACHE_DIR", str(tmp_path / "cache"))


def by_name(result):
    return {u["name"]: u for u in result["units"]}


def secs(t):
    return t / TPS


@pytest.fixture(scope="module")
def shoot(tmp_path_factory):
    d = tmp_path_factory.mktemp("shoot")
    s = scene(160, seed=1)
    room = mic(s, seed=2, gain=1.0, noise=0.005)
    write_wav(d / "rec1.wav", room[: 70 * SR])
    write_wav(d / "rec2.wav", room[75 * SR:])
    write_wav(d / "lav.wav", mic(s, seed=3, gain=0.8, noise=0.01, lowpass=2500)[20 * SR: 150 * SR])
    cam = mic(s, seed=4, gain=0.4, noise=0.03, lowpass=3000)
    write_video(d / "camA.mp4", cam[8 * SR: 58 * SR])
    write_video(d / "camB.mp4", cam[95 * SR: 125 * SR])
    write_wav(d / "other.wav", scene(10, seed=99))
    write_video(d / "silent.mp4", seconds=5)

    items = [
        item("rec1", "A1", d / "rec1.wav", 0, 70),
        item("rec2", "A1", d / "rec2.wav", 75, 85),
        # Second recorder: true position 20s, placed at 0.
        item("lav", "A3", d / "lav.wav", 0, 130),
        # Camera A trimmed by 2s, so visible audio is scene 10..50s; placed at 30s.
        item("camA-v", "V1", d / "camA.mp4", 30, 40, in_s=2, linked=["camA-a"]),
        item("camA-a", "A2", d / "camA.mp4", 30, 40, in_s=2, linked=["camA-v"]),
        # Camera B is scene 95..125s, placed at 80s.
        item("camB-v", "V1", d / "camB.mp4", 80, 30, linked=["camB-a"]),
        item("camB-a", "A2", d / "camB.mp4", 80, 30, linked=["camB-v"]),
        # Unrelated audio and a video without audio: can't be matched, follow camB.
        item("other", "A2", d / "other.wav", 140, 10),
        item("silent", "V1", d / "silent.mp4", 120, 5),
    ]
    return d, sequence(items, ["V1", "A1", "A2", "A3"])


def test_syncs_cameras_and_second_recorder(shoot):
    _, seq = shoot
    res = by_name(analyze(seq, "A1"))
    assert res["rec1"]["status"] == "master" and res["rec1"]["deltaTicks"] == 0
    assert res["rec2"]["deltaTicks"] == 0

    lav = res["lav"]
    assert lav["status"] == "matched"
    assert abs(secs(lav["newStartTicks"]) - 20.0) < 0.001

    for name, truth in (("camA-a", 10.0), ("camB-a", 95.0)):
        u = res[name]
        assert u["status"] == "matched", u
        assert sorted(u["tracks"]) == ["A2", "V1"]
        assert u["newStartTicks"] == ticks(truth)
        assert u["deltaTicks"] % TPF_25 == 0


def test_unmatched_clips_follow_previous_and_are_flagged(shoot):
    _, seq = shoot
    res = by_name(analyze(seq, "A1"))
    camB_delta = res["camB-a"]["deltaTicks"]
    for name in ("other", "silent"):
        u = res[name]
        assert u["status"] == "unmatched", u
        assert u["deltaTicks"] == camB_delta
        assert any("moves with" in n for n in u["notes"])
    assert any("no audio" in n for n in res["silent"]["notes"])


def test_ops_move_whole_linked_units(shoot):
    _, seq = shoot
    result = analyze(seq, "A1")
    ops = {o["unit"]: o for o in result["ops"]}
    cam = ops[by_name(result)["camA-a"]["id"]]
    assert sorted(cam["items"]) == ["camA-a", "camA-v"]
    assert all(o["unit"] not in ("rec1", "rec2") for o in result["ops"])


def test_video_track_as_master(shoot):
    _, seq = shoot
    seq = json.loads(json.dumps(seq))
    # Put camB on the same clock as camA (scene time t at timeline t + 20) so the master is self-consistent.
    for it in seq["items"]:
        if it["id"].startswith("camB"):
            it["startTicks"], it["endTicks"] = ticks(115), ticks(145)
    res = by_name(analyze(seq, "V1"))
    assert res["camA-a"]["status"] == "master"
    for name, truth in (("rec1", 20.0), ("rec2", 95.0), ("lav", 40.0)):
        u = res[name]
        assert u["status"] == "matched", u
        assert abs(secs(u["newStartTicks"]) - truth) < 0.001, (name, secs(u["newStartTicks"]))


def test_special_and_locked_clips(shoot):
    d, seq = shoot
    seq = json.loads(json.dumps(seq))
    for it in seq["items"]:
        if it["id"] == "camB-v":
            it["speed"] = 2.0
    seq["tracks"] = [dict(t, locked=(t["id"] == "A3")) for t in seq["tracks"]]
    res = by_name(analyze(seq, "A1"))
    assert res["camB-a"]["status"] == "skipped"
    assert "speed changed" in res["camB-a"]["notes"]
    assert res["lav"]["status"] == "locked" and res["lav"]["deltaTicks"] == 0


def test_before_zero_shifts_everything(tmp_path):
    s = scene(80, seed=5)
    write_wav(tmp_path / "rec.wav", mic(s, seed=6)[30 * SR:])
    write_wav(tmp_path / "early.wav", mic(s, seed=7, lowpass=3000)[10 * SR: 50 * SR])
    seq = sequence([
        item("rec", "A1", tmp_path / "rec.wav", 0, 50),
        item("early", "A2", tmp_path / "early.wav", 5, 40),
    ], ["A1", "A2"])
    result = analyze(seq, "A1")
    res = by_name(result)
    # early starts 20s before rec, so everything shifts right by 20s.
    assert res["early"]["newStartTicks"] == 0
    assert res["rec"]["newStartTicks"] == ticks(20)
    assert any("shifted" in w for w in result["warnings"])


def test_drift_is_detected(tmp_path):
    s = scene(200, seed=8)
    write_wav(tmp_path / "rec.wav", mic(s, seed=9))
    clip = mic(s, seed=10, lowpass=3000)[20 * SR: 200 * SR]
    # Camera clock 400 ppm fast: 180s of audio stretched by 72 ms (more than a 40 ms frame).
    stretched = signal.resample(clip, int(len(clip) * 1.0004)).astype(np.float32)
    write_wav(tmp_path / "cam.wav", stretched)
    seq = sequence([
        item("rec", "A1", tmp_path / "rec.wav", 0, 200),
        item("cam", "A2", tmp_path / "cam.wav", 0, 170),
    ], ["A1", "A2"])
    u = by_name(analyze(seq, "A1"))["cam"]
    assert u["status"] == "matched"
    assert abs(secs(u["newStartTicks"]) - 20.0) < 0.002
    assert u["driftMs"] is not None and 55 < abs(u["driftMs"]) < 75
    assert any("drift" in n for n in u["notes"])


def test_cli_emits_progress_and_result(shoot, tmp_path):
    _, seq = shoot
    p = tmp_path / "seq.json"
    p.write_text(json.dumps(seq))
    proc = subprocess.run([sys.executable, "-m", "avsync", "--master", "A1", "--input", str(p)],
                          capture_output=True, text=True, cwd="python")
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-2000:]
    out = proc.stdout
    lines = [json.loads(line) for line in out.splitlines()]
    assert any("progress" in line for line in lines)
    assert "result" in lines[-1]


def test_mixes_all_audio_streams(tmp_path):
    """Camera files with one mono stream per channel: a silent channel 1 must not hide channel 2."""
    s = scene(60, seed=11)
    write_wav(tmp_path / "rec.wav", mic(s, seed=12))
    write_wav(tmp_path / "silent.wav", np.zeros(30 * SR, np.float32) + 1e-6)
    write_wav(tmp_path / "ch2.wav", mic(s, seed=13, lowpass=3000)[15 * SR: 45 * SR])
    cam = tmp_path / "cam.mov"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(tmp_path / "silent.wav"), "-i", str(tmp_path / "ch2.wav"),
                    "-map", "0:a", "-map", "1:a", "-c:a", "pcm_s24le", str(cam)], check=True)
    assert audio.audio_stream_count(str(cam)) == 2
    seq = sequence([
        item("rec", "A1", tmp_path / "rec.wav", 0, 60),
        item("cam", "A2", cam, 0, 30),
    ], ["A1", "A2"])
    u = by_name(analyze(seq, "A1"))["cam"]
    assert u["status"] == "matched", u
    assert abs(secs(u["newStartTicks"]) - 15.0) < 0.001


def test_master_gap_opens_when_clips_recorded_in_between_need_room(tmp_path):
    """The recorder paused 5 s between files, but the files are butted on the master
    track. A camera clip recorded across the pause can only fit if a gap opens."""
    s = scene(160, seed=31)
    room = mic(s, seed=32, gain=1.0, noise=0.005)
    write_wav(tmp_path / "rec1.wav", room[: 70 * SR])        # scene 0-70
    write_wav(tmp_path / "rec2.wav", room[75 * SR:])          # scene 75-160 (5 s pause)
    cam = mic(s, seed=33, gain=0.4, noise=0.03, lowpass=3000)
    write_wav(tmp_path / "camA.wav", cam[40 * SR: 60 * SR])   # scene 40-60
    write_wav(tmp_path / "camB.wav", cam[61 * SR: 90 * SR])   # scene 61-90, mostly after the pause
    seq = sequence([
        item("rec1", "A1", tmp_path / "rec1.wav", 0, 70),
        item("rec2", "A1", tmp_path / "rec2.wav", 70, 85),     # butted: the pause is missing
        item("camA", "A2", tmp_path / "camA.wav", 0, 20),
        item("camB", "A2", tmp_path / "camB.wav", 20, 29),
    ], ["A1", "A2"])
    res = by_name(analyze(seq, "A1"))
    assert res["rec1"]["deltaTicks"] == 0
    assert res["camA"]["status"] == res["camB"]["status"] == "matched"
    assert abs(secs(res["camA"]["newStartTicks"]) - 40.0) < 0.001
    # camB sits 14 s before scene 75, i.e. relative to rec2 it is exactly right ...
    assert abs(secs(res["camB"]["newStartTicks"] - res["rec2"]["newStartTicks"]) + 14.0) < 0.001
    # ... and rec2 moved right just enough that camB starts after camA ends.
    gap = secs(res["rec2"]["deltaTicks"])
    assert 3.9 < gap < 4.1, gap
    assert res["camB"]["newStartTicks"] >= res["camA"]["newStartTicks"] + ticks(20)
    assert any("make room" in n for n in res["rec2"]["notes"])


def test_master_does_not_move_without_need(shoot):
    _, seq = shoot
    res = by_name(analyze(seq, "A1"))
    assert res["rec1"]["deltaTicks"] == 0 and res["rec2"]["deltaTicks"] == 0
