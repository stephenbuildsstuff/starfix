#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""A stand-in TAK network for tests: three made-up friendly units, one hostile and one neutral marker
moving around central Denver, sent as Cursor-on-Target on the SA multicast group (one unit in TAK
protocol v1 protobuf, the rest in XML), a GeoChat message now and then, and a record of what Starfix sends.

usage: fake_tak.py IFACE_IP RECORD.json
"""

import json
import math
import socket
import struct
import sys
import threading
import time

sys.path.insert(0, __import__("os").path.join(__import__("os").path.dirname(__file__), "..", "app"))
import tak as TK  # noqa: E402

SA = ("239.2.3.1", 6969)
CHAT = ("224.10.10.1", 17012)
UNITS = [  # uid, callsign, type, centre lat, lon, radius (deg), period (s), protobuf?
    ("TEST-HAWK-1", "HAWK-1", "a-f-G-U-C", 39.7420, -104.9880, 0.0030, 90, False),
    ("TEST-HAWK-2", "HAWK-2", "a-f-G-U-C", 39.7360, -104.9800, 0.0025, 120, True),
    ("TEST-MEDIC", "MEDIC", "a-f-G-U-C-I", 39.7445, -104.9760, 0.0015, 150, False),
    ("TEST-OBJ-RED", "OBJECTIVE RED", "a-h-G", 39.7480, -104.9935, 0.0, 1, False),
    ("TEST-RALLY", "RALLY POINT", "a-n-G", 39.7340, -104.9930, 0.0, 1, False),
]
CHATS = ["Radio check, how copy?", "Moving to the rally point.", "Eyes on the objective.", "All good here."]


def pb_varint(v):
    out = b""
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out += bytes([b | 0x80])
        else:
            return out + bytes([b])


def pb_field(n, wt, payload):
    key = pb_varint((n << 3) | wt)
    if wt == 2:
        return key + pb_varint(len(payload)) + payload
    return key + payload


def pli_protobuf(uid, callsign, typ, lat, lon, course, speed):
    now = int(time.time() * 1000)
    contact = pb_field(1, 2, b"*:-1:stcp") + pb_field(2, 2, callsign.encode())
    group = pb_field(1, 2, b"Cyan") + pb_field(2, 2, b"Team Member")
    track = pb_field(1, 1, struct.pack("<d", speed)) + pb_field(2, 1, struct.pack("<d", course))
    detail = pb_field(2, 2, contact) + pb_field(3, 2, group) + pb_field(7, 2, track)
    ev = (pb_field(1, 2, typ.encode()) + pb_field(5, 2, uid.encode()) + pb_field(6, 0, pb_varint(now)) +
          pb_field(7, 0, pb_varint(now)) + pb_field(8, 0, pb_varint(now + 120000)) + pb_field(9, 2, b"m-g") +
          pb_field(10, 1, struct.pack("<d", lat)) + pb_field(11, 1, struct.pack("<d", lon)) +
          pb_field(12, 1, struct.pack("<d", 1600.0)) + pb_field(13, 1, struct.pack("<d", 10.0)) +
          pb_field(14, 1, struct.pack("<d", 9999999.0)) + pb_field(15, 2, detail))
    return b"\xbf\x01\xbf" + pb_field(2, 2, ev)


def main():
    iface, record = sys.argv[1], sys.argv[2]
    out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    out.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(iface))
    out.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
    rec = {"pli_from_starfix": 0, "chat_from_starfix": [], "callsigns": []}

    def listen():
        sk = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sk.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sk.bind(("", 6969))
        sk.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, socket.inet_aton(SA[0]) + socket.inet_aton(iface))
        sk2 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sk2.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sk2.bind(("", 17012))
        sk2.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, socket.inet_aton(CHAT[0]) + socket.inet_aton(iface))
        import select
        while True:
            r, _, _ = select.select([sk, sk2], [], [], 1)
            for s in r:
                data, _ = s.recvfrom(70000)
                e = TK.parse(data)
                if not e or (e.get("uid") or "").startswith("TEST-"):
                    continue
                if e.get("type") == "a-f-G-U-C":
                    rec["pli_from_starfix"] += 1
                    if e.get("callsign") and e["callsign"] not in rec["callsigns"]:
                        rec["callsigns"].append(e["callsign"])
                elif e.get("type") == "b-t-f":
                    rec["chat_from_starfix"].append(e.get("remarks"))
                with open(record, "w") as f:
                    json.dump(rec, f)

    threading.Thread(target=listen, daemon=True).start()
    t0 = time.time()
    k = 0
    while True:
        t = time.time() - t0
        for uid, cs, typ, lat0, lon0, rad, per, pb in UNITS:
            a = 2 * math.pi * t / per
            lat, lon = lat0 + rad * math.sin(a), lon0 + rad * math.cos(a) * 1.3
            course = (math.degrees(math.atan2(-math.sin(a) * 1.3, math.cos(a))) + 360) % 360 if rad else 0.0
            speed = 2 * math.pi * rad * 111000 / per if rad else 0.0
            if pb:
                pkt = pli_protobuf(uid, cs, typ, lat, lon, course, speed)
            else:
                pkt = TK.pli_xml(uid, cs, "Cyan", "Team Member", lat, lon, 1600.0, 10.0, course, speed).replace(
                    b'type="a-f-G-U-C"', ('type="%s"' % typ).encode())
            out.sendto(pkt, SA)
        if k % 8 == 3:
            out.sendto(TK.chat_xml("TEST-HAWK-1", "HAWK-1", CHATS[(k // 8) % len(CHATS)]), CHAT)
        k += 1
        time.sleep(2)


if __name__ == "__main__":
    main()
