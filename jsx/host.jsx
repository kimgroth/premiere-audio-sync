// ExtendScript side of Audio Sync: reads the active sequence and applies clip moves.
// ExtendScript is ES3, so JSON is serialised by hand.

var AVS_TICKS_PER_SECOND = 254016000000;

function avs_json(v) {
    if (v === null || v === undefined) return "null";
    var t = typeof v;
    if (t === "number") return isFinite(v) ? String(v) : "null";
    if (t === "boolean") return v ? "true" : "false";
    if (t === "string") {
        return '"' + v.replace(/\\/g, "\\\\").replace(/"/g, '\\"').replace(/\n/g, "\\n")
            .replace(/\r/g, "\\r").replace(/\t/g, "\\t").replace(/[\x00-\x1f]/g, "") + '"';
    }
    if (v instanceof Array) {
        var a = [];
        for (var i = 0; i < v.length; i++) a.push(avs_json(v[i]));
        return "[" + a.join(",") + "]";
    }
    var parts = [];
    for (var k in v) {
        if (v.hasOwnProperty(k)) parts.push(avs_json(String(k)) + ":" + avs_json(v[k]));
    }
    return "{" + parts.join(",") + "}";
}

function avs_safe(fn) {
    try { return fn(); } catch (e) { return undefined; }
}

function avs_trackList(seq) {
    var out = [];
    var i;
    for (i = 0; i < seq.videoTracks.numTracks; i++) out.push({ id: "V" + (i + 1), kind: "video", track: seq.videoTracks[i] });
    for (i = 0; i < seq.audioTracks.numTracks; i++) out.push({ id: "A" + (i + 1), kind: "audio", track: seq.audioTracks[i] });
    return out;
}

function avs_itemMap(seq) {
    var map = {};
    var tracks = avs_trackList(seq);
    for (var t = 0; t < tracks.length; t++) {
        var clips = tracks[t].track.clips;
        for (var c = 0; c < clips.numItems; c++) map[clips[c].nodeId] = clips[c];
    }
    return map;
}

function avs_findSequence(id) {
    for (var i = 0; i < app.project.sequences.numSequences; i++) {
        if (app.project.sequences[i].sequenceID === id) return app.project.sequences[i];
    }
    return null;
}

// The active sequence, or the one with sequenceID `id`.
function avs_getSequence(id) {
    try {
        var seq = id ? avs_findSequence(id) : app.project.activeSequence;
        if (!seq) return avs_json({ error: "No active sequence. Open a sequence in the timeline." });
        var tracks = avs_trackList(seq);
        var trackOut = [];
        var items = [];
        for (var t = 0; t < tracks.length; t++) {
            var tr = tracks[t];
            trackOut.push({
                id: tr.id,
                kind: tr.kind,
                name: tr.track.name,
                locked: !!avs_safe(function () { return tr.track.isLocked(); })
            });
            var clips = tr.track.clips;
            for (var c = 0; c < clips.numItems; c++) {
                var it = clips[c];
                var pi = it.projectItem;
                var linked = [];
                var li = avs_safe(function () { return it.getLinkedItems(); });
                if (li) {
                    for (var l = 0; l < li.numItems; l++) {
                        if (li[l].nodeId !== it.nodeId) linked.push(li[l].nodeId);
                    }
                }
                items.push({
                    id: it.nodeId,
                    track: tr.id,
                    name: it.name,
                    mediaType: it.mediaType,
                    startTicks: Number(it.start.ticks),
                    endTicks: Number(it.end.ticks),
                    inTicks: Number(it.inPoint.ticks),
                    outTicks: Number(it.outPoint.ticks),
                    mediaPath: pi ? (avs_safe(function () { return pi.getMediaPath(); }) || "") : "",
                    speed: avs_safe(function () { return it.getSpeed(); }),
                    reversed: !!avs_safe(function () { return it.isSpeedReversed(); }),
                    isSequence: pi ? !!avs_safe(function () { return pi.isSequence(); }) : false,
                    isMerged: pi ? !!avs_safe(function () { return pi.isMergedClip(); }) : false,
                    isAdjustment: !!avs_safe(function () { return it.isAdjustmentLayer(); }),
                    linked: linked
                });
            }
        }
        return avs_json({
            sequence: {
                name: seq.name,
                id: seq.sequenceID,
                ticksPerFrame: Number(seq.timebase),
                ticksPerSecond: AVS_TICKS_PER_SECOND,
                endTicks: Number(seq.end)
            },
            tracks: trackOut,
            items: items
        });
    } catch (e) {
        return avs_json({ error: "Reading sequence failed: " + e.toString() + " (line " + e.line + ")" });
    }
}

// Duplicates the active sequence as a backup before applying moves.
function avs_backupSequence() {
    try {
        var seq = app.project.activeSequence;
        if (!seq) return avs_json({ error: "No active sequence." });
        var before = app.project.sequences.numSequences;
        seq.clone();
        var after = app.project.sequences.numSequences;
        // clone() can switch the active sequence; keep working on the original.
        app.project.activeSequence = seq;
        return avs_json({ ok: after > before });
    } catch (e) {
        return avs_json({ error: "Backup failed: " + e.toString() });
    }
}

function avs_deselectAll(seq) {
    var sel = seq.getSelection();
    if (!sel) return;
    for (var i = 0; i < sel.length; i++) sel[i].setSelected(false, true);
}

// Selects exactly `ids` and runs fn(); linkSelection/unlinkSelection act on the selection.
function avs_withSelection(seq, ids, fn) {
    avs_deselectAll(seq);
    var map = avs_itemMap(seq);
    for (var i = 0; i < ids.length; i++) if (map[ids[i]]) map[ids[i]].setSelected(true, true);
    var r = fn();
    avs_deselectAll(seq);
    return r;
}

// ops: [{ items: [nodeId...], deltaTicks: n }] applied in order. Each op moves
// every item of one linked unit by the same delta. TrackItem.move() moves only
// the item it's called on, so a linked group is unlinked, moved and relinked:
// moving members one by one while linked leaves Premiere showing red
// out-of-sync numbers even after they line up again.
function avs_applyOps(opsJson) {
    try {
        var seq = app.project.activeSequence;
        if (!seq) return avs_json({ error: "No active sequence." });
        var ops = eval("(" + opsJson + ")");
        var done = 0;
        var errors = [];
        for (var o = 0; o < ops.length; o++) {
            var op = ops[o];
            var map = avs_itemMap(seq);
            var targets = {};
            var k;
            for (k = 0; k < op.items.length; k++) {
                var item = map[op.items[k]];
                if (!item) { errors.push("Clip " + op.items[k] + " not found"); continue; }
                targets[op.items[k]] = Number(item.start.ticks) + op.deltaTicks;
            }
            var linked = op.items.length > 1;
            if (linked) avs_withSelection(seq, op.items, function () { return seq.unlinkSelection(); });
            map = avs_itemMap(seq);
            for (k = 0; k < op.items.length; k++) {
                var id = op.items[k];
                var it = map[id];
                if (!it) continue;
                var remaining = targets[id] - Number(it.start.ticks);
                if (remaining !== 0) {
                    var tm = new Time();
                    tm.ticks = String(remaining);
                    it.move(tm);
                }
            }
            if (linked) avs_withSelection(seq, op.items, function () { return seq.linkSelection(); });
            map = avs_itemMap(seq);
            for (k = 0; k < op.items.length; k++) {
                var chk = map[op.items[k]];
                if (chk && Number(chk.start.ticks) !== targets[op.items[k]]) {
                    errors.push(chk.name + " ended at " + chk.start.ticks + " instead of " + targets[op.items[k]]);
                }
            }
            done++;
        }
        return avs_json({ ok: errors.length === 0, applied: done, errors: errors });
    } catch (e) {
        return avs_json({ error: "Applying moves failed: " + e.toString() + " (line " + e.line + ")" });
    }
}

// Unlinks and relinks each group of nodeIds without moving anything. This
// clears stale out-of-sync markers left by an earlier version of the apply.
function avs_relinkGroups(groupsJson) {
    try {
        var seq = app.project.activeSequence;
        var groups = eval("(" + groupsJson + ")");
        var n = 0;
        for (var g = 0; g < groups.length; g++) {
            avs_withSelection(seq, groups[g], function () { return seq.unlinkSelection(); });
            avs_withSelection(seq, groups[g], function () { return seq.linkSelection(); });
            n++;
        }
        return avs_json({ ok: true, relinked: n });
    } catch (e) {
        return avs_json({ error: "Relinking failed: " + e.toString() + " (line " + e.line + ")" });
    }
}

function avs_timecode(ticks, seq) {
    // Sequence display timecode (non-drop) for a frame-aligned time; QE razor takes timecodes.
    var tpf = Number(seq.timebase);
    var fps = Math.round(AVS_TICKS_PER_SECOND / tpf);
    var frames = Math.round((ticks + Number(seq.zeroPoint)) / tpf);
    function p(n) { return (n < 10 ? "0" : "") + n; }
    var f = frames % fps, s = Math.floor(frames / fps);
    return p(Math.floor(s / 3600)) + ":" + p(Math.floor(s / 60) % 60) + ":" + p(s % 60) + ":" + p(f);
}

// plan (from avsync.linkplan): { groups: [{camera: [ids], start, end, pieces: [{track, start, end}]}],
// cuts: [{track: "A5", ticks}] }. Duplicates the active sequence as `name`, cuts
// the recorder tracks in the copy and links each camera group with its pieces.
// The original sequence is not modified. Item ids in the plan refer to the original.
function avs_linkSyncedAudio(planJson, name) {
    try {
        var plan = eval("(" + planJson + ")");
        var orig = app.project.activeSequence;
        if (!orig) return avs_json({ error: "No active sequence." });
        // Remember where each planned camera item sits, to find it again in the copy.
        var origMap = avs_itemMap(orig);
        var keyOf = {};
        var tracks = avs_trackList(orig);
        for (var t = 0; t < tracks.length; t++) {
            var cl = tracks[t].track.clips;
            for (var c = 0; c < cl.numItems; c++) keyOf[cl[c].nodeId] = tracks[t].id + "@" + cl[c].start.ticks;
        }
        var existing = {};
        for (var i = 0; i < app.project.sequences.numSequences; i++) existing[app.project.sequences[i].sequenceID] = true;
        orig.clone();
        var copy = null;
        for (i = 0; i < app.project.sequences.numSequences; i++) {
            if (!existing[app.project.sequences[i].sequenceID]) copy = app.project.sequences[i];
        }
        if (!copy) return avs_json({ error: "Duplicating the sequence failed." });
        copy.name = name;
        app.project.openSequence(copy.sequenceID);
        app.project.activeSequence = copy;

        app.enableQE();
        var qs = qe.project.getActiveSequence();
        if (qs.name !== copy.name) return avs_json({ error: "Couldn't activate the copy for cutting.", copyId: copy.sequenceID });
        var cuts = 0;
        for (var k = 0; k < plan.cuts.length; k++) {
            var cut = plan.cuts[k];
            var idx = Number(cut.track.substr(1)) - 1;
            qs.getAudioTrackAt(idx).razor(avs_timecode(cut.ticks, copy));
            cuts++;
        }

        // Index the copy by track + start so planned pieces and camera items can be found.
        var at = {};
        var ctracks = avs_trackList(copy);
        for (t = 0; t < ctracks.length; t++) {
            var cc = ctracks[t].track.clips;
            for (c = 0; c < cc.numItems; c++) at[ctracks[t].id + "@" + cc[c].start.ticks] = cc[c];
        }
        var linked = 0, problems = [];
        for (var g = 0; g < plan.groups.length; g++) {
            var grp = plan.groups[g];
            var ids = [];
            for (k = 0; k < grp.camera.length; k++) {
                var it = at[keyOf[grp.camera[k]]];
                if (it) ids.push(it.nodeId); else problems.push(grp.name + ": camera item not found in copy");
            }
            for (k = 0; k < grp.pieces.length; k++) {
                var pc = grp.pieces[k];
                var piece = at[pc.track + "@" + pc.start];
                if (piece && Number(piece.end.ticks) === pc.end) ids.push(piece.nodeId);
                else problems.push(grp.name + ": recorder piece on " + pc.track + " not found after cutting");
            }
            if (ids.length < grp.camera.length + grp.pieces.length) continue;
            avs_withSelection(copy, ids, function () { return copy.unlinkSelection(); });
            avs_withSelection(copy, ids, function () { return copy.linkSelection(); });
            linked++;
        }
        return avs_json({ ok: problems.length === 0, copyId: copy.sequenceID, copyName: copy.name,
                          cuts: cuts, linked: linked, problems: problems });
    } catch (e) {
        return avs_json({ error: "Linking failed: " + e.toString() + " (line " + e.line + ")" });
    }
}
