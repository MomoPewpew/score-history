# Phase 2: experiments

Answers open questions 1 and 2 in `score-history-design.md`. Questions 3 and 4
were answered while building phase 1.

Everything happens in a copy, **`ID test.mscz`**, made from `Exe10-2.mscz`: the
sample score (147 bars, piano on 2 staves, time and key changes, ties, slurs).

## A. Do IDs survive editing? (you, alone, ~15 minutes)

The watcher stores every save, and `tools/compare_ids.py` compares the IDs
between consecutive saves. So: **one edit, then Ctrl+S**, in this order.
Bar numbers are as MuseScore shows them at that moment.

| Step | Edit | Tests |
|---|---|---|
| 0 | Open `Exe10-2.mscz`, **File → Save As…** `ID test` in the same folder. Work only in `ID test` from now on. | Baseline |
| 1 | Bar 3: change a rhythm, e.g. turn a quarter note into two eighths. | Rhythm edits |
| 2 | Select bar 10, insert 2 bars before it (Add → Measures → Insert before selection). | Inserting bars |
| 3 | Select bars 20–21, delete them (Ctrl+Del). | Deleting bars |
| 4 | Select bars 30–31, delete them, then Ctrl+Z. | Undo |
| 5 | Copy bars 40–41 (both staves), paste onto bar 50. | Copy/paste within the score |
| 6 | Bar 70: select a note in the middle of the bar, Tools → Measures → Split measure before selected note. | Splitting a bar |
| 7 | Select bars 80–81, Tools → Measures → Join selected measures. | Joining bars |
| 8 | Bar 90, **lower staff only**: change one note. | Edit outside the first staff |
| 9 | Drag a 2/4 time signature onto bar 110. | Time signature changes (may rebuild bars) |
| 10 | Close the score, reopen it, change one note in bar 100. | IDs after reloading |

If a step goes wrong or you do something else, just say what; nothing depends
on doing it exactly.

## B. Does MuseScore accept bars we put on the clipboard? (together, ~5 minutes)

Needs both of us at once, because I take over the clipboard between your steps.

1. In `ID test`, select bars 1–2 (both staves) and press Ctrl+C. Tell me.
2. I save what MuseScore put on the clipboard, then put back an **unchanged**
   copy from my side. Select bar 5, press Ctrl+V, and tell me what happened.
   Then press Ctrl+Z and tell me whether it undid the paste.
3. I put back a copy with **one pitch changed**. Paste at bar 8 and tell me
   whether the changed note appears. This shows MuseScore read our data rather
   than its own cached copy.

## Results

### A. IDs (2026-12-29, MuseScore 4.7.8, snapshots #133-#143 of `ID test.mscz`)

Output of `python3 tools/compare_ids.py "ID test.mscz"`, by step:

| Step | Snapshot | Result |
|---|---|---|
| 0 Save As | #133 | Same content hash as the original; a new path starts its own history |
| 1 Rhythm | #134 | All 3,135 IDs kept; only the added note and chord are new |
| 2 Insert bars | #144 (done after step 10) | Two new bars at exactly positions 10-11; every other ID kept |
| 3 Delete bars | #135 | All other bars and their contents kept |
| 4 Delete, undo | #136, #137 | Saved in between. Undo restores **identical** IDs (#137 = #135) |
| 5 Copy/paste | #138 | Target bars keep their IDs; pasted elements get new ones; no duplicates |
| 6 Split | #139 | The split bar's ID is gone; both halves have new IDs; most notes keep theirs |
| 7 Join | #140 | Both bars' IDs gone; the joined bar and everything in it are new |
| 8 Lower staff | #141 | All kept |
| 9 Time signature | #142 | All 15 bars up to the next time signature rebuilt as 30 new bars, all contents new |
| 10 Reload | #143 | All kept |

No snapshot had a duplicate ID; staves always had equal bar counts.

**Answer: yes, mostly.** IDs survive note and rhythm edits, inserting and
deleting other bars, undo, paste, edits on other staves, and reloading. They do **not**
survive splitting or joining bars, or a time signature change, which rebuilds
every bar up to the next time signature.

**Consequences for phase 3:** IDs stay the main method; the plan's "if IDs
don't survive" branch does not apply. The nearest-surviving-bar fallback
handles split and join, since new bars sit between bars that kept their IDs.
A time signature change can rebuild a long run of bars, so a selection inside
such a run needs note matching within the run, marked approximate; the
surrounding bars only bound it.

Bar numbers: step 3's "bars 20-21" removed the 21st and 22nd bars, but a
repeat check (#145, delete bars 40-41) removed exactly positions 40-41. So
step 3 was a selection slip, and in this score displayed bar numbers match
positions. (Pickup bars or bars excluded from the count would make them
differ; the plugin should pass IDs and positions, never displayed numbers.)

### B. Clipboard (2026-12-29, MuseScore 4.7.8, X11)

| Step | Result |
|---|---|
| Copy bars 1-2 in MuseScore | Clipboard offers one type, `application/musescore/stafflist`: 3.8 KB of `<StaffList version="4.70" tick="0/1" len="6/4" staff="0" staves="2">` with one `<Staff>` per staff. **No IDs** in it. Slurs are `<Spanner>`s with relative `ticks_f`/`<next><location>`. Saved as `experiments/clipboard/stafflist-original.xml` |
| Unchanged copy served by `xclip -selection clipboard -t application/musescore/stafflist -i`, pasted at bar 5 | Pasted correctly; Ctrl+Z undid it |
| Copy with the first note changed from E4 (pitch 64, tpc 18) to C4 (60, 14), pasted at bar 8 | The C appeared, so MuseScore read our data |

**Answer: yes.** Restore by clipboard works as planned, with undo. The
copied data has no IDs, which matches step 5 of experiment A: pasted
elements get new IDs. Phase 6 can build a `StaffList` from a snapshot using
`stafflist-original.xml` as the format reference.

## Phase 2 outcome

All four open questions are answered. Neither "decision after phase 2"
branch applies: IDs mostly survive (phase 3 keeps the ID method, plus note
matching inside bars rebuilt by a time signature change), and clipboard
restore works (phase 6 stays).

