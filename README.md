# Starfix

An offline field map for the ClockworkPi uConsole and other Linux cyberdecks. One D-pad screen shows offline
OpenStreetMap maps, your GPS position, tracks and waypoints, a TAK team on your network and mesh radio nodes. It
needs no phone and no internet.

![Starfix following its GPS fix through central Denver: a neon street map, friendly TAK units, a hostile marker, mesh nodes and a recording track](docs/images/following.png)

Starfix reads vector maps that you cut for any area from the free Protomaps planet build. It draws them in a night
style made for a small screen. It shows where you are, and where your TAK team and mesh nodes are, with distance and
bearing to each. It records tracks and waypoints to GPX, and it chats with ATAK, iTAK and WinTAK users on the same
network. It was made for the uConsole's 1280x720 screen, keypad and trackball, and it runs on any Linux desktop with
X11.

## Screenshots

| Street level | Nearby: distance and bearing to everything |
|---|---|
| ![Zoomed in to street level, following the GPS position](docs/images/street.png) | ![The Nearby list: waypoints, TAK contacts and mesh nodes sorted by distance, with bearings](docs/images/nearby.png) |
| **TAK chat with ATAK users** | **It asks before sharing your position** |
| ![GeoChat messages from TAK users and a message typed on the uConsole keyboard](docs/images/chat.png) | ![A confirmation dialog explaining who will see your position before sharing starts](docs/images/share.png) |

These screenshots are a real offline map of Denver. The GPS fix, the TAK team and the mesh nodes come from the test
stand-ins in `tests/`.

## What it does

- **Offline maps.** It uses [Protomaps](https://protomaps.com) vector tiles (OpenStreetMap data) in `.pmtiles` files.
  Starfix draws them itself, so zooming stays sharp, and it magnifies them past street level. Nothing is fetched while
  you use it.
- **GPS through gpsd.** The top bar shows:
  - the fix and satellites;
  - latitude and longitude, and the Maidenhead grid square;
  - speed, heading and altitude;
  - battery and UTC time.
- **Tracks and waypoints.** It records your track as a GPX file and marks waypoints at your position or at the
  crosshair. Waypoints export to GPX for other apps.
- **TAK.** It shows friendly, hostile, neutral and unknown contacts, and markers, from TAK devices on your network
  (Cursor-on-Target over the usual multicast groups, XML or TAK protocol v1). You can read and send GeoChat.
  **Sharing your own position is off until you switch it on, and it asks first.**
- **Mesh nodes.** It shows MeshCore and Meshtastic nodes that broadcast a position:
  - from [Spectral](https://github.com/stephenbuildsstuff/spectral)'s mesh engines when they run;
  - or straight from meshtasticd if you set that up.
  Starfix never transmits on the mesh.
- **Nearby.** One list of everything around you, sorted by distance, with bearings. Choosing an entry flies the map
  there.

## What you need

- Linux with X11 and Python 3.9 or newer. On the uConsole, the stock Kali image works.
- A GPS that gpsd reads, for your position. The map works without one.
- Optional: a TAK device on the same network, or Spectral for mesh nodes.

## Install

```sh
git clone https://github.com/stephenbuildsstuff/starfix
cd starfix
sudo ./install.sh
```

The installer:

1. installs pygame and the DejaVu fonts from apt, after apt shows you its plan;
2. copies Starfix into `/opt/starfix`;
3. makes a Python environment that adds the `pmtiles` reader and `python-xlib`;
4. adds the `starfix` and `starfix-get-map` commands and a menu entry.

To update, run `git pull` and then `sudo ./install.sh` again. To remove it, run `sudo ./install.sh --uninstall`.

## Get a map

`starfix-get-map` (`tools/get-map.sh`) cuts an area out of the newest Protomaps planet build. It downloads only the
tiles inside the area, and it fetches its cutting tool, go-pmtiles, once (checked against a pinned hash). Run it as
yourself, not root:

```sh
starfix-get-map --around 39.74 -104.99 40 denver          # 40 km around a point, street level
starfix-get-map colorado -109.1 36.9 -102.0 41.1 10       # a box, zoomed out to level 10
starfix-get-map --world                                   # the whole world, zoom 0-6
```

Maps go into `~/.local/share/starfix/maps`, and Starfix uses every `.pmtiles` file there, the most detailed first. A
city at street level is tens of megabytes. Each extra zoom level roughly doubles the size.

## Use

| uConsole | Keyboard | What it does |
|---|---|---|
| D-pad, trackball | arrows | pan |
| A | Enter, + | zoom in |
| B | Esc, − | zoom out |
| Y | Tab | menu |
| | F | follow my position |
| | W | mark a waypoint |
| | T | start or stop recording a track |
| | N | nearby list |
| | C | TAK chat |
| | Q | quit |

The menu (Y) has center on me, mark waypoint, record track, nearby, TAK chat, share my position, layers, maps,
settings (callsign, TAK team, units, trackball) and quit. `starfix --windowed` opens it in a window.

## Privacy

- **Your position stays on your computer until you share it.** Sharing is off by default. Switching it on shows who
  will see it, and while it is on a pink TAK SHARING light stays at the bottom of the screen.
- **The log never contains a position.** The files that do (state, waypoints, tracks) can only be read by you.
- **Network input is untrusted.** Packets from the network are size-limited and parsed without network access.
  XML with a DOCTYPE or entities is dropped.

## Tests

`tests/README.md` explains how to run them. Stand-ins for gpsd, a TAK network and Spectral's mesh engines feed a real
Starfix on a virtual screen. A script drives it with the uConsole keypad's key codes and takes screenshots. It
checks that position sharing stops when switched off, that chat reaches TAK users, that tracks are valid GPX, that
file permissions are private, and that no coordinate ever reaches the log.

## Licence and credits

Starfix is GPL-3.0-or-later (see `LICENSE`). Map data is © OpenStreetMap contributors under the ODbL, via
[Protomaps](https://protomaps.com). `THIRD_PARTY.md` lists the libraries and tools it uses.
