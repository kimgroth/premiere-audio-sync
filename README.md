# Audio Sync for Premiere Pro

A Premiere Pro panel that lines up every clip in the open sequence by comparing
its audio with a master track, then moves each clip to the right time **on the
track it is already on**. It can also make a copy of the synced sequence where
each camera clip is linked to the recorder audio under it.

![The Audio Sync panel after Analyze](docs/panel.png)

- **Analyze** finds where every clip belongs and shows a preview. Nothing in the
  timeline changes yet.
- **Apply moves** makes a backup copy of the sequence, moves the clips and then
  checks the result.
- **Link synced audio (copy)** duplicates the synced sequence, cuts the
  recorder audio at the edges of each synced camera clip and links those pieces
  to the camera clip. The original sequence is left as it is.

It is built for multi-camera, multi-recorder shoots in one room: several
cameras with their own scratch audio, plus one or more audio recorders whose
files cover the whole session.

> This is a personal tool. It runs on macOS only, the extension is unsigned,
> and it has been used with Premiere Pro 26.x.

---

## Contents

- [Requirements](#requirements)
- [Install](#install)
- [Using the panel](#using-the-panel)
- [Rules it follows](#rules-it-follows)
- [How the matching works](#how-the-matching-works)
- [Limitations](#limitations)
- [Development](#development)
- [Credits](#credits)

---

## Requirements

- macOS
- Adobe Premiere Pro. The manifest accepts version 15 and later; it has been
  tested on 26.x.
- [ffmpeg](https://ffmpeg.org/), which decodes the audio. Install it with
  `brew install ffmpeg`. The panel looks for it on `PATH`, then in
  `/opt/homebrew/bin` and `/usr/local/bin`.
- Python 3. It has been tested with 3.14. The installer puts numpy and scipy
  into a virtualenv inside the project.

## Install

```sh
git clone https://github.com/kimgroth/premiere-audio-sync.git
cd premiere-audio-sync
./install.sh
```

`install.sh` does the following:

1. Creates `.venv/` in the project and installs `requirements.txt` (numpy and
   scipy) into it.
2. Turns on `PlayerDebugMode` for CEP 11 and 12. Premiere needs this to load
   unsigned extensions.
3. Symlinks the project to
   `~/Library/Application Support/Adobe/CEP/extensions/com.kim.audiosync`.
   Because it's a symlink, a `git pull` updates the installed panel.

Then restart Premiere Pro and open **Window → Extensions → Audio Sync**.

To uninstall, remove the symlink. If no other unsigned extensions need it, turn
debug mode off as well:

```sh
rm "$HOME/Library/Application Support/Adobe/CEP/extensions/com.kim.audiosync"
defaults delete com.adobe.CSXS.12 PlayerDebugMode   # optional
rm -rf ~/Library/Caches/premiere-audio-sync          # decoded-audio cache
```

## Using the panel

### 1. Pick the master track

Open the sequence and click **Refresh** if the panel shows a different one.
Then choose the **Master track**, which is the reference the other clips are
synced to. Any track can be the master, but the best choice is a recorder track
that runs through the whole shoot. The panel remembers your choice for each
sequence.

### 2. Analyze

Analyze reads the sequence, decodes each clip's audio and compares it with the
master. Each decoded segment is cached in
`~/Library/Caches/premiere-audio-sync`, so later runs are much faster. The
table lists every clip, or every group of linked clips, in timeline order:

| Column  | Meaning |
|---------|---------|
| Clip    | Clip name. Notes appear underneath, for example "moves with C0012", "matched via A5", "drift +45 ms" or "media offline". |
| Tracks  | The tracks the linked group occupies, e.g. `V1+A1–A4`. |
| Current / New | Start timecode now and after the move. |
| Shift   | How far the clip moves. Video moves in whole frames; audio-only clips can move by fractions of a frame. |
| Agree   | How many of the short analysis windows agree on the position, e.g. `14/14`. Higher means more certain. |
| Status  | See below. |

| Status | Meaning |
|--------|---------|
| **synced** | A confident match. The clip moves to that position. When drift was detected, the status is shown in orange. |
| **master** | A clip on the master track. It stays put. |
| **master, moved** | A master clip that moves right to open a gap, because clips recorded before it need the room (see [Rules](#rules-it-follows)). |
| **no match** | No confident match was found. The clip moves along with the matched clip before it, so the track stays in order. |
| **conflict** | It matched, but its synced position would overlap another clip. It follows the previous clip instead, or stays put. |
| **skipped** | A special clip that can't be analysed, such as a nested sequence or a speed change. It is moved along like a no-match clip. |
| **locked** | It is on a locked track and never moves. |

Flagged clips, the ones that need a look, have an orange status and an orange
mark at the left edge of the row. The line above the table sums up the run,
for example "37 synced, 4 flagged, 17 to move".

### 3. Apply moves

1. The panel first checks that the timeline hasn't changed since the analysis.
   If it has, it asks you to analyze again.
2. If **Back up sequence before applying** is ticked (the default), it
   duplicates the sequence as "*name* Copy". The backup is the easiest way to
   get back to where you started.
3. It moves the clips. Each linked group is unlinked, moved as a whole and
   relinked, so linked video and audio never go out of sync, even part-way
   through.
4. It checks that every clip is exactly where the plan put it, that every link
   group is unchanged and that every member of a group still has the same
   (start − in point). Any problem is listed in red.

### 4. Link synced audio (copy), optional

A recorder file usually spans many camera clips. This step makes a new
sequence, "*name* linked", in which each synced camera clip is linked to the
recorder audio under it. Moving, trimming or making subclips from a camera clip
then carries its synced sound with it.

- It uses the synced camera clips and synced recorder clips (plus the master)
  from the latest Analyze or Apply. Clips that aren't at their synced position
  yet are left out, with a warning.
- In the copy, the recorder clips are cut at each camera clip's first and last
  frame. Each camera clip's video, its camera audio and the recorder pieces
  under it then become one linked group.
- Afterwards it checks that:
  - the original sequence is unchanged;
  - the copy is identical apart from the recorder cuts;
  - the pieces cover each recorder clip exactly, at the same source offset;
  - each group is linked to exactly its own camera items and pieces.

## Rules it follows

These were agreed on before the tool was built, and the test suite checks them.

- **Linked clips stay together and in sync.** A linked group (for example a
  camera's video plus its four audio channels) is matched and moved as one
  unit.
- **Each clip stays on its own track.** Clips are only moved in time.
- **The order on each track is kept.** Clips on a track are assumed to be in
  recording order. A match that would break that order is treated as wrong. A
  clip without a match moves by the same amount as the nearest matched clip
  before it, keeping its gap.
- **The master track mostly stays put.** It moves in two cases:
  - When clips recorded between two master files need more room than the
    master's current layout allows, the later master clips move right by the
    minimum needed, in whole frames. Earlier master clips never move.
  - When anything would land before 00:00:00:00, everything moves right
    together, master included, in whole frames.
- **Overlaps are skipped and flagged.** A clip whose synced position would
  cover another clip isn't forced in.
- **Locked tracks are never touched.**
- **Special clips are skipped and flagged:** nested sequences, merged clips,
  adjustment layers, speed changes or reversed clips, and offline or missing
  media.
- **Precision:** clips with video move in whole frames. Audio-only clips move
  to the nearest audio sample (1/48000 s).
- **Drift** (recorder and camera clocks running at slightly different speeds)
  is measured and reported in the notes. It isn't corrected: the clip is synced
  at its start.
- Audio files with several streams are mixed down for analysis. For example, an
  MXF with four mono channels, two of them silent, still matches.

## How the matching works

The panel is HTML/JS running in Premiere's CEP browser with Node enabled. It
reads the sequence through ExtendScript (`jsx/host.jsx`) and hands it as JSON
to a Python engine (`python/avsync`). The engine sends back progress lines and
a plan, and ExtendScript carries the plan out.

```
Premiere ── ExtendScript (host.jsx) ──JSON──▶ panel (main.js) ──stdin──▶ python -m avsync
   ▲                                              │  ◀── progress / result (JSON lines)
   └──────────── moves, links, cuts ◀─────────────┘
```

1. **Decode.** ffmpeg decodes the master track's timeline audio, and the audio
   used by each clip, to mono at 8 kHz. All of a file's audio streams are
   mixed. The output is cut to the exact sample, which avoids an off-by-one-frame
   error that seeking the input causes with AAC files.
2. **Coarse search.** Each clip is correlated with the whole master at 2 kHz,
   using GCC-PHAT-style cross-correlation with partial whitening (α = 0.75) to
   sharpen the peak. Long clips are searched in 60 s windows, and the top three
   candidate positions are kept.
3. **Verification.** For each candidate, the clip is split into 4 s windows.
   Each window is located on its own within ±0.25 s of the candidate. A match
   is accepted when:
   - at least two windows, and at least 40 % of them, agree within 15 ms;
   - those windows have a normalised correlation of at least 0.15;
   - a clip with only one usable window needs at least 0.4.

   This step removes most of the false peaks that plain cross-correlation
   finds in long, noisy recordings. A linear fit through the agreeing windows
   measures drift.
4. **Chronology.** On each track, the matches are filtered to the
   highest-scoring chain that keeps the recording order without overlaps. Any
   other match is rejected.
5. **Second pass.** Clips that didn't match the master are tried again against
   tracks that are now synced. This catches, for example, a camera clip that
   only overlaps a second recorder. Its note then reads "matched via A5".
6. **Plan.** The planner opens master gaps where they are needed, gives
   unmatched clips the delta of the clip before them, removes overlaps, applies
   the shift for anything before zero, and orders the moves so no clip ever
   lands on top of another while they are being moved.

The linking step (`python/avsync/linkplan.py`) works out the frame-aligned cuts
and which recorder pieces belong to which camera clip. ExtendScript then
duplicates the sequence and makes the cuts with the QE DOM's `razor`. It links
each group with `unlinkSelection` / `linkSelection`.

## Limitations

- **macOS only, unsigned.** The panel needs `PlayerDebugMode`, and it calls
  `.venv/bin/python` and Homebrew's ffmpeg directly.
- **The clips need shared sound.** Two clips can only be matched if they heard
  the same thing. A clip with silence, or with nothing in common with the
  master or any synced track, is reported as "no match" and moved along with
  the clip before it.
- **Camera clips are frame-accurate, not sample-accurate.** A clip with video
  is snapped to whole frames, so its audio can be up to half a frame (20 ms at
  25 fps) off the recorder. Moving the master by a sub-frame amount instead was
  discussed but hasn't been built.
- **Drift is reported, not corrected.**
- **Linking re-checks clips by audio.** Linking uses the clips that the latest
  analysis confirmed. If the timeline has been edited since it was synced (for
  example, recorder clips cut up and their gaps closed), a fresh Analyze can
  fail to confirm some clips that are still in sync, and those clips won't be
  linked.
- **No merged clips or multicam sequences.** Premiere's scripting API can't
  create them.
- **Undo.** Use the backup sequence to go back rather than relying on Undo.

## Development

```
CSXS/manifest.xml       CEP extension manifest (bundle com.kim.audiosync)
index.html, css/, js/   the panel; js/main.js runs the Python engine and verifies results
jsx/host.jsx            ExtendScript: read the sequence, back up, move/link/cut clips
python/avsync/
  audio.py              ffmpeg decoding, stream mixing, disk cache
  correlate.py          GCC-PHAT coarse search, windowed refinement
  engine.py             analysis pipeline (match, verify, chronology, second pass)
  planner.py            turns matches into safe, ordered moves
  linkplan.py           cuts/pieces for "Link synced audio"
  __main__.py           CLI used by the panel
tests/                  pytest suite (offline + live in Premiere)
dev/autoopen/           optional launcher that opens the panel on Premiere start
install.sh              venv + debug mode + symlink
```

### Running the engine by hand

The panel talks to the engine through a small CLI that reads JSON on stdin and
writes JSON lines. It can be run on its own with a sequence dump from
`avs_getSequence()`:

```sh
cd python
../.venv/bin/python -m avsync --master A6 < sequence.json
../.venv/bin/python -m avsync --link-plan < link_input.json   # {seq, cameraGroups, recorderIds}
```

### Tests

```sh
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest -m "not premiere"     # offline: 25 tests, about 20 s
.venv/bin/pytest -m premiere -s        # live: needs Premiere running with the panel open
```

- **Offline tests** (`test_planner.py`, `test_engine.py`, `test_linkplan.py`)
  build synthetic "same room, different microphones" recordings with known true
  offsets (`tests/synth.py`). They check:
  - matching and confidence;
  - unmatched clips following the previous clip;
  - linked groups moving together;
  - special and locked clips;
  - the shift for clips before zero;
  - drift detection;
  - multi-stream mixing;
  - master gap opening;
  - the link plan.
- **Live tests** (`test_live.py`) drive the real panel through the Chrome
  DevTools Protocol (`tests/cdp.py`), the same way a user would. Using
  `tests/live_helpers.jsx`, they:
  1. build a throwaway bin and sequence from generated media;
  2. click Analyze, Apply and Link;
  3. check the result against the known offsets, including link groups and
     link sync;
  4. take screenshots, then delete everything they created.

  If the panel is open, a plain `pytest` also runs them. They skip
  automatically when it isn't.
- `AVS_LIVE_SEQUENCE=A6 .venv/bin/pytest -m premiere -k open_sequence` also analyses
  whatever sequence is open, using the given master track. It only reads the
  sequence and doesn't change it.

Test output (screenshots, JSON dumps, generated media) goes to
`tests/artifacts/`. That folder is not committed.

### Debugging the panel

`.debug` exposes the panel's DevTools on <http://localhost:8091> (open it in
Chrome). `window.avs` gives access to the panel state and to
`avs.evalHost("…")` for running ExtendScript.

`dev/autoopen/` is a hidden helper extension that opens the panel whenever
Premiere starts, which is useful for unattended test runs. Symlink it into the
CEP extensions folder as `com.kim.audiosync.autoopen` to use it.

## Credits

The audio-matching approach of FFT cross-correlation on ffmpeg-decoded audio
follows [syncstart](https://github.com/rpuntaie/syncstart) by Roland Puntaier
(MIT). The engine here is its own numpy/scipy code. It adds GCC-PHAT weighting,
window-by-window verification, drift measurement and timeline-wide planning.
