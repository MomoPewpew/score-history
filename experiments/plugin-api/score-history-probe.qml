// Score History probe: checks what the MuseScore 4.7.8 plugin API offers.
// Writes probe-report.json next to this file. Safe: it changes nothing in the score.
import QtQuick
import MuseScore 3.0

MuseScore {
    id: root
    title: "Score History probe"
    description: "Checks the plugin API for Score History. Changes nothing."
    version: "0.2"
    requiresScore: true

    function here() {
        var u = Qt.resolvedUrl(".").toString()
        return decodeURIComponent(u.replace(/^file:\/\//, ""))
    }

    // Create a type by trying several imports; returns [object, import used or errors].
    function make(type, imports) {
        var errors = []
        for (var i = 0; i < imports.length; i++) {
            try {
                return [Qt.createQmlObject(imports[i] + "\n" + type + " {}", root), imports[i]]
            } catch (e) { errors.push(imports[i] + ": " + e) }
        }
        return [null, errors]
    }

    function keys(obj) {
        var out = []
        try { for (var k in obj) { if (typeof obj[k] !== "function") out.push(k) } }
        catch (e) { out.push("ERROR " + e) }
        return out.sort()
    }

    function safe(f) { try { var v = f(); return v === undefined ? "undefined" : (v === null ? null : String(v)) } catch (e) { return "ERROR " + e } }

    onRun: {
        var r = { mscoreVersion: safe(function() { return mscoreVersion }),
                  dir: here(), score: {}, selection: {}, measures: [], fileio: {}, qprocess: {} }
        r.score.keys = keys(curScore)
        r.score.path = safe(function() { return curScore.path })
        r.score.filePath = safe(function() { return curScore.filePath })
        r.score.scoreName = safe(function() { return curScore.scoreName })
        r.score.nstaves = safe(function() { return curScore.nstaves })

        var sel = curScore.selection
        r.selection.keys = keys(sel)
        r.selection.isRange = safe(function() { return sel.isRange })
        r.selection.startStaff = safe(function() { return sel.startStaff })
        r.selection.endStaff = safe(function() { return sel.endStaff })
        r.selection.startTick = safe(function() { return sel.startSegment ? sel.startSegment.tick : null })
        r.selection.endTick = safe(function() { return sel.endSegment ? sel.endSegment.tick : null })
        r.selection.elementCount = safe(function() { return sel.elements.length })

        try {
            var start = sel.startSegment ? sel.startSegment.tick : -1
            var end = sel.endSegment ? sel.endSegment.tick : 1e12
            var i = 0
            for (var m = curScore.firstMeasure; m; m = m.nextMeasure, i++) {
                var t = m.firstSegment.tick
                if (t >= start && t < end)
                    r.measures.push({ index: i, tick: t, eid: safe(function() { return m.eid }),
                                      eidType: typeof m.eid })
            }
            r.measureKeys = keys(curScore.firstMeasure)
        } catch (e) { r.measures.push("ERROR " + e) }

        var p = make("QProcess", ["import MuseScore 3.0", "import QProcess 3.0"])
        var proc = p[0]
        r.qprocess.via = p[1]
        if (proc) {
            try {
                proc.startWithArgs("/bin/sh", ["-c", "date > \"$0/qprocess-ok.txt\"", here()])
                r.qprocess.waited = proc.waitForFinished(5000)
            } catch (e) { r.qprocess.error = String(e) }
        }

        var f = make("FileIO", ["import FileIO 3.0", "import MuseScore 3.0", "import MuseScore.FileIO 1.0"])
        var file = f[0]
        r.fileio.via = f[1]
        var text = ""
        if (file) {
            try {
                file.source = "/home/marijn/.local/share/score-history/probe-fileio.txt"
                r.fileio.outsideWrite = file.write("probe")
            } catch (e) { r.fileio.outsideError = String(e) }
            text = JSON.stringify(r, null, 2)
            file.source = here() + "/probe-report.json"
            r.fileio.reportWrite = file.write(text)
        }
        if (proc) {  // also write the report through the shell, in case FileIO failed
            text = JSON.stringify(r, null, 2)
            proc.startWithArgs("/bin/sh", ["-c", "printf '%s' \"$1\" > \"$0/probe-report-shell.json\"", here(), text])
            proc.waitForFinished(5000)
        }
    }
}
