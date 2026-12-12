#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Drive Starfix on a virtual 1280x720 screen with the uConsole keypad's real key codes (A = XF86Open,
# B = Cancel, Y = SunProps) and the keyboard, against stand-ins for gpsd, a TAK network and Spectral's
# mesh engines. Screenshots go to shots/. Then check what it wrote and sent.
#   tests/shots.sh            DEPTH=16 tests/shots.sh imitates the uConsole's 16-bit screen
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
PY=${PYTHON:-$ROOT/venv/bin/python}
OUT=$ROOT/shots
rm -rf "$OUT"; mkdir -p "$OUT"
TMP=$(mktemp -d)
export HOME=$TMP/home
mkdir -p "$HOME/.config/starfix" "$TMP/sock"
cat > "$HOME/.config/starfix/settings.json" <<EOF
{"tak_iface": "127.0.0.1", "gpsd": "127.0.0.1:2948", "units": "imperial", "callsign": "TEST-DECK"}
EOF
export DISPLAY=:96
Xvfb :96 -screen 0 1280x720x${DEPTH:-24} -nolisten tcp >/dev/null 2>&1 & XV=$!
"$PY" "$ROOT/tests/fake_gpsd.py" 2948 >/dev/null 2>&1 & G=$!
"$PY" "$ROOT/tests/fake_spectral_mesh.py" "$TMP/sock" >/dev/null 2>&1 & M=$!
"$PY" "$ROOT/tests/fake_tak.py" 127.0.0.1 "$OUT/tak-record.json" >/dev/null 2>&1 & K=$!
sleep 1.5
export STARFIX_MAPS=${STARFIX_MAPS:-$ROOT/maps} STARFIX_SPECTRAL_SOCKETS=$TMP/sock STARFIX_SHOT_DIR=$OUT STARFIX_PERF=1
"$PY" "$ROOT/app/starfix.py" --windowed --goto 39.7400,-104.9850,15 > "$OUT/app.out" 2>&1 & APP=$!
sleep 6
xdotool mousemove 640 360
shot() { kill -USR1 $APP; sleep 0.8; echo "shot: $1"; }
k() { xdotool key "$@"; sleep 0.45; }

shot "01 map at z15, crosshair (not following)"
k f; k XF86Open; sleep 3
shot "02 following me, z16"
k Cancel; k Cancel; sleep 3
shot "03 zoomed out to z14"
k t; sleep 9
shot "04 recording a track"
k w; sleep 0.6
shot "05 waypoint marked"
k SunProps; sleep 0.5
shot "06 menu"
k Down; k Down; k Down; k XF86Open; sleep 0.6
shot "07 nearby"
k Cancel; k Down; k Down; k Down; k Down; k XF86Open; sleep 0.4
xdotool type --delay 40 "On my way"; sleep 0.3; k Return; sleep 1
shot "08 chat"
k Escape; k SunProps; k Down; k Down; k Down; k Down; k Down; k XF86Open; sleep 0.6
shot "09 asked before sharing"
k XF86Open; sleep 12
shot "10 sharing my position"
PLI_ON=$("$PY" -c "import json;print(json.load(open('$OUT/tak-record.json'))['pli_from_starfix'])" 2>/dev/null || echo 0)
k SunProps; k Down; k Down; k Down; k Down; k Down; k XF86Open; sleep 2
PLI_OFF1=$("$PY" -c "import json;print(json.load(open('$OUT/tak-record.json'))['pli_from_starfix'])" 2>/dev/null || echo 0)
sleep 12
PLI_OFF2=$("$PY" -c "import json;print(json.load(open('$OUT/tak-record.json'))['pli_from_starfix'])" 2>/dev/null || echo 0)
k SunProps; for i in 1 2 3 4 5 6 7 8; do k Down; done; k XF86Open; sleep 0.5
shot "11 settings"
k Cancel; k Cancel
for i in 1 2 3; do k Left; done; for i in 1 2; do k Up; done; sleep 2
shot "12 panned"
k q; sleep 3
echo "app exit: $(wait $APP; echo $?)"
kill $G $M $K 2>/dev/null
echo "== processes left (want none) =="; pgrep -af "app/starfix.py|render.worker|multiprocessing.spawn" | grep -v pgrep || echo none
echo "== TAK: position packets while sharing / right after off / 12 s later (want >0, then no growth) =="
echo "$PLI_ON / $PLI_OFF1 / $PLI_OFF2"
echo "== TAK record =="; cat "$OUT/tak-record.json"; echo
echo "== file modes =="; stat -c '%a %n' "$HOME/.config/starfix" "$HOME/.config/starfix/settings.json" "$HOME/.local/state/starfix" \
  "$HOME/.local/state/starfix/"*.json "$HOME/.local/state/starfix/starfix.log" "$HOME/.local/share/starfix" \
  "$HOME/.local/share/starfix/waypoints.json" "$HOME/.local/share/starfix/tracks" "$HOME/.local/share/starfix/tracks/"*.gpx 2>&1 | sed "s|$HOME|~|"
echo "== track file closes properly =="; tail -c 40 "$HOME/.local/share/starfix/tracks/"*.gpx; echo
"$PY" -c "import glob,xml.dom.minidom as m; [m.parse(f) for f in glob.glob('$HOME/.local/share/starfix/tracks/*.gpx')]; print('GPX parses')"
echo "== any coordinates in the log? (want none) =="; grep -E -- "-?1?[0-9]{1,2}\.[0-9]{3,}" "$HOME/.local/state/starfix/starfix.log" || echo none
echo "== app output =="; tail -5 "$OUT/app.out"
echo "== starfix.log =="; cat "$HOME/.local/state/starfix/starfix.log"
kill $XV 2>/dev/null
rm -rf "$TMP"
