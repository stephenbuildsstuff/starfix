# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Stephen Paul
"""Draws one map tile in Starfix's night style. Runs in worker processes, so it never touches the display:
it returns raw RGB pixels and the label candidates for the screen to place."""

import math
import os

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
import pygame  # noqa: E402

import tiles as T  # noqa: E402

OCEAN = (8, 34, 52)
EARTH = (7, 12, 20)
WATER = (8, 38, 58)
BUILDING = (17, 27, 40)
BUILDING_EDGE = (27, 42, 60)

LANDCOVER = {"forest": (9, 26, 20), "grassland": (10, 22, 18), "farmland": (11, 20, 18), "urban_area": (12, 16, 26),
             "barren": (16, 16, 18), "glacier": (22, 34, 46), "scrub": (11, 22, 18)}
GREEN = (10, 30, 22)
LANDUSE = {}
for k in ("park", "garden", "golf_course", "nature_reserve", "protected_area", "grass", "meadow", "recreation_ground",
          "playground", "pitch", "village_green", "dog_park", "national_park", "zoo", "camp_site"):
    LANDUSE[k] = GREEN
for k in ("forest", "wood", "orchard", "vineyard", "scrub", "heath"):
    LANDUSE[k] = (9, 28, 20)
for k in ("residential",):
    LANDUSE[k] = (10, 15, 24)
for k in ("industrial", "commercial", "retail", "railway", "brownfield", "construction", "landfill", "quarry"):
    LANDUSE[k] = (14, 14, 26)
for k in ("aerodrome", "runway", "taxiway", "apron"):
    LANDUSE[k] = (16, 18, 30)
for k in ("hospital", "school", "university", "college", "kindergarten", "library", "townhall", "post_office"):
    LANDUSE[k] = (17, 14, 28)
for k in ("cemetery", "grave_yard"):
    LANDUSE[k] = (14, 24, 20)
for k in ("military", "naval_base", "airfield", "barracks", "danger_area", "range"):
    LANDUSE[k] = (26, 12, 18)
for k in ("beach", "sand", "dune"):
    LANDUSE[k] = (26, 24, 16)
for k in ("wetland", "marsh", "swamp", "bog", "mud"):
    LANDUSE[k] = (10, 26, 32)
for k in ("pedestrian", "footway", "platform", "parking"):
    LANDUSE[k] = (13, 18, 27)

# roads: kind -> (core colour, glow colour or None, {zoom: width}) ; widths are interpolated between zooms
ROADS = {
    "highway": ((255, 179, 77), (92, 54, 18), {7: 1, 10: 2, 12: 3, 14: 5, 16: 9, 18: 18}),
    "major_road": ((92, 214, 222), (18, 58, 66), {8: 1, 11: 1, 12: 2, 14: 3, 16: 6, 18: 12}),
    "minor_road": ((38, 80, 98), None, {12: 1, 14: 1, 15: 2, 16: 4, 18: 9}),
    "path": ((58, 78, 92), None, {14: 1, 18: 2}),
    "rail": ((112, 82, 146), None, {10: 1, 18: 2}),
    "aeroway": ((38, 50, 74), None, {11: 1, 13: 3, 15: 8, 18: 30}),
    "ferry": ((40, 92, 144), None, {8: 1, 18: 2}),
    "pier": ((30, 42, 58), None, {14: 2, 18: 8}),
    "aerialway": ((90, 70, 110), None, {13: 1, 18: 1}),
}
ROAD_ORDER = ("aerialway", "ferry", "pier", "path", "rail", "aeroway", "minor_road", "major_road", "highway")
MINOR_MIN_Z = {"minor_road": 12, "path": 14, "rail": 10, "aeroway": 11, "ferry": 8, "pier": 14, "aerialway": 13}
BOUNDARY = (128, 66, 150)
# major roads: trunk and primary shine; secondary and tertiary are quieter
MAJOR_DETAIL = {"trunk": 1.0, "primary": 1.0, "secondary": 0.72, "tertiary": 0.55, "trunk_link": 0.8,
                "primary_link": 0.8, "secondary_link": 0.6, "tertiary_link": 0.5}

PLACE_PRIO = {"city": 0, "town": 1, "village": 2, "suburb": 3, "quarter": 3, "neighbourhood": 4, "hamlet": 4,
              "locality": 4, "isolated_dwelling": 5, "farm": 5}


def width(stops, z):
    ks = sorted(stops)
    if z <= ks[0]:
        return stops[ks[0]] if z >= ks[0] - 1 else 0
    for a, b in zip(ks, ks[1:]):
        if a <= z <= b:
            t = (z - a) / float(b - a)
            return stops[a] + (stops[b] - stops[a]) * t
    return stops[ks[-1]]


def dim(c, f):
    return tuple(int(v * f) for v in c)


class Renderer:
    def __init__(self, paths):
        self.archives = []
        for p in paths:
            try:
                self.archives.append(T.Archive(p))
            except (OSError, ValueError, KeyError):
                pass
        self.archives.sort(key=lambda a: -a.maxz)

    def source(self, z, x, y):
        """The archive and data tile to use for (z, x, y): the deepest one that covers it (z>15 uses a parent)."""
        for a in self.archives:
            dz = max(0, z - a.maxz)
            pz, px, py = z - dz, x >> dz, y >> dz
            if a.covers(pz, px, py):
                data = a.get(pz, px, py)
                if data:
                    return a, pz, px, py, data
        return None

    def render(self, z, x, y):
        """-> (rgb bytes, labels) for screen tile z/x/y, or (None, []) when no archive has it."""
        src = self.source(z, x, y)
        if src is None:
            return None, []
        a, pz, px, py, data = src
        want = {"earth", "landcover", "landuse", "water", "roads", "boundaries", "places"}
        if z >= 14:
            want.add("buildings")
        layers = T.decode(data, want)
        dz = z - pz
        k = 1 << dz                                   # magnification for zooms past the data
        surf = pygame.Surface((T.TILE, T.TILE))
        surf.fill(OCEAN)
        labels = []

        def tf(extent):
            s = T.TILE * k / float(extent)
            return s, s, -(x - (px << dz)) * T.TILE, -(y - (py << dz)) * T.TILE

        def polys(name, colour_of):
            lay = layers.get(name)
            if not lay:
                return
            ext, feats = lay
            sx, sy, ox, oy = tf(ext)
            feats = sorted(feats, key=lambda f: f[1].get("sort_rank", 0))
            for gtype, props, cmds in feats:
                if gtype != 3:
                    continue
                col = colour_of(props)
                if col is None:
                    continue
                for ring in T.geometry(cmds, sx, sy, ox, oy):
                    if len(ring) < 3:
                        continue
                    hole = T.ring_area(ring) < 0
                    pygame.draw.polygon(surf, EARTH_HOLE.get(name, col) if hole else col, ring)

        polys("earth", lambda p: EARTH)
        if z <= 9:
            polys("landcover", lambda p: LANDCOVER.get(p.get("kind")))
        polys("landuse", lambda p: LANDUSE.get(p.get("kind")))
        # water: areas, then rivers and streams as lines
        lay = layers.get("water")
        if lay:
            ext, feats = lay
            sx, sy, ox, oy = tf(ext)
            for gtype, props, cmds in feats:
                mz = props.get("min_zoom", 0)
                if isinstance(mz, (int, float)) and mz > z + 0.5:
                    continue
                if gtype == 3:
                    for ring in T.geometry(cmds, sx, sy, ox, oy):
                        if len(ring) >= 3:
                            pygame.draw.polygon(surf, EARTH if T.ring_area(ring) < 0 else WATER, ring)
                elif gtype == 2:
                    kd = props.get("kind_detail") or props.get("kind")
                    w = {"river": 2.5, "canal": 1.6, "stream": 1.0, "drain": 0.8, "ditch": 0.8}.get(kd, 1.0)
                    w = max(1, int(round(w * (1 + max(0, z - 12) * 0.35))))
                    for line in T.geometry(cmds, sx, sy, ox, oy):
                        if len(line) >= 2:
                            pygame.draw.lines(surf, (18, 66, 96), False, line, w)
                if gtype in (1, 3) and props.get("name") and z >= 12:
                    labels.append(_area_label(props, cmds, sx, sy, ox, oy, gtype, "water", 6))
        if z >= 14:
            lay = layers.get("buildings")
            if lay:
                ext, feats = lay
                sx, sy, ox, oy = tf(ext)
                edge = z >= 16
                for gtype, props, cmds in feats:
                    if gtype != 3:
                        continue
                    for ring in T.geometry(cmds, sx, sy, ox, oy):
                        if len(ring) >= 3 and T.ring_area(ring) > 0:
                            pygame.draw.polygon(surf, BUILDING, ring)
                            if edge:
                                pygame.draw.lines(surf, BUILDING_EDGE, True, ring, 1)
        # boundaries
        lay = layers.get("boundaries")
        if lay:
            ext, feats = lay
            sx, sy, ox, oy = tf(ext)
            for gtype, props, cmds in feats:
                if gtype == 2:
                    for line in T.geometry(cmds, sx, sy, ox, oy):
                        _dashed(surf, BOUNDARY, line, 2 if props.get("kind") == "country" else 1, 7, 5)
        # roads: glows first, then cores, lowest class first
        lay = layers.get("roads")
        if lay:
            ext, feats = lay
            sx, sy, ox, oy = tf(ext)
            groups = {kd: [] for kd in ROAD_ORDER}
            for gtype, props, cmds in feats:
                kind = props.get("kind")
                if gtype != 2 or kind not in groups:
                    continue
                if z < MINOR_MIN_Z.get(kind, 0):
                    continue
                mz = props.get("min_zoom", 0)
                if isinstance(mz, (int, float)) and mz > z + 0.5:
                    continue
                groups[kind].append((props, T.geometry(cmds, sx, sy, ox, oy)))
            for kind in ROAD_ORDER:
                core, glow, stops = ROADS[kind]
                w = width(stops, z)
                if w <= 0 or not groups[kind] or glow is None:
                    continue
                gw = max(3, int(round(w * 2.6)))
                for props, lines in groups[kind]:
                    if kind == "major_road" and MAJOR_DETAIL.get(props.get("kind_detail"), 1.0) < 0.8:
                        continue
                    for line in lines:
                        if len(line) >= 2:
                            pygame.draw.lines(surf, dim(glow, 0.6) if props.get("is_tunnel") else glow, False, line, gw)
            for kind in ROAD_ORDER:
                core, glow, stops = ROADS[kind]
                w = width(stops, z)
                if w <= 0:
                    continue
                for props, lines in groups[kind]:
                    kd = props.get("kind_detail")
                    f = MAJOR_DETAIL.get(kd, 1.0) if kind == "major_road" else 1.0
                    ww = w * (0.6 if kd in ("service", "track", "driveway") or props.get("is_link") else 1.0) * \
                        (0.7 if f < 0.8 else 1.0)
                    iw = max(1, int(round(ww)))
                    col = dim(core, f * (0.55 if props.get("is_tunnel") else 1.0))
                    for line in lines:
                        if len(line) < 2:
                            continue
                        if kind in ("rail", "ferry"):
                            _dashed(surf, col, line, iw, 6, 4)
                        elif kind == "path":
                            _dashed(surf, col, line, iw, 2, 3)
                        elif iw <= 1:
                            pygame.draw.aalines(surf, col, False, line)
                        else:
                            pygame.draw.lines(surf, col, False, line, iw)
                    name = props.get("name") or (props.get("ref") if kind == "highway" else None)
                    if name and ((kind in ("highway", "major_road") and z >= 12) or (kind == "minor_road" and z >= 15)):
                        lab = _line_label(name, kind, lines, 1 if kind == "highway" else (2 if kind == "major_road" else 5))
                        if lab:
                            labels.append(lab)
        # places
        lay = layers.get("places")
        if lay:
            ext, feats = lay
            sx, sy, ox, oy = tf(ext)
            for gtype, props, cmds in feats:
                if gtype != 1 or not props.get("name"):
                    continue
                mz = props.get("min_zoom", 0)
                if isinstance(mz, (int, float)) and mz > z + 0.5:
                    continue
                pts = T.geometry(cmds, sx, sy, ox, oy)
                if not pts or not pts[0]:
                    continue
                px_, py_ = pts[0][0]
                if not (-T.TILE * 0.05 <= px_ < T.TILE * 1.05 and -T.TILE * 0.05 <= py_ < T.TILE * 1.05):
                    continue
                kd = props.get("kind_detail") or props.get("kind")
                prio = PLACE_PRIO.get(kd, 4) * 10 - int(props.get("population_rank", 0) or 0) * 0.5
                style = "city" if kd == "city" else ("town" if kd in ("town",) else
                                                     ("village" if kd in ("village", "hamlet") else "neigh"))
                labels.append((props["name"], style, px_, py_, 0.0, prio))
        labels = [l for l in labels if l]
        return pygame.image.tobytes(surf, "RGB"), labels


EARTH_HOLE = {"earth": OCEAN}


def _dashed(surf, col, line, w, on, off):
    acc = 0.0
    draw = True
    for (x1, y1), (x2, y2) in zip(line, line[1:]):
        seg = math.hypot(x2 - x1, y2 - y1)
        if seg <= 0:
            continue
        pos = 0.0
        while pos < seg:
            step = min((on if draw else off) - acc, seg - pos)
            if draw:
                a = pos / seg
                b = (pos + step) / seg
                pygame.draw.line(surf, col, (x1 + (x2 - x1) * a, y1 + (y2 - y1) * a),
                                 (x1 + (x2 - x1) * b, y1 + (y2 - y1) * b), w)
            pos += step
            acc += step
            if acc >= (on if draw else off) - 1e-6:
                acc = 0.0
                draw = not draw


def _line_label(text, kind, lines, prio):
    best = None
    for line in lines:
        for (x1, y1), (x2, y2) in zip(line, line[1:]):
            d = math.hypot(x2 - x1, y2 - y1)
            mx, my = (x1 + x2) / 2, (y1 + y2) / 2
            if not (0 <= mx < T.TILE and 0 <= my < T.TILE):
                continue
            if best is None or d > best[0]:
                best = (d, mx, my, math.degrees(math.atan2(-(y2 - y1), x2 - x1)))
    if not best or best[0] < 40:
        return None
    _, mx, my, ang = best
    if ang > 90:
        ang -= 180
    elif ang < -90:
        ang += 180
    return (text, "road_" + kind, mx, my, round(ang, 1), prio * 10 + 3)


def _area_label(props, cmds, sx, sy, ox, oy, gtype, style, prio):
    parts = T.geometry(cmds, sx, sy, ox, oy)
    if not parts:
        return None
    if gtype == 1:
        x, y = parts[0][0]
    else:
        ring = max(parts, key=lambda r: abs(T.ring_area(r)) if len(r) > 2 else 0)
        if len(ring) < 3 or abs(T.ring_area(ring)) < 900:
            return None
        xs = [p[0] for p in ring]
        ys = [p[1] for p in ring]
        x, y = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    if not (0 <= x < T.TILE and 0 <= y < T.TILE):
        return None
    return (props["name"], style, x, y, 0.0, prio * 10)


# --------------------------------------------------------------------------- worker process entry points
_R = None
_CACHE = None


def worker_init(paths, cache_dir):
    global _R, _CACHE
    os.environ["SDL_VIDEODRIVER"] = "dummy"
    _R = Renderer(paths)
    _CACHE = cache_dir


def _cache_paths(z, x, y):
    d = os.path.join(_CACHE, str(z), str(x))
    return d, os.path.join(d, "%d.png" % y), os.path.join(d, "%d.json" % y)


def worker_render(job):
    """(z, x, y) -> (job, rgb bytes or None, labels, error). Rendered tiles are kept on disk."""
    import json
    z, x, y = job
    try:
        if _CACHE:
            d, png, lab = _cache_paths(z, x, y)
            if os.path.exists(png) and os.path.exists(lab):
                try:
                    with open(lab) as f:
                        labels = [tuple(v) for v in json.load(f)]
                    surf = pygame.image.load(png)
                    return job, pygame.image.tobytes(surf, "RGB"), labels, None
                except (OSError, ValueError, pygame.error):
                    pass
        rgb, labels = _R.render(z, x, y)
        if rgb is not None and _CACHE:
            try:
                os.makedirs(d, exist_ok=True)
                tmp = png + ".%d.tmp.png" % os.getpid()
                pygame.image.save(pygame.image.frombuffer(rgb, (T.TILE, T.TILE), "RGB"), tmp)
                os.replace(tmp, png)
                tmp = lab + ".%d.tmp" % os.getpid()
                with open(tmp, "w") as f:
                    json.dump(labels, f)
                os.replace(tmp, lab)
            except (OSError, pygame.error):
                pass
        return job, rgb, labels, None
    except Exception as exc:  # a bad tile must not kill the worker
        return job, None, [], "%s: %s" % (exc.__class__.__name__, exc)
