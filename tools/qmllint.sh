#!/bin/sh
# Syntax-check QML files before MuseScore loads them, using the qmllint that
# ships with PySide6 in the ProtonUp-Qt flatpak (no Qt tools are installed
# system-wide). Prints only syntax errors; MuseScore-specific types are
# unknown to qmllint, so its type warnings are ignored.
# Usage: tools/qmllint.sh FILE.qml...   Exit status 1 if any file has a syntax error.
status=0
for f in "$@"; do
    out=$(flatpak run --filesystem=/mnt/files --filesystem=/tmp \
        --command=/app/lib/python3.13/site-packages/PySide6/qmllint \
        net.davidotek.pupgui2 "$f" 2>&1 | grep '\[syntax\]')
    if [ -n "$out" ]; then echo "$out"; status=1; fi
done
exit $status
