/* Audio Sync panel: reads the sequence via ExtendScript, runs the Python
 * engine through Node, previews the proposed moves and applies them. */
(function () {
  "use strict";

  const childProcess = require("child_process");
  const path = require("path");
  const fs = require("fs");

  const EXT_DIR = path.dirname(decodeURIComponent(location.pathname));
  const PYTHON = path.join(EXT_DIR, ".venv", "bin", "python");
  const TPS = 254016000000;

  const $ = (id) => document.getElementById(id);
  // linkSource: the latest analysis of a sequence (and whether its moves were applied),
  // used by "Link synced audio".
  const state = { seq: null, result: null, busy: false, lastApply: null, linkSource: null, lastLink: null };

  function evalHost(script) {
    return new Promise((resolve, reject) => {
      window.__adobe_cep__.evalScript(script, (res) => {
        if (res === "EvalScript error.") return reject(new Error("ExtendScript error running " + script.slice(0, 40)));
        try { resolve(JSON.parse(res)); } catch (e) { reject(new Error("Bad response from Premiere: " + res)); }
      });
    });
  }

  // ---------- formatting ----------
  function timecode(ticks, tpf) {
    const neg = ticks < 0;
    const frames = Math.round(Math.abs(ticks) / tpf);
    const fps = Math.round(TPS / tpf);
    const f = frames % fps, s = Math.floor(frames / fps);
    const p = (n) => String(n).padStart(2, "0");
    return (neg ? "-" : "") + p(Math.floor(s / 3600)) + ":" + p(Math.floor(s / 60) % 60) + ":" + p(s % 60) + ":" + p(f);
  }
  function shift(ticks) {
    if (ticks === 0) return "–";
    const s = ticks / TPS;
    return (s > 0 ? "+" : "−") + Math.abs(s).toFixed(Math.abs(s) < 10 ? 3 : 1) + "s";
  }
  // "A1","A2","A3","A4","V1" -> "V1+A1–A4"
  function trackLabel(tracks) {
    const parts = [];
    ["V", "A"].forEach((kind) => {
      const nums = tracks.filter((t) => t[0] === kind).map((t) => Number(t.slice(1))).sort((a, b) => a - b);
      for (let i = 0; i < nums.length;) {
        let j = i;
        while (j + 1 < nums.length && nums[j + 1] === nums[j] + 1) j++;
        parts.push(j - i >= 2 ? kind + nums[i] + "–" + kind + nums[j]
          : nums.slice(i, j + 1).map((n) => kind + n).join("+"));
        i = j + 1;
      }
    });
    return parts.join("+");
  }
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

  function message(text, kind) {
    const div = document.createElement("div");
    div.className = "msg " + (kind || "warn");
    div.textContent = text;
    $("messages").appendChild(div);
  }
  function clearMessages() { $("messages").innerHTML = ""; }

  function setBusy(busy) {
    state.busy = busy;
    $("analyzeBtn").disabled = busy || !state.seq;
    $("refreshBtn").disabled = busy;
    $("masterSelect").disabled = busy;
    $("applyBtn").disabled = busy || !state.result || !state.result.ops.length;
    $("linkBtn").disabled = busy || !state.seq || !state.linkSource ||
      state.linkSource.seqId !== state.seq.sequence.id;
  }

  function progress(done, total, text) {
    $("progress").classList.toggle("hidden", done === null);
    $("progressFill").style.width = total ? (100 * done / total).toFixed(0) + "%" : "0%";
    $("progressText").textContent = text || "";
  }

  // ---------- sequence ----------
  async function refresh() {
    clearMessages();
    state.result = null;
    renderResults();
    const seq = await evalHost("avs_getSequence()");
    if (seq.error) {
      state.seq = null;
      $("seqName").textContent = "–";
      $("masterSelect").innerHTML = "";
      message(seq.error, "error");
      setBusy(false);
      return;
    }
    state.seq = seq;
    $("seqName").textContent = seq.sequence.name;
    const counts = {};
    seq.items.forEach((it) => { counts[it.track] = (counts[it.track] || 0) + 1; });
    const saved = loadPref("master:" + seq.sequence.id);
    const sel = $("masterSelect");
    sel.innerHTML = "";
    seq.tracks.forEach((t) => {
      const opt = document.createElement("option");
      opt.value = t.id;
      opt.textContent = t.id + (t.name && t.name !== t.id ? " – " + t.name : "") +
        " (" + (counts[t.id] || 0) + " clips)" + (t.locked ? " 🔒" : "");
      opt.disabled = !counts[t.id];
      sel.appendChild(opt);
    });
    const firstAudio = seq.tracks.find((t) => t.kind === "audio" && counts[t.id]);
    const fallback = firstAudio || seq.tracks.find((t) => counts[t.id]);
    sel.value = (saved && counts[saved]) ? saved : (fallback ? fallback.id : "");
    $("summary").textContent = seq.items.length + " clips on " + Object.keys(counts).length + " tracks";
    setBusy(false);
  }

  function loadPref(k) { try { return localStorage.getItem("avs:" + k); } catch (e) { return null; } }
  function savePref(k, v) { try { localStorage.setItem("avs:" + k, v); } catch (e) { /* ignore */ } }

  // ---------- analysis ----------
  function runEngine(seq, master) {
    return runPython(["--master", master], seq);
  }

  function runPython(args, input) {
    return new Promise((resolve, reject) => {
      if (!fs.existsSync(PYTHON)) {
        return reject(new Error("Python environment missing at " + PYTHON + ". Run install.sh."));
      }
      const proc = childProcess.spawn(PYTHON, ["-m", "avsync"].concat(args), {
        cwd: path.join(EXT_DIR, "python"),
        env: Object.assign({}, process.env, { PATH: "/opt/homebrew/bin:/usr/local/bin:" + (process.env.PATH || "") }),
      });
      let buf = "", result = null, error = null, stderr = "";
      proc.stdout.on("data", (chunk) => {
        buf += chunk.toString();
        let nl;
        while ((nl = buf.indexOf("\n")) >= 0) {
          const line = buf.slice(0, nl);
          buf = buf.slice(nl + 1);
          if (!line.trim()) continue;
          let msg;
          try { msg = JSON.parse(line); } catch (e) { continue; }
          if (msg.progress) progress(msg.progress.done, msg.progress.total, msg.progress.message);
          if (msg.result) result = msg.result;
          if (msg.error) error = msg.error;
        }
      });
      proc.stderr.on("data", (c) => { stderr += c.toString(); });
      proc.on("error", reject);
      proc.on("close", (code) => {
        if (result) resolve(result);
        else reject(new Error(error || ("Engine exited with code " + code + ": " + stderr.slice(-500))));
      });
      proc.stdin.end(JSON.stringify(input));
    });
  }

  async function analyze() {
    if (state.busy) return;
    const master = $("masterSelect").value;
    if (!master) return;
    savePref("master:" + state.seq.sequence.id, master);
    setBusy(true);
    clearMessages();
    state.result = null;
    renderResults();
    try {
      // Always analyze the current timeline state.
      const seq = await evalHost("avs_getSequence()");
      if (seq.error) throw new Error(seq.error);
      state.seq = seq;
      progress(0, 1, "Starting…");
      const t0 = Date.now();
      state.result = await runEngine(seq, master);
      state.result.seconds = (Date.now() - t0) / 1000;
      state.result.warnings.forEach((w) => message(w, "warn"));
      state.linkSource = { seqId: seq.sequence.id, result: state.result, applied: false };
    } catch (e) {
      message(e.message, "error");
    } finally {
      progress(null);
      renderResults();
      setBusy(false);
    }
  }

  function unitFlag(u) {
    if (u.status === "master") return { cls: "master", label: u.deltaTicks ? "master, moved" : "master" };
    if (u.status === "locked") return { cls: "locked", label: "locked" };
    if (u.status === "matched" && !u.demoted) {
      const warn = u.notes.some((n) => n.indexOf("drift") === 0);
      return { cls: warn ? "flagged" : "matched", label: "synced" };
    }
    return { cls: "flagged", label: u.status === "matched" ? "conflict" : u.status === "skipped" ? "skipped" : "no match" };
  }

  function renderResults() {
    const table = $("results"), body = table.querySelector("tbody");
    state.lastApply = state.result ? null : state.lastApply;
    body.innerHTML = "";
    const r = state.result;
    table.classList.toggle("hidden", !r);
    if (!r) return;
    const tpf = state.seq.sequence.ticksPerFrame;
    let synced = 0, flagged = 0, moving = 0;
    r.units.slice().sort((a, b) => a.startTicks - b.startTicks).forEach((u) => {
      const f = unitFlag(u);
      if (f.label === "synced") synced++;
      if (f.cls === "flagged") flagged++;
      if (u.deltaTicks) moving++;
      const tr = document.createElement("tr");
      tr.className = f.cls;
      tr.dataset.unit = u.id;
      tr.innerHTML =
        '<td class="clip"><div class="name" title="' + esc(u.name) + '">' + esc(u.name) + "</div>" +
          (u.notes.length ? '<div class="notes">' + esc(u.notes.join("; ")) + "</div>" : "") + "</td>" +
        "<td>" + esc(trackLabel(u.tracks)) + "</td>" +
        "<td>" + timecode(u.startTicks, tpf) + "</td>" +
        "<td>" + timecode(u.newStartTicks, tpf) + "</td>" +
        "<td>" + shift(u.deltaTicks) + "</td>" +
        '<td title="analysis windows that agree on this position">' +
          (u.windows && u.windows[1] ? u.windows[0] + "/" + u.windows[1] : "") + "</td>" +
        '<td><span class="status ' + f.cls + '">' + esc(f.label) + "</span></td>";
      body.appendChild(tr);
    });
    $("summary").textContent = synced + " synced, " + flagged + " flagged, " + moving + " to move" +
      (r.seconds ? " · analysed in " + r.seconds.toFixed(1) + "s" : "");
  }

  // ---------- apply ----------
  function snapshot(seq) {
    const m = {};
    seq.items.forEach((it) => { m[it.id] = it.startTicks; });
    return m;
  }

  async function apply() {
    if (state.busy || !state.result) return;
    setBusy(true);
    clearMessages();
    try {
      const now = await evalHost("avs_getSequence()");
      if (now.error) throw new Error(now.error);
      const before = snapshot(state.seq), current = snapshot(now);
      const changed = Object.keys(before).some((id) => current[id] !== before[id]) ||
        Object.keys(current).length !== Object.keys(before).length;
      if (changed) throw new Error("The timeline changed since the analysis. Click Analyze again.");

      if ($("backupChk").checked) {
        const b = await evalHost("avs_backupSequence()");
        if (b.error) throw new Error(b.error);
      }
      progress(0, 1, "Moving clips…");
      const ops = state.result.ops.map((o) => ({ items: o.items, deltaTicks: o.deltaTicks }));
      const res = await evalHost("avs_applyOps(" + JSON.stringify(JSON.stringify(ops)) + ")");
      if (res.error) throw new Error(res.error);
      (res.errors || []).forEach((e) => message(e, "error"));

      // Verify every clip landed where the plan says.
      const after = await evalHost("avs_getSequence()");
      const pos = snapshot(after);
      const wrong = [];
      state.result.units.forEach((u) => {
        u.items.forEach((id) => {
          const it = state.seq.items.find((x) => x.id === id);
          if (pos[id] !== it.startTicks + u.deltaTicks) wrong.push(it.name + " on " + it.track);
        });
      });
      // Linked groups must be the same groups, each still in sync with itself.
      const linkKey = (seq) => {
        const m = {};
        seq.items.forEach((it) => { m[it.id] = [it.id].concat(it.linked).sort().join(","); });
        return m;
      };
      const kb = linkKey(state.seq), ka = linkKey(after);
      const byId = {};
      after.items.forEach((it) => { byId[it.id] = it; });
      const broken = [];
      after.items.forEach((it) => {
        if (kb[it.id] !== ka[it.id]) broken.push(it.name + " on " + it.track + " (link changed)");
        it.linked.forEach((l) => {
          const o = byId[l];
          if (o && (o.startTicks - o.inTicks) !== (it.startTicks - it.inTicks)) broken.push(it.name + " on " + it.track + " (out of sync)");
        });
      });
      state.lastApply = { applied: res.applied, wrong: wrong, broken: broken };
      if (!wrong.length && !broken.length) {
        state.linkSource = { seqId: after.sequence.id, result: state.result, applied: true };
      }
      if (broken.length) message("Linked clips changed: " + broken.slice(0, 10).join(", "), "error");
      if (wrong.length) message("These clips didn't end up where planned: " + wrong.join(", "), "error");
      else if (!broken.length) message("Applied " + res.applied + " moves. All clips verified in place, linked clips in sync.", "ok");
      state.seq = after;
      state.result = null;
      $("summary").textContent = after.items.length + " clips";
    } catch (e) {
      message(e.message, "error");
    } finally {
      progress(null);
      renderResults();
      setBusy(false);
    }
  }

  // ---------- link synced audio ----------
  // Synced camera units and synced audio-only clips, from the latest analysis.
  // Without an apply, only clips already within a frame of their synced spot count.
  function linkSelectionFromAnalysis(src, tpf) {
    const inPlace = (u) => src.applied || Math.abs(u.deltaTicks) <= tpf;
    const ok = (u) => u.status === "master" || (u.status === "matched" && !u.demoted);
    const camera = [], recorders = [], notInPlace = [];
    src.result.units.forEach((u) => {
      if (!ok(u)) return;
      if (!inPlace(u)) { notInPlace.push(u.name); return; }
      if (u.tracks.some((t) => t[0] === "V")) camera.push(u.items);
      else recorders.push.apply(recorders, u.items);
    });
    return { camera, recorders, notInPlace };
  }

  function uniqueName(base, seqs) {
    let name = base, n = 2;
    while (seqs.indexOf(name) >= 0) name = base + " " + n++;
    return name;
  }

  async function linkSyncedAudio() {
    if (state.busy || !state.linkSource) return;
    setBusy(true);
    clearMessages();
    try {
      const seq = await evalHost("avs_getSequence()");
      if (seq.error) throw new Error(seq.error);
      if (seq.sequence.id !== state.linkSource.seqId) throw new Error("Analyze this sequence first.");
      const tpf = seq.sequence.ticksPerFrame;
      const sel = linkSelectionFromAnalysis(state.linkSource, tpf);
      if (sel.notInPlace.length) {
        message(sel.notInPlace.length + " synced clips aren't at their synced position yet and were left out. Apply moves first to include them.", "warn");
      }
      if (!sel.camera.length) throw new Error("No synced camera clips to link.");
      progress(0, 3, "Planning cuts…");
      const plan = await runPython(["--link-plan"], { seq: seq, cameraGroups: sel.camera, recorderIds: sel.recorders });
      plan.skipped.forEach((m) => message("Skipped " + m, "warn"));
      if (!plan.groups.length) throw new Error("Nothing to link.");

      const names = await evalHost("(function(){var n=[];for(var i=0;i<app.project.sequences.numSequences;i++)n.push(app.project.sequences[i].name);return avs_json(n);})()");
      const name = uniqueName(seq.sequence.name + " linked", names);
      progress(1, 3, "Duplicating, cutting and linking…");
      const res = await evalHost("avs_linkSyncedAudio(" + JSON.stringify(JSON.stringify(plan)) + "," + JSON.stringify(name) + ")");
      if (res.error) throw new Error(res.error);
      (res.problems || []).forEach((p) => message(p, "error"));

      progress(2, 3, "Verifying…");
      const copy = await evalHost("avs_getSequence(" + JSON.stringify(res.copyId) + ")");
      const origAfter = await evalHost("avs_getSequence(" + JSON.stringify(seq.sequence.id) + ")");
      const issues = verifyLinkedCopy(seq, origAfter, copy, plan, sel.recorders);
      // Premiere now shows the copy; reflect that in the panel.
      state.seq = copy;
      $("seqName").textContent = copy.sequence.name;
      $("summary").textContent = copy.items.length + " clips";
      state.lastLink = { copyId: res.copyId, name: res.copyName, linked: res.linked, cuts: res.cuts, issues: issues };
      issues.slice(0, 10).forEach((m) => message(m, "error"));
      if (!issues.length && !(res.problems || []).length) {
        message("Created “" + res.copyName + "”: " + res.linked + " camera clips linked with their synced recorder audio (" +
          res.cuts + " cuts). Verified; " + seq.sequence.name + " is unchanged.", "ok");
      }
    } catch (e) {
      message(e.message, "error");
    } finally {
      progress(null);
      setBusy(false);
    }
  }

  // Checks the linked copy against the plan and the original. Returns a list of problems.
  function verifyLinkedCopy(orig, origAfter, copy, plan, recorderIds) {
    const issues = [];
    const key = (it) => it.track + "@" + it.startTicks;
    const sig = (it) => [it.track, it.startTicks, it.endTicks, it.inTicks, it.outTicks].join("|");

    // 1. The original sequence is untouched (positions and links).
    const before = {};
    orig.items.forEach((it) => { before[it.id] = sig(it) + "|" + it.linked.slice().sort().join(","); });
    origAfter.items.forEach((it) => {
      if (before[it.id] !== sig(it) + "|" + it.linked.slice().sort().join(",")) issues.push("Original changed: " + it.name + " on " + it.track);
    });
    if (origAfter.items.length !== orig.items.length) issues.push("Original clip count changed");

    // 2. Everything except the cut recorder clips is identical in the copy.
    const recSet = {};
    recorderIds.forEach((id) => { recSet[id] = true; });
    const copyBy = {};
    copy.items.forEach((it) => { copyBy[key(it)] = it; });
    orig.items.forEach((it) => {
      if (recSet[it.id]) return;
      const c = copyBy[key(it)];
      if (!c || sig(c) !== sig(it)) issues.push("Copy differs: " + it.name + " on " + it.track);
    });

    // 3. Each synced recorder clip is covered exactly by its pieces, same source offset.
    orig.items.filter((it) => recSet[it.id]).forEach((r) => {
      const off = r.startTicks - r.inTicks;
      const pieces = copy.items.filter((c) => c.track === r.track && c.mediaPath === r.mediaPath &&
        c.startTicks >= r.startTicks && c.endTicks <= r.endTicks).sort((a, b) => a.startTicks - b.startTicks);
      let at = r.startTicks;
      pieces.forEach((p) => {
        if (p.startTicks !== at || p.startTicks - p.inTicks !== off) issues.push("Recorder " + r.name + " not cut cleanly at " + p.startTicks);
        at = p.endTicks;
      });
      if (at !== r.endTicks) issues.push("Recorder " + r.name + " not fully covered after cutting");
    });

    // 4. Each camera group is linked to exactly its camera items and its pieces, still in sync.
    const origById = {};
    orig.items.forEach((it) => { origById[it.id] = it; });
    plan.groups.forEach((g) => {
      const cam = g.camera.map((id) => copyBy[key(origById[id])]).filter(Boolean);
      const pcs = g.pieces.map((p) => copyBy[p.track + "@" + p.start]).filter(Boolean);
      const want = cam.concat(pcs).map((c) => c.id).sort().join(",");
      cam.concat(pcs).forEach((c) => {
        const got = [c.id].concat(c.linked).sort().join(",");
        if (got !== want) issues.push(g.name + ": " + c.track + " not linked to its group");
      });
      if (new Set(cam.map((c) => c.startTicks - c.inTicks)).size > 1) issues.push(g.name + ": camera clips out of sync");
    });
    return issues;
  }

  $("refreshBtn").addEventListener("click", () => refresh().catch((e) => message(e.message, "error")));
  $("analyzeBtn").addEventListener("click", analyze);
  $("applyBtn").addEventListener("click", apply);
  $("linkBtn").addEventListener("click", linkSyncedAudio);

  // Exposed for the automated UI tests.
  window.avs = { state, refresh, analyze, apply, linkSyncedAudio, evalHost };

  // Load host.jsx explicitly so a panel reload also picks up ExtendScript changes.
  const hostFile = path.join(EXT_DIR, "jsx", "host.jsx");
  window.__adobe_cep__.evalScript("$.evalFile(" + JSON.stringify(hostFile) + "); 'ok'", () => {
    refresh().catch((e) => message(e.message, "error"));
  });
})();
