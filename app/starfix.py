#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Stephen Paul
"""Starfix: an offline field map for the ClockworkPi uConsole and other Linux cyberdecks.

Offline vector maps (Protomaps .pmtiles), the GPS through gpsd, tracks and waypoints, TAK contacts and chat
on the local network, and mesh radio nodes, on one D-pad screen.
Keypad: D-pad pans, A zooms in, B zooms out, Y opens the menu. The trackball pans too.
Keyboard: arrows pan, +/- zoom, Tab menu, F follow me, W waypoint, T track, N nearby, C chat, Q quit.
"""

import argparse
import math
import os
import queue
import signal
import sys
import time

os.environ.setdefault("SDL_VIDEO_X11_WMCLASS", "Starfix")
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
# Frames go to X through shared memory, not an OpenGL texture (much cheaper on a Pi; see Orbiter's notes).
os.environ.setdefault("SDL_FRAMEBUFFER_ACCELERATION", "0")

import pygame  # noqa: E402

import geo  # noqa: E402
import look as L  # noqa: E402
import store as S  # noqa: E402
import tiles as T  # noqa: E402
from gps import GPS  # noqa: E402
from mesh import Mesh, MESH_NAMES  # noqa: E402
from tak import Tak  # noqa: E402
from tilecache import TileManager, find_maps  # noqa: E402

VERSION = "0.1.0"
C = L.C
W, H = L.W, L.H
TOP_H, BOT_H = 46, 40
MAX_Z = 19
TEAMS = ("Cyan", "White", "Yellow", "Orange", "Magenta", "Red", "Maroon", "Purple", "Dark Blue", "Blue", "Teal",
         "Green", "Dark Green", "Brown")
AFF_COL = {"friend": (90, 200, 255), "hostile": (255, 80, 80), "neutral": (110, 230, 120),
           "unknown": (250, 230, 90), "marker": (255, 182, 66)}
MESH_COL = {"mc": (186, 120, 255), "mt": (110, 230, 140)}
_SANS = {}


def sans(size, bold=False):
    key = (size, bold)
    f = _SANS.get(key)
    if f is None:
        name = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
        path = next((os.path.join(d, name) for d in L._FONT_DIRS if os.path.exists(os.path.join(d, name))), None)
        f = _SANS[key] = pygame.font.Font(path, size)
    return f


def clamp(v, a, b):
    return a if v < a else b if v > b else v


def make_icon(size=64):
    s = pygame.Surface((size, size), pygame.SRCALPHA, 32)
    pygame.draw.rect(s, (6, 10, 20), (0, 0, size, size), border_radius=size // 5)
    pygame.draw.rect(s, C["amber2"], (0, 0, size, size), 2, border_radius=size // 5)
    c = size / 2
    pygame.draw.circle(s, C["vfd2"], (int(c), int(c)), int(size * 0.34), max(1, size // 32))
    pts = []
    for k in range(8):
        a = -math.pi / 2 + k * math.pi / 4
        r = size * (0.42 if k % 2 == 0 else 0.13)
        pts.append((c + r * math.cos(a), c + r * math.sin(a)))
    pygame.draw.polygon(s, C["amber"], pts)
    pygame.draw.circle(s, C["magenta"], (int(c), int(c)), max(2, size // 18))
    return s


def battery_percent():
    root = "/sys/class/power_supply"
    try:
        for d in sorted(os.listdir(root)):
            p = os.path.join(root, d)
            try:
                with open(os.path.join(p, "type")) as f:
                    if f.read().strip() != "Battery":
                        continue
                with open(os.path.join(p, "capacity")) as f:
                    return int(f.read().strip())
            except (OSError, ValueError):
                continue
    except OSError:
        pass
    return None


class App:
    def __init__(self, args):
        self.args = args
        self.paths = S.Paths()
        self.log = S.Log(self.paths.log)
        self.store = S.Store(self.paths)
        self.set = self.store.settings
        self.q = queue.Queue()
        self.log("start: Starfix %s" % VERSION)

        maps = find_maps(self.paths.map_dirs())
        self.log("maps: %d file(s)" % len(maps))
        self.tiles = TileManager(maps, self.paths.cache, self.log)  # worker processes start before the display

        pygame.display.init()
        pygame.font.init()
        pygame.display.set_caption("Starfix")
        desk = (pygame.display.get_desktop_sizes() or [(0, 0)])[0]
        if args.windowed:
            flags = 0 if desk[0] >= W and desk[1] >= H else pygame.SCALED
        else:
            flags = pygame.FULLSCREEN if tuple(desk) == (W, H) else pygame.FULLSCREEN | pygame.SCALED
        disp = pygame.display.set_mode((W, H), flags)
        self.canvas = disp.get_bitsize() < 24          # a 16-bit screen: draw in 32 bits, convert at the end
        self.screen = pygame.Surface((W, H), 0, 32) if self.canvas else disp
        self.tiles.fmt = self.screen
        pygame.display.set_icon(make_icon(64))
        self.fullscreen = not args.windowed
        pygame.mouse.set_visible(bool(args.windowed))
        pygame.key.set_repeat(260, 45)
        self.grab = False
        self.clock = pygame.time.Clock()
        self.xkeys = None
        try:
            wid = pygame.display.get_wm_info().get("window")
            if wid:
                from keys import XKeys
                self.xkeys = XKeys(wid, self.post)
        except Exception as exc:  # noqa: BLE001 - no X keypad listener: the keyboard still works
            self.log("keypad: X listener unavailable (%s)" % exc.__class__.__name__)

        self.gps = GPS(args.gpsd or self.set["gpsd"], self.post, self.log)
        self.tak = Tak(self.set, self.store.state["uid"], self.post, self.log)
        self.mesh = Mesh(self.set, self.post, self.log)

        # the view: centre in world pixels at zoom z
        v = self.store.state.get("view")
        cov = self.tiles.coverage()
        if args.goto:
            lat, lon, z = args.goto
        elif isinstance(v, list) and len(v) == 3:
            lon, lat, z = v
        elif cov:
            (w, s, e, n), mz, xz = cov
            lon, lat, z = (w + e) / 2, (s + n) / 2, min(xz, 12)
        else:
            lon, lat, z = 0.0, 20.0, 2
        self.z = int(clamp(z, 0, MAX_Z))
        self.cx, self.cy = self.world(lon, lat)
        self.follow = bool(self.store.state.get("follow", True)) and not args.goto
        self.recording = None
        if self.store.state.get("recording"):
            self.start_track()
        self.overlay = None
        self.ov_sel = 0
        self.chat_text = ""
        self.edit = None                 # (setting, text) while typing a value
        self.toast = None
        self.dirty = True
        self.labels_cache = None
        self.text_cache = {}
        self.battery = battery_percent()
        self.t_battery = time.time()
        self.t_prune = time.time()
        self.drag = None
        self.running = True
        self.shot_n = 0
        self.shot_req = False
        if os.environ.get("STARFIX_SHOT_DIR"):
            signal.signal(signal.SIGUSR1, lambda *a: setattr(self, "shot_req", True))
        self.perf = os.environ.get("STARFIX_PERF")

    # ------------------------------------------------------------------ plumbing
    def post(self, ev):
        self.q.put(ev)

    def say(self, msg, secs=2.2):
        self.toast = (msg, time.time() + secs)
        self.dirty = True

    def world(self, lon, lat, z=None):
        x, y = T.lonlat_to_tile(lon, lat, self.z if z is None else z)
        return x * T.TILE, y * T.TILE

    def lonlat(self, wx, wy, z=None):
        return T.tile_to_lonlat(wx / T.TILE, wy / T.TILE, self.z if z is None else z)

    def to_screen(self, lon, lat):
        wx, wy = self.world(lon, lat)
        n = T.TILE << self.z
        dx = wx - self.cx
        if dx > n / 2:
            dx -= n
        elif dx < -n / 2:
            dx += n
        return W / 2 + dx, H / 2 + (wy - self.cy)

    def center_lonlat(self):
        return self.lonlat(self.cx, self.cy)

    def here(self):
        """My position if the GPS has a fix, else None."""
        f = self.gps.fix
        return (f.lat, f.lon) if f.ok() else None

    def set_zoom(self, z):
        """Zoom about the centre of the screen."""
        z = int(clamp(z, 0, MAX_Z))
        if z == self.z:
            return
        lon, lat = self.center_lonlat()
        self.z = z
        self.cx, self.cy = self.world(lon, lat)
        self.dirty = True

    def zoom_by(self, dz):
        if self.follow and self.here():
            self.set_zoom(self.z + dz)
            lat, lon = self.here()
            self.cx, self.cy = self.world(lon, lat)
        else:
            self.set_zoom(self.z + dz)
        self.say("ZOOM %d" % self.z, 0.8)

    def pan(self, dx, dy):
        n = T.TILE << self.z
        self.cx = (self.cx + dx) % n
        self.cy = clamp(self.cy + dy, 0, n)
        if self.follow:
            self.follow = False
        self.dirty = True

    def center_on_me(self):
        h = self.here()
        if not h:
            self.say("NO GPS FIX YET")
            return
        self.follow = True
        self.cx, self.cy = self.world(h[1], h[0])
        self.dirty = True

    def start_track(self):
        try:
            self.recording = S.TrackWriter(self.paths.tracks)
            self.store.state["recording"] = True
            self.log("track: recording")
        except OSError as exc:
            self.recording = None
            self.say("CANNOT RECORD: %s" % exc.strerror)

    def stop_track(self):
        if self.recording:
            self.recording.close()
            self.log("track: stopped (%d points)" % len(self.recording.points))
            self.say("TRACK SAVED  ·  %d POINTS" % len(self.recording.points), 3)
        self.recording = None
        self.store.state["recording"] = False

    def mark(self):
        h = self.here()
        lat, lon = h if (h and self.follow) else self.center_lonlat()[::-1]
        wp = self.store.add_waypoint(lat, lon)
        self.say("%s MARKED%s" % (wp["name"], "" if (h and self.follow) else " AT CROSSHAIR"))
        self.dirty = True

    # ------------------------------------------------------------------ input
    def action(self, act):
        self.dirty = True
        if act == "fs":
            pygame.display.toggle_fullscreen()
            self.fullscreen = not self.fullscreen
            return
        if self.edit is not None:
            return self.edit_action(act)
        if self.overlay:
            return self.overlay_action(act)
        if act in ("up", "down", "left", "right"):
            step = 72
            self.pan(*{"up": (0, -step), "down": (0, step), "left": (-step, 0), "right": (step, 0)}[act])
        elif act in ("a", "zin"):
            self.zoom_by(1)
        elif act in ("b", "zout"):
            self.zoom_by(-1)
        elif act == "y":
            self.open_menu()
        elif act == "follow":
            self.center_on_me()
        elif act == "mark":
            self.mark()
        elif act == "track":
            self.stop_track() if self.recording else (self.start_track(), self.say("RECORDING TRACK"))
        elif act == "nearby":
            self.open("nearby")
        elif act == "chat":
            self.open("chat")
        elif act == "quit":
            self.running = False

    def open(self, ov):
        self.overlay = ov
        self.ov_sel = 0
        if ov == "chat":
            self.chat_text = ""
            pygame.key.start_text_input()
        else:
            pygame.key.stop_text_input()

    def close_overlay(self):
        self.overlay = None
        pygame.key.stop_text_input()

    def menu_items(self):
        share = self.set["tak_share"]
        return [
            ("follow", "CENTER ON ME", "F"),
            ("mark", "MARK WAYPOINT", "W"),
            ("track", "STOP RECORDING TRACK" if self.recording else "RECORD TRACK", "T"),
            ("nearby", "NEARBY  ·  CONTACTS, NODES, WAYPOINTS", "N"),
            ("chat", "TAK CHAT", "C"),
            ("share", "SHARE MY POSITION: %s" % ("ON" if share else "OFF"), ""),
            ("layers", "LAYERS", ""),
            ("maps", "MAPS", ""),
            ("settings", "SETTINGS", ""),
            ("quit", "QUIT STARFIX", "Q"),
        ]

    def open_menu(self):
        self.open("menu")

    def ov_rows(self):
        ov = self.overlay
        if ov == "menu":
            return self.menu_items()
        if ov == "nearby":
            return self.nearby()
        if ov == "layers":
            lay = self.set["layers"]
            return [(k, "%s: %s" % (lbl, "ON" if lay[k] else "OFF"), "") for k, lbl in
                    (("labels", "MAP LABELS"), ("track", "TRACK"), ("waypoints", "WAYPOINTS"), ("tak", "TAK CONTACTS"),
                     ("mesh", "MESH NODES"))]
        if ov == "maps":
            rows = []
            for a in self.tiles.archives:
                rows.append((a, "%s  ·  Z%d-%d" % (os.path.basename(a.path), a.minz, a.maxz), ""))
            return rows or [(None, "NO MAPS: SEE ~/.local/share/starfix/maps", "")]
        if ov == "settings":
            s = self.set
            return [("callsign", "CALLSIGN: %s" % s["callsign"], ""), ("team", "TAK TEAM: %s" % s["team"].upper(), ""),
                    ("units", "UNITS: %s" % s["units"].upper(), ""),
                    ("trackball_pan", "TRACKBALL PANS THE MAP: %s" % ("ON" if s["trackball_pan"] else "OFF"), ""),
                    ("gpx", "EXPORT WAYPOINTS AS GPX", "")]
        return []

    def overlay_action(self, act):
        ov = self.overlay
        if ov == "confirm_share":
            if act == "a":
                self.set["tak_share"] = True
                self.store.save()
                self.tak.last_sent = 0
                self.log("tak: sharing my position: on")
                self.say("SHARING MY POSITION AS %s" % self.set["callsign"], 3)
            self.close_overlay()
            return
        if ov == "chat":
            if act == "b":
                self.close_overlay()
            elif act == "a":
                self.send_chat()
            elif act == "backspace":
                self.chat_text = self.chat_text[:-1]
            elif act.startswith("text:"):
                self.chat_text = (self.chat_text + act[5:])[:200]
            return
        rows = self.ov_rows()
        if act in ("b", "y") and ov == "menu" or act == "b":
            self.close_overlay() if ov == "menu" else self.open("menu")
            return
        if act == "y":
            self.close_overlay()
            return
        if act in ("up", "down"):
            if rows:
                self.ov_sel = (self.ov_sel + (1 if act == "down" else -1)) % len(rows)
            return
        if act == "delete" and ov == "nearby" and rows:
            r = rows[self.ov_sel]
            if r[0][0] == "wp":
                self.store.delete_waypoint(r[0][1])
                self.say("%s DELETED" % r[0][1]["name"])
            return
        if act != "a" or not rows:
            return
        key = rows[min(self.ov_sel, len(rows) - 1)][0]
        if ov == "menu":
            if key == "share":
                if self.set["tak_share"]:
                    self.set["tak_share"] = False
                    self.store.save()
                    self.log("tak: sharing my position: off")
                    self.say("POSITION SHARING OFF")
                    self.close_overlay()
                else:
                    self.open("confirm_share")
            elif key in ("layers", "maps", "settings"):
                self.open(key)
            else:
                self.close_overlay()
                self.action(key)
        elif ov == "layers":
            self.set["layers"][key] = not self.set["layers"][key]
            self.store.save()
        elif ov == "maps":
            if key is not None:
                w, s, e, n = key.bounds
                self.follow = False
                self.z = min(key.maxz, 12)
                self.cx, self.cy = self.world((w + e) / 2, (s + n) / 2)
                self.close_overlay()
        elif ov == "settings":
            if key == "callsign":
                self.edit = ("callsign", self.set["callsign"])
                pygame.key.start_text_input()
            elif key == "team":
                i = TEAMS.index(self.set["team"]) if self.set["team"] in TEAMS else 0
                self.set["team"] = TEAMS[(i + 1) % len(TEAMS)]
            elif key == "units":
                self.set["units"] = "imperial" if self.set["units"] == "metric" else "metric"
            elif key == "trackball_pan":
                self.set["trackball_pan"] = not self.set["trackball_pan"]
                self.update_grab()
            elif key == "gpx":
                p = self.store.export_gpx()
                self.say("SAVED %s" % p.replace(os.path.expanduser("~"), "~"), 4)
            self.store.save()
        elif ov == "nearby":
            kind, obj = key
            self.follow = False
            self.cx, self.cy = self.world(obj["lon"], obj["lat"])
            self.close_overlay()

    def edit_action(self, act):
        name, txt = self.edit
        if act == "a":
            v = "".join(ch for ch in txt.strip() if ch.isprintable())[:24]
            if v:
                self.set[name] = v
                self.store.save()
            self.edit = None
            pygame.key.stop_text_input()
        elif act == "b":
            self.edit = None
            pygame.key.stop_text_input()
        elif act == "backspace":
            self.edit = (name, txt[:-1])
        elif act.startswith("text:"):
            self.edit = (name, (txt + act[5:])[:24])

    def send_chat(self):
        msg = self.chat_text.strip()
        if not msg:
            return
        try:
            self.tak.send_chat(msg, self.gps.fix)
            self.chat_text = ""
        except OSError as exc:
            self.say("CHAT NOT SENT: %s" % (exc.strerror or exc.__class__.__name__).upper())

    def nearby(self):
        ref = self.here()
        if ref is None:
            lon, lat = self.center_lonlat()
            ref = (lat, lon)
        rows = []
        if self.set["layers"]["tak"]:
            for c in self.tak.snapshot():
                rows.append((("tak", c), c["callsign"], "TAK " + c["aff"].upper()))
        if self.set["layers"]["mesh"]:
            for n in self.mesh.snapshot():
                rows.append((("mesh", n), n["name"], MESH_NAMES.get(n["mesh"], "MESH").upper()))
        if self.set["layers"]["waypoints"]:
            for w in self.store.waypoints:
                rows.append((("wp", w), w["name"], "WAYPOINT"))
        out = []
        for key, name, kind in rows:
            o = key[1]
            d = geo.distance(ref[0], ref[1], o["lat"], o["lon"])
            b = geo.bearing(ref[0], ref[1], o["lat"], o["lon"])
            out.append((key, name, kind, d, b))
        out.sort(key=lambda r: r[3])
        return [(r[0], "%s|%s|%s|%s" % (r[1], r[2], geo.fmt_dist(r[3], self.set["units"]),
                                        "%s %03d°" % (geo.cardinal(r[4]), round(r[4]) % 360)), "") for r in out[:60]]

    def pygame_event(self, e):
        if e.type == pygame.QUIT:
            self.running = False
        elif e.type == pygame.TEXTINPUT:
            if self.edit is not None or self.overlay == "chat":
                self.action("text:" + e.text)
        elif e.type == pygame.KEYDOWN:
            k = e.key
            act = {pygame.K_UP: "up", pygame.K_DOWN: "down", pygame.K_LEFT: "left", pygame.K_RIGHT: "right",
                   pygame.K_RETURN: "a", pygame.K_KP_ENTER: "a", pygame.K_ESCAPE: "b", pygame.K_TAB: "y",
                   pygame.K_F11: "fs", pygame.K_BACKSPACE: "backspace", pygame.K_DELETE: "delete",
                   pygame.K_PAGEUP: "zin", pygame.K_PAGEDOWN: "zout"}.get(k)
            if act is None and e.scancode == 155 and not self.xkeys:
                act = "b"
            typing = self.edit is not None or self.overlay == "chat"
            if act is None and not typing:
                act = {pygame.K_PLUS: "zin", pygame.K_EQUALS: "zin", pygame.K_KP_PLUS: "zin", pygame.K_MINUS: "zout",
                       pygame.K_KP_MINUS: "zout", pygame.K_f: "follow", pygame.K_w: "mark", pygame.K_t: "track",
                       pygame.K_n: "nearby", pygame.K_c: "chat", pygame.K_q: "quit"}.get(k)
                if self.overlay and act in ("zin", "zout", "follow", "mark", "track", "nearby", "chat"):
                    act = None
            if act:
                self.action(act)
        elif e.type == pygame.MOUSEWHEEL:
            if not self.overlay:
                self.zoom_by(1 if e.y > 0 else -1)
        elif e.type == pygame.MOUSEBUTTONDOWN and e.button == 1 and not self.grab:
            self.drag = e.pos
        elif e.type == pygame.MOUSEBUTTONUP and e.button == 1:
            self.drag = None
        elif e.type == pygame.MOUSEMOTION:
            if self.overlay:
                return
            if self.grab:
                dx, dy = e.rel
                if dx or dy:
                    self.pan(-dx * 2, -dy * 2)
            elif self.drag:
                self.pan(-e.rel[0], -e.rel[1])
        elif e.type in (pygame.WINDOWFOCUSGAINED, pygame.WINDOWFOCUSLOST):
            self.update_grab()
            self.dirty = True
        elif e.type in (pygame.WINDOWEXPOSED, pygame.VIDEOEXPOSE):
            self.dirty = True

    def update_grab(self):
        want = self.fullscreen and self.set["trackball_pan"] and pygame.key.get_focused()
        if want != self.grab:
            pygame.event.set_grab(want)
            pygame.mouse.set_relative_mode(want) if hasattr(pygame.mouse, "set_relative_mode") else None
            self.grab = want

    def handle_queue(self):
        while True:
            try:
                ev = self.q.get_nowait()
            except queue.Empty:
                return
            kind = ev[0]
            if kind == "key":
                self.action(ev[1])
            elif kind == "gps":
                f = self.gps.fix
                if f.ok():
                    if self.follow:
                        self.cx, self.cy = self.world(f.lon, f.lat)
                    if self.recording:
                        self.recording.add(f.lat, f.lon, f.alt, time.time())
                self.dirty = True
            elif kind == "tak_chat":
                c = self.tak.chat[-1] if self.tak.chat else None
                if c and self.overlay != "chat":
                    self.say("%s: %s" % (c[1], c[3][:60]), 4)
                self.dirty = True
            elif kind in ("tak", "mesh"):
                self.dirty = True

    # ------------------------------------------------------------------ periodic work
    def tick(self):
        now = time.time()
        f = self.gps.fix
        if self.set["tak_share"] and f.ok():
            moved = self.tak.last_pos is None or geo.distance(f.lat, f.lon, *self.tak.last_pos) > 25
            if now - self.tak.last_sent >= max(3, int(self.set.get("tak_every", 10))) or (
                    moved and now - self.tak.last_sent > 3):
                try:
                    self.tak.send_pli(f, self.battery)
                except OSError as exc:
                    if now - getattr(self, "_tak_err_t", 0) > 60:
                        self.log("tak: cannot send (%s)" % exc.strerror)
                        self._tak_err_t = now
                    self.tak.last_sent = now
        if now - self.t_prune > 5:
            self.t_prune = now
            if self.tak.prune():
                self.dirty = True
        if now - self.t_battery > 30:
            self.t_battery = now
            self.battery = battery_percent()
        if self.toast and now > self.toast[1]:
            self.toast = None
            self.dirty = True

    # ------------------------------------------------------------------ drawing: the map
    def visible_tiles(self):
        x0, y0 = self.cx - W / 2, self.cy - H / 2
        n = 1 << self.z
        tx0, ty0 = int(math.floor(x0 / T.TILE)), int(math.floor(y0 / T.TILE))
        tx1, ty1 = int(math.floor((x0 + W - 1) / T.TILE)), int(math.floor((y0 + H - 1) / T.TILE))
        out = []
        for ty in range(ty0, ty1 + 1):
            if not 0 <= ty < n:
                continue
            for tx in range(tx0, tx1 + 1):
                sx, sy = tx * T.TILE - x0, ty * T.TILE - y0
                out.append(((self.z, tx % n, ty), int(round(sx)), int(round(sy))))
        return out

    def draw_map(self):
        s = self.screen
        s.fill((5, 9, 16))
        vis = self.visible_tiles()
        cxs, cys = W / 2, H / 2
        want = sorted(vis, key=lambda v: (v[1] + 128 - cxs) ** 2 + (v[2] + 128 - cys) ** 2)
        keys = [v[0] for v in want]
        # also the ring just outside the screen, so short pans find their tiles ready
        z, n = self.z, 1 << self.z
        ring = set()
        for (kz, kx, ky) in keys:
            for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                k2 = (kz, (kx + dx) % n, ky + dy)
                if 0 <= k2[2] < n and k2 not in ring:
                    ring.add(k2)
        self.tiles.request(keys + [k for k in ring if k not in keys])
        complete = True
        for key, sx, sy in vis:
            t = self.tiles.get(key)
            if t is not None:
                s.blit(t[0], (sx, sy))
                continue
            complete = False
            if self.tiles.missing(key):
                self._empty_tile(sx, sy)
                continue
            fb = self.tiles.fallback(key)
            if fb is not None:
                s.blit(fb, (sx, sy))
            else:
                self._empty_tile(sx, sy)
        return complete

    def _empty_tile(self, sx, sy):
        pygame.draw.rect(self.screen, (12, 20, 32), (sx, sy, T.TILE, T.TILE), 1)

    def place_labels(self):
        """Pick the labels that fit, from the tiles on screen; redone when the view or tiles change."""
        vis = self.visible_tiles()
        key = (self.z, int(self.cx), int(self.cy), tuple(1 if self.tiles.get(k) else 0 for k, _, _ in vis))
        if self.labels_cache and self.labels_cache[0] == key:
            return self.labels_cache[1]
        cands = []
        for k, sx, sy in vis:
            t = self.tiles.get(k)
            if t is None:
                continue
            for text, style, x, y, ang, prio in t[1]:
                cands.append((prio, text, style, sx + x, sy + y, ang))
        cands.sort(key=lambda c: c[0])
        placed, out = [], []
        hud = [pygame.Rect(0, 0, W, TOP_H + 4), pygame.Rect(0, H - BOT_H - 4, W, BOT_H + 4)]
        seen_text = {}
        for prio, text, style, x, y, ang in cands:
            if len(out) >= 90:
                break
            surf = self.label_surface(text, style, ang)
            r = surf.get_rect(center=(int(x), int(y)))
            if r.right < 0 or r.left > W or r.bottom < 0 or r.top > H:
                continue
            pad = r.inflate(10, 6)
            if any(pad.colliderect(p) for p in placed) or any(r.colliderect(hh) for hh in hud):
                continue
            # the same road name again only far from where it already is
            prev = seen_text.get(text)
            if prev and any(math.hypot(px - x, py - y) < 260 for px, py in prev):
                continue
            seen_text.setdefault(text, []).append((x, y))
            placed.append(pad)
            out.append((surf, r))
        self.labels_cache = (key, out)
        return out

    def label_surface(self, text, style, ang=0.0):
        key = (text, style, ang)
        s = self.text_cache.get(key)
        if s is not None:
            return s
        if style == "city":
            f, col, up = L.font(17, True), (150, 255, 240), True
        elif style == "town":
            f, col, up = L.font(15, True), (130, 230, 220), True
        elif style == "village":
            f, col, up = L.font(13, True), (120, 200, 200), True
        elif style == "neigh":
            f, col, up = L.font(12, False), (128, 160, 178), True
        elif style == "water":
            f, col, up = sans(12), (90, 160, 205), False
        elif style.startswith("road_highway"):
            f, col, up = sans(12, True), (255, 210, 150), False
        else:
            f, col, up = sans(12), (184, 210, 218), False
        t = text.upper() if up else text
        main = f.render(t, True, col)
        w, h = main.get_size()
        out = pygame.Surface((w + 4, h + 4), pygame.SRCALPHA, 32)
        halo = f.render(t, True, (2, 6, 12))
        for dx, dy in ((-1, -1), (0, -1), (1, -1), (-1, 0), (1, 0), (-1, 1), (0, 1), (1, 1), (0, 2), (2, 0)):
            out.blit(halo, (2 + dx, 2 + dy))
        out.blit(main, (2, 2))
        if ang:
            out = pygame.transform.rotozoom(out, ang, 1.0)
        if len(self.text_cache) > 2000:
            self.text_cache.clear()
        self.text_cache[key] = out
        return out

    # ------------------------------------------------------------------ drawing: things on the map
    def draw_track(self):
        if not (self.recording and self.set["layers"]["track"]):
            return
        pts = self.recording.points[-4000:]
        if len(pts) < 2:
            return
        sp = [self.to_screen(lon, lat) for lat, lon in pts]
        pygame.draw.lines(self.screen, (90, 20, 60), False, sp, 7)
        pygame.draw.lines(self.screen, C["magenta"], False, sp, 3)

    def draw_waypoints(self):
        if not self.set["layers"]["waypoints"]:
            return
        for w in self.store.waypoints:
            x, y = self.to_screen(w["lon"], w["lat"])
            if not (-40 < x < W + 40 and -40 < y < H + 40):
                continue
            x, y = int(x), int(y)
            pygame.draw.line(self.screen, (60, 40, 10), (x + 1, y + 1), (x + 1, y - 21), 3)
            pygame.draw.line(self.screen, C["amber"], (x, y), (x, y - 22), 2)
            pygame.draw.polygon(self.screen, C["amber"], [(x, y - 22), (x + 14, y - 17), (x, y - 12)])
            pygame.draw.circle(self.screen, C["amber"], (x, y), 3)
            self._tag(w["name"], x + 8, y - 6, C["amber"])

    def _tag(self, text, x, y, col):
        key = ("tag", text, col)
        s = self.text_cache.get(key)
        if s is None:
            t = L.font(12, True).render(text, True, col)
            s = pygame.Surface((t.get_width() + 10, t.get_height() + 4), pygame.SRCALPHA, 32)
            s.fill((3, 8, 14, 200))
            s.blit(t, (5, 2))
            self.text_cache[key] = s
        self.screen.blit(s, (x, y - s.get_height() // 2))

    def draw_mesh(self):
        if not self.set["layers"]["mesh"]:
            return
        for nd in self.mesh.snapshot():
            x, y = self.to_screen(nd["lon"], nd["lat"])
            if not (-40 < x < W + 40 and -40 < y < H + 40):
                continue
            col = MESH_COL.get(nd["mesh"], (200, 200, 200))
            x, y = int(x), int(y)
            pts = [(x, y - 8), (x + 8, y), (x, y + 8), (x - 8, y)]
            pygame.draw.polygon(self.screen, (8, 10, 22), pts)
            pygame.draw.polygon(self.screen, col, pts, 2)
            pygame.draw.circle(self.screen, col, (x, y), 2)
            self._tag(nd["name"], x + 12, y, col)

    def draw_tak(self):
        if not self.set["layers"]["tak"]:
            return
        for c in self.tak.snapshot():
            x, y = self.to_screen(c["lon"], c["lat"])
            if not (-40 < x < W + 40 and -40 < y < H + 40):
                continue
            col = AFF_COL.get(c["aff"], (220, 220, 220))
            x, y = int(x), int(y)
            aff = c["aff"]
            if aff == "friend":
                pygame.draw.circle(self.screen, (6, 14, 26), (x, y), 10)
                pygame.draw.circle(self.screen, col, (x, y), 10, 2)
            elif aff == "hostile":
                pts = [(x, y - 12), (x + 12, y), (x, y + 12), (x - 12, y)]
                pygame.draw.polygon(self.screen, (26, 6, 8), pts)
                pygame.draw.polygon(self.screen, col, pts, 2)
            elif aff == "neutral":
                pygame.draw.rect(self.screen, (6, 22, 10), (x - 9, y - 9, 18, 18))
                pygame.draw.rect(self.screen, col, (x - 9, y - 9, 18, 18), 2)
            elif aff == "marker":
                pygame.draw.circle(self.screen, col, (x, y), 5)
            else:
                pygame.draw.circle(self.screen, (24, 22, 6), (x, y), 10)
                pygame.draw.circle(self.screen, col, (x, y), 10, 2)
            if c.get("course") is not None and (c.get("speed") or 0) > 0.5:
                a = math.radians(c["course"])
                pygame.draw.line(self.screen, col, (x, y), (x + 20 * math.sin(a), y - 20 * math.cos(a)), 2)
            self._tag(c["callsign"], x + 14, y, col)

    def draw_me(self):
        f = self.gps.fix
        if not f.ok():
            if not self.follow:
                self.crosshair()
            return
        x, y = self.to_screen(f.lon, f.lat)
        if not self.follow:
            self.crosshair()
        if not (-60 < x < W + 60 and -60 < y < H + 60):
            return
        x, y = int(x), int(y)
        if f.eph:
            r = int(f.eph / geo.metres_per_pixel(f.lat, self.z))
            if 12 < r < 900:
                ring = pygame.Surface((2 * r + 2, 2 * r + 2), pygame.SRCALPHA, 32)
                pygame.draw.circle(ring, (255, 182, 66, 28), (r + 1, r + 1), r)
                pygame.draw.circle(ring, (255, 182, 66, 110), (r + 1, r + 1), r, 1)
                self.screen.blit(ring, (x - r - 1, y - r - 1))
        hdg = f.track if (f.track is not None and (f.speed or 0) > 0.7) else None
        if hdg is None:
            pygame.draw.circle(self.screen, (40, 24, 4), (x, y), 12)
            pygame.draw.circle(self.screen, C["amber"], (x, y), 12, 3)
            pygame.draw.circle(self.screen, C["amber"], (x, y), 4)
        else:
            a = math.radians(hdg)
            pts = []
            for ang, r in ((0, 17), (2.45, 12), (math.pi, 5), (-2.45, 12)):
                pts.append((x + r * math.sin(a + ang), y - r * math.cos(a + ang)))
            pygame.draw.polygon(self.screen, (40, 24, 4), [(px + 1, py + 2) for px, py in pts])
            pygame.draw.polygon(self.screen, C["amber"], pts)
            pygame.draw.polygon(self.screen, (255, 236, 190), pts, 2)

    def crosshair(self):
        x, y = W // 2, H // 2
        col = C["vfd"]
        for a, b in (((x - 22, y), (x - 7, y)), ((x + 7, y), (x + 22, y)), ((x, y - 22), (x, y - 7)), ((x, y + 7), (x, y + 22))):
            pygame.draw.line(self.screen, (0, 0, 0), (a[0] + 1, a[1] + 1), (b[0] + 1, b[1] + 1), 3)
            pygame.draw.line(self.screen, col, a, b, 2)
        pygame.draw.circle(self.screen, col, (x, y), 2)

    # ------------------------------------------------------------------ drawing: the HUD
    def txt(self, s, size, col, spacing=1):
        """L.text with a cache: the HUD redraws often, its strings change rarely."""
        key = ("t", s, size, col, spacing)
        t = self.text_cache.get(key)
        if t is None:
            if len(self.text_cache) > 2500:
                self.text_cache.clear()
            t = self.text_cache[key] = L.text(s, size, col, spacing=spacing)
        return t

    def bar(self, h):
        key = ("bar", h)
        b = self.text_cache.get(key)
        if b is None:
            b = pygame.Surface((W, h), pygame.SRCALPHA, 32)
            b.fill((3, 7, 14, 222))
            self.text_cache[key] = b
        return b

    def pill(self, x, y, label, col, filled=False):
        t = self.txt(label, 12, (4, 8, 14) if filled else col)
        w = t.get_width() + 16
        r = pygame.Rect(x, y, w, 22)
        if filled:
            pygame.draw.rect(self.screen, col, r, border_radius=11)
        else:
            pygame.draw.rect(self.screen, col, r, 1, border_radius=11)
        self.screen.blit(t, (x + 8, y + 11 - t.get_height() // 2))
        return w

    def draw_hud(self):
        s = self.screen
        s.blit(self.bar(TOP_H), (0, 0))
        pygame.draw.line(s, C["edge"], (0, TOP_H), (W, TOP_H))
        # wordmark
        ic = self.text_cache.get("icon")
        if ic is None:
            ic = self.text_cache["icon"] = pygame.transform.smoothscale(make_icon(64), (30, 30))
        s.blit(ic, (12, 8))
        wm = self.text_cache.get("wordmark")
        if wm is None:
            wm = self.text_cache["wordmark"] = L.text("STARFIX", 19, C["amber"], spacing=4)
        s.blit(wm, (50, TOP_H // 2 - wm.get_height() // 2))
        x = 50 + wm.get_width() + 18
        f = self.gps.fix
        gstate = self.gps.state
        if f.ok():
            x += self.pill(x, 12, "%dD FIX" % f.mode, C["vfd"], filled=True) + 8
        elif gstate == "up":
            x += self.pill(x, 12, "NO FIX", C["amber"]) + 8
        else:
            x += self.pill(x, 12, "NO GPS", C["muted"]) + 8
        if gstate == "up":
            sat = self.txt("SAT %d/%d" % (f.used, f.seen), 13, C["muted"])
            s.blit(sat, (x, TOP_H // 2 - sat.get_height() // 2))
            x += sat.get_width() + 18
        # position: mine when following, else the crosshair's
        if f.ok() and self.follow:
            lat, lon, tag = f.lat, f.lon, "ME"
        else:
            lon, lat = self.center_lonlat()
            tag = "X"
        pos = "%s  %s  %s" % (tag, geo.fmt_latlon(lat, lon), geo.maidenhead(lat, lon))
        t = self.txt(pos, 14, C["text"])
        s.blit(t, (x, TOP_H // 2 - t.get_height() // 2))
        # right side: speed and heading, battery, clock
        right = []
        if f.ok():
            spd = geo.fmt_speed(f.speed, self.set["units"])
            hdg = "%s %03d°" % (geo.cardinal(f.track), round(f.track) % 360) if f.track is not None else "---"
            right.append((spd + "  " + hdg, C["vfd"]))
            right.append(("ALT " + geo.fmt_alt(f.alt, self.set["units"]), C["muted"]))
        if self.battery is not None:
            right.append(("BAT %d%%" % self.battery, C["amber"] if self.battery < 20 else C["muted"]))
        right.append((time.strftime("UTC %H:%M:%S", time.gmtime()), C["vfd2"]))
        rx = W - 14
        for txt, col in reversed(right):
            t = self.txt(txt, 13, col)
            rx -= t.get_width()
            s.blit(t, (rx, TOP_H // 2 - t.get_height() // 2))
            rx -= 20
        # bottom bar
        by = H - BOT_H
        s.blit(self.bar(BOT_H), (0, by))
        pygame.draw.line(s, C["edge"], (0, by), (W, by))
        lat_ref = lat
        mpp = geo.metres_per_pixel(lat_ref, self.z)
        m, px = geo.nice_scale(mpp, self.set["units"], 150)
        sx0 = 16
        y = by + 24
        pygame.draw.line(s, C["text"], (sx0, y), (sx0 + px, y), 2)
        pygame.draw.line(s, C["text"], (sx0, y - 6), (sx0, y + 2), 2)
        pygame.draw.line(s, C["text"], (sx0 + px, y - 6), (sx0 + px, y + 2), 2)
        st = self.txt(geo.fmt_dist(m, self.set["units"]), 12, C["text"])
        s.blit(st, (sx0, by + 3))
        zt = self.txt("Z%d" % self.z, 14, C["amber"])
        s.blit(zt, (sx0 + max(px, st.get_width()) + 18, by + BOT_H // 2 - zt.get_height() // 2))
        x = sx0 + max(px, st.get_width()) + 18 + zt.get_width() + 22
        if self.follow and f.ok():
            x += self.pill(x, by + 9, "FOLLOW", C["vfd2"]) + 8
        if self.recording:
            blink = int(time.time() * 2) % 2 == 0
            x += self.pill(x, by + 9, "● REC %d" % len(self.recording.points), C["red"], filled=blink) + 8
        if self.set["tak_share"]:
            x += self.pill(x, by + 9, "TAK SHARING" if f.ok() else "TAK SHARING · NO FIX", C["magenta"], filled=True) + 8
        nt = len(self.tak.contacts)
        if self.set.get("tak_listen", True):
            x += self.pill(x, by + 9, "TAK %d" % nt, AFF_COL["friend"]) + 8
        mesh_n = {"mc": 0, "mt": 0}
        for nd in self.mesh.snapshot():
            mesh_n[nd["mesh"]] = mesh_n.get(nd["mesh"], 0) + 1
        for m_ in ("mc", "mt"):
            if m_ in self.mesh.status:
                x += self.pill(x, by + 9, "%s %d" % ("MC" if m_ == "mc" else "MT", mesh_n[m_]), MESH_COL[m_]) + 8
        # key hints
        hints = self.text_cache.get("hints")
        if hints is None:
            hints = pygame.Surface((420, BOT_H), pygame.SRCALPHA, 32)
            hx = 0
            for kind, lab in (("A", "ZOOM +"), ("B", "ZOOM −"), ("Y", "MENU"), ("d", "PAN")):
                if kind == "d":
                    L.dpad_glyph(hints, (hx + 11, BOT_H // 2), 11, axis="h")
                    hx += 26
                else:
                    L.button_glyph(hints, (hx + 11, BOT_H // 2), kind, r=11)
                    hx += 26
                t = L.text(lab, 12, C["amber"], spacing=2)
                hints.blit(t, (hx, BOT_H // 2 - t.get_height() // 2))
                hx += t.get_width() + 20
            hints = hints.subsurface((0, 0, hx, BOT_H)).copy()
            self.text_cache["hints"] = hints
        s.blit(hints, (W - hints.get_width() - 10, by))
        # attribution (ODbL)
        if self.tiles.archives:
            at = self.text_cache.get("attrib")
            if at is None:
                at = self.text_cache["attrib"] = sans(10).render("© OpenStreetMap contributors · Protomaps", True,
                                                                 (110, 130, 140))
            s.blit(at, (W - at.get_width() - 8, by - at.get_height() - 4))

    def draw_nomaps(self):
        if self.tiles.archives:
            return
        r = pygame.Rect(W // 2 - 330, H // 2 - 80, 660, 160)
        pygame.draw.rect(self.screen, C["glass"], r)
        L.panel(self.screen, r)
        lines = [("NO MAPS YET", 20, C["amber"]),
                 ("Put .pmtiles files in ~/.local/share/starfix/maps", 14, C["text"]),
                 ("tools/get-map.sh makes one for any area: see the README", 13, C["muted"]),
                 ("GPS, TAK and mesh work without a map.", 13, C["muted"])]
        y = r.top + 22
        for txt, size, col in lines:
            t = L.text(txt, size, col, bold=size >= 20, spacing=2 if size >= 20 else 0)
            self.screen.blit(t, (r.centerx - t.get_width() // 2, y))
            y += t.get_height() + 10

    def draw_overlay(self):
        ov = self.overlay
        s = self.screen
        shade = self.text_cache.get("shade")
        if shade is None:
            shade = pygame.Surface((W, H), pygame.SRCALPHA, 32)
            shade.fill((0, 0, 0, 150))
            self.text_cache["shade"] = shade
        s.blit(shade, (0, 0))
        if ov == "confirm_share":
            r = pygame.Rect(W // 2 - 360, H // 2 - 120, 720, 240)
            pygame.draw.rect(s, C["glass"], r)
            L.panel(s, r)
            y = r.top + 24
            for txt, size, col in (("SHARE MY POSITION?", 20, C["magenta"]),
                                   ("Starfix will send this computer's GPS position every %ds as %s" % (
                                       int(self.set["tak_every"]), self.set["callsign"]), 14, C["text"]),
                                   ("to TAK devices on this network (multicast %s)." % self.set["tak_sa"], 14, C["text"]),
                                   ("Anyone on the network can see it. Switch it off in the menu.", 13, C["muted"])):
                t = L.text(txt, size, col, bold=size >= 20, spacing=2 if size >= 20 else 0)
                s.blit(t, (r.centerx - t.get_width() // 2, y))
                y += t.get_height() + 12
            hx = r.centerx - 150
            L.button_glyph(s, (hx, r.bottom - 34), "A", r=12)
            s.blit(L.text("SHARE", 14, C["amber"], spacing=2), (hx + 18, r.bottom - 43))
            L.button_glyph(s, (hx + 170, r.bottom - 34), "B", r=12)
            s.blit(L.text("CANCEL", 14, C["amber"], spacing=2), (hx + 188, r.bottom - 43))
            return
        if ov == "chat":
            return self.draw_chat()
        rows = self.ov_rows()
        titles = {"menu": "STARFIX", "nearby": "NEARBY", "layers": "LAYERS", "maps": "MAPS", "settings": "SETTINGS"}
        wide = ov == "nearby"
        bw = 820 if wide else 560
        vis = 12
        r = pygame.Rect(W // 2 - bw // 2, 64, bw, 70 + vis * 40)
        pygame.draw.rect(s, C["glass"], r, border_radius=6)
        L.panel(s, r)
        s.blit(L.text(titles.get(ov, ov.upper()), 18, C["amber"], spacing=4), (r.left + 24, r.top + 18))
        if ov == "nearby":
            ref = "FROM ME" if self.here() else "FROM THE CROSSHAIR"
            t = L.text(ref, 12, C["muted"], spacing=2)
            s.blit(t, (r.right - 24 - t.get_width(), r.top + 22))
        if not rows:
            t = L.text("NOTHING YET", 15, C["muted"], spacing=2)
            s.blit(t, (r.left + 24, r.top + 70))
        sel = min(self.ov_sel, max(0, len(rows) - 1))
        top = clamp(sel - vis // 2, 0, max(0, len(rows) - vis))
        for i in range(top, min(len(rows), top + vis)):
            y = r.top + 60 + (i - top) * 40
            key, label, hint = rows[i]
            if i == sel:
                rr = pygame.Rect(r.left + 14, y, r.width - 28, 34)
                pygame.draw.rect(s, C["glass2"], rr, border_radius=4)
                pygame.draw.rect(s, C["vfd2"], rr, 1, border_radius=4)
                pygame.draw.rect(s, C["amber"], (rr.left, rr.top + 6, 4, rr.height - 12))
            col = C["text"] if i == sel else (190, 210, 214)
            if ov == "nearby":
                name, kind, dist, brg = label.split("|")
                kcol = MESH_COL.get("mc") if "MESHCORE" in kind else MESH_COL.get("mt") if "MESHTASTIC" in kind else \
                    C["amber"] if kind == "WAYPOINT" else AFF_COL.get(kind.split()[-1].lower(), C["vfd"])
                s.blit(L.fit(name, 15, col, 330), (r.left + 30, y + 8))
                s.blit(L.text(kind, 12, kcol, spacing=1), (r.left + 380, y + 11))
                t = L.text(dist, 14, C["vfd"], spacing=1)
                s.blit(t, (r.right - 150 - t.get_width(), y + 9))
                t = L.text(brg, 14, C["muted"], spacing=1)
                s.blit(t, (r.right - 30 - t.get_width(), y + 9))
            else:
                s.blit(L.fit(label, 15, col, r.width - 120), (r.left + 30, y + 8))
                if hint:
                    t = L.text(hint, 12, C["muted"], spacing=1)
                    s.blit(t, (r.right - 34 - t.get_width(), y + 10))
        if self.edit is not None:
            name, txt = self.edit
            er = pygame.Rect(r.left + 40, r.bottom - 70, r.width - 80, 44)
            pygame.draw.rect(s, (4, 10, 18), er, border_radius=4)
            pygame.draw.rect(s, C["vfd"], er, 2, border_radius=4)
            cursor = "▌" if int(time.time() * 2) % 2 == 0 else " "
            s.blit(L.text("%s: %s%s" % (name.upper(), txt, cursor), 16, C["text"]), (er.left + 12, er.top + 11))
        foot = "A SELECT   B BACK" + ("   DEL REMOVES A WAYPOINT" if ov == "nearby" else "")
        t = L.text(foot, 12, C["muted"], spacing=2)
        s.blit(t, (r.left + 24, r.bottom - 26))

    def draw_chat(self):
        s = self.screen
        r = pygame.Rect(W // 2 - 420, 64, 840, 560)
        pygame.draw.rect(s, C["glass"], r, border_radius=6)
        L.panel(s, r)
        s.blit(L.text("TAK CHAT  ·  ALL CHAT ROOMS", 18, C["amber"], spacing=3), (r.left + 24, r.top + 18))
        t = L.text("AS %s" % self.set["callsign"], 12, C["muted"], spacing=2)
        s.blit(t, (r.right - 24 - t.get_width(), r.top + 22))
        msgs = list(self.tak.chat)[-11:]
        y = r.top + 62
        if not msgs:
            s.blit(L.text("NO MESSAGES YET", 14, C["muted"], spacing=2), (r.left + 24, y))
        for t_, who, room, text, mine in msgs:
            hdr = L.text("%s  %s" % (time.strftime("%H:%M", time.localtime(t_)), who), 12,
                         C["amber"] if mine else C["vfd"], spacing=1)
            s.blit(hdr, (r.left + 24, y))
            body = L.fit(text, 15, C["text"], r.width - 60, bold=False)
            s.blit(body, (r.left + 24, y + 16))
            y += 40
        er = pygame.Rect(r.left + 20, r.bottom - 74, r.width - 40, 42)
        pygame.draw.rect(s, (4, 10, 18), er, border_radius=4)
        pygame.draw.rect(s, C["vfd"], er, 2, border_radius=4)
        cursor = "▌" if int(time.time() * 2) % 2 == 0 else " "
        s.blit(L.fit(self.chat_text + cursor, 16, C["text"], er.width - 24, bold=False), (er.left + 12, er.top + 11))
        t = L.text("TYPE A MESSAGE   ENTER SENDS   ESC BACK", 12, C["muted"], spacing=2)
        s.blit(t, (r.left + 24, r.bottom - 24))

    def draw_toast(self):
        if not self.toast:
            return
        msg = self.toast[0]
        t = L.text(msg, 15, C["text"], spacing=2)
        rr = t.get_rect(center=(W // 2, H - BOT_H - 40)).inflate(32, 16)
        pygame.draw.rect(self.screen, (8, 16, 26), rr, border_radius=8)
        pygame.draw.rect(self.screen, C["vfd2"], rr, 1, border_radius=8)
        self.screen.blit(t, t.get_rect(center=rr.center))

    def marker_rects(self):
        """Where markers sit on screen, so map labels can step out of their way."""
        pts = []
        lay = self.set["layers"]
        if lay["tak"]:
            pts += [(c["lon"], c["lat"], c["callsign"]) for c in self.tak.snapshot()]
        if lay["mesh"]:
            pts += [(n["lon"], n["lat"], n["name"]) for n in self.mesh.snapshot()]
        if lay["waypoints"]:
            pts += [(w["lon"], w["lat"], w["name"]) for w in self.store.waypoints]
        h = self.here()
        if h:
            pts.append((h[1], h[0], ""))
        out = []
        for lon, lat, name in pts:
            x, y = self.to_screen(lon, lat)
            if -300 < x < W + 30 and -30 < y < H + 30:
                tag = 24 + 8 * len(name) if name else 0      # the name box drawn to the right
                out.append(pygame.Rect(int(x) - 16, int(y) - 18, 34 + tag, 36))
        if not self.follow:
            out.append(pygame.Rect(W // 2 - 24, H // 2 - 24, 48, 48))
        return out

    def draw(self):
        complete = self.draw_map()
        if self.set["layers"]["labels"]:
            marks = self.marker_rects()
            for surf, r in self.place_labels():
                if not marks or r.collidelist(marks) < 0:
                    self.screen.blit(surf, r)
        self.draw_track()
        self.draw_waypoints()
        self.draw_mesh()
        self.draw_tak()
        self.draw_me()
        self.draw_hud()
        self.draw_nomaps()
        if self.overlay:
            self.draw_overlay()
        self.draw_toast()
        if self.canvas:
            pygame.display.get_surface().blit(self.screen, (0, 0))
        pygame.display.flip()
        if self.shot_req:
            self.shot_req = False
            self.shot_n += 1
            pygame.image.save(self.screen, os.path.join(os.environ["STARFIX_SHOT_DIR"], "shot-%02d.png" % self.shot_n))
        return complete

    # ------------------------------------------------------------------ loop
    def run(self):
        self.update_grab()
        acc, frames, mark = 0.0, 0, time.time()
        last_sec = -1
        try:
            while self.running:
                for e in pygame.event.get():
                    self.pygame_event(e)
                self.handle_queue()
                self.tick()
                if self.tiles.poll():
                    self.dirty = True
                sec = int(time.time())
                if sec != last_sec:          # the clock, blinking REC, stale contacts
                    last_sec = sec
                    self.dirty = True
                if self.overlay in ("chat",) or self.edit is not None:
                    self.dirty = True
                if self.dirty or self.shot_req:
                    t0 = time.perf_counter()
                    self.dirty = False
                    self.draw()
                    if self.perf:
                        acc += time.perf_counter() - t0
                        frames += 1
                        if time.time() - mark > 5:
                            self.log("perf: %.1f ms per frame, %d frames" % (1000 * acc / max(1, frames), frames))
                            acc, frames, mark = 0.0, 0, time.time()
                busy = self.tiles.busy() or pygame.key.get_pressed()[pygame.K_UP] or self.drag
                self.clock.tick(self.set.get("fps", 30) if busy or self.dirty else 12)
        finally:
            self.shutdown()

    def shutdown(self):
        lon, lat = self.center_lonlat()
        self.store.state["view"] = [round(lon, 6), round(lat, 6), self.z]
        self.store.state["follow"] = self.follow
        if self.recording:
            self.recording.close()
        try:
            self.store.save()
        except OSError:
            pass
        self.log("quit")
        self.tak.close()
        self.mesh.close()
        self.gps.stop = True
        self.tiles.close()
        pygame.quit()


def parse_goto(s):
    try:
        lat, lon, z = s.split(",")
        return float(lat), float(lon), int(z)
    except ValueError:
        raise argparse.ArgumentTypeError("use LAT,LON,ZOOM")


def main():
    ap = argparse.ArgumentParser(description="Starfix - an offline field map for the uConsole and other cyberdecks")
    ap.add_argument("--windowed", action="store_true", help="run in a window instead of full screen")
    ap.add_argument("--goto", type=parse_goto, metavar="LAT,LON,ZOOM", help="open the map here (and not following)")
    ap.add_argument("--gpsd", metavar="HOST:PORT", help="gpsd to read (default from settings, 127.0.0.1:2947)")
    ap.add_argument("--write-icon", metavar="PNG", help="write the app icon and exit")
    ap.add_argument("--version", action="version", version="Starfix " + VERSION)
    args = ap.parse_args()
    try:  # worker processes start in our working directory, so it must be one they can enter
        os.chdir(os.path.expanduser("~"))
    except OSError:
        os.chdir("/")
    if args.write_icon:
        pygame.image.save(make_icon(128), args.write_icon)
        return 0
    paths = S.Paths()
    lock = S.single_instance(paths)
    if lock is None:
        os.system("xdotool search --class Starfix windowactivate >/dev/null 2>&1")
        print("Starfix is already running.", file=sys.stderr)
        return 0
    App(args).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
