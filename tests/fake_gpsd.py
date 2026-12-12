#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""A stand-in gpsd for tests: speaks gpsd's JSON on a TCP port and walks a made-up route through central
Denver (a public place, not anyone's home), one fix a second.

usage: fake_gpsd.py PORT [--hold] [--nofix SECONDS]
"""

import json
import math
import socket
import sys
import threading
import time

ROUTE = [(39.7392, -104.9903), (39.7392, -104.9845), (39.7430, -104.9845), (39.7465, -104.9800),
         (39.7465, -104.9740), (39.7420, -104.9740), (39.7392, -104.9790), (39.7392, -104.9903)]
SPEED = 6.0  # m/s


def dist(a, b):
    dy = (b[0] - a[0]) * 111320.0
    dx = (b[1] - a[1]) * 111320.0 * math.cos(math.radians(a[0]))
    return math.hypot(dx, dy)


def at(t):
    legs = [(a, b, dist(a, b)) for a, b in zip(ROUTE, ROUTE[1:])]
    total = sum(l[2] for l in legs)
    d = (t * SPEED) % total
    for a, b, ln in legs:
        if d <= ln:
            f = d / ln
            lat, lon = a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f
            brg = (math.degrees(math.atan2((b[1] - a[1]) * math.cos(math.radians(a[0])), b[0] - a[0])) + 360) % 360
            return lat, lon, brg
        d -= ln
    return ROUTE[0][0], ROUTE[0][1], 0.0


def serve(conn, t0, hold, nofix):
    try:
        conn.settimeout(10)
        conn.recv(4096)
        conn.sendall(b'{"class":"VERSION","release":"3.25","rev":"test","proto_major":3,"proto_minor":15}\n')
        while True:
            t = time.time() - t0
            if t < nofix:
                tpv = {"class": "TPV", "mode": 1}
            else:
                lat, lon, brg = at(0 if hold else t - nofix)
                tpv = {"class": "TPV", "mode": 3, "lat": lat, "lon": lon, "altHAE": 1609.0, "speed": 0.0 if hold else SPEED,
                       "track": brg, "eph": 6.5, "time": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())}
            sky = {"class": "SKY", "satellites": [{"PRN": i, "used": i < 9} for i in range(13)]}
            conn.sendall((json.dumps(tpv) + "\n" + json.dumps(sky) + "\n").encode())
            time.sleep(1)
    except OSError:
        pass
    finally:
        conn.close()


def main():
    port = int(sys.argv[1])
    hold = "--hold" in sys.argv
    nofix = float(sys.argv[sys.argv.index("--nofix") + 1]) if "--nofix" in sys.argv else 0.0
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", port))
    srv.listen(4)
    t0 = time.time()
    while True:
        c, _ = srv.accept()
        threading.Thread(target=serve, args=(c, t0, hold, nofix), daemon=True).start()


if __name__ == "__main__":
    main()
