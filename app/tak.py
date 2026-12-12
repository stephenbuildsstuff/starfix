# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Stephen Paul
"""TAK over the local network: Cursor-on-Target positions (PLI) and GeoChat on the usual multicast groups,
as ATAK, iTAK and WinTAK use them without a server.

Listening is on by default; sending this computer's position is off until the user switches it on (the
app asks first). Packets from the network are untrusted: size-capped, no DOCTYPE, parsed without network
access. Positions never reach the log.
"""

import socket
import struct
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from xml.sax.saxutils import quoteattr, escape

MAX_PACKET = 65000
MAX_CONTACTS = 500
VERSION = "0.1"


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + ".%03dZ" % int((t % 1) * 1000)


def parse_iso(s):
    try:
        import calendar
        base, _, frac = s.rstrip("Z").partition(".")
        t = calendar.timegm(time.strptime(base, "%Y-%m-%dT%H:%M:%S"))
        return t + (float("0." + frac) if frac.isdigit() else 0.0)
    except (ValueError, AttributeError, TypeError):
        return None


def affiliation(cot_type):
    if not cot_type or not cot_type.startswith("a-"):
        return None
    return {"f": "friend", "a": "friend", "h": "hostile", "s": "hostile", "j": "hostile", "k": "hostile",
            "n": "neutral", "u": "unknown", "p": "unknown"}.get(cot_type[2:3], "unknown")


# --------------------------------------------------------------------------- building events
def pli_xml(uid, callsign, team, role, lat, lon, hae, ce, course, speed, battery=None, stale_s=120, device="uConsole"):
    now = time.time()
    hae_s = "%.1f" % hae if hae is not None else "9999999.0"
    ce_s = "%.1f" % ce if ce is not None else "9999999.0"
    det = [
        '<takv device=%s platform="Starfix" os="Linux" version="%s"/>' % (quoteattr(device), VERSION),
        '<contact callsign=%s endpoint="*:-1:stcp"/>' % quoteattr(callsign),
        '<uid Droid=%s/>' % quoteattr(callsign),
        '<__group name=%s role=%s/>' % (quoteattr(team), quoteattr(role)),
        '<precisionlocation geopointsrc="GPS" altsrc="GPS"/>',
    ]
    if course is not None or speed is not None:
        det.append('<track course="%.1f" speed="%.2f"/>' % (course or 0.0, speed or 0.0))
    if battery is not None:
        det.append('<status battery="%d"/>' % int(battery))
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<event version="2.0" uid=%s type="a-f-G-U-C" how="m-g" time="%s" start="%s" stale="%s">'
            '<point lat="%.7f" lon="%.7f" hae="%s" ce="%s" le="9999999.0"/><detail>%s</detail></event>' % (
                quoteattr(uid), iso(now), iso(now), iso(now + stale_s), lat, lon, hae_s, ce_s, "".join(det))).encode()


def chat_xml(uid, callsign, text, lat=0.0, lon=0.0, room="All Chat Rooms"):
    now = time.time()
    mid = str(uuid.uuid4())
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<event version="2.0" uid=%s type="b-t-f" how="h-g-i-g-o" time="%s" start="%s" stale="%s">'
            '<point lat="%.7f" lon="%.7f" hae="9999999.0" ce="9999999.0" le="9999999.0"/><detail>'
            '<__chat parent="RootContactGroup" groupOwner="false" chatroom=%s id=%s senderCallsign=%s>'
            '<chatgrp uid0=%s uid1=%s id=%s/></__chat>'
            '<link uid=%s type="a-f-G-U-C" relation="p-p"/>'
            '<remarks source=%s to=%s time="%s">%s</remarks>'
            '</detail></event>' % (
                quoteattr("GeoChat.%s.%s.%s" % (uid, room, mid)), iso(now), iso(now), iso(now + 86400),
                lat, lon, quoteattr(room), quoteattr(room), quoteattr(callsign),
                quoteattr(uid), quoteattr(room), quoteattr(room), quoteattr(uid),
                quoteattr("BAO.F.ATAK." + uid), quoteattr(room), iso(now), escape(text))).encode()


# --------------------------------------------------------------------------- reading events
def _pb_fields(b, i=0, end=None):
    """A protobuf message's fields: [(number, wire type, value)] (value = int, bytes, or 8/4 raw bytes)."""
    end = len(b) if end is None else end
    out = []
    while i < end:
        key, i = _uvarint(b, i)
        f, wt = key >> 3, key & 7
        if wt == 0:
            v, i = _uvarint(b, i)
        elif wt == 1:
            v, i = b[i:i + 8], i + 8
        elif wt == 2:
            n, i = _uvarint(b, i)
            v, i = b[i:i + n], i + n
        elif wt == 5:
            v, i = b[i:i + 4], i + 4
        else:
            raise ValueError("wire type")
        out.append((f, wt, v))
    return out


def _uvarint(b, i):
    r = s = 0
    while True:
        if i >= len(b):
            raise ValueError("truncated")
        v = b[i]
        i += 1
        r |= (v & 0x7F) << s
        if v < 0x80:
            return r, i
        s += 7
        if s > 63:
            raise ValueError("varint")


def _d(v):
    return struct.unpack("<d", v)[0] if isinstance(v, (bytes, bytearray)) and len(v) == 8 else None


def parse_protobuf(data):
    """TAK protocol v1 mesh packet (0xbf 0x01 0xbf + TakMessage) -> event dict."""
    msg = _pb_fields(data, 3)
    ev = None
    for f, wt, v in msg:
        if f == 2 and wt == 2:
            ev = v
    if ev is None:
        return None
    e = {"detail_xml": ""}
    for f, wt, v in _pb_fields(ev):
        if f == 1 and wt == 2:
            e["type"] = v.decode("utf-8", "replace")
        elif f == 5 and wt == 2:
            e["uid"] = v.decode("utf-8", "replace")
        elif f == 8 and wt == 0:
            e["stale"] = v / 1000.0
        elif f == 9 and wt == 2:
            e["how"] = v.decode("utf-8", "replace")
        elif f in (10, 11, 12, 13) and wt == 1:
            e[{10: "lat", 11: "lon", 12: "hae", 13: "ce"}[f]] = _d(v)
        elif f == 15 and wt == 2:
            for g, gwt, gv in _pb_fields(v):
                if g == 1 and gwt == 2:
                    e["detail_xml"] = gv.decode("utf-8", "replace")
                elif g == 2 and gwt == 2:
                    for h, hwt, hv in _pb_fields(gv):
                        if h == 2 and hwt == 2:
                            e["callsign"] = hv.decode("utf-8", "replace")
                elif g == 3 and gwt == 2:
                    for h, hwt, hv in _pb_fields(gv):
                        if hwt == 2:
                            e["team" if h == 1 else "role"] = hv.decode("utf-8", "replace")
                elif g == 5 and gwt == 2:
                    for h, hwt, hv in _pb_fields(gv):
                        if h == 1 and hwt == 0:
                            e["battery"] = hv
                elif g == 7 and gwt == 2:
                    for h, hwt, hv in _pb_fields(gv):
                        if hwt == 1:
                            e["speed" if h == 1 else "course"] = _d(hv)
    if e.get("detail_xml"):
        try:
            _detail_into(ET.fromstring("<detail>%s</detail>" % e["detail_xml"]), e)
        except ET.ParseError:
            pass
    return e


def _detail_into(det, e):
    for el in det:
        tag = el.tag
        if tag == "contact" and el.get("callsign"):
            e.setdefault("callsign", el.get("callsign"))
        elif tag == "__group":
            e.setdefault("team", el.get("name"))
            e.setdefault("role", el.get("role"))
        elif tag == "track":
            for k in ("course", "speed"):
                try:
                    e.setdefault(k, float(el.get(k)))
                except (TypeError, ValueError):
                    pass
        elif tag == "status" and el.get("battery"):
            try:
                e.setdefault("battery", int(float(el.get("battery"))))
            except ValueError:
                pass
        elif tag == "__chat":
            e["chat_from"] = el.get("senderCallsign")
            e["chat_room"] = el.get("chatroom") or el.get("id")
        elif tag == "remarks":
            e["remarks"] = (el.text or "").strip()


def parse_xml(data):
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        return None
    root = ET.fromstring(data)
    if root.tag != "event":
        return None
    e = {"uid": root.get("uid"), "type": root.get("type"), "how": root.get("how"),
         "stale": parse_iso(root.get("stale"))}
    pt = root.find("point")
    if pt is not None:
        for k in ("lat", "lon", "hae", "ce"):
            try:
                e[k] = float(pt.get(k))
            except (TypeError, ValueError):
                pass
    det = root.find("detail")
    if det is not None:
        _detail_into(det, e)
    return e


def parse(data):
    if len(data) > MAX_PACKET or not data:
        return None
    try:
        if data[:3] == b"\xbf\x01\xbf":
            return parse_protobuf(data)
        if data.lstrip()[:1] == b"<":
            return parse_xml(data)
    except (ValueError, ET.ParseError, IndexError, struct.error):
        return None
    return None


# --------------------------------------------------------------------------- the network side
def _hostport(s, default_port):
    h, _, p = s.rpartition(":")
    return h, int(p or default_port)


class Tak:
    def __init__(self, settings, uid, post, log):
        self.s = settings
        self.uid = uid
        self.post, self.log = post, log
        self.contacts = {}          # uid -> dict
        self.chat = []              # [(t, sender, room, text, mine)]
        self.lock = threading.Lock()
        self.rx = {"sa": 0, "chat": 0, "bad": 0}
        self.socks = []
        self.out = None
        self.err = None
        self.stop = False
        self.last_sent = 0.0
        self.last_pos = None
        if settings.get("tak_listen", True):
            for key, port in (("tak_sa", 6969), ("tak_chat", 17012)):
                try:
                    self.socks.append(self._listen(*_hostport(settings[key], port)))
                except OSError as exc:
                    self.err = "listen: %s" % exc.strerror
                    log("tak: cannot listen on %s (%s)" % (settings[key], exc.strerror))
            if self.socks:
                threading.Thread(target=self._run, daemon=True).start()

    def _iface(self):
        return (self.s.get("tak_iface") or "").strip() or "0.0.0.0"

    def _listen(self, group, port):
        sk = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sk.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            try:
                sk.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            except OSError:
                pass
        sk.bind(("", port))
        mreq = socket.inet_aton(group) + socket.inet_aton(self._iface())
        sk.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
        sk.settimeout(1.0)
        return sk

    def _sender(self):
        if self.out is None:
            sk = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            sk.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, max(1, min(32, int(self.s.get("tak_ttl", 1)))))
            sk.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
            if self._iface() != "0.0.0.0":
                sk.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(self._iface()))
            self.out = sk
        return self.out

    def _run(self):
        import select
        while not self.stop:
            try:
                ready, _, _ = select.select(self.socks, [], [], 1.0)
            except (OSError, ValueError):
                return
            for sk in ready:
                try:
                    data, _ = sk.recvfrom(MAX_PACKET + 1)
                except OSError:
                    continue
                self._take(data)

    def _take(self, data):
        e = parse(data)
        if not e or not e.get("uid") or e["uid"] == self.uid or e["uid"].startswith("GeoChat.%s." % self.uid):
            if e is None:
                self.rx["bad"] += 1
            return
        t = e.get("type") or ""
        now = time.time()
        if t == "b-t-f" and e.get("remarks"):
            self.rx["chat"] += 1
            with self.lock:
                self.chat.append((now, (e.get("chat_from") or e.get("callsign") or "?")[:40],
                                  (e.get("chat_room") or "All Chat Rooms")[:40], e["remarks"][:500], False))
                del self.chat[:-200]
            self.post(("tak_chat",))
            return
        aff = affiliation(t)
        is_marker = t.startswith("b-m-p")
        if (aff or is_marker) and e.get("lat") is not None and e.get("lon") is not None:
            if not (-90 <= e["lat"] <= 90 and -180 <= e["lon"] <= 180):
                return
            self.rx["sa"] += 1
            stale = e.get("stale") or now + 120
            with self.lock:
                new = e["uid"] not in self.contacts
                if new and len(self.contacts) >= MAX_CONTACTS:
                    return
                self.contacts[e["uid"]] = {
                    "uid": e["uid"], "callsign": (e.get("callsign") or e["uid"])[:40], "type": t, "aff": aff or "marker",
                    "lat": e["lat"], "lon": e["lon"], "hae": e.get("hae"), "course": e.get("course"),
                    "speed": e.get("speed"), "team": e.get("team"), "role": e.get("role"), "battery": e.get("battery"),
                    "last": now, "stale": min(stale, now + 86400)}
            if new:
                self.log("tak: new contact %s" % (e.get("callsign") or "?")[:40])
            self.post(("tak",))

    def prune(self):
        now = time.time()
        with self.lock:
            gone = [u for u, c in self.contacts.items() if c["stale"] < now - 30]
            for u in gone:
                del self.contacts[u]
        return bool(gone)

    def snapshot(self):
        with self.lock:
            return [dict(c) for c in self.contacts.values()]

    def send_pli(self, fix, battery=None):
        s = self.s
        group, port = _hostport(s["tak_sa"], 6969)
        pkt = pli_xml(self.uid, s["callsign"], s["team"], s["role"], fix.lat, fix.lon, fix.alt, fix.eph,
                      fix.track, fix.speed, battery, stale_s=max(60, int(s.get("tak_every", 10)) * 6))
        self._sender().sendto(pkt, (group, port))
        self.last_sent = time.time()
        self.last_pos = (fix.lat, fix.lon)

    def send_chat(self, text, fix=None):
        group, port = _hostport(self.s["tak_chat"], 17012)
        lat, lon = (fix.lat, fix.lon) if fix is not None and fix.ok() and self.s.get("tak_share") else (0.0, 0.0)
        self._sender().sendto(chat_xml(self.uid, self.s["callsign"], text[:500], lat, lon), (group, port))
        with self.lock:
            self.chat.append((time.time(), self.s["callsign"], "All Chat Rooms", text[:500], True))
            del self.chat[:-200]

    def close(self):
        self.stop = True
        for sk in self.socks + ([self.out] if self.out else []):
            try:
                sk.close()
            except OSError:
                pass
