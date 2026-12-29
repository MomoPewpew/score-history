// Score History: browse earlier versions of the selected bars.
//
// Reads the range selection (bar IDs and staves) and opens the history window
// (`score-history window`, installed by install.sh). Changes nothing in the score.
//
// MuseScore 4.7.8 facts this relies on (checked with a probe plugin, see
// experiments/plugin-api/): QProcess comes with `import MuseScore 3.0` and
// startWithArgs works; measure.eid is the bar ID as a string; selection
// endStaff is exclusive; the score's file path is not available, so the window
// finds the score from its name and bar IDs.
import QtQuick
import MuseScore 3.0

MuseScore {
    title: "Score History"
    description: "Browse earlier versions of the selected bars."
    version: "0.1"
    categoryCode: "composing-arranging-tools"
    requiresScore: true

    QProcess { id: proc }

    // The window is started through a shell that clears what the MuseScore
    // AppImage puts in the environment for itself, and detached with setsid so
    // it stays open when the plugin finishes.
    readonly property string launcher:
        'unset LD_LIBRARY_PATH QT_PLUGIN_PATH QML2_IMPORT_PATH QML_IMPORT_PATH ' +
        'APPDIR APPIMAGE ARGV0 OWD PYTHONPATH PYTHONHOME; ' +
        'mkdir -p "$HOME/.local/share/score-history"; ' +
        'setsid "$HOME/.local/bin/score-history" "$@" ' +
        '>>"$HOME/.local/share/score-history/window.log" 2>&1 < /dev/null &'

    function launch(args) {
        proc.startWithArgs("/bin/sh", ["-c", launcher, "score-history"].concat(args))
        proc.waitForFinished(3000)
    }

    onRun: {
        var name = curScore.scoreName
        var sel = curScore.selection
        if (!sel.isRange || !sel.startSegment) {
            launch(["window", "--score-name", name, "--error", "no-selection"])
            return
        }
        var start = sel.startSegment.tick
        var end = sel.endSegment ? sel.endSegment.tick : -1  // no end segment: to the end
        var ids = []
        for (var m = curScore.firstMeasure; m; m = m.nextMeasure) {
            var t = m.firstSegment.tick
            if (t >= start && (end < 0 || t < end) && m.eid)
                ids.push(m.eid)
        }
        launch(["window", "--score-name", name, "--bar-ids", ids.join(","),
                "--staves", (sel.startStaff + 1) + "-" + sel.endStaff])
    }
}
