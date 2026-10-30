// ExtendScript helpers used only by the live tests (loaded with $.evalFile).

function avst_findBin(name) {
    var root = app.project.rootItem;
    for (var i = 0; i < root.children.numItems; i++) {
        if (root.children[i].name === name && root.children[i].type === ProjectItemType.BIN) return root.children[i];
    }
    return null;
}

function avst_findItem(bin, name) {
    for (var i = 0; i < bin.children.numItems; i++) if (bin.children[i].name === name) return bin.children[i];
    return null;
}

// spec: { bin, sequence, files: [paths], first: name, places: [{name, track: "V1"|"A2", seconds}] }
function avst_build(specJson) {
    try {
        var spec = eval("(" + specJson + ")");
        var original = app.project.activeSequence;
        var bin = app.project.rootItem.createBin(spec.bin);
        app.project.importFiles(spec.files, true, bin, false);
        var first = avst_findItem(bin, spec.first);
        var seq = app.project.createNewSequenceFromClips(spec.sequence, [first], bin);
        app.project.activeSequence = seq;
        for (var i = 0; i < spec.places.length; i++) {
            var p = spec.places[i];
            var item = avst_findItem(bin, p.name);
            var idx = Number(p.track.substr(1)) - 1;
            var tracks = p.track.charAt(0) === "V" ? seq.videoTracks : seq.audioTracks;
            if (idx >= tracks.numTracks) return '{"error":"sequence has no track ' + p.track + '"}';
            tracks[idx].overwriteClip(item, p.seconds);
        }
        return '{"ok":true,"original":"' + (original ? original.sequenceID : "") + '","audioTracks":' +
            seq.audioTracks.numTracks + ',"videoTracks":' + seq.videoTracks.numTracks + '}';
    } catch (e) {
        return '{"error":"' + String(e).replace(/"/g, "'") + ' line ' + e.line + '"}';
    }
}

function avst_cleanup(binName, sequenceName, originalId) {
    try {
        var removed = 0;
        for (var i = app.project.sequences.numSequences - 1; i >= 0; i--) {
            var s = app.project.sequences[i];
            if (s.name.indexOf(sequenceName) === 0) { app.project.deleteSequence(s); removed++; }
        }
        var bin = avst_findBin(binName);
        if (bin) bin.deleteBin();
        if (originalId) {
            for (var j = 0; j < app.project.sequences.numSequences; j++) {
                if (app.project.sequences[j].sequenceID === originalId) {
                    app.project.openSequence(originalId);
                    app.project.activeSequence = app.project.sequences[j];
                }
            }
        }
        return '{"ok":true,"removed":' + removed + '}';
    } catch (e) {
        return '{"error":"' + String(e).replace(/"/g, "'") + '"}';
    }
}
