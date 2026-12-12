# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Stephen Paul
"""The GPS, through gpsd's JSON stream (localhost only by default). Keeps the latest fix in memory; never
logs it."""

import json
import socket
import threading
import time


class Fix:
    __slots__ = ("mode", "lat", "lon", "alt", "speed", "track", "eph", "time", "used", "seen", "at")

    def __init__(self):
        self.mode = 0          # 0/1 no fix, 2 = 2D, 3 = 3D
        self.lat = self.lon = self.alt = self.speed = self.track = self.eph = None
        self.time = None
        self.used = self.seen = 0
        self.at = 0.0          # when this computer got it

    def ok(self):
        return self.mode >= 2 and self.lat is not None and self.lon is not None and time.time() - self.at < 10


class GPS:
    def __init__(self, addr, post, log):
        host, _, port = addr.rpartition(":")
        self.host, self.port = host or "127.0.0.1", int(port or 2947)
        self.post, self.log = post, log
        self.fix = Fix()
        self.state = "connecting"      # connecting | up | none
        self.lock = threading.Lock()
        self.stop = False
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        logged_down = False
        while not self.stop:
            try:
                with socket.create_connection((self.host, self.port), timeout=5) as s:
                    s.settimeout(30)
                    s.sendall(b'?WATCH={"enable":true,"json":true};\n')
                    self.state = "up"
                    self.log("gps: gpsd %s" % ("answers again" if logged_down else "connected"))
                    logged_down = False
                    buf = b""
                    while not self.stop:
                        try:
                            chunk = s.recv(65536)
                        except socket.timeout:
                            continue          # gpsd is quiet while no receiver reports: keep waiting
                        if not chunk:
                            break
                        buf += chunk
                        while b"\n" in buf:
                            line, buf = buf.split(b"\n", 1)
                            self._line(line)
                        if len(buf) > 1 << 20:
                            buf = b""
            except OSError:
                pass
            if not logged_down:
                self.log("gps: no gpsd at %s:%d (trying again every 5 s)" % (self.host, self.port))
                logged_down = True
            self.state = "none"
            time.sleep(5)

    def _line(self, line):
        try:
            m = json.loads(line)
        except ValueError:
            return
        cls = m.get("class")
        if cls == "TPV":
            with self.lock:
                f = Fix()
                old = self.fix
                f.mode = int(m.get("mode") or 0)
                f.lat, f.lon = m.get("lat"), m.get("lon")
                f.alt = m.get("altHAE", m.get("altMSL", m.get("alt")))
                f.speed, f.track, f.time = m.get("speed"), m.get("track"), m.get("time")
                f.eph = m.get("eph") or (max(m.get("epx") or 0, m.get("epy") or 0) or None)
                f.used, f.seen = old.used, old.seen
                f.at = time.time()
                had = old.ok()
                self.fix = f
            if f.ok() != had:
                self.log("gps: %s" % ("fix (%dD)" % f.mode if f.ok() else "fix lost"))
            self.post(("gps",))
        elif cls == "SKY":
            sats = m.get("satellites")
            with self.lock:
                if isinstance(sats, list):
                    self.fix.seen = len(sats)
                    self.fix.used = sum(1 for s in sats if s.get("used"))
                else:
                    self.fix.seen = int(m.get("nSat") or self.fix.seen)
                    self.fix.used = int(m.get("uSat") or self.fix.used)
