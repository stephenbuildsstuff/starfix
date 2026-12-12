#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""A stand-in for Spectral's two mesh engines, for tests: answers {"op": "nodes"} on mesh-mc.sock and
mesh-mt.sock in DIR with made-up nodes around central Denver (one without a position, which must not show).

usage: fake_spectral_mesh.py DIR
"""

import json
import os
import socketserver
import sys
import threading
import time

NODES = {
    "mc": [{"id": "mc:aa01", "name": "Capitol Hill Rptr", "kind": "repeater", "lat": 39.7395, "lon": -104.9770, "hops": 0},
           {"id": "mc:aa02", "name": "LoDo Node", "kind": "companion", "lat": 39.7530, "lon": -104.9990, "hops": 1},
           {"id": "mc:aa03", "name": "No Position", "kind": "companion", "lat": None, "lon": None, "hops": 2}],
    "mt": [{"id": "mt:!a1b2c3d4", "name": "Cheesman Base", "kind": "client", "lat": 39.7330, "lon": -104.9670, "hops": 0},
           {"id": "mt:!a1b2c3d5", "name": "Union Stn", "kind": "router", "lat": 39.7530, "lon": -105.0000, "hops": 2}],
}


def serve(mesh, path):
    class H(socketserver.StreamRequestHandler):
        def handle(self):
            req = json.loads(self.rfile.readline(65536))
            if req.get("op") == "nodes":
                now = time.time()
                out = {"ok": True, "nodes": [dict(n, mesh=mesh, last=now - 60, snr=7.5) for n in NODES[mesh]]}
            else:
                out = {"ok": False, "err": "unknown op"}
            self.wfile.write((json.dumps(out) + "\n").encode())

    try:
        os.unlink(path)
    except OSError:
        pass
    srv = socketserver.ThreadingUnixStreamServer(path, H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()


def main():
    d = sys.argv[1]
    os.makedirs(d, exist_ok=True)
    serve("mc", os.path.join(d, "mesh-mc.sock"))
    serve("mt", os.path.join(d, "mesh-mt.sock"))
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()
