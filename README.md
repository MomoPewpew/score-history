# Score History

Automatic version history for MuseScore 4 scores, per bar.

Select some bars in MuseScore, open Score History, and step through every
distinct version those bars have had: see each one, hear it, and bring one
back with Ctrl+V.

- A background service records a snapshot of a score every time it is saved.
  Score files are never written to.
- The window finds the selected bars in every older save, even after bars were
  inserted, deleted, split or joined, and groups unchanged saves into versions.
- Each version is drawn, can be played next to the current bars, and can be
  copied to the clipboard in MuseScore's own format, so pasting it is one
  undoable step.

Built for MuseScore 4.7 on Linux. The design and the findings behind it are in
[score-history-design.md](score-history-design.md) and
[phase2-experiments.md](phase2-experiments.md).

## Requirements

- Linux with systemd (user services) and inotify
- Python 3.10+ with PyGObject (GTK 3, GStreamer 1.0): on Ubuntu,
  `python3-gi gir1.2-gtk-3.0 gstreamer1.0-plugins-base`
- MuseScore 4 as an AppImage at `~/.local/bin/MuseScore-Studio.AppImage`
  (or set `SCORE_HISTORY_MUSESCORE`), used to draw previews and make sound
- `xclip`, for copying a version
- Pillow (`python3-pil`), for previews that span several pages

## Install

    ./install.sh

This installs the `score-history` command in `~/.local/bin`, the MuseScore
plugin, and the `score-history` systemd user service, which watches the
MuseScore `Scores` folder (with subfolders) and starts at login. Restart
MuseScore and enable the plugin under Plugins → Manage plugins.

Paths are set for this machine: the plugin folder in `install.sh`
(`SCORE_HISTORY_PLUGINS` overrides it) and the Scores folder in
`score_history/watcher.py` (`DEFAULT_SCORES_DIR`; `score-history watch
--scores-dir` overrides it).

## Use

In MuseScore, select some bars (one or more staves) and run
**Plugins → Score History**. The window lists every version of those bars,
oldest first; arrow keys step through them.

- **Compare with now** (on by default) shows the current bars under the
  selected version.
- **▶ Play** (Space), top right, plays the selected version; with *Compare
  with now* on, the Now view has its own ▶ Play for the current bars. The
  first press takes about 5 seconds while the sound is made.
- **Star** and **Name** mark versions worth finding again.
- **Copy this version** puts the bars on the clipboard. Click the first bar in
  MuseScore and press Ctrl+V; Ctrl+Z undoes it. If the paste will cut ties,
  slurs or octave lines at its edges, a message lists them and how to redo
  them.
- **Open full save** opens the whole score as it was, as a separate copy.

## Command line

    score-history list                                  # recorded scores
    score-history list "Woodlands"                      # saves of one score (path or part of it)
    score-history versions "ID test" --bars 30-31       # versions of some bars
    score-history versions "ID test" --bars 90 --staves 2
    score-history preview "ID test" --bars 5-6          # draw them; prints image paths
    score-history copy "ID test" --bars 5-6 --version 2 # put a version on the clipboard
    score-history restore-file 42 -o ~/Desktop          # write save #42 out as a new .mscz
    journalctl --user -u score-history -f               # watch the service work

In `versions`, `~` means matched by the surrounding bars (after splits or
joins), `?` matched by comparing notes (approximate), `-` not in those saves.

## Where things are kept

- Snapshots: `~/.local/share/score-history/` (SQLite index plus one
  compressed copy per distinct save)
- Previews and sound: `~/.cache/score-history/` (safe to delete)
- Window log: `~/.local/share/score-history/window.log`

## Development

    python3 -m unittest discover -s tests -t .

Tools in `tools/`:

- `check_audio.py`: plays random selections of real scores and compares them
  with the full score, by MIDI
- `compare_stafflist.py`, `record_clipboard.sh`: check the clipboard format
  against MuseScore's own copies
- `compare_ids.py`: how element IDs change between saves
- `midi_notes.py`: list the notes in a MIDI file
- `qmllint.sh`: syntax-check the plugin

## Known limits

- Sound is made from the selected bars alone. Tempo, dynamics and lines set
  earlier are put back, but a hairpin cut by the selection is approximate and
  a note tied in from before is struck again.
- A pasted version doesn't bring back ties or slurs whose other end is
  outside it; the copy message says which.
- Previews leave out slurs and lines that continue past the selection, and
  say so.
