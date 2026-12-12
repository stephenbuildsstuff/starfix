#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Stephen Paul
#
# Make an offline map for Starfix: cut an area out of the newest Protomaps planet build (OpenStreetMap data,
# ODbL) without downloading the whole planet. Only the tiles inside the area are fetched.
#
#   tools/get-map.sh NAME MIN_LON MIN_LAT MAX_LON MAX_LAT [MAXZOOM]     a box (degrees)
#   tools/get-map.sh --around LAT LON KM NAME [MAXZOOM]                 a square KM wide around a point
#   tools/get-map.sh --world [MAXZOOM]                                  the whole world, zoomed out (default 6)
#
# MAXZOOM defaults to 15 (street level; every level more roughly doubles the size). The file goes to
# ~/.local/share/starfix/maps (or $STARFIX_MAP_DIR). The cutting tool, go-pmtiles, is downloaded once from
# its GitHub release and checked against the hash below.
set -euo pipefail

PMT_VERSION=1.31.2
declare -A PMT_SHA=(
    [arm64]=f8bd47e7ea866863489cad588fbaf2f31f42e5821f7a03f009b3769f05801cb1
    [x86_64]=3ed7dbf4ec2e6dfe5e25b6f70d1ffc932729f93c86db353bf514dd71010a312f
)
BUILDS_JSON=https://build-metadata.protomaps.dev/builds.json
BUILDS_HOST=https://build.protomaps.com

DEST=${STARFIX_MAP_DIR:-$HOME/.local/share/starfix/maps}
TOOLS=${XDG_CACHE_HOME:-$HOME/.cache}/starfix/tools

usage() { sed -n '5,14p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-2}"; }

case "${1:-}" in
    -h|--help|"") usage 0 ;;
    --world) NAME=world; BBOX="-180,-85,180,85"; MAXZ=${2:-6} ;;
    --around)
        [ $# -ge 5 ] || usage
        NAME=$5; MAXZ=${6:-15}
        BBOX=$(python3 -c '
import math, sys
lat, lon, km = map(float, sys.argv[1:4])
dlat = km / 2 / 111.32
dlon = km / 2 / (111.32 * max(0.01, math.cos(math.radians(lat))))
print("%.5f,%.5f,%.5f,%.5f" % (lon - dlon, lat - dlat, lon + dlon, lat + dlat))' "$2" "$3" "$4") ;;
    *)
        [ $# -ge 5 ] || usage
        NAME=$1; BBOX="$2,$3,$4,$5"; MAXZ=${6:-15} ;;
esac
case "$NAME" in *[!A-Za-z0-9._-]*|"") echo "NAME: letters, digits, . _ - only" >&2; exit 2 ;; esac
[[ "$MAXZ" =~ ^[0-9]+$ ]] && [ "$MAXZ" -le 15 ] || { echo "MAXZOOM: 0 to 15" >&2; exit 2; }

fetch() {  # url file
    if command -v curl >/dev/null; then curl -fsSL --retry 2 -o "$2" "$1"
    else python3 -c 'import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])' "$1" "$2"; fi
}

# 1. go-pmtiles
ARCH=$(uname -m); case "$ARCH" in aarch64|arm64) ARCH=arm64 ;; x86_64|amd64) ARCH=x86_64 ;; *)
    echo "no go-pmtiles build for $ARCH: install it yourself (github.com/protomaps/go-pmtiles) and put it on PATH" >&2; exit 1 ;; esac
PMT=$(command -v pmtiles || command -v go-pmtiles || true)
if [ -z "$PMT" ]; then
    PMT=$TOOLS/pmtiles-$PMT_VERSION
    if [ ! -x "$PMT" ]; then
        mkdir -p "$TOOLS"
        TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
        TGZ="go-pmtiles_${PMT_VERSION}_Linux_${ARCH}.tar.gz"
        echo "Getting go-pmtiles $PMT_VERSION ($ARCH)..."
        fetch "https://github.com/protomaps/go-pmtiles/releases/download/v$PMT_VERSION/$TGZ" "$TMP/$TGZ"
        echo "${PMT_SHA[$ARCH]}  $TMP/$TGZ" | sha256sum -c --quiet
        tar -xzf "$TMP/$TGZ" -C "$TMP"
        install -m 755 "$TMP/pmtiles" "$PMT"
    fi
fi

# 2. the newest planet build
LATEST=$(fetch "$BUILDS_JSON" /dev/stdout | python3 -c 'import sys, json; print(sorted(b["key"] for b in json.load(sys.stdin))[-1])')
echo "Cutting $NAME ($BBOX, zoom 0-$MAXZ) from Protomaps build $LATEST..."
mkdir -p "$DEST"
OUT="$DEST/$NAME.pmtiles"
"$PMT" extract "$BUILDS_HOST/$LATEST" "$OUT.part" --bbox="$BBOX" --maxzoom="$MAXZ" --download-threads=4
mv "$OUT.part" "$OUT"
echo "Done: $OUT ($(du -h "$OUT" | cut -f1)). Map data © OpenStreetMap contributors (ODbL), via Protomaps."
