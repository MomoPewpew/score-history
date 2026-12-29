# Score History for MuseScore: design plan

Status: phase 1 (watcher) done and running as of 2026-12-29: three quick real saves a second apart gave three valid snapshots. Phase 2 (experiments) done the same day: all four questions answered, see `phase2-experiments.md`. Phase 3 (core) built the same day: `score-history versions`. Phase 4 (preview), phase 5 (window and plugin) and phase 6 (restore) built the same day. Phase 6 round trip confirmed the same day: after pasting version 1 back and redoing what the copy message listed, the whole score (#159) matches the original (#151) bar for bar, and bars 40-44 show as "same as 1". Phase 7 (playback) done the same day: checked against MIDI exports of full scores and confirmed by listening. Written 2026-12-28 against MuseScore 4.7.8 on Linux.

## Goal

Select some bars in MuseScore, open a window, and step through every distinct version those bars have had:

> Aug 11, 11:07 → Aug 12, 14:00 → now

Each version can be seen and brought back into the score. History is recorded automatically on every save.

**Not in scope for v1:** audio playback (planned for after v1), branching and merging, collaboration, cloud sync, Windows/macOS, replacing MuseScore's own backups.

## Architecture

| Part | Job |
|---|---|
| **Watcher** (background service) | Stores a snapshot whenever a score is saved |
| **Core library + CLI** | Finds a selection in old snapshots, removes duplicates, renders, builds clipboard data |
| **Plugin** (QML, small) | Reads the current selection and launches the history window |
| **History window** | Version list, preview, restore |

The watcher is separate because history should be recorded whether or not a plugin is running. The plugin stays small so most of the logic can be tested without MuseScore.

## What is already known

### Tested on this machine
- A `.mscz` is a zip. The score is the `.mscx` XML file inside it. The sample score is 160 KB zipped, with 512 KB of XML.
- `.mscbackup/` holds only one backup of the sample score, so it can't serve as history.
- In the sample score (147 bars, 2 staves), every note, chord, rest and bar has an `<eid>`, and all 3,135 are unique. `<Spanner>` wrappers have none, but the slurs, ottavas and voltas inside them do.
- **Bar IDs appear only on the first `<Staff>`.** Other staves must be matched by bar index within the same snapshot.
- Cutting the score to its first 2 bars by deleting the other `<Measure>` elements, then rendering with the command line, works. It took about 4 seconds and gave a clean, cropped PNG:
  `QT_QPA_PLATFORM=offscreen MuseScore-Studio.AppImage -T 20 -r 120 -o out.png excerpt.mscz` (writes `out-1.png`)
- Only an excerpt from the *start* of the score has been tested. See "Rendering" for later bars.

### Read in the MuseScore source, not run
- Plugins can read `element.eid` (since 4.6; confirmed in the 4.7.8 tag).
- On the `master` branch (809efa4), plugins have `curScore.selection` with `startSegment`, `endSegment`, `startStaff` and `endStaff`, plus `FileIO`, `QProcess.startWithArgs(program, args)`, `readScore` and `writeScore`. **Check these in 4.7.8.** Forum posts report that some did not work in earlier 4.x versions.
- On `master`, `FileIO` only writes to certain folders, including the user data, plugins and scores folders.
- The clipboard type for copied bars is `application/musescore/stafflist`, with a `<StaffList>` root element.

### Still unknown
1. Do IDs survive editing, copy/paste, and inserting, splitting or joining bars? The only comparison so far was with an identical backup, which proves nothing. **Answered 2026-12-29: mostly.** They survive note edits, deleting bars, undo, paste, other-staff edits and reloading. Splitting, joining and time signature changes give new IDs (a time signature change rebuilds every bar up to the next one). Details in `phase2-experiments.md`.
2. Does MuseScore 4.7.8 accept `StaffList` data placed on the clipboard by another program? A [forum thread from 2019](https://musescore.org/en/node/295346) reports success with `xclip` on an older version. **Answered 2026-12-29: yes.** An edited `StaffList` served by `xclip` pasted correctly, and Ctrl+Z undid it. Details in `phase2-experiments.md`.
3. Do file-change notifications work on `/mnt/files`? It is a `fuseblk` mount. **Answered 2026-12-29: yes**, for changes made through the mount. A test got one `IN_MOVED_TO` per save with saves 50 ms apart.
4. How does MuseScore write a save (in place, or temporary file plus rename)? **Probably temporary file plus rename**: after a real save, the score had a new inode and the folder's modification time came just after the file's. The watcher handles both.

## Environment

- MuseScore: `/home/marijn/.local/bin/MuseScore-Studio.AppImage`. There is also a 4.6.4 AppImage in `/usr/local/bin`; don't use it by accident.
- Scores: `/mnt/files/Documents/MuseScore4/Scores`. Plugins: `/mnt/files/Documents/MuseScore4/Plugins`.
- Cinnamon on X11. A systemd user session is running. `git`, `xclip` and `wl-copy` are installed.
- Python 3.12 with `lxml`. Not installed: `watchdog`, PySide6, PyQt6, `tkinter`, `inotifywait`.

## Component design

### 1. Watcher

- Runs as a systemd user service over the Scores folder.
- ~~Start with polling~~ **Built with notifications** (inotify through `ctypes`, no dependencies), plus a full scan at start and every 60 seconds. Polling every 2 seconds, with a stability wait, merged quick saves into one: three saves a second or so apart gave one snapshot. Each save is now stored as soon as it's written. Falls back to polling every 2 seconds (`--poll`) if notifications are unavailable.
- Ignore `.mscbackup/`, autosaves and temporary files.
- Before storing, wait until the file is stable, then check that the zip opens and its XML parses.
- Skip a save if its contents match the previous snapshot. Compare the contents, not the zip bytes, since zip timestamps change on every save.
  - Built: the hash covers every zip entry except the thumbnail and `META-INF/container.xml`, with the score entry under a fixed name. MuseScore names that entry after the file (`Foo.mscz` holds `Foo.mscx`), so a "Save As" copy hashes the same as its original.
  - Checked: MuseScore 4.7.8 writing the same score twice gives identical entries, thumbnail included.
  - Found in a real save: MuseScore writes the `tracks` list in `audiosettings.json` in no fixed order (two tracks of one part swapped on a save with no changes). The hash sorts `tracks` by part and instrument. The store keeps a hash version and recomputes stored hashes when the method changes.
- **Never write to the user's score files.**

**Storage:** full `.mscz` copies in `~/.local/share/score-history/`, named by content hash, with a SQLite index:

```
scores(id, path, first_seen)
snapshots(id, score_id, saved_at, content_hash, label, starred)
```

Full copies are simple and restorable by hand: 1,000 saves of the sample score is about 160 MB. Git would be smaller but adds complexity; revisit if size becomes a problem. Delete nothing automatically in v1.

**Renames and "Save As":** a new path whose IDs mostly match a known score is probably the same score or a copy. Offer to link the histories; don't link them silently.

### 2. Finding the selection in old snapshots

Input: score path, IDs of the selected bars, and the staff range.

1. Look up the bar IDs in the first staff of the old snapshot, and get their positions.
2. If all are found, take the span from the first to the last.
3. If some are missing, find the nearest surviving bar on each side of the selection and use everything between them. This covers "2 bars became 3".
4. If that fails, compare the notes to find the best match and mark the result as **approximate**.
5. If nothing matches, report "didn't exist yet".

Never present an approximate match as an exact one.

Built (`score_history/excerpt.py`):
- Each snapshot is matched against the next newer one, not against "now", so IDs lost in one edit don't break matching further back. A match is never rated better than a newer link in the chain.
- Three match qualities are shown: exact, **matched by the surrounding bars** (step 3: reliable for splits and joins), and **matched by notes** (step 4, with a similarity percentage). Note matching compares pitches only, since re-barring splits notes into tied pieces.
- Step 3 is used only when the region between the surrounding bars is at most twice the selection (or 2 bars longer). A larger region, as after a time signature change, goes to note matching within it.

### 3. Removing duplicates

Reduce each excerpt to a normalised form and hash it. Consecutive snapshots with the same hash become one version, dated by when it first appeared.

- **Compare:** pitch, spelling, rhythm, voices, ties, slurs, articulations, dynamics, chord symbols, lyrics, and text.
- **Ignore:** IDs, manual position offsets, stem directions, beaming, layout breaks, and style.
- **Include the context in force:** clef, key and time signature may be set in an earlier bar.
- Only compare selected staves, so a bass edit doesn't create a new melody version.
- If the music goes A → B → A, show all three. The return to A is part of the history.
- Built: a slur, tie or other spanner end **outside** the selection counts only as "continues outside". Without this, deleting bars a slur ran into made a new version of every selected bar the slur started in; this showed up three times in the phase 2 data. Ends inside the selection count exactly.
- Built: a version that returns to an earlier state is marked "same as N".

### 4. Rendering

- Build a temporary score with only the needed bars and staves, then use the command shown above.
- For bars later in the score, copy the clef, key, time signature and transposition in force into the first kept bar.
- Handle slurs, ties, hairpins and voltas that cross the excerpt's edges. Cut them cleanly or drop them, and say so in the window.
- Cache images by excerpt hash. At about 4 seconds each, render the newest first and fill in the rest in the background, one at a time.
- Built (`score_history/render.py`), checked on real scores:
  - The clef, key and time signature in force are inserted at the start of the first bar. An inserted clef must keep `<isHeader>1</isHeader>`, or MuseScore draws the staff's default clef followed by a clef change.
  - Previews always use page view. 45 of the 128 scores are saved in continuous view, which the export follows, giving one very wide line.
  - Bars are numbered as in the full score (`<noOffset>`), visible from the second line on.
  - Spanners crossing the edges (slurs, ties, octave lines, voltas) are left out and reported as "continues past the edge, not drawn". **Known gap:** two versions that differ only in such a slur look the same; the message tells them apart. Drawing the slur cut off at the edge needs note positions and is left for later.
  - Takes about 4.4 s per image. Identical versions (A -> B -> A) share one cached image.
  - Built (phase 5): starting MuseScore is nearly all of that time, so all versions are drawn in one MuseScore run (`-j` job file) when the window opens: 4 versions took 4.5 s instead of about 17 s. Batches of 25, current version first.

### 5. Plugin

- Require a range selection, and show a clear message if there isn't one.
- Collect the bar IDs, staff range and score path, and pass them to the history window with `QProcess.startWithArgs`.
- If launching fails in 4.7.8, write a request file with `FileIO` for the background service to pick up.
- The selection may contain unsaved edits. Tell the user that "now" means the last save.
- Assign a keyboard shortcut in MuseScore.

### 6. History window

- Version list with times, a large preview, and arrow keys to step through.
- Side-by-side comparison with the current version.
- **Copy this version** button, **Open full snapshot** button, naming, and starring.
- Toolkit: check whether system PyGObject (GTK) is available. If not, a local page served by Python's standard library needs no dependencies; bind it to `127.0.0.1` only.

### 7. Restore

Preferred: build a `StaffList`, put it on the clipboard with `xclip -selection clipboard -t application/musescore/stafflist`, and let the user press Ctrl+V. MuseScore does the edit, so undo works and the open file is never changed behind its back.

- Copy real bars in MuseScore and save the clipboard contents first. Use that as the template rather than guessing the format.
- Pasting overwrites by duration. If the old version has a different length, warn the user that they may need to add or remove bars.
- **Fallback:** open the snapshot as a separate, clearly named copy and let the user copy the bars.
- Built (`score_history/clipboard.py`, "Copy this version" in the window, `score-history copy`):
  - The format was worked out from four real MuseScore copies, and our output is **identical** to them (`tests/test_clipboard.py`). They cover one and two voices on both staves, a key and time change, an irregular bar, ties across the edges, and a triplet. Main points: each staff's bars flattened voice by voice; a cursor moved with relative `<location>` (`<voices>`, `<fractions>`) that starts at 0 and carries across staves; spanner ends as time distances, with `<ticks_f>` on the start; signatures at the very start left out; voice-level spanners starting earlier left out.
  - **MuseScore pastes a tie or slur only when both of its ends are pasted** (seen in testing: a slur from bar 5 to bar 8 wasn't pasted with bars 5-6, and pasting bars 41-44 cut the tie from bar 40). MuseScore's own copy and paste behaves the same, since the data is identical. **An octave line running into the pasted bars is shortened** to end where the paste starts (seen in the round-trip test: pasting bars 41-44 ended the line from bar 36 at bar 40). The copy message lists what a paste will cut or leave behind, in three groups: what the version had too (with how to redo it, naming each tied note), what only the score has now, and what the version had that won't be pasted. Other line kinds (hairpins, pedal) are untested and get "check it after pasting". No popup when there is nothing to warn about, only a short note beside the button. First round-trip attempt: after pasting version 1 and re-tying, the bars differed from the original only by the shortened octave line and one extra tie (E2, staff 2) that the old instruction "select the notes in bar 40, press T" caused.
  - Compare with now is on by default.

## Build order

Each phase is useful by itself.

| Phase | Deliverable | Done when |
|---|---|---|
| **1. Watcher** | Service + `score-history list` / `score-history restore-file` commands (not `history`, which is a bash builtin) | Three real saves give three valid snapshots, and saving with no changes adds none |
| **2. Experiments** | Written answers to the four unknowns | Each has a yes/no answer with evidence |
| **3. Core** | `score-history versions --bars … --staves …` (or `--bar-ids`, as the plugin will pass them) | Correct on the test cases below |
| **4. Preview** | Excerpt images (`score-history preview`) | Mid-score bars show the right clef, key and time signature |
| **5. Window + plugin** | Select → shortcut → browse | Works from inside MuseScore |
| **6. Restore** | Copy button | Round trip keeps slurs, dynamics and articulations, and Ctrl+Z undoes it |

**Do phase 1 first:** saves made before the watcher exists can't be recovered.

**Decision after phase 2:**
- IDs don't survive edits → matching by musical content becomes the main method, and phase 3 grows considerably.
- Clipboard restore fails → use the fallback and skip phase 6.

## Test cases

Work on copies, never on real scores.

1. Change one note in the selected bars.
2. Insert bars before the selection.
3. Change 2 selected bars into 3, and 3 into 2.
4. Delete the selected bars, then undo.
5. Change only an unselected staff (expect no new version).
6. Change only layout (expect no new version).
7. Edit to B and back to A (expect three versions).
8. Select bars after a key, clef or time signature change.
9. Select bars crossed by a slur or tie.
10. Copy and paste bars within the score, and check for duplicate or changed IDs.
11. Rename the score, and use "Save As".

## Decisions (2026-12-29)

- **Coverage:** record every score under `Scores`, including subfolders.
- **Different bar count on restore:** a warning is enough. Show the difference before copying, and the user adds or removes bars before pasting. Restore does not adjust the bar count.
- **Audio playback:** planned as phase 7, after v1 (see below).

## After v1

| Phase | Deliverable | Done when |
|---|---|---|
| **7. Playback** | Play button for each version in the history window | An old version and the current one can be played back to back. Done 2026-12-29 (each played on its own, by choice). |

Approach to work out then: export the excerpt score built for previews to audio with the same command line (for example `-o out.mp3`), cache it by excerpt hash like the images, and play it in the window. Check render time and whether MuseScore's sounds load in offscreen mode.

**Built (2026-12-29):**
- MuseScore exports audio offscreen with the score's own sounds (Muse Sounds piano in the ID test). A batch of excerpts in one `-j` run costs about the same as one: 30 short excerpts in under 5 s.
- The window: **▶ Play** (Space), at the top right beside the version header, plays the selected version only (playing now after it automatically was dropped at the user's request). The Now view, shown when comparing, has its own ▶ Play at its top right. One plays at a time: the other button switches, Space stops. Sound is made when Play is first pressed (selected and now first, then all others), as OGG, cached by the excerpt's own score XML (not the version key: the sound depends on tempo and dynamics set outside the bars). Played with GStreamer.
- The audio excerpt (`audio.prepare_audio`, `build_excerpt(audio=True)`) differs from the drawn one. Found by comparing MIDI exports of excerpts with the full score (`tools/check_audio.py`):
  - Tempo and dynamic in force at the first bar are put in. A hairpin with no dynamic at its end moves the level one step, as MuseScore plays it.
  - Octave lines, hairpins and other lines running in or out are cut at the edges rather than dropped (a dropped 8va put a note an octave low). A line ending at the last bar line needs a new end too: its end mark sits in the next bar.
  - Repeats, voltas and jumps are removed (an end repeat played the first bar twice).
  - Repeat-bar signs (%) are replaced by the notes they stand for, before anything else is added to the bars.
  - All staves of the selected instruments stay, the unselected ones silenced: a piano's dynamics are often on one staff only. Tempo marks are copied from the top staff when it isn't selected.
- Known differences from the full score: a tied note from before the selection sounds again at the first bar; a hairpin cut by an edge ramps over the part inside the selection, so the loudness there is approximate; arpeggios can be a few hundredths of a second apart. MuseScore itself plays some repeat-bar groups whose bars are themselves repeats differently from how they are written ("No Way Out", "Fearless Heart"); the excerpt follows the notation.
