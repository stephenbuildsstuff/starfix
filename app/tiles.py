# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Stephen Paul
"""Starfix's offline map: PMTiles archives of Protomaps vector tiles, decoded and drawn here.

Nothing is fetched from the network while the map is in use: every tile comes from .pmtiles files on disk
(see tools/get-map.sh). Tiles are drawn at 256 px in worker processes, cached in memory and on disk, and
handed to the screen as raw pixels plus the labels the screen places itself (so labels never get cut at
tile edges).
"""

import gzip
import json
import math
import os
import threading
import zlib
from collections import OrderedDict

from pmtiles.tile import Compression, deserialize_directory, deserialize_header, find_tile, zxy_to_tileid

TILE = 256                 # pixels per tile on screen
STYLE_VERSION = "s2"       # bump when the look changes, so old cached tiles are not reused
MAX_DATA_Z = 15            # Protomaps builds stop at 15; deeper zooms magnify z15 tiles


# --------------------------------------------------------------------------- the archives
class Archive:
    """One .pmtiles file (spec v3). Directories are read once and kept."""

    def __init__(self, path):
        self.path = path
        self.f = open(path, "rb")
        self.h = deserialize_header(self._read(0, 127))
        self.minz, self.maxz = self.h["min_zoom"], self.h["max_zoom"]
        self.bounds = (self.h["min_lon_e7"] / 1e7, self.h["min_lat_e7"] / 1e7,
                       self.h["max_lon_e7"] / 1e7, self.h["max_lat_e7"] / 1e7)
        self.dirs = {}
        self.lock = threading.Lock()
        st = os.stat(path)
        self.key = "%s-%d-%d" % (os.path.basename(path).rsplit(".", 1)[0], st.st_size, int(st.st_mtime))

    def _read(self, off, n):
        self.f.seek(off)
        return self.f.read(n)

    def _dir(self, off, n):
        d = self.dirs.get((off, n))
        if d is None:
            raw = self._read(off, n)
            if self.h["internal_compression"] != Compression.GZIP:
                raw = gzip.compress(raw)  # the pmtiles library expects gzip'd directories
            d = self.dirs[(off, n)] = deserialize_directory(raw)
        return d

    def covers(self, z, x, y):
        if not (self.minz <= z <= self.maxz):
            return False
        w, s, e, n = self.bounds
        x0, y1 = lonlat_to_tile(w, s, z)
        x1, y0 = lonlat_to_tile(e, n, z)
        return int(x0) <= x <= int(x1) and int(y0) <= y <= int(y1)

    def get(self, z, x, y):
        """The tile's MVT bytes (uncompressed), or None."""
        tid = zxy_to_tileid(z, x, y)
        with self.lock:
            off, n = self.h["root_offset"], self.h["root_length"]
            for _ in range(4):
                e = find_tile(self._dir(off, n), tid)
                if e is None:
                    return None
                if e.run_length == 0:
                    off, n = self.h["leaf_directory_offset"] + e.offset, e.length
                    continue
                data = self._read(self.h["tile_data_offset"] + e.offset, e.length)
                break
            else:
                return None
        if self.h["tile_compression"] == Compression.GZIP:
            data = zlib.decompress(data, 31)
        return data

    def info(self):
        try:
            self.f.seek(self.h["metadata_offset"])
            raw = self.f.read(self.h["metadata_length"])
            if self.h["internal_compression"] == Compression.GZIP:
                raw = gzip.decompress(raw)
            return json.loads(raw)
        except (OSError, ValueError):
            return {}


def lonlat_to_tile(lon, lat, z):
    """Fractional tile coordinates (Web Mercator)."""
    n = 1 << z
    lat = max(-85.05112878, min(85.05112878, lat))
    x = (lon + 180.0) / 360.0 * n
    r = math.radians(lat)
    y = (1.0 - math.log(math.tan(r) + 1.0 / math.cos(r)) / math.pi) / 2.0 * n
    return x, y


def tile_to_lonlat(x, y, z):
    n = 1 << z
    lon = x / n * 360.0 - 180.0
    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
    return lon, lat


# --------------------------------------------------------------------------- Mapbox Vector Tile decoding
def _varint(b, i):
    v = b[i]
    if v < 0x80:
        return v, i + 1
    r, s = v & 0x7F, 7
    i += 1
    while True:
        v = b[i]
        i += 1
        r |= (v & 0x7F) << s
        if v < 0x80:
            return r, i
        s += 7


def _skip(b, i, wt):
    if wt == 0:
        while b[i] & 0x80:
            i += 1
        return i + 1
    if wt == 1:
        return i + 8
    if wt == 2:
        n, i = _varint(b, i)
        return i + n
    if wt == 5:
        return i + 4
    raise ValueError("bad wire type %d" % wt)


def _packed(b, i, end):
    out = []
    app = out.append
    while i < end:
        v = b[i]
        if v < 0x80:
            app(v)
            i += 1
        else:
            v, i = _varint(b, i)
            app(v)
    return out


def _value(b, i, end):
    import struct
    while i < end:
        key, i = _varint(b, i)
        f, wt = key >> 3, key & 7
        if f == 1:
            n, i = _varint(b, i)
            return b[i:i + n].decode("utf-8", "replace")
        if f == 2:
            return struct.unpack_from("<f", b, i)[0]
        if f == 3:
            return struct.unpack_from("<d", b, i)[0]
        if f in (4, 5):
            v, i = _varint(b, i)
            if f == 4 and v >= 1 << 63:
                v -= 1 << 64
            return v
        if f == 6:
            v, i = _varint(b, i)
            return (v >> 1) ^ -(v & 1)
        if f == 7:
            v, i = _varint(b, i)
            return bool(v)
        i = _skip(b, i, wt)
    return None


def decode(data, layers=None):
    """{layer: (extent, [(geom_type, props, geometry_commands), ...])} for the wanted layers."""
    out = {}
    b = data
    i, n = 0, len(b)
    while i < n:
        key, i = _varint(b, i)
        f, wt = key >> 3, key & 7
        if f == 3 and wt == 2:
            ln, i = _varint(b, i)
            r = _layer(b, i, i + ln, layers)
            if r:
                out[r[0]] = r[1]
            i += ln
        else:
            i = _skip(b, i, wt)
    return out


def _layer(b, i, end, wanted):
    name, extent, keys, vals, feats = None, 4096, [], [], []
    while i < end:
        key, i = _varint(b, i)
        f, wt = key >> 3, key & 7
        if wt == 2:
            ln, i = _varint(b, i)
            if f == 1:
                name = b[i:i + ln].decode("utf-8", "replace")
                if wanted is not None and name not in wanted:
                    return None
            elif f == 2:
                feats.append((i, i + ln))
            elif f == 3:
                keys.append(b[i:i + ln].decode("utf-8", "replace"))
            elif f == 4:
                vals.append(_value(b, i, i + ln))
            i += ln
        elif f == 5 and wt == 0:
            extent, i = _varint(b, i)
        else:
            i = _skip(b, i, wt)
    out = []
    for s, e in feats:
        gtype, tags, geom = 0, None, None
        j = s
        while j < e:
            key, j = _varint(b, j)
            f, wt = key >> 3, key & 7
            if wt == 2:
                ln, j = _varint(b, j)
                if f == 2:
                    tags = _packed(b, j, j + ln)
                elif f == 4:
                    geom = _packed(b, j, j + ln)
                j += ln
            elif f == 3:
                gtype, j = _varint(b, j)
            else:
                j = _skip(b, j, wt)
        props = {}
        if tags:
            for k in range(0, len(tags) - 1, 2):
                try:
                    props[keys[tags[k]]] = vals[tags[k + 1]]
                except IndexError:
                    pass
        if geom:
            out.append((gtype, props, geom))
    return name, (extent, out)


def geometry(cmds, sx, sy, ox, oy):
    """Geometry commands -> list of point lists in pixels (x*sx+ox, y*sy+oy)."""
    parts = []
    x = y = 0
    cur = None
    i, n = 0, len(cmds)
    while i < n:
        c = cmds[i]
        i += 1
        cid, cnt = c & 7, c >> 3
        if cid == 1:          # MoveTo
            for _ in range(cnt):
                dx, dy = cmds[i], cmds[i + 1]
                i += 2
                x += (dx >> 1) ^ -(dx & 1)
                y += (dy >> 1) ^ -(dy & 1)
                cur = [(x * sx + ox, y * sy + oy)]
                parts.append(cur)
        elif cid == 2:        # LineTo
            app = cur.append
            for _ in range(cnt):
                dx, dy = cmds[i], cmds[i + 1]
                i += 2
                x += (dx >> 1) ^ -(dx & 1)
                y += (dy >> 1) ^ -(dy & 1)
                app((x * sx + ox, y * sy + oy))
        elif cid == 7:        # ClosePath
            pass
        else:
            break
    return parts


def ring_area(pts):
    a = 0.0
    for k in range(len(pts)):
        x1, y1 = pts[k - 1]
        x2, y2 = pts[k]
        a += x1 * y2 - x2 * y1
    return a / 2.0
