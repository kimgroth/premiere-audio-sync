from avsync.linkplan import plan_links
from synth import TPF_25, item, sequence, ticks


def seq_for_linking():
    # camera A: 10-30s, camera B: 40-60s (frame aligned); recorder 1 spans 0-50s, recorder 2 50-90s.
    items = [
        item("camA-v", "V1", "/m/camA.mxf", 10, 20, linked=["camA-a"]),
        item("camA-a", "A1", "/m/camA.mxf", 10, 20, linked=["camA-v"]),
        item("camB-v", "V1", "/m/camB.mxf", 40, 20, linked=["camB-a"]),
        item("camB-a", "A1", "/m/camB.mxf", 40, 20, linked=["camB-v"]),
        item("rec1", "A2", "/m/rec1.wav", 0.013, 49.987, in_s=0.0),
        item("rec2", "A2", "/m/rec2.wav", 50, 40, in_s=2.5),
        item("lav", "A3", "/m/lav.wav", 5, 30),          # covers camera A only
        item("junk", "A4", "/m/junk.wav", 0, 90),        # not synced: never cut or linked
    ]
    return sequence(items, ["V1", "A1", "A2", "A3", "A4"])


def test_cuts_recorders_at_camera_edges_and_assigns_pieces():
    seq = seq_for_linking()
    plan = plan_links(seq, [["camA-v", "camA-a"], ["camB-v", "camB-a"]], ["rec1", "rec2", "lav"])
    assert plan["skipped"] == []
    cuts = {(c["track"], c["ticks"]) for c in plan["cuts"]}
    # rec1 is cut at 10, 30, 40 (50 is its own end); rec2 isn't cut (camera B ends where... 60 is inside rec2)
    assert cuts == {("A2", ticks(10)), ("A2", ticks(30)), ("A2", ticks(40)), ("A2", ticks(60)),
                    ("A3", ticks(10)), ("A3", ticks(30))}
    assert all(t % TPF_25 == 0 for _, t in cuts)
    a, b = plan["groups"]
    assert [(p["track"], p["start"], p["end"]) for p in a["pieces"]] == [
        ("A2", ticks(10), ticks(30)), ("A3", ticks(10), ticks(30))]
    # camera B spans the boundary between the two recorder files: one piece of each
    assert [(p["track"], p["start"], p["end"]) for p in b["pieces"]] == [
        ("A2", ticks(40), ticks(50)), ("A2", ticks(50), ticks(60))]
    assert b["pieces"][1]["offset"] == ticks(50) - ticks(2.5)
    assert not any(p["mediaPath"].endswith("junk.wav") for g in plan["groups"] for p in g["pieces"])


def test_skips_camera_without_recorder_audio_or_off_frame():
    seq = seq_for_linking()
    seq["items"].append(item("camC-v", "V1", "/m/camC.mxf", 95, 5))
    seq["items"].append(item("camD-v", "V1", "/m/camD.mxf", 100.01, 5))
    plan = plan_links(seq, [["camC-v"], ["camD-v"]], ["rec1", "rec2"])
    assert plan["groups"] == []
    assert any("no synced recorder audio" in s for s in plan["skipped"])
    assert any("whole frames" in s for s in plan["skipped"])
