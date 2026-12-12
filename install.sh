#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Stephen Paul
#
# Install Starfix on Kali or Debian. Made for the ClockworkPi uConsole; any Linux desktop on X11 should do.
#   sudo ./install.sh              install, or update after a git pull (into /opt/starfix)
#   sudo ./install.sh --yes        the same, without apt's question
#   sudo ./install.sh --no-apt     skip apt: you provide pygame and the fonts yourself
#   sudo ./install.sh --uninstall  remove it (each user's maps, waypoints and tracks stay)
# Maps are separate: tools/get-map.sh cuts one for any area (see the README).
set -euo pipefail
export PYGAME_HIDE_SUPPORT_PROMPT=1

PREFIX=${PREFIX:-/opt/starfix}
BINDIR=${BINDIR:-/usr/local/bin}
APPDIR=${APPDIR:-/usr/local/share/applications}
HERE=$(cd "$(dirname "$0")" && pwd)
APT=1; YES=""; UNINSTALL=0
for a in "$@"; do
    case "$a" in
        --no-apt) APT=0 ;;
        --yes|-y) YES=-y ;;
        --uninstall) UNINSTALL=1 ;;
        -h|--help) sed -n '5,10p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "unknown option: $a (see --help)" >&2; exit 2 ;;
    esac
done
[ "$(id -u)" = 0 ] || { echo "Run it with sudo." >&2; exit 1; }

if [ "$UNINSTALL" = 1 ]; then
    rm -rf "$PREFIX" "$BINDIR/starfix" "$BINDIR/starfix-get-map" "$APPDIR/starfix.desktop"
    echo "Starfix is removed. Each user's maps, waypoints and tracks stay in ~/.local/share/starfix."
    exit 0
fi

python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' || { echo "Starfix needs Python 3.9 or newer." >&2; exit 1; }

if [ "$APT" = 1 ]; then
    echo "== Packages from apt"
    apt-get install --no-install-recommends $YES python3-venv python3-pygame fonts-dejavu-core
fi

echo "== Starfix into $PREFIX"
install -d -m 755 "$PREFIX" "$PREFIX/app" "$PREFIX/bin" "$PREFIX/tools" "$PREFIX/maps"
for f in geo gps keys look mesh render store tak tilecache tiles; do
    install -m 644 "$HERE/app/$f.py" "$PREFIX/app/"
done
install -m 755 "$HERE/app/starfix.py" "$PREFIX/app/"
install -m 755 "$HERE/tools/get-map.sh" "$PREFIX/tools/"
install -m 644 "$HERE/requirements.txt" "$PREFIX/requirements.txt"

echo "== Python environment"
[ -x "$PREFIX/venv/bin/python" ] || python3 -m venv --system-site-packages "$PREFIX/venv"
PIP=("$PREFIX/venv/bin/python" -m pip install -q --disable-pip-version-check --no-input --root-user-action=ignore)
"${PIP[@]}" -r "$PREFIX/requirements.txt"
"$PREFIX/venv/bin/python" -c "import pygame" 2>/dev/null || { echo "pygame is not on the system: adding it to the venv"; "${PIP[@]}" "pygame>=2.5"; }
"$PREFIX/venv/bin/python" -c "import pygame, Xlib, pmtiles; print('everything Starfix needs loads (pygame %s)' % pygame.version.ver)"

echo "== Launcher and menu entry"
sed "s|@PREFIX@|$PREFIX|g" "$HERE/packaging/starfix" > "$PREFIX/bin/starfix"
chmod 755 "$PREFIX/bin/starfix"
install -d -m 755 "$BINDIR"
ln -sfn "$PREFIX/bin/starfix" "$BINDIR/starfix"
ln -sfn "$PREFIX/tools/get-map.sh" "$BINDIR/starfix-get-map"
"$PREFIX/venv/bin/python" "$PREFIX/app/starfix.py" --write-icon "$PREFIX/starfix.png"
install -d -m 755 "$APPDIR"
sed -e "s|@PREFIX@|$PREFIX|g" -e "s|@BINDIR@|$BINDIR|g" "$HERE/packaging/starfix.desktop" > "$APPDIR/starfix.desktop"
chmod 644 "$APPDIR/starfix.desktop" "$PREFIX/starfix.png"
if command -v update-desktop-database >/dev/null; then update-desktop-database "$APPDIR" 2>/dev/null || true; fi

echo
echo "$("$BINDIR/starfix" --version) is installed. Open it from the menu (Accessories > Starfix) or run: starfix"
echo "No map yet? Make one for your area as yourself, not root, for example:"
echo "    starfix-get-map --around 39.74 -104.99 40 denver"
command -v gpsd >/dev/null || echo "For the GPS, install and set up gpsd (apt install gpsd); Starfix reads it on 127.0.0.1:2947."
