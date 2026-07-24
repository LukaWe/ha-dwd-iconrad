# ICON-D2-RUC decoder sidecar

A tiny HTTP service that fetches hourly **ICON-D2-RUC** from DWD Open Data, decodes its
CCSDS/AEC-compressed native-grid GRIB2 with the proven **libaec** (via `imagecodecs`), and
serves the values at the grid point nearest a requested lat/lon as JSON — plus a rendered
RUC map as PNG. It exists because Home Assistant's Alpine container cannot build libaec; this
image can.

Part of the [DWD ICON-D2 integration](../README.md). Only needed when `ruc_mode` is set to
`sidecar`.

**Languages:** [English](#english) · [Deutsch](#deutsch)

---

<a name="english"></a>

## English

### When to use it

The integration also ships a builtin pure-Python CCSDS decoder (`ruc_mode: builtin`) that
produces identical values without any extra container. The sidecar remains the right choice
when the decoding CPU cost should stay off the Home Assistant host — libaec decodes a field in
milliseconds where pure Python needs seconds — or on very weak hardware. Both modes create the
same entities with the same IDs, so switching between them is a one-line options change.

### Why a separate container

RUC uses CCSDS compression on the native icosahedral grid, which needs the compiled libaec
library. Home Assistant's container is Alpine (musl) with no compiler, so libaec cannot be
built there. This image is `python:3.12-slim` (glibc), where `imagecodecs` installs instantly
from a prebuilt wheel. Because it is its own image, it **survives container/pod rebuilds**
automatically — there is no manual `pip install` to redo.

### API

```
GET /?lat=51.1657&lon=10.4515                                            # point values (JSON)
GET /map?lat=51.1657&lon=10.4515&layer=sigwx&hour=auto&area=Mittel&name=MyPlace   # PNG
GET /health                                                             # {"status": "ok"}
```

`/map` renders the RUC map (native grid resampled onto an OpenStreetMap base) and returns a
PNG. Parameters:

- `layer` — `sigwx` | `precip` | `temp` | `clouds` | `wind`
- `hour` — `auto` (nearest to now) or `0`…`27`
- `area` — `Nah` | `Mittel` | `Weit` (near / medium / wide)
- `name` — marker label drawn at the location

The Home Assistant integration drives these from its RUC-map selects, slider and switch.

The point endpoint responds:

```json
{
  "values": {"T_2M": 23.6, "TD_2M": 17.1, "RELHUM_2M": 66.7, "PMSL": 1018.8,
             "CLCT": 91.2, "TOT_PREC": 0.0, "U_10M": -2.1, "V_10M": 0.4,
             "VMAX_10M": 11.0, "WW": 3.0},
  "run": "2026-07-15T09:00:00+00:00", "forecast_hour": 1,
  "valid_time": "2026-07-15T10:00:00+00:00",
  "grid_lat": 51.1663, "grid_lon": 10.4498, "grid_distance_km": 1.2,
  "decode_seconds": 2.4
}
```

Temperatures are °C, pressure hPa, winds km/h, `WW` is the WMO significant-weather code.
`decode_seconds` reports how long that request spent decoding (0 when everything was already
cached). Decoded fields are cached per model run, so the first request each hour takes a
couple of seconds and the rest are instant — any number of locations reuse the same decode,
and the point and map endpoints share the cache.

### Deploy (Dockge / docker-compose)

This folder can run as its own stack, or the `ruc-decoder` service can be dropped into an
existing Home Assistant stack.

```bash
docker compose up -d --build     # from this sidecar/ folder
```

Alternatively paste `compose.yaml` into Dockge and deploy. The service listens on port
**8092**.

- If the sidecar runs in the **same Docker network** as Home Assistant, HA reaches it at
  `http://ruc-decoder:8092` (the default).
- Otherwise use `http://<host-ip>:8092`.

Then in Home Assistant: set **`ruc_mode`** to **`sidecar`** in the integration's options and
point the sidecar URL at this service. The `RUC …` sensors and the RUC map start updating
hourly.

Test it directly:

```bash
curl "http://localhost:8092/?lat=51.1657&lon=10.4515"
```

### Configuration (environment variables)

| Variable | Meaning | Default |
| --- | --- | --- |
| `RUC_PORT` | Listen port | `8092` |
| `RUC_BASE_URL` | Override the DWD base URL | the public open-data path |
| `TZ` | Local timezone for the map's "… Uhr" labels | `Europe/Berlin` |
| `RUC_TILE_DIR` | Where OpenStreetMap tiles are cached | `/tmp/ruc_tiles` |

`TZ` is set in the `Dockerfile` and `compose.yaml`; it should match the Home Assistant host so
the map timestamps line up with the ICON-D2 map. The tile cache keeps repeated map renders
from re-fetching the same OpenStreetMap tiles.

---

<a name="deutsch"></a>

## Deutsch

Ein kleiner HTTP-Dienst, der stündliches **ICON-D2-RUC** von DWD Open Data lädt, das
CCSDS/AEC-komprimierte GRIB2 auf dem nativen Gitter mit dem bewährten **libaec** (über
`imagecodecs`) dekodiert und die Werte am Gitterpunkt nächst einer angefragten Lat/Lon als
JSON liefert — dazu eine gerenderte RUC-Karte als PNG. Der Dienst existiert, weil sich libaec
im Alpine-Container von Home Assistant nicht bauen lässt; in diesem Image geht es.

Teil der [DWD-ICON-D2-Integration](../README.md). Nur nötig, wenn `ruc_mode` auf `sidecar`
steht.

### Wann es sinnvoll ist

Die Integration bringt auch einen eingebauten Pure-Python-CCSDS-Decoder mit
(`ruc_mode: builtin`), der ohne Zusatz-Container identische Werte erzeugt. Das Sidecar bleibt
die richtige Wahl, wenn die Dekodier-CPU-Last vom Home-Assistant-Host fernbleiben soll —
libaec dekodiert ein Feld in Millisekunden, reines Python braucht Sekunden — oder auf sehr
schwacher Hardware. Beide Modi erzeugen dieselben Entitäten mit denselben IDs, ein Wechsel ist
also eine einzeilige Options-Änderung.

### Warum ein eigener Container

RUC nutzt CCSDS-Kompression auf dem nativen ikosaedrischen Gitter, was die kompilierte
Bibliothek libaec voraussetzt. Der Home-Assistant-Container ist Alpine (musl) ohne Compiler,
libaec lässt sich dort nicht bauen. Dieses Image basiert auf `python:3.12-slim` (glibc), wo
sich `imagecodecs` sofort aus einem vorgefertigten Wheel installiert. Da es ein eigenes Image
ist, **übersteht es Container-/Pod-Neubauten** automatisch — kein manuelles `pip install` muss
wiederholt werden.

### API

```
GET /?lat=51.1657&lon=10.4515                                            # Punktwerte (JSON)
GET /map?lat=51.1657&lon=10.4515&layer=sigwx&hour=auto&area=Mittel&name=MyPlace   # PNG
GET /health                                                             # {"status": "ok"}
```

`/map` rendert die RUC-Karte (natives Gitter auf eine OpenStreetMap-Grundkarte resampelt) und
liefert ein PNG. Parameter:

- `layer` — `sigwx` | `precip` | `temp` | `clouds` | `wind`
- `hour` — `auto` (am nächsten zu jetzt) oder `0`…`27`
- `area` — `Nah` | `Mittel` | `Weit`
- `name` — Markierungs-Beschriftung am Ort

Die Home-Assistant-Integration steuert diese Werte über ihre RUC-Karten-Auswahlfelder, den
Schieberegler und den Schalter.

Der Punkt-Endpunkt antwortet:

```json
{
  "values": {"T_2M": 23.6, "TD_2M": 17.1, "RELHUM_2M": 66.7, "PMSL": 1018.8,
             "CLCT": 91.2, "TOT_PREC": 0.0, "U_10M": -2.1, "V_10M": 0.4,
             "VMAX_10M": 11.0, "WW": 3.0},
  "run": "2026-07-15T09:00:00+00:00", "forecast_hour": 1,
  "valid_time": "2026-07-15T10:00:00+00:00",
  "grid_lat": 51.1663, "grid_lon": 10.4498, "grid_distance_km": 1.2,
  "decode_seconds": 2.4
}
```

Temperaturen in °C, Druck in hPa, Wind in km/h, `WW` ist der WMO-Code für signifikantes
Wetter. `decode_seconds` gibt an, wie lange die Anfrage mit Dekodieren verbracht hat (0, wenn
bereits alles im Cache lag). Dekodierte Felder werden pro Modelllauf zwischengespeichert, die
erste Anfrage je Stunde dauert also ein paar Sekunden und der Rest ist sofort da — beliebig
viele Orte nutzen dieselbe Dekodierung wieder, und Punkt- und Karten-Endpunkt teilen sich den
Cache.

### Bereitstellen (Dockge / docker-compose)

Dieser Ordner läuft als eigener Stack, oder der Dienst `ruc-decoder` wird in einen bestehenden
Home-Assistant-Stack aufgenommen.

```bash
docker compose up -d --build     # aus diesem sidecar/-Ordner
```

Alternativ `compose.yaml` in Dockge einfügen und bereitstellen. Der Dienst lauscht auf Port
**8092**.

- Läuft das Sidecar im **selben Docker-Netzwerk** wie Home Assistant, erreicht HA es unter
  `http://ruc-decoder:8092` (die Vorgabe).
- Andernfalls `http://<host-ip>:8092` verwenden.

Dann in Home Assistant: in den Optionen der Integration **`ruc_mode`** auf **`sidecar`** setzen
und die Sidecar-URL auf diesen Dienst zeigen lassen. Die `RUC …`-Sensoren und die RUC-Karte
beginnen dann, sich stündlich zu aktualisieren.

Direkt testen:

```bash
curl "http://localhost:8092/?lat=51.1657&lon=10.4515"
```

### Konfiguration (Umgebungsvariablen)

| Variable | Bedeutung | Vorgabe |
| --- | --- | --- |
| `RUC_PORT` | Lausch-Port | `8092` |
| `RUC_BASE_URL` | DWD-Basis-URL überschreiben | der öffentliche Open-Data-Pfad |
| `TZ` | Lokale Zeitzone für die „… Uhr"-Beschriftungen der Karte | `Europe/Berlin` |
| `RUC_TILE_DIR` | Wo OpenStreetMap-Kartenteile zwischengespeichert werden | `/tmp/ruc_tiles` |

`TZ` ist im `Dockerfile` und in `compose.yaml` gesetzt und sollte zum Home-Assistant-Host
passen, damit die Zeitstempel der Karte mit der ICON-D2-Karte übereinstimmen. Der
Kartenteil-Cache verhindert, dass wiederholte Karten-Renderings dieselben OpenStreetMap-Kartenteile
erneut laden.
