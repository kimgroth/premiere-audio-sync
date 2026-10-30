"""End-to-end tests against a running Premiere Pro with the Audio Sync panel open.

Run with:  .venv/bin/pytest -m premiere -s
They are skipped automatically when the panel's debug port isn't reachable.
"""
import json
import os
from pathlib import Path

import pytest

from cdp import Panel, panel_available
from synth import SR, TPS, scene, mic, write_wav, write_video

pytestmark = [pytest.mark.premiere,
              pytest.mark.skipif(not panel_available(), reason="Audio Sync panel not open in Premiere")]

ROOT = Path(__file__).resolve().parent
ART = ROOT / "artifacts"
BIN = "AudioSync Live Test"
SEQ = "AudioSync Live Test Seq"


@pytest.fixture(scope="module")
def panel():
    ART.mkdir(exist_ok=True)
    p = Panel()
    p.reload()
    yield p
    p.close()


def run_analyze(panel, master):
    panel.eval(f"document.getElementById('masterSelect').value = {json.dumps(master)}")
    panel.click("analyzeBtn")
    panel.wait("avs.state.busy === true || avs.state.result !== null", timeout=10)
    panel.wait("avs.state.busy === false", timeout=900)
    return panel.eval("avs.state.result")


def items_by_name(seq):
    out = {}
    for it in seq["items"]:
        out.setdefault(it["name"], []).append(it)
    return out


@pytest.fixture(scope="module")
def synthetic_sequence(panel):
    """A throwaway sequence built from synthetic media with known true offsets."""
    media = ART / "media"
    media.mkdir(parents=True, exist_ok=True)
    s = scene(100, seed=21)
    write_wav(media / "avs_rec.wav", mic(s, seed=22, gain=1.0, noise=0.005))
    write_wav(media / "avs_lav.wav", mic(s, seed=23, gain=0.7, lowpass=2500)[5 * SR: 95 * SR])
    write_video(media / "avs_camA.mp4", mic(s, seed=24, gain=0.4, noise=0.03, lowpass=3000)[10 * SR: 40 * SR])
    write_video(media / "avs_camB.mp4", mic(s, seed=25, gain=0.4, noise=0.03, lowpass=3000)[60 * SR: 80 * SR])

    panel.host(f"$.evalFile({json.dumps(str(ROOT / 'live_helpers.jsx'))}); '{{}}'")
    spec = {
        "bin": BIN, "sequence": SEQ,
        "files": [str(media / f) for f in ("avs_rec.wav", "avs_lav.wav", "avs_camA.mp4", "avs_camB.mp4")],
        # camA lands at 0 on V1/A1 (truth 10s); the rest are placed off by a few seconds.
        "first": "avs_camA.mp4",
        "places": [
            {"name": "avs_camB.mp4", "track": "V1", "seconds": 45},  # truth 60
            {"name": "avs_rec.wav", "track": "A2", "seconds": 0},    # master, scene time = timeline time
            {"name": "avs_lav.wav", "track": "A3", "seconds": 0},    # truth 5
        ],
    }
    built = panel.host(f"avst_build({json.dumps(json.dumps(spec))})")
    assert built.get("ok"), built
    yield built
    res = panel.host(f"avst_cleanup({json.dumps(BIN)}, {json.dumps(SEQ)}, {json.dumps(built['original'])})")
    assert res.get("ok"), res


def test_synthetic_sequence_syncs_to_ground_truth(panel, synthetic_sequence):
    panel.eval("avs.refresh()")
    assert panel.eval("avs.state.seq.sequence.name") == SEQ
    options = panel.eval("[...document.querySelectorAll('#masterSelect option')].map(o => o.value)")
    assert "A2" in options and "V1" in options

    result = run_analyze(panel, "A2")
    assert result, panel.eval("document.getElementById('messages').innerText")
    panel.screenshot(ART / "live_synthetic_preview.png")
    by = {u["name"]: u for u in result["units"]}
    assert by["avs_rec.wav"]["status"] == "master"
    for name in ("avs_camA.mp4", "avs_camB.mp4", "avs_lav.wav"):
        assert by[name]["status"] == "matched", by[name]

    rows = panel.eval("document.querySelectorAll('#results tbody tr').length")
    assert rows == len(result["units"])
    assert not panel.eval("document.getElementById('applyBtn').disabled")

    panel.eval("document.getElementById('backupChk').checked = false")
    panel.click("applyBtn")
    panel.wait("avs.state.busy === false && avs.state.lastApply !== null", timeout=120)
    panel.screenshot(ART / "live_synthetic_applied.png")
    assert panel.eval("avs.state.lastApply.wrong.length") == 0
    assert panel.eval("avs.state.lastApply.broken.length") == 0
    assert "verified" in panel.eval("document.getElementById('messages').innerText")

    seq = panel.host("avs_getSequence()")
    named = items_by_name(seq)
    truth = {"avs_camA.mp4": 10.0, "avs_camB.mp4": 60.0, "avs_lav.wav": 5.0, "avs_rec.wav": 0.0}
    for name, t in truth.items():
        for it in named[name]:
            # video clips snap to frames; audio-only to the nearest ms
            tol = seq["sequence"]["ticksPerFrame"] / 2 if name.endswith(".mp4") else TPS / 1000
            assert abs(it["startTicks"] - t * TPS) <= tol, (name, it["track"], it["startTicks"] / TPS)
    # linked video and audio of each camera still line up, and are still linked to each other
    for cam in ("avs_camA.mp4", "avs_camB.mp4"):
        assert len({it["startTicks"] for it in named[cam]}) == 1
        ids = {it["id"] for it in named[cam]}
        for it in named[cam]:
            assert ids - {it["id"]} <= set(it["linked"]), (cam, it["track"], it["linked"])

    # Link synced audio: a copy where each camera clip is linked to the recorder audio under it.
    original = seq
    assert not panel.eval("document.getElementById('linkBtn').disabled")
    panel.click("linkBtn")
    panel.wait("avs.state.busy === true || avs.state.lastLink !== null", timeout=10)
    panel.wait("avs.state.busy === false", timeout=300)
    panel.screenshot(ART / "live_synthetic_linked.png")
    link = panel.eval("avs.state.lastLink")
    assert link and link["issues"] == [], panel.eval("document.getElementById('messages').innerText")
    assert link["linked"] == 2 and link["cuts"] == 8
    copy = panel.host(f"avs_getSequence({json.dumps(link['copyId'])})")
    assert copy["sequence"]["name"] == SEQ + " linked"
    by_id = {it["id"]: it for it in copy["items"]}
    for cam, (t0, t1) in (("avs_camA.mp4", (10, 40)), ("avs_camB.mp4", (60, 80))):
        v = next(it for it in copy["items"] if it["name"] == cam and it["track"] == "V1")
        group = [by_id[i] for i in v["linked"]]
        recs = sorted((g["track"], round(g["startTicks"] / TPS, 3), round(g["endTicks"] / TPS, 3))
                      for g in group if g["name"] in ("avs_rec.wav", "avs_lav.wav"))
        assert recs == [("A2", t0, t1), ("A3", t0, t1)], (cam, recs)
    # the original sequence is untouched
    after_orig = panel.host(f"avs_getSequence({json.dumps(original['sequence']['id'])})")
    sig = lambda s: sorted((i["track"], i["startTicks"], i["endTicks"], i["inTicks"], tuple(sorted(i["linked"]))) for i in s["items"])
    assert sig(after_orig) == sig(original)


@pytest.mark.skipif(not os.environ.get("AVS_LIVE_SEQUENCE"), reason="set AVS_LIVE_SEQUENCE=<master track> to analyse the open sequence")
def test_analyze_users_open_sequence(panel):
    """Analysis only (no apply) of whatever sequence is active."""
    panel.eval("avs.refresh()")
    result = run_analyze(panel, os.environ["AVS_LIVE_SEQUENCE"])
    panel.screenshot(ART / "live_user_preview.png")
    assert result
    (ART / "live_user_result.json").write_text(json.dumps(result, indent=1))
