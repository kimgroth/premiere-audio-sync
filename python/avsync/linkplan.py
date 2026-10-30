"""Plans linking synced recorder audio to camera clips.

Recorder clips usually span many camera clips, so they are cut at each synced
camera clip's edges and the pieces under a camera clip are linked into its
group. This module only computes the cuts and pieces; jsx/host.jsx does the
editing in a duplicate of the sequence.
"""


def plan_links(seq, camera_groups, recorder_ids):
    """camera_groups: [[item ids of one linked camera unit]]; recorder_ids: synced
    audio-only clips whose pieces should be linked.

    Returns {"groups": [{"camera", "start", "end", "pieces"}], "cuts": [{"track", "ticks"}],
    "skipped": [reason]}. Each piece is {"track", "start", "end", "offset", "mediaPath"}
    where offset = start - inPoint of the recorder clip it was cut from.
    """
    tpf = seq["sequence"]["ticksPerFrame"]
    items = {it["id"]: it for it in seq["items"]}
    recorders = [items[i] for i in recorder_ids if i in items]
    groups, cuts, skipped = [], set(), []
    for ids in camera_groups:
        members = [items[i] for i in ids if i in items]
        if not members:
            continue
        start = min(m["startTicks"] for m in members)
        end = max(m["endTicks"] for m in members)
        if start % tpf or end % tpf:
            # Cuts are made by timecode, so they must land on whole frames.
            skipped.append(f"{members[0]['name']}: not on whole frames")
            continue
        pieces = []
        for r in recorders:
            a, b = max(r["startTicks"], start), min(r["endTicks"], end)
            if b <= a:
                continue
            for t in (start, end):
                if r["startTicks"] < t < r["endTicks"]:
                    cuts.add((r["track"], t))
            pieces.append({"track": r["track"], "start": a, "end": b,
                           "offset": r["startTicks"] - r["inTicks"], "mediaPath": r["mediaPath"]})
        if not pieces:
            skipped.append(f"{members[0]['name']}: no synced recorder audio under it")
            continue
        pieces.sort(key=lambda p: (p["track"], p["start"]))
        groups.append({"camera": [m["id"] for m in members], "name": members[0]["name"],
                       "start": start, "end": end, "pieces": pieces})
    return {"groups": groups,
            "cuts": [{"track": t, "ticks": k} for t, k in sorted(cuts)],
            "skipped": skipped}


def expected_coverage(seq, recorder_ids):
    """For verification: each recorder clip as (track, start, end, offset, mediaPath)."""
    items = {it["id"]: it for it in seq["items"]}
    return [(r["track"], r["startTicks"], r["endTicks"], r["startTicks"] - r["inTicks"], r["mediaPath"])
            for r in (items[i] for i in recorder_ids if i in items)]
