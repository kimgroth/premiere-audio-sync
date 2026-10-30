"""Turns per-clip match results into final moves.

Rules (agreed with the user):
- The master track doesn't move, except to open a gap between two master clips
  when clips recorded in between need the room (engine.open_master_gaps), and
  for a global shift when anything would land before 0.
- Clips on locked tracks never move.
- Clips that couldn't be matched (or were skipped as special clips) move by the
  same delta as the nearest matched clip before them on their track, so the
  track stays chronological. They are flagged.
- A clip whose synced position overlaps another clip first falls back to the
  follow-previous delta; if that still overlaps it stays put. Either way it is flagged.
- If anything would start before 0, everything (master included) shifts right.
"""
from dataclasses import dataclass, field

MATCHED, UNMATCHED, SKIPPED, MASTER, LOCKED = "matched", "unmatched", "skipped", "master", "locked"


@dataclass
class Unit:
    id: str
    items: list            # [{"id", "track", "startTicks", "endTicks"}]
    anchor_track: str
    status: str            # one of the constants above
    delta: int = 0         # matched delta in ticks (relative, before any global shift)
    confidence: float = 0.0
    snap: int = 1          # deltas are rounded to a multiple of this (frame or audio sample)
    notes: list = field(default_factory=list)

    @property
    def start(self):
        return min(i["startTicks"] for i in self.items)

    @property
    def fixed(self):
        return self.status in (MASTER, LOCKED)


def _round_to(v, step):
    return int(round(v / step)) * step


def _follow_deltas(units, demoted):
    """Delta for each follower: the nearest matched (non-demoted) unit before it on
    any track it occupies, else the nearest one after it, else 0."""
    leaders = [u for u in units if u.status == MATCHED and u.id not in demoted]
    out = {}
    for u in units:
        if u.fixed:
            continue
        best_prev = best_next = None
        for it in u.items:
            for l in leaders:
                if l is u:
                    continue
                for li in l.items:
                    if li["track"] != it["track"]:
                        continue
                    gap = it["startTicks"] - li["startTicks"]
                    if gap >= 0 and (best_prev is None or gap < best_prev[0]):
                        best_prev = (gap, l)
                    elif gap < 0 and (best_next is None or -gap < best_next[0]):
                        best_next = (-gap, l)
        leader = (best_prev or best_next or (0, None))[1]
        out[u.id] = (leader.delta if leader else 0, leader)
    return out


def _overlaps(units, final):
    """Pairs of units whose items overlap on some track after applying `final` deltas."""
    by_track = {}
    for u in units:
        for it in u.items:
            d = final[u.id]
            by_track.setdefault(it["track"], []).append((it["startTicks"] + d, it["endTicks"] + d, u))
    pairs = []
    seen = set()
    for spans in by_track.values():
        spans.sort(key=lambda s: s[0])
        for i in range(len(spans)):
            for j in range(i + 1, len(spans)):
                if spans[j][0] >= spans[i][1]:
                    break
                a, b = spans[i][2], spans[j][2]
                if a is b:
                    continue
                key = tuple(sorted((a.id, b.id)))
                if key not in seen:
                    seen.add(key)
                    pairs.append((a, b))
    return pairs


def _priority(u):
    rank = {MASTER: 4, LOCKED: 4, MATCHED: 2, UNMATCHED: 1, SKIPPED: 1}[u.status]
    return (rank, u.confidence)


def plan(units, ticks_per_frame, shift_tolerance=0):
    """Computes final deltas. Returns {unit_id: final_delta_ticks} and annotates unit.notes."""
    demoted = {}      # unit id -> fallback level (1: follow previous, 2: stay)
    warnings = []
    final = {}
    shift = 0
    for _ in range(len(units) * 3 + 5):
        follow = _follow_deltas(units, demoted)
        rel = {}
        for u in units:
            level = demoted.get(u.id, 0)
            if u.status == LOCKED:
                rel[u.id] = 0
            elif u.status == MASTER:
                rel[u.id] = u.delta  # gaps opened for chronology (0 unless needed)
            elif level >= 2:
                rel[u.id] = 0
            elif u.status == MATCHED and level == 0:
                rel[u.id] = u.delta
            else:
                rel[u.id] = _round_to(follow[u.id][0], u.snap)
        min_start = min((u.start + rel[u.id] for u in units if u.status != LOCKED), default=0)
        # Shift right by whole frames; ignore sub-millisecond overshoot (clamped to 0 below).
        need = -min_start - shift_tolerance
        shift = -(-need // ticks_per_frame) * ticks_per_frame if need > 0 else 0
        final = {u.id: (0 if u.status == LOCKED else max(rel[u.id] + shift, -u.start)) for u in units}
        pairs = _overlaps(units, final)
        if not pairs:
            break
        changed = False
        for a, b in pairs:
            # Demote the lower-priority clip; if it can't fall back any further, the other one.
            for victim in sorted((a, b), key=_priority):
                level = demoted.get(victim.id, 0)
                if victim.fixed or level >= 2:
                    continue
                # Followers already use the follow delta, so their next step is "stay".
                demoted[victim.id] = level + 1 if victim.status == MATCHED else 2
                changed = True
                break
        if not changed:
            warnings.append("Some clips still overlap a fixed (master/locked) clip; they were left in place.")
            break

    follow = _follow_deltas(units, demoted)
    for u in units:
        level = demoted.get(u.id, 0)
        if u.status in (UNMATCHED, SKIPPED) and level < 2:
            _, leader = follow[u.id]
            u.notes.append(f"moves with {getattr(leader, 'name', leader.id)}" if leader else "no synced clip on this track to move with; not moved")
        if level == 1:
            u.notes.append("synced position overlapped another clip; moved with the previous matched clip instead")
        elif level >= 2:
            u.notes.append("would overlap another clip; left in place")
        if u.status == LOCKED and any(final[v.id] for v in units):
            u.notes.append("on a locked track; not moved")
    if shift:
        warnings.append(f"Clips would start before 0; everything was shifted right by "
                        f"{shift / 254016000000:.2f}s.")
    return final, warnings, demoted


def order_ops(units, final):
    """Orders moves so no clip is ever dropped onto another one mid-way.

    Returns [(unit, delta)] where a unit may appear twice: once parked past the
    end of the timeline and once into its final place, to break cycles.
    """
    pos = {u.id: 0 for u in units}  # current applied delta
    pending = [u for u in units if final[u.id] != 0]
    ops = []
    parked = set()

    def spans(u, d):
        return [(it["track"], it["startTicks"] + d, it["endTicks"] + d) for it in u.items]

    def free(u, d):
        mine = spans(u, d)
        for v in units:
            if v is u:
                continue
            for t2, s2, e2 in spans(v, pos[v.id]):
                for t1, s1, e1 in mine:
                    if t1 == t2 and s1 < e2 and s2 < e1:
                        return False
        return True

    park_at = max(max(it["endTicks"] + max(final[u.id], 0) for it in u.items) for u in units) if units else 0
    while pending:
        progressed = False
        for u in list(pending):
            if free(u, final[u.id]):
                ops.append((u, final[u.id] - pos[u.id]))
                pos[u.id] = final[u.id]
                pending.remove(u)
                progressed = True
        if progressed:
            continue
        # Deadlock: park the first pending unit past everything else.
        u = pending[0]
        if u.id in parked:
            # Its target is blocked by something that never moves; place it anyway.
            ops.append((u, final[u.id] - pos[u.id]))
            pos[u.id] = final[u.id]
            pending.remove(u)
            continue
        parked.add(u.id)
        d = park_at - u.start
        ops.append((u, d - pos[u.id]))
        pos[u.id] = d
        park_at += max(it["endTicks"] for it in u.items) - u.start
    return ops
