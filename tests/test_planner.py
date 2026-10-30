from avsync.planner import Unit, plan, order_ops, MATCHED, UNMATCHED, SKIPPED, MASTER, LOCKED

F = 100  # ticks per frame, for readability


def unit(uid, track, start, end, status=MATCHED, delta=0, conf=50.0, extra_tracks=()):
    items = [{"id": uid, "track": track, "startTicks": start, "endTicks": end}]
    for k, t in enumerate(extra_tracks):
        items.append({"id": f"{uid}-{k}", "track": t, "startTicks": start, "endTicks": end})
    return Unit(id=uid, items=items, anchor_track=track, status=status, delta=delta, confidence=conf, snap=F)


def apply(units, final):
    return {u.id: u.start + final[u.id] for u in units}


def test_master_never_moves_and_matched_clips_move():
    m = unit("m", "A1", 0, 10000, MASTER)
    a = unit("a", "A2", 0, 1000, delta=500)
    final, warnings, _ = plan([m, a], F)
    assert final == {"m": 0, "a": 500}
    assert not warnings


def test_unmatched_follows_previous_matched_on_its_track():
    m = unit("m", "A1", 0, 100000, MASTER)
    a = unit("a", "A2", 0, 1000, delta=2000)
    b = unit("b", "A2", 1500, 2500, UNMATCHED)
    c = unit("c", "A2", 3000, 4000, delta=2200)
    final, _, _ = plan([m, a, b, c], F)
    assert final["b"] == 2000
    assert any("moves with a" in n for n in b.notes)
    pos = apply([a, b, c], final)
    assert pos["a"] < pos["b"] < pos["c"]


def test_unmatched_before_any_matched_follows_next():
    m = unit("m", "A1", 0, 100000, MASTER)
    b = unit("b", "A2", 0, 1000, SKIPPED)
    a = unit("a", "A2", 2000, 3000, delta=700)
    final, _, _ = plan([m, b, a], F)
    assert final["b"] == 700


def test_unmatched_with_no_matched_on_track_stays():
    m = unit("m", "A1", 0, 100000, MASTER)
    b = unit("b", "A3", 0, 1000, UNMATCHED)
    final, _, _ = plan([m, b], F)
    assert final["b"] == 0


def test_before_zero_shifts_everything_including_master():
    m = unit("m", "A1", 0, 10000, MASTER)
    a = unit("a", "A2", 1000, 2000, delta=-1250)  # would land at -250
    final, warnings, _ = plan([m, a], F)
    assert final["m"] == 300  # ceil(250) to whole frames
    assert final["a"] == -1250 + 300
    assert any("shifted" in w for w in warnings)


def test_locked_track_never_moves_even_on_shift():
    m = unit("m", "A1", 0, 10000, MASTER)
    lk = unit("l", "A3", 5000, 6000, LOCKED)
    a = unit("a", "A2", 1000, 2000, delta=-1100)
    final, _, _ = plan([m, lk, a], F)
    assert final["l"] == 0
    assert final["m"] == 100


def test_overlap_falls_back_to_follow_previous_then_stay():
    m = unit("m", "A1", 0, 100000, MASTER)
    a = unit("a", "A2", 0, 1000, delta=5000, conf=90)
    # b's own match would land on top of a's new position (5000-6000).
    b = unit("b", "A2", 2000, 3000, delta=3500, conf=20)
    final, _, demoted = plan([m, a, b], F)
    pos = apply([a, b], final)
    assert pos["a"] == 5000
    # Following a (+5000) puts b at 7000, which no longer overlaps.
    assert final["b"] == 5000 and demoted["b"] == 1
    assert pos["b"] >= 6000


def test_overlap_with_no_fallback_stays_put():
    m = unit("m", "A1", 0, 100000, MASTER)
    a = unit("a", "A2", 0, 1000, delta=0, conf=90)
    b = unit("b", "A2", 5000, 6000, delta=-4500, conf=20)  # lands on a
    c = unit("c", "A2", 7000, 8000, UNMATCHED)  # follows b initially
    final, _, demoted = plan([m, a, b, c], F)
    # Follow-previous for b is a's delta (0) -> b stays; that's level 1 with delta 0.
    pos = apply([a, b, c], final)
    assert pos["b"] == 5000
    assert pos["a"] + 1000 <= pos["b"] <= pos["c"]


def test_linked_unit_overlap_checked_on_every_track():
    m = unit("m", "A1", 0, 100000, MASTER)
    cam = unit("cam", "A2", 0, 1000, delta=4000, extra_tracks=("V1",))
    other = unit("o", "V1", 4500, 5500, LOCKED)
    final, _, demoted = plan([m, cam, other], F)
    assert final["cam"] == 0  # it would land on the locked V1 clip
    assert demoted["cam"] >= 1


def test_order_ops_avoids_transient_overlap_and_breaks_cycles():
    # Two clips swapping places on the same track need a parking step.
    a = unit("a", "A2", 0, 1000)
    b = unit("b", "A2", 1000, 2000)
    final = {"a": 1000, "b": -1000}
    ops = order_ops([a, b], final)
    pos = {"a": 0, "b": 0}
    for u, d in ops:
        pos[u.id] += d
        # after each step nothing overlaps
        sa, sb = 0 + pos["a"], 1000 + pos["b"]
        assert sa + 1000 <= sb or sb + 1000 <= sa
    assert pos == final
    assert len(ops) == 3


def test_order_ops_shift_right_moves_rightmost_first():
    units = [unit(str(i), "A2", i * 1000, i * 1000 + 1000) for i in range(4)]
    final = {u.id: 500 for u in units}
    ops = order_ops(units, final)
    assert [u.id for u, _ in ops] == ["3", "2", "1", "0"]


def test_chronology_rejects_matches_that_break_clip_order():
    from avsync.engine import enforce_chronology

    def matched(uid, start, end, delta, agree):
        u = unit(uid, "A2", start, end, MATCHED, delta=delta)
        u.rep = u.items[0]
        u.best = {"agree": agree, "ncc": 0.3}
        return u

    a = matched("a", 0, 100, 1000, 20)
    b = matched("b", 100, 200, 5000, 3)   # lands after c: out of order
    c = matched("c", 200, 300, 2000, 25)
    d = matched("d", 300, 400, 1950, 10)  # overlaps c's new span (2200-2300)
    rejected = enforce_chronology([a, b, c, d], tolerance=0)
    assert {u.id for u in rejected} == {"b", "d"}
    assert a.status == c.status == MATCHED
    assert b.status == d.status == UNMATCHED and b.out_of_order
