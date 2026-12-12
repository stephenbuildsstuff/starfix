# Third-party software and data

Starfix's own code is GPL-3.0-or-later. It uses the following. None of it is copied into this repository.

| What | Licence | How Starfix gets it |
|---|---|---|
| Map data: [OpenStreetMap](https://www.openstreetmap.org/copyright) via the [Protomaps](https://protomaps.com) basemap build | ODbL (© OpenStreetMap contributors; shown on the map) | `tools/get-map.sh` cuts an area from the newest build into your own folder |
| [go-pmtiles](https://github.com/protomaps/go-pmtiles) (the `pmtiles extract` tool) | BSD-3-Clause | `tools/get-map.sh` downloads release v1.31.2 once and checks its sha256 |
| [pmtiles](https://pypi.org/project/pmtiles/) (Python reader) | BSD-3-Clause | pip, into Starfix's venv (`requirements.txt`) |
| [pygame](https://www.pygame.org) | LGPL-2.1 | apt (`python3-pygame`), or pip if the system has none |
| [python-xlib](https://github.com/python-xlib/python-xlib) | LGPL-2.1-or-later | pip (`requirements.txt`) |
| DejaVu Sans and Sans Mono | DejaVu Fonts licence (free, based on the Bitstream Vera licence) | apt (`fonts-dejavu-core`); read from the system |
| [gpsd](https://gpsd.io) | BSD-2-Clause | your system; Starfix reads it over its socket |

Optional: the [meshtastic](https://pypi.org/project/meshtastic/) Python library, only if you set Starfix to read
meshtasticd directly.

Starfix decodes Mapbox Vector Tiles and TAK protocol v1 messages with its own small decoders. It uses no code from
those projects.
