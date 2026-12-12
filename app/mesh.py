# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Stephen Paul
"""Mesh radio nodes with a position, for the map. Read only: Starfix never transmits on the mesh.

Two sources:
* Spectral's mesh engines, when Spectral's radio app runs on this computer: MeshCore and Meshtastic node
  lists over their UNIX sockets ($XDG_RUNTIME_DIR/digi-radio/mesh-mc.sock and mesh-mt.sock).
* meshtasticd's TCP API, only when the user sets "meshtastic_tcp" (it allows a single client, so Starfix
  does not take it by default).
"""

import json
import os
import socket
import threading
import time

MESH_NAMES = {"mc": "MeshCore", "mt": "Meshtastic"}


def _ask_socket(path, req, timeout=3.0):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(path)
        s.sendall((json.dumps(req) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n") and len(buf) < 4 << 20:
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
    return json.loads(buf.decode("utf-8", "replace"))


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


class Mesh:
    def __init__(self, settings, post, log):
        self.s, self.post, self.log = settings, post, log
        self.nodes = {}                 # id -> node dict
        self.status = {}                # "mc"/"mt" -> "up" | "off" | text
        self.lock = threading.Lock()
        self.stop = False
        self.mt_iface = None
        threading.Thread(target=self._run, daemon=True).start()

    def _sockets(self):
        rt = os.environ.get("XDG_RUNTIME_DIR") or "/run/user/%d" % os.getuid()
        d = os.environ.get("STARFIX_SPECTRAL_SOCKETS") or os.path.join(rt, "digi-radio")
        return {"mc": os.path.join(d, "mesh-mc.sock"), "mt": os.path.join(d, "mesh-mt.sock")}

    def _run(self):
        while not self.stop:
            seen = {}
            if self.s.get("spectral_mesh", True):
                for mesh, path in self._sockets().items():
                    if not os.path.exists(path):
                        self.status.pop(mesh, None)
                        continue
                    try:
                        r = _ask_socket(path, {"op": "nodes"})
                        if not r.get("ok"):
                            raise ValueError(r.get("err") or "refused")
                        for n in r.get("nodes") or []:
                            node = self._norm(n, mesh)
                            if node:
                                seen[node["id"]] = node
                        self.status[mesh] = "up"
                    except (OSError, ValueError) as exc:
                        self.status[mesh] = "error"
                        self.log("mesh: %s engine: %s" % (MESH_NAMES[mesh], exc.__class__.__name__))
            tcp = (self.s.get("meshtastic_tcp") or "").strip()
            if tcp:
                seen.update(self._meshtastic_tcp(tcp))
            with self.lock:
                changed = set(seen) != set(self.nodes) or any(
                    (seen[k]["lat"], seen[k]["lon"], seen[k]["last"]) != (self.nodes[k]["lat"], self.nodes[k]["lon"],
                                                                          self.nodes[k]["last"]) for k in seen)
                self.nodes = seen
            if changed:
                self.post(("mesh",))
            for _ in range(20):
                if self.stop:
                    return
                time.sleep(1)

    def _norm(self, n, mesh):
        lat, lon = _num(n.get("lat")), _num(n.get("lon"))
        if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return None
        return {"id": str(n.get("id") or "")[:64] or "%s:%s" % (mesh, n.get("name")), "mesh": mesh,
                "name": str(n.get("name") or n.get("short") or "?")[:40], "lat": lat, "lon": lon,
                "last": _num(n.get("last")), "snr": _num(n.get("snr")), "hops": _num(n.get("hops")),
                "kind": str(n.get("kind") or "")[:20]}

    def _meshtastic_tcp(self, addr):
        out = {}
        host, _, port = addr.rpartition(":")
        try:
            if self.mt_iface is None:
                import meshtastic.tcp_interface as ti  # optional: pip install meshtastic
                self.mt_iface = ti.TCPInterface(hostname=host or "127.0.0.1", portNumber=int(port or 4403))
                self.log("mesh: reading meshtasticd at %s" % addr)
            for nid, n in (self.mt_iface.nodes or {}).items():
                pos = n.get("position") or {}
                user = n.get("user") or {}
                node = self._norm({"id": "mt:" + str(nid), "name": user.get("longName") or user.get("shortName") or nid,
                                   "lat": pos.get("latitude"), "lon": pos.get("longitude"), "last": n.get("lastHeard"),
                                   "snr": n.get("snr"), "hops": n.get("hopsAway"), "kind": user.get("role")}, "mt")
                if node:
                    out[node["id"]] = node
            self.status["mt"] = "up"
        except ImportError:
            self.status["mt"] = "no library"
        except Exception as exc:  # noqa: BLE001 - a radio library can raise anything; keep the map going
            self.status["mt"] = "error"
            self.log("mesh: meshtasticd: %s" % exc.__class__.__name__)
            try:
                if self.mt_iface:
                    self.mt_iface.close()
            except Exception:  # noqa: BLE001
                pass
            self.mt_iface = None
        return out

    def snapshot(self):
        with self.lock:
            return [dict(n) for n in self.nodes.values()]

    def close(self):
        self.stop = True
        try:
            if self.mt_iface:
                self.mt_iface.close()
        except Exception:  # noqa: BLE001
            pass
