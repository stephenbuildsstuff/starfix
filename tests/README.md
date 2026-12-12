# Tests

`tests/shots.sh` runs the real Starfix on a virtual 1280x720 screen against three stand-ins:

- `fake_gpsd.py`: speaks gpsd's JSON and walks a made-up route through central Denver;
- `fake_tak.py`: three friendly units, one hostile and one neutral marker, and GeoChat messages on the usual TAK
  multicast groups (one unit in TAK protocol v1, the rest in XML). It also records everything Starfix sends;
- `fake_spectral_mesh.py`: answers like Spectral's MeshCore and Meshtastic engines, with made-up nodes (one without a
  position, which must not appear).

The script presses the uConsole keypad's real key codes with xdotool (A = XF86Open, B = Cancel, Y = SunProps) and
keyboard keys. It takes 12 screenshots into `shots/` and then checks:

- the app quits cleanly and leaves no worker processes behind;
- position packets go out only while sharing is on, and stop when it is switched off;
- a chat message typed on the keyboard reaches the TAK stand-in;
- the recorded track is valid GPX, and every file Starfix writes is private (0600 in 0700 folders);
- no coordinate appears in the log.

## Setting up

You need Xvfb, xdotool and Python 3.9+ (`apt install xvfb xdotool`). Then, from the repository:

```sh
python3 -m venv venv
venv/bin/pip install pygame python-xlib pmtiles
STARFIX_MAP_DIR=maps tools/get-map.sh denver-demo -105.12 39.62 -104.80 39.84 15
STARFIX_MAP_DIR=maps tools/get-map.sh colorado-z10 -109.1 36.9 -102.0 41.1 10
tests/shots.sh                 # DEPTH=16 tests/shots.sh imitates the uConsole's 16-bit screen
```

Multicast stays on 127.0.0.1 during the tests, so nothing reaches your network. `PYTHON=/path/to/python
tests/shots.sh` uses another interpreter.
