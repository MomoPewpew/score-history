#!/bin/sh
# Save every distinct set of bars copied in MuseScore (clipboard type
# application/musescore/stafflist) as DIR/capture-N.xml. Stops after N captures.
# Usage: tools/record_clipboard.sh DIR [N]
dir=$1; want=${2:-3}; n=0
# Skip whatever is on the clipboard already.
last=$(xclip -selection clipboard -t application/musescore/stafflist -o 2>/dev/null | sha256sum)
mkdir -p "$dir"
while [ "$n" -lt "$want" ]; do
    if xclip -selection clipboard -t TARGETS -o 2>/dev/null | grep -qx 'application/musescore/stafflist'; then
        cur=$(xclip -selection clipboard -t application/musescore/stafflist -o 2>/dev/null | sha256sum)
        if [ "$cur" != "$last" ]; then
            n=$((n + 1)); last=$cur
            xclip -selection clipboard -t application/musescore/stafflist -o > "$dir/capture-$n.xml"
            echo "capture $n: $(head -c 300 "$dir/capture-$n.xml" | grep -o '<StaffList[^>]*>')"
        fi
    fi
    sleep 0.5
done
