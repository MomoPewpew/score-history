#!/bin/sh
# Install the score-history command and start the watcher as a systemd user service.
# Safe to run again after changing the code or the unit file.
set -eu

here=$(cd "$(dirname "$0")" && pwd)
bin="$HOME/.local/bin/score-history"
unit_dir="$HOME/.config/systemd/user"

mkdir -p "$(dirname "$bin")" "$unit_dir"

cat > "$bin" <<EOF
#!/bin/sh
PYTHONPATH="$here\${PYTHONPATH:+:\$PYTHONPATH}" exec /usr/bin/python3 -m score_history "\$@"
EOF
chmod +x "$bin"

# MuseScore plugin (MuseScore reads plugins at startup: restart it after changes).
plugins="${SCORE_HISTORY_PLUGINS:-/mnt/files/Documents/MuseScore4/Plugins}"
mkdir -p "$plugins/score-history"
cp "$here/plugin/score-history.qml" "$plugins/score-history/"

cp "$here/systemd/score-history.service" "$unit_dir/"
systemctl --user daemon-reload
systemctl --user enable score-history.service
systemctl --user restart score-history.service
systemctl --user --no-pager status score-history.service | head -5
