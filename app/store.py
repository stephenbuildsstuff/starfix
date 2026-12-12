# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Stephen Paul
"""Starfix's files: settings, state, the log, waypoints and recorded tracks.

Positions are private: the log never holds a coordinate, and the files that do (state, waypoints, tracks)
are readable only by this user.
"""

import json
import locale
import os
import tempfile
import threading
import time
import uuid
from xml.sax.saxutils import escape


class Paths:
    def __init__(self, home=None):
        home = home or os.path.expanduser("~")
        env = os.environ.get
        self.config = os.path.join(env("XDG_CONFIG_HOME") or os.path.join(home, ".config"), "starfix")
        self.state = os.path.join(env("XDG_STATE_HOME") or os.path.join(home, ".local", "state"), "starfix")
        self.data = os.path.join(env("XDG_DATA_HOME") or os.path.join(home, ".local", "share"), "starfix")
        self.cache = os.path.join(env("XDG_CACHE_HOME") or os.path.join(home, ".cache"), "starfix")
        self.tracks = os.path.join(self.data, "tracks")
        self.maps = os.path.join(self.data, "maps")
        for d in (self.config, self.state, self.data, self.tracks):
            os.makedirs(d, mode=0o700, exist_ok=True)
            os.chmod(d, 0o700)
        for d in (self.maps, self.cache):
            os.makedirs(d, mode=0o755, exist_ok=True)
        self.settings = os.path.join(self.config, "settings.json")
        self.statefile = os.path.join(self.state, "state.json")
        self.log = os.path.join(self.state, "starfix.log")
        self.lock = os.path.join(self.state, "lock")
        self.waypoints = os.path.join(self.data, "waypoints.json")

    def map_dirs(self):
        """Where .pmtiles maps are looked for: the user's folder, then system-wide ones."""
        out = [self.maps, "/usr/local/share/starfix/maps", "/usr/share/starfix/maps", "/opt/starfix/maps"]
        extra = os.environ.get("STARFIX_MAPS")
        if extra:
            out = extra.split(os.pathsep) + out
        return out


def write_private(path, text):
    """Atomic write of a file only this user can read."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp-")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_json(path, default):
    try:
        with open(path) as f:
            v = json.load(f)
        return v if isinstance(v, type(default)) else default
    except (OSError, ValueError):
        return default


class Log:
    """Events only: never a position."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()

    def __call__(self, msg):
        with self.lock:
            try:
                if os.path.exists(self.path) and os.path.getsize(self.path) > 1_000_000:
                    os.unlink(self.path)
                fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                with os.fdopen(fd, "a") as f:
                    f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
            except OSError:
                pass


def single_instance(paths):
    import fcntl

    fd = os.open(paths.lock, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except OSError:
        os.close(fd)
        return None


def default_units():
    try:
        loc = (locale.getlocale()[0] or os.environ.get("LANG") or "").lower()
    except ValueError:
        loc = (os.environ.get("LANG") or "").lower()
    return "imperial" if loc.startswith(("en_us", "en-us", "my_", "lr_")) else "metric"


class Store:
    DEFAULTS = {
        "units": None,                 # "metric" or "imperial"; None = from the locale
        "callsign": None,              # TAK callsign; None = STARFIX-xxxx
        "team": "Cyan",                # TAK team colour
        "role": "Team Member",
        "tak_share": False,            # send my position over TAK (off until switched on, with a question first)
        "tak_listen": True,            # show TAK contacts and chat from the network
        "tak_sa": "239.2.3.1:6969",    # situational awareness (positions)
        "tak_chat": "224.10.10.1:17012",
        "tak_iface": "",               # an IPv4 address of the interface to use; empty = the system's choice
        "tak_ttl": 1,
        "tak_every": 10,               # seconds between position reports while sharing
        "gpsd": "127.0.0.1:2947",
        "meshtastic_tcp": "",          # e.g. "127.0.0.1:4403" to read meshtasticd directly (it allows one client)
        "spectral_mesh": True,         # read mesh nodes from Spectral's mesh engines when they run
        "layers": {"buildings": True, "labels": True, "track": True, "waypoints": True, "tak": True, "mesh": True},
        "trackball_pan": True,
        "fps": 30,
    }

    def __init__(self, paths):
        self.p = paths
        s = read_json(paths.settings, {})
        self.settings = dict(self.DEFAULTS)
        self.settings.update({k: v for k, v in s.items() if k in self.DEFAULTS})
        lay = dict(self.DEFAULTS["layers"])
        if isinstance(s.get("layers"), dict):
            lay.update({k: bool(v) for k, v in s["layers"].items() if k in lay})
        self.settings["layers"] = lay
        if self.settings["units"] not in ("metric", "imperial"):
            self.settings["units"] = default_units()
        self.state = read_json(paths.statefile, {})
        if not self.state.get("uid"):
            self.state["uid"] = "STARFIX-" + uuid.uuid4().hex[:12].upper()
        if not self.settings["callsign"]:
            self.settings["callsign"] = "STARFIX-" + self.state["uid"][-4:]
        self.waypoints = read_json(paths.waypoints, [])

    def save(self):
        write_private(self.p.settings, json.dumps(self.settings, indent=1, sort_keys=True))
        write_private(self.p.statefile, json.dumps(self.state, indent=1, sort_keys=True))

    def save_waypoints(self):
        write_private(self.p.waypoints, json.dumps(self.waypoints, indent=1))

    def add_waypoint(self, lat, lon, name=None):
        n = 1 + max([0] + [int(w["name"][2:]) for w in self.waypoints
                           if str(w.get("name", "")).startswith("WP") and w["name"][2:].isdigit()])
        wp = {"name": name or "WP%03d" % n, "lat": round(lat, 7), "lon": round(lon, 7), "t": int(time.time())}
        self.waypoints.append(wp)
        self.save_waypoints()
        return wp

    def delete_waypoint(self, wp):
        self.waypoints = [w for w in self.waypoints if w is not wp]
        self.save_waypoints()

    def export_gpx(self, path=None):
        """All waypoints as GPX 1.1 (for other apps), next to the waypoint list."""
        path = path or os.path.join(self.p.data, "waypoints.gpx")
        rows = ['<?xml version="1.0" encoding="UTF-8"?>',
                '<gpx version="1.1" creator="Starfix" xmlns="http://www.topografix.com/GPX/1/1">']
        for w in self.waypoints:
            rows.append('  <wpt lat="%.7f" lon="%.7f"><time>%s</time><name>%s</name></wpt>' % (
                w["lat"], w["lon"], time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(w.get("t", 0))), escape(w["name"])))
        rows.append("</gpx>")
        write_private(path, "\n".join(rows) + "\n")
        return path


class TrackWriter:
    """A GPX track written as it is recorded: closed properly on stop, readable if the app dies (the
    closing tags are re-added when it is read)."""

    def __init__(self, folder):
        self.path = os.path.join(folder, time.strftime("track-%Y%m%d-%H%M%S.gpx"))
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        self.f = os.fdopen(fd, "w", buffering=1)
        self.f.write('<?xml version="1.0" encoding="UTF-8"?>\n'
                     '<gpx version="1.1" creator="Starfix" xmlns="http://www.topografix.com/GPX/1/1">\n'
                     '<trk><name>%s</name><trkseg>\n' % os.path.basename(self.path)[:-4])
        self.points = []
        self.last = None

    def add(self, lat, lon, ele, t, min_m=4.0):
        if self.last is not None:
            from geo import distance
            if distance(self.last[0], self.last[1], lat, lon) < min_m:
                return False
        self.last = (lat, lon)
        self.points.append((lat, lon))
        ele_s = "<ele>%.1f</ele>" % ele if ele is not None else ""
        self.f.write('<trkpt lat="%.7f" lon="%.7f">%s<time>%s</time></trkpt>\n' % (
            lat, lon, ele_s, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))))
        return True

    def close(self):
        try:
            self.f.write("</trkseg></trk>\n</gpx>\n")
            self.f.close()
        except (OSError, ValueError):
            pass
