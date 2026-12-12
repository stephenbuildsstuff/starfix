# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Stephen Paul
"""Small geography helpers: distances, bearings, grid locators and units."""

import math

R_EARTH = 6371008.8
CARDINALS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")


def distance(lat1, lon1, lat2, lon2):
    """Metres along the great circle."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R_EARTH * math.asin(min(1.0, math.sqrt(a)))


def bearing(lat1, lon1, lat2, lon2):
    """Degrees from north, 0-360."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def cardinal(deg):
    return CARDINALS[int((deg % 360) / 45.0 + 0.5) % 8]


def maidenhead(lat, lon, chars=6):
    """The Maidenhead grid locator hams use, e.g. DM79lr."""
    lon = max(-180.0, min(179.9999999, lon)) + 180.0
    lat = max(-90.0, min(89.9999999, lat)) + 90.0
    out = chr(ord("A") + int(lon // 20)) + chr(ord("A") + int(lat // 10))
    lon, lat = lon % 20, lat % 10
    out += str(int(lon // 2)) + str(int(lat // 1))
    if chars >= 6:
        lon, lat = lon % 2, lat % 1
        out += chr(ord("a") + int(lon / (2 / 24.0))) + chr(ord("a") + int(lat / (1 / 24.0)))
    return out


def fmt_latlon(lat, lon):
    return "%.5f°%s  %.5f°%s" % (abs(lat), "N" if lat >= 0 else "S", abs(lon), "E" if lon >= 0 else "W")


def fmt_dist(m, units):
    if units == "imperial":
        ft = m * 3.28084
        if ft < 1000:
            return "%d FT" % round(ft)
        mi = m / 1609.344
        return ("%.2f MI" % mi) if mi < 10 else ("%.1f MI" % mi) if mi < 100 else "%d MI" % round(mi)
    if m < 1000:
        return "%d M" % round(m)
    km = m / 1000.0
    return ("%.2f KM" % km) if km < 10 else ("%.1f KM" % km) if km < 100 else "%d KM" % round(km)


def fmt_speed(mps, units):
    if mps is None:
        return "--"
    if units == "imperial":
        return "%d MPH" % round(mps * 2.236936)
    return "%d KM/H" % round(mps * 3.6)


def fmt_alt(m, units):
    if m is None:
        return "--"
    return ("%d FT" % round(m * 3.28084)) if units == "imperial" else ("%d M" % round(m))


def metres_per_pixel(lat, z, tile=256):
    return math.cos(math.radians(lat)) * 2 * math.pi * 6378137.0 / (tile * (1 << z))


def nice_scale(mpp, units, max_px=140):
    """A round distance that fits in max_px, and its length in pixels."""
    unit = 0.3048 if units == "imperial" else 1.0          # feet or metres
    big = 1609.344 if units == "imperial" else 1000.0      # miles or kilometres
    best = None
    for v in (1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000):
        m = v * unit
        if units == "imperial" and v >= 1000:
            continue
        px = m / mpp
        if px <= max_px:
            best = (m, px)
    for v in (0.25, 0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000):
        m = v * big
        px = m / mpp
        if px <= max_px and (best is None or m > best[0]):
            best = (m, px)
    return best or (unit, unit / mpp)
