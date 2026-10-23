# DWD ICON-D2 for Home Assistant

[![HACS: custom repository](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/docs/faq/custom_repositories)
[![Add repository to HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=LukaWe&repository=ha-dwd-iconrad&category=integration)

Local, high-resolution weather for any point in Germany and the surrounding
countries, taken straight from the **Deutscher Wetterdienst (DWD) ICON-D2**
model — DWD's 2.2 km short-range model. A location is configured by name and
coordinates, and the integration provides a weather entity, a set of sensors,
and up to five rendered maps: the ICON-D2 model chart, the hourly ICON-D2-RUC
chart, a live rain radar, a convective-cell (thunderstorm) nowcast, and an
optional combined view that draws the storm cells over the rain radar. The
underlying DWD open-data files are read directly and every map is rendered
locally.

**Languages:** [English](#english) · [Deutsch](#deutsch)

---

## Example maps · Beispielkarten

<table>
  <tr>
    <td width="50%" align="center"><strong>ICON-D2 model map · Modellkarte</strong><br>
      <img src="docs/images/icon-d2-map.png" alt="ICON-D2 model map" width="100%"></td>
    <td width="50%" align="center"><strong>ICON-D2-RUC map · RUC-Karte</strong><br>
      <img src="docs/images/ruc-map.png" alt="ICON-D2-RUC hourly map" width="100%"></td>
  </tr>
  <tr>
    <td width="50%" align="center"><strong>Rain radar nowcast · Regenradar</strong><br>
      <img src="docs/images/radar-nowcast.png" alt="RADOLAN RV rain radar nowcast" width="100%"></td>
    <td width="50%" align="center"><strong>KONRAD3D storm cells · Gewitterzellen</strong><br>
      <img src="docs/images/konrad-storm-cells.png" alt="KONRAD3D convective storm cells" width="100%"></td>
  </tr>
  <tr>
    <td colspan="2" align="center"><strong>Combined: rain radar + storm cells · Kombikarte</strong><br>
      <img src="docs/images/radar-plus-konrad.png" alt="Rain radar with KONRAD3D storm cells overlaid" width="50%"></td>
  </tr>
</table>

---

<a name="english"></a>

## English

### What it does

Five data paths are combined. Only the first is mandatory; the other four are
optional and can be enabled independently.

1. **Open-Meteo (`dwd_icon_d2`)** — clean JSON, no API key. Powers the
   `weather` entity (current conditions plus a daily and hourly forecast) and a
   set of current-value sensors. Polled every 20 minutes.
2. **DWD Open Data, raw GRIB2** — the ICON-D2 GRIB2 files are downloaded and the
   nearest grid point is decoded in pure Python, with no `eccodes`, `cfgrib` or
   other native libraries. The result is the genuine model value at the grid
   point plus a readable "significant weather" category derived from the DWD WW
   code. This path also renders the **ICON-D2 model map** locally.
3. **ICON-D2-RUC (hourly rapid update)** — DWD's hourly rapid-update run, out to
   +27 h. It is published on the native icosahedral grid with CCSDS/AEC
   compression. Two interchangeable decoders are available: a small **sidecar
   container** (compiled libaec) or a **builtin pure-Python decoder** that runs
   inside Home Assistant with no extra container — see
   [Choosing a RUC mode](#choosing-a-ruc-mode). Either way this adds hourly
   point sensors and an hourly **RUC map**.
4. **RADOLAN RV radar nowcast** — a 1 km precipitation nowcast, refreshed every
   5 minutes and reaching +2 h in 5-minute steps. It ships as ODIM_H5 (HDF5)
   and is decoded in-process by a small bundled pure-Python HDF5 reader (plus the
   `numpy`/`Pillow` that Home Assistant already bundles), so neither a sidecar
   nor an extra package is required. Adds a live **radar map** and three
   nowcast sensors.
5. **KONRAD3D convective-cell nowcast** — DWD's object-based thunderstorm-cell
   detection and tracking, refreshed every 5 minutes. Each detected cell carries
   a severity, hail, gust and mesocyclone flags, its motion and a forecast track
   out to +60 minutes. It ships as plain XML and is parsed in-process (no GRIB,
   no CCSDS, no sidecar). Adds convective-cell sensors, severe-weather binary
   sensors and a **storm-cell map**.

The maps are rendered over an OpenStreetMap base centred on the configured
location, with legends and timestamps in the local timezone. Tiles are cached
under `<config>/dwd_icon_d2_tiles/`.

### Installation

**HACS (custom repository).** The badge below opens the *Add custom repository*
dialog in HACS with the owner, repository and category pre-filled; otherwise open
HACS, then the three-dot menu, then *Custom repositories*, and add this repository
as an *Integration*. Then install it and restart Home Assistant.

[![Add repository to HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=LukaWe&repository=ha-dwd-iconrad&category=integration)

**Manual.** Copy `custom_components/dwd_icon_d2/` into the Home Assistant
`config/custom_components/` directory and restart.

Afterwards, go to *Settings, Devices & Services, Add Integration* and search for
**DWD ICON-D2**.

### Configuration

The setup dialog offers the following fields:

| Field | Meaning | Default |
| --- | --- | --- |
| `name` | Device name; also the entity-ID prefix | the Home Assistant location name |
| `latitude` / `longitude` | The point to fetch data for | the Home Assistant home |
| `enable_dwd_direct` | Add the raw ICON-D2 grid-point sensors | on |
| `ruc_mode` | ICON-D2-RUC: `disabled`, `sidecar` or `builtin` (see below) | `disabled` |
| `enable_radar` | Add the RADOLAN RV radar map and sensors | off |
| `enable_konrad` | Add the KONRAD3D convective-cell nowcast (sensors, binary sensors, map) | off |
| `enable_combined` | Add the combined map: rain radar as background with the KONRAD3D cells on top | off |
| `ruc_sidecar_url` | Where the RUC decoder sidecar is reachable (sidecar mode only) | `http://ruc-decoder:8092` |

All of these can be changed later through the integration's *Configure* button.
The integration can be added more than once to track several locations. The
weather entity, the current-value sensors and the ICON-D2 map are always created;
the DWD-direct sensors, the RUC pieces, the radar pieces and the KONRAD3D pieces
appear only when their toggle is on.

When a data source is briefly unreachable, the affected entities go unavailable
and recover on the next refresh. The maps keep showing the last good frame rather
than a broken image, and the map controls stay usable, so the interface never
gets stuck.

<a name="choosing-a-ruc-mode"></a>

### Choosing a RUC mode

ICON-D2-RUC is compressed with CCSDS/AEC entropy coding. Decoding it needs
either the compiled `libaec` library (which cannot be installed inside the
Alpine-based Home Assistant container) or a pure-Python implementation of the
same algorithm. Both are provided; `ruc_mode` selects which one runs.

| Mode | Extra container | Where the CPU work happens | Best for |
| --- | --- | --- | --- |
| `disabled` | none | nowhere — no RUC entities | keeping things minimal |
| `sidecar` | yes (`sidecar/`) | in the sidecar, via compiled libaec | offloading the HA host; weak hardware |
| `builtin` | none | inside Home Assistant, bundled pure-Python decoder | plain HACS installs without container management |

All three modes produce the same entities with the same IDs, so switching
`ruc_mode` later does not recreate or rename anything.

**Constraints of `builtin` mode** — stated plainly, because they are the price
of not running a container:

- *CPU.* Pure Python decodes each field in roughly a second on a desktop CPU
  and a few seconds on a Raspberry Pi 4. A full hourly sensor refresh (ten
  fields) costs on the order of half a minute of one core on a Pi 4; changing
  the map layer or hour decodes up to four more fields. The work runs in a
  background thread, so the Home Assistant UI stays responsive, but on very
  weak hosts (Pi 3 and below) the sidecar is the better choice.
- *Memory.* The decoded-field cache is capped at about 70 MB; the native-grid
  coordinates and map lookup add roughly 12 MB while RUC is active.
- *First use.* The first refresh after a restart downloads the grid-coordinate
  fields (about 1.2 MB) and builds the map lookup once.
- *Rendering.* The builtin RUC map uses a bin-based nearest-point lookup
  instead of the sidecar's KD-tree; at the model's 2.2 km cell size the two are
  visually identical.

**Reliability of the builtin decoder.** The decoder is an original
implementation of the CCSDS 121.0 algorithm and is held to a bit-exact
standard: during development every decoded value is compared against libaec,
the reference implementation used by DWD's own toolchain. The verification
suite covers full real ICON-D2-RUC fields (tens of millions of samples,
byte-for-byte identical) plus randomized encode/decode round-trips that
exercise every coding mode of the format — zero-block runs of every length,
remainder-of-segment markers, second-extension blocks, all sample-splitting
depths, uncompressed blocks, and reference samples in each of these — across
multiple block sizes, reference intervals and sample resolutions. At runtime
the decoder validates the stream structurally and raises an error rather than
ever returning silently wrong values; a failed decode leaves the affected
entities unavailable until the next refresh, exactly like a network failure.

**Legal note.** The decoder implements the openly published CCSDS 121.0-B
recommended standard ("Lossless Data Compression", available from the CCSDS at
no cost); the underlying Rice-coding patents from the early 1990s expired long
ago. The implementation is original code; the BSD-licensed libaec library was
used only as an independent test reference, and no code was copied from it.
The data itself is expressly published by DWD as open data (GeoNutzV), and
decoding an openly documented format from an open-data server involves no
circumvention of any protection measure.

### The RUC sidecar (only in `sidecar` mode)

The sidecar is a separate container built from `python:3.12-slim` (glibc),
where the `imagecodecs` wheel with compiled libaec installs cleanly. The
integration only talks to it over HTTP.

A minimal `compose.yaml` lives in `sidecar/`:

```yaml
services:
  ruc-decoder:
    build: .
    container_name: ruc-decoder
    restart: unless-stopped
    ports:
      - "8092:8092"
    environment:
      - RUC_PORT=8092
      - TZ=Europe/Berlin
```

It runs on the same Docker network as Home Assistant, reachable at
`http://ruc-decoder:8092`, or at `http://<host-ip>:8092` from elsewhere. If the
sidecar is down, only the RUC entities are affected. See
[`sidecar/README.md`](sidecar/README.md) for details. The radar does not use the
sidecar.

### Entities

The entity IDs are prefixed with the configured device name. The list below uses
`myplace` as a stand-in for that name.

**Always present**

- `weather.myplace` — condition, temperature, humidity, pressure, wind and
  gusts, cloud cover, visibility, dew point, plus a daily and hourly forecast.
- Current-value sensors from Open-Meteo:
  `sensor.myplace_temperature`, `..._apparent_temperature`, `..._dew_point`,
  `..._humidity`, `..._pressure`, `..._wind_speed`, `..._wind_gust`,
  `..._wind_bearing`, `..._cloud_cover`, `..._visibility`,
  `..._precipitation`, `..._significant_weather` (German label, with
  `wmo_code`, `category` and `english` in the attributes).
- `image.myplace_significant_weather_map` — the ICON-D2 model chart, with
  `select.myplace_map_layer`, `select.myplace_map_area`,
  `number.myplace_map_forecast_hour` (0 to 24 h) and
  `switch.myplace_map_auto_hour`.

**With `enable_dwd_direct` (raw ICON-D2 at the grid point)**

`sensor.myplace_icon_d2_significant_weather`, and `..._icon_d2_temperature`,
`..._icon_d2_dew_point`, `..._icon_d2_humidity`, `..._icon_d2_pressure`,
`..._icon_d2_cloud_cover`, `..._icon_d2_precipitation`, `..._icon_d2_wind_speed`,
`..._icon_d2_wind_gust`, `..._icon_d2_wind_bearing`. Each carries `model_run`,
`forecast_hour` and `valid_time` attributes.

**With `ruc_mode` set to `sidecar` or `builtin` (hourly ICON-D2-RUC)**

The same point values as `..._ruc_significant_weather`, `..._ruc_temperature` and
so on, refreshed hourly, each with a `grid_distance_km` attribute showing how far
the nearest RUC grid point is from the configured location. This family also
includes `sensor.myplace_ruc_lightning_potential` — the model's Lightning
Potential Index (J/kg), a forecast of where thunderstorms are likely to
electrify (a model potential, not an observation of strikes). Plus the hourly map
`image.myplace_ruc_map` with `select.myplace_ruc_map_layer`,
`select.myplace_ruc_map_area`, `number.myplace_ruc_map_forecast_hour`
(0 to 27 h) and `switch.myplace_ruc_map_auto_hour`. Entities and values are
identical in both modes; only where the decoding runs differs.

**With `enable_radar` (RADOLAN RV radar nowcast)**

- `image.myplace_radar_nowcast` — the radar echoes over the map, with an mm/h
  legend, controlled by `number.myplace_radar_forecast_minute` (0 to 120 min,
  5-minute steps) and `select.myplace_radar_area`.
- `sensor.myplace_radar_rain_now` (mm/h at the location right now),
  `sensor.myplace_radar_rain_starts_in` (minutes until rain begins; *unknown* if
  it stays dry for the full two hours) and
  `sensor.myplace_radar_precipitation_next_2_h` (total mm). Each sensor keeps the
  full 5-minute series in a `forecast` attribute for charts and automations.

Radar coverage is Germany plus a margin around it (the DWD radar network
footprint). A location outside that footprint returns no radar value.

**With `enable_konrad` (KONRAD3D convective-cell nowcast)**

- `sensor.myplace_storm_cell_distance` — distance to the nearest detected cell
  (within 150 km). Its attributes carry that cell's severity, motion, hail, gust
  and mesocyclone flags, its observed `lightning_rate` (flashes per minute) and
  its forecast track.
- `sensor.myplace_storm_cell_arrives_in` — minutes until a cell's forecast track
  first comes within 25 km of the location; *unknown* if none is approaching.
- `sensor.myplace_storm_cell_severity` and `sensor.myplace_storm_cells_nearby` —
  the nearest cell's severity value and the number of cells within 150 km.
- `binary_sensor.myplace_storm_cell_nearby`, `..._hail_nearby` and
  `..._mesocyclone_nearby` — severe-weather flags for automations, on only while
  the matching condition is detected near the location.
- `image.myplace_storm_cells` — the cells drawn over the map, coloured by
  severity, with motion arrows, forecast tracks and hail/mesocyclone markers;
  `select.myplace_storm_cells_area` sets the extent.

Cells exist only where convection is occurring, so these entities read "no cell"
or off most of the time. This is short-range nowcast guidance, not a substitute
for DWD's official warnings.

**With `enable_combined` (radar background + KONRAD3D cells)**

- `image.myplace_radar_storm_cells` — a single map that draws the rain radar as
  the background and the KONRAD3D cells (motion, hail and mesocyclone markers) on
  top, for a combined "what is happening now" picture. `select.myplace_radar_storm_cells_area`
  sets the extent. This map fetches both feeds itself, so it works whether or not
  the standalone radar and cell maps are also enabled — it just does not need
  them.

  *To use it:* turn on `enable_combined` in the setup dialog (or later under
  *Settings, Devices & Services, DWD ICON-D2, Configure, Nowcasts*), then show
  `image.myplace_radar_storm_cells` on a Picture Entity card — see the *Combined
  map* dashboard example below.

The maps share the same three area presets: **Nah**, **Mittel**, **Weit**
(near, medium, wide). The two model maps share five layers:
*Signifikantes Wetter* (clouds, weather categories and wind), *Niederschlag*,
*Temperatur (2 m)*, *Bewölkung* and *Wind (10 m)*. The RUC map adds a sixth,
*Blitzpotenzial (LPI)*, which exists only on the native grid.

### Dashboard examples

There is no `image` card in Lovelace; a **Picture Entity** card is used to show
any of the rendered maps. The examples use `myplace` as the device name — the
real entity IDs use whichever name was chosen at setup. The picture cards set
`show_name: false` and `show_state: false`: each map already carries its own
title bar at the top and a colour legend flush against the bottom edge, so Home
Assistant's own name/time overlay would only cover the legend.

**Weather and current conditions**

```yaml
type: vertical-stack
cards:
  - type: weather-forecast
    entity: weather.myplace
    forecast_type: daily
  - type: glance
    title: Jetzt
    entities:
      - sensor.myplace_temperature
      - sensor.myplace_humidity
      - sensor.myplace_wind_speed
      - sensor.myplace_precipitation
      - sensor.myplace_significant_weather
```

**ICON-D2 model map**

```yaml
type: vertical-stack
cards:
  - type: picture-entity
    entity: image.myplace_significant_weather_map
    show_name: false
    show_state: false
    camera_view: auto
  - type: entities
    title: ICON-D2 map (model run)
    entities:
      - entity: select.myplace_map_layer
        name: Parameter
      - entity: switch.myplace_map_auto_hour
        name: Auto (now)
      - entity: number.myplace_map_forecast_hour
        name: Forecast hour
      - entity: select.myplace_map_area
        name: Extent
```

**ICON-D2-RUC map (hourly)**

```yaml
type: vertical-stack
cards:
  - type: picture-entity
    entity: image.myplace_ruc_map
    show_name: false
    show_state: false
    camera_view: auto
  - type: entities
    title: RUC map (hourly)
    entities:
      - entity: select.myplace_ruc_map_layer
        name: Parameter
      - entity: switch.myplace_ruc_map_auto_hour
        name: Auto (now)
      - entity: number.myplace_ruc_map_forecast_hour
        name: Forecast hour
      - entity: select.myplace_ruc_map_area
        name: Extent
```

**Radar nowcast**

```yaml
type: vertical-stack
cards:
  - type: picture-entity
    entity: image.myplace_radar_nowcast
    show_name: false
    show_state: false
    camera_view: auto
  - type: entities
    title: Rain radar (5-minute nowcast)
    entities:
      - entity: number.myplace_radar_forecast_minute
        name: Forecast (minutes)
      - entity: select.myplace_radar_area
        name: Extent
      - entity: sensor.myplace_radar_rain_now
        name: Rain now
      - entity: sensor.myplace_radar_rain_starts_in
        name: Rain starts in
      - entity: sensor.myplace_radar_precipitation_next_2_h
        name: Rain next 2 h
```

**Storm cells (KONRAD3D)**

```yaml
type: vertical-stack
cards:
  - type: picture-entity
    entity: image.myplace_storm_cells
    show_name: false
    show_state: false
    camera_view: auto
  - type: entities
    title: KONRAD3D
    entities:
      - select.myplace_storm_cells_area
      - sensor.myplace_storm_cell_distance
      - sensor.myplace_storm_cell_arrives_in
      - binary_sensor.myplace_hail_nearby
      - binary_sensor.myplace_mesocyclone_nearby
```

The rows carry no `name:` override, so each label follows the Home Assistant
language automatically (German on a German instance, English otherwise).

**Combined map (radar + storm cells)**

```yaml
type: vertical-stack
cards:
  - type: picture-entity
    entity: image.myplace_radar_storm_cells
    show_name: false
    show_state: false
    camera_view: auto
  - type: entities
    entities:
      - select.myplace_radar_storm_cells_area
```

**DWD-direct and RUC point sensors**

```yaml
type: entities
title: ICON-D2 grid point
entities:
  - sensor.myplace_icon_d2_temperature
  - sensor.myplace_icon_d2_precipitation
  - sensor.myplace_icon_d2_wind_speed
  - sensor.myplace_icon_d2_significant_weather
  # RUC equivalents, if enabled:
  - sensor.myplace_ruc_temperature
  - sensor.myplace_ruc_precipitation
```

**Automation: warn before rain arrives**

```yaml
alias: Rain warning
trigger:
  - platform: numeric_state
    entity_id: sensor.myplace_radar_rain_starts_in
    below: 15
condition:
  - condition: template
    value_template: "{{ states('sensor.myplace_radar_rain_starts_in') not in ['unknown', 'unavailable'] }}"
action:
  - service: notify.mobile_app
    data:
      message: >
        Rain in about {{ states('sensor.myplace_radar_rain_starts_in') }} minutes.
```

**Automation: warn when a storm cell approaches**

```yaml
alias: Storm cell warning
trigger:
  - platform: state
    entity_id: binary_sensor.myplace_storm_cell_nearby
    to: "on"
action:
  - service: notify.mobile_app
    data:
      message: >
        Storm cell approaching
        ({{ state_attr('sensor.myplace_storm_cell_distance', 'severity_label') }}),
        about {{ states('sensor.myplace_storm_cell_arrives_in') }} minutes out.
```

### Notes

- `myplace` is only a placeholder for the chosen device name; the real entity IDs
  use that name instead. The exact IDs are listed under *Developer Tools, States*
  when filtered for `significant_weather_map`, `radar` or `ruc`.
- Entity display names follow the Home Assistant language: with the interface set
  to German every sensor, control and map is labelled in German (Temperatur,
  Windböen, Regenradar …), and in English otherwise. The entity ID is separate
  and always uses the canonical English name shown in this document (for example
  `sensor.myplace_storm_cell_distance`), regardless of the interface language, so
  the examples here can be copied verbatim and dashboards stay portable. The IDs
  in this document are therefore the ones a new install gets on a German instance
  too.
- The chosen map parameter and extent are remembered across restarts. Whatever
  is selected in the *Parameter* and *Ausschnitt* dropdowns (for any of the maps)
  becomes the default and is restored after a Home Assistant restart, so there is
  no need to re-pick it. The shipped starting values (*Signifikantes Wetter*,
  *Mittel*) only apply until the first selection is made.
- The map edges are deliberately left sharp. ICON-D2 draws one rectangle per
  2.2 km grid cell and the radar one square per 1 km cell; that is the true
  resolution of the data, not a rendering artefact.
- Each radar refresh (and each slider move) briefly decompresses the roughly
  500 KB archive to about 66 MB in a worker thread and then frees it. That is
  light enough for a Raspberry Pi 4, which is why the radar is opt-in rather than
  always on.

### Data and attribution

Weather data by **Deutscher Wetterdienst (DWD)**, retrieved from
[opendata.dwd.de](https://opendata.dwd.de/) and
[Open-Meteo](https://open-meteo.com/en/docs/dwd-api). DWD open data may be reused
under the [GeoNutzV](https://www.dwd.de/EN/service/copyright/copyright_node.html)
terms. Map backgrounds are © [OpenStreetMap](https://www.openstreetmap.org/copyright)
contributors; tiles are cached locally and requested at low volume. This project
is for personal, non-commercial use and is not affiliated with DWD or
OpenStreetMap.

### Disclaimer

Large parts of this project were created with the help of AI. It is a personal,
non-commercial project provided as-is, without warranty: I cannot guarantee that
everything is 100 % correct or works, and I take no responsibility for its use or
results. For safety-relevant decisions the official DWD warnings always apply.

This README itself was written entirely by an AI. I have reviewed it for accuracy
and correctness to the best of my knowledge, but I accept no liability for any
remaining errors or omissions.

---

<a name="deutsch"></a>

## Deutsch

### Was es macht

Lokale, hochaufgelöste Wetterdaten für jeden Punkt in Deutschland und den
Nachbarländern, direkt aus dem **ICON-D2-Modell des Deutschen Wetterdienstes
(DWD)** — dem 2,2-km-Kurzfristmodell des DWD. Ein Ort wird über Name und
Koordinaten konfiguriert, und die Integration liefert eine Wetter-Entität,
mehrere Sensoren und bis zu fünf gerenderte Karten: die ICON-D2-Modellkarte, die
stündliche ICON-D2-RUC-Karte, ein Live-Regenradar, einen Gewitterzellen-Nowcast
und eine optionale Kombikarte, die die Gewitterzellen über das Regenradar legt.
Die zugrunde liegenden DWD-Open-Data-Dateien werden direkt gelesen und jede Karte
wird lokal gerendert.

Fünf Datenwege werden kombiniert. Nur der erste ist Pflicht, die anderen vier
sind optional und einzeln aktivierbar.

1. **Open-Meteo (`dwd_icon_d2`)** — sauberes JSON, kein API-Schlüssel. Speist die
   `weather`-Entität (aktuelle Werte plus Tages- und Stundenvorhersage) und eine
   Reihe von Aktuellwert-Sensoren. Abruf alle 20 Minuten.
2. **DWD Open Data, rohes GRIB2** — die ICON-D2-GRIB2-Dateien werden geladen und
   der nächstgelegene Gitterpunkt in reinem Python dekodiert, ohne `eccodes`,
   `cfgrib` oder andere native Bibliotheken. Ergebnis ist der echte Modellwert am
   Gitterpunkt sowie eine gut lesbare Kategorie „signifikantes Wetter" aus dem
   DWD-WW-Code. Über diesen Weg wird auch die **ICON-D2-Modellkarte** lokal
   gerendert.
3. **ICON-D2-RUC (stündliches Rapid Update)** — der stündliche Lauf des DWD, bis
   +27 h. RUC liegt auf dem nativen ikosaedrischen Gitter mit CCSDS/AEC-Kompression
   vor. Zwei austauschbare Decoder stehen bereit: ein kleiner
   **Sidecar-Container** (kompiliertes libaec) oder ein **eingebauter
   Pure-Python-Decoder**, der ohne zusätzlichen Container direkt in Home
   Assistant läuft — siehe [Die Wahl des RUC-Modus](#ruc-modus). In beiden
   Fällen kommen stündliche Punktsensoren und eine stündliche **RUC-Karte**
   dazu.
4. **RADOLAN-RV-Regenradar** — ein 1-km-Niederschlagsnowcast, alle 5 Minuten
   aktualisiert und bis +2 h in 5-Minuten-Schritten. RV kommt als ODIM_H5 (HDF5)
   und wird direkt im Prozess von einem kleinen mitgelieferten HDF5-Leser in
   reinem Python dekodiert (plus das in Home Assistant ohnehin enthaltene
   `numpy`/`Pillow`), ganz ohne Sidecar und ohne Zusatzpaket. Ergänzt eine
   Live-**Radarkarte** und drei Nowcast-Sensoren.
5. **KONRAD3D-Gewitterzellen-Nowcast** — die objektbasierte Erkennung und
   Verfolgung konvektiver Zellen des DWD, alle 5 Minuten aktualisiert. Jede
   erkannte Zelle trägt einen Schweregrad, Hagel-, Böen- und
   Mesozyklonen-Kennungen, ihre Bewegung und einen Vorhersage-Track bis +60
   Minuten. KONRAD3D kommt als einfaches XML und wird direkt im Prozess geparst
   (kein GRIB, kein CCSDS, kein Sidecar). Ergänzt Gewitterzellen-Sensoren,
   Unwetter-Binärsensoren und eine **Gewitterzellen-Karte**.

Die Karten werden über einer OpenStreetMap-Grundkarte gerendert, zentriert
auf den konfigurierten Ort, mit Legenden und Zeitangaben in der lokalen Zeitzone.
Die Kartenteile werden unter `<config>/dwd_icon_d2_tiles/` zwischengespeichert.

### Installation

**HACS (eigenes Repository).** Die Schaltfläche unten öffnet in HACS den Dialog
*Benutzerdefiniertes Repository hinzufügen* mit vorausgefüllten Feldern (Besitzer,
Repository, Kategorie); alternativ in HACS über das Drei-Punkte-Menü zu
*Benutzerdefinierte Repositories* wechseln und dieses Repository als *Integration*
hinzufügen. Anschließend installieren und Home Assistant neu starten.

[![Repository zu HACS hinzufügen](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=LukaWe&repository=ha-dwd-iconrad&category=integration)

**Manuell.** `custom_components/dwd_icon_d2/` in das Home-Assistant-Verzeichnis
`config/custom_components/` kopieren und neu starten.

Danach unter *Einstellungen, Geräte & Dienste, Integration hinzufügen* nach
**DWD ICON-D2** suchen.

### Konfiguration

Der Einrichtungsdialog bietet folgende Felder:

| Feld | Bedeutung | Vorgabe |
| --- | --- | --- |
| `name` | Gerätename, zugleich Präfix der Entity-IDs | der Home-Assistant-Standortname |
| `latitude` / `longitude` | Der abzurufende Punkt | der Home-Assistant-Standort |
| `enable_dwd_direct` | Rohe ICON-D2-Gitterpunkt-Sensoren ergänzen | an |
| `ruc_mode` | ICON-D2-RUC: `disabled`, `sidecar` oder `builtin` (siehe unten) | `disabled` |
| `enable_radar` | RADOLAN-RV-Radarkarte und -Sensoren ergänzen | aus |
| `enable_konrad` | KONRAD3D-Gewitterzellen-Nowcast ergänzen (Sensoren, Binärsensoren, Karte) | aus |
| `enable_combined` | Kombikarte ergänzen: Regenradar als Hintergrund mit den KONRAD3D-Zellen darüber | aus |
| `ruc_sidecar_url` | Wo das RUC-Decoder-Sidecar erreichbar ist (nur Sidecar-Modus) | `http://ruc-decoder:8092` |

Alles lässt sich später über die Schaltfläche *Konfigurieren* ändern. Die
Integration kann mehrfach hinzugefügt werden, um mehrere Orte zu verfolgen. Die
Wetter-Entität, die Aktuellwert-Sensoren und die ICON-D2-Karte werden immer
angelegt; die DWD-Direct-Sensoren sowie die RUC-, Radar- und KONRAD3D-Teile
erscheinen nur bei aktivem Schalter.

Ist eine Datenquelle kurz nicht erreichbar, werden die betroffenen Entitäten
„nicht verfügbar" und erholen sich beim nächsten Abruf. Die Karten zeigen weiter
das letzte gute Bild statt eines kaputten, und die Bedienelemente bleiben nutzbar,
sodass die Oberfläche nie feststeckt.

<a name="ruc-modus"></a>

### Die Wahl des RUC-Modus

ICON-D2-RUC ist mit CCSDS/AEC-Entropiekodierung komprimiert. Zum Dekodieren
braucht es entweder die kompilierte Bibliothek `libaec` (die sich im
Alpine-basierten Home-Assistant-Container nicht installieren lässt) oder eine
Pure-Python-Implementierung desselben Algorithmus. Beides liegt bei;
`ruc_mode` wählt aus, was läuft.

| Modus | Zusatz-Container | Wo die CPU-Arbeit anfällt | Geeignet für |
| --- | --- | --- | --- |
| `disabled` | keiner | nirgends — keine RUC-Entitäten | minimale Installationen |
| `sidecar` | ja (`sidecar/`) | im Sidecar, über kompiliertes libaec | Entlastung des HA-Hosts; schwache Hardware |
| `builtin` | keiner | in Home Assistant, eingebauter Pure-Python-Decoder | reine HACS-Installationen ohne Container-Verwaltung |

Alle drei Modi erzeugen dieselben Entitäten mit denselben IDs; ein späterer
Wechsel von `ruc_mode` benennt nichts um und legt nichts neu an.

**Einschränkungen des `builtin`-Modus** — offen benannt, denn sie sind der
Preis dafür, keinen Container zu betreiben:

- *CPU.* Pure Python dekodiert ein Feld in etwa einer Sekunde auf einer
  Desktop-CPU und in wenigen Sekunden auf einem Raspberry Pi 4. Eine volle
  stündliche Sensor-Aktualisierung (zehn Felder) kostet auf einem Pi 4 rund
  eine halbe Minute eines Kerns; ein Wechsel von Kartenebene oder -stunde
  dekodiert bis zu vier weitere Felder. Die Arbeit läuft in einem
  Hintergrund-Thread, die Oberfläche bleibt bedienbar — auf sehr schwachen
  Hosts (Pi 3 und älter) ist dennoch das Sidecar die bessere Wahl.
- *Speicher.* Der Cache dekodierter Felder ist auf rund 70 MB begrenzt; die
  Gitterkoordinaten und die Karten-Zuordnung belegen etwa 12 MB, solange RUC
  aktiv ist.
- *Erster Abruf.* Die erste Aktualisierung nach einem Neustart lädt die
  Koordinatenfelder (rund 1,2 MB) und baut die Karten-Zuordnung einmalig auf.
- *Rendering.* Die eingebaute RUC-Karte nutzt eine Bin-basierte
  Nächster-Punkt-Zuordnung statt des KD-Baums im Sidecar; bei der
  2,2-km-Zellgröße des Modells sind beide visuell identisch.

**Zuverlässigkeit des eingebauten Decoders.** Der Decoder ist eine originale
Implementierung des CCSDS-121.0-Algorithmus und wird an einem bitgenauen
Maßstab gemessen: In der Entwicklung wird jeder dekodierte Wert gegen libaec
verglichen, die Referenzimplementierung, die auch in der DWD-Werkzeugkette
steckt. Die Prüfsuite umfasst vollständige echte ICON-D2-RUC-Felder (mehrere
zehn Millionen Werte, Byte für Byte identisch) sowie randomisierte
Kodier-/Dekodier-Rundläufe, die jeden Kodiermodus des Formats abdecken —
Nullblock-Läufe jeder Länge, Segmentrest-Markierungen,
Second-Extension-Blöcke, alle Splitting-Tiefen, unkomprimierte Blöcke und
Referenzwerte in jedem dieser Modi — über mehrere Blockgrößen,
Referenzintervalle und Bit-Auflösungen. Zur Laufzeit validiert der Decoder den
Datenstrom strukturell und bricht mit einem Fehler ab, statt jemals still
falsche Werte zu liefern; ein fehlgeschlagener Abruf lässt die betroffenen
Entitäten bis zur nächsten Aktualisierung „nicht verfügbar", genau wie ein
Netzwerkfehler.

**Rechtlicher Hinweis.** Der Decoder implementiert den offen publizierten
Standard CCSDS 121.0-B („Lossless Data Compression", kostenfrei bei der CCSDS
erhältlich); die zugrunde liegenden Rice-Coding-Patente aus den frühen
1990er-Jahren sind seit Langem abgelaufen. Der Code ist eine Eigenentwicklung;
die BSD-lizenzierte Bibliothek libaec diente ausschließlich als unabhängige
Testreferenz, Code wurde nicht übernommen. Die Daten selbst stellt der DWD
ausdrücklich als Open Data bereit (GeoNutzV); das Dekodieren eines offen
dokumentierten Formats von einem Open-Data-Server umgeht keinerlei
Schutzmaßnahme.

### Das RUC-Sidecar (nur im `sidecar`-Modus)

Das Sidecar ist ein eigener Container auf Basis von `python:3.12-slim` (glibc),
in dem sich das `imagecodecs`-Wheel mit kompiliertem libaec sauber installiert.
Die Integration kommuniziert nur per HTTP mit ihm.

Eine minimale `compose.yaml` liegt in `sidecar/`:

```yaml
services:
  ruc-decoder:
    build: .
    container_name: ruc-decoder
    restart: unless-stopped
    ports:
      - "8092:8092"
    environment:
      - RUC_PORT=8092
      - TZ=Europe/Berlin
```

Der Container läuft im selben Docker-Netzwerk wie Home Assistant und ist dann
unter `http://ruc-decoder:8092` erreichbar, von außen unter
`http://<host-ip>:8092`. Ist das Sidecar aus, sind nur die RUC-Entitäten
betroffen. Details stehen in [`sidecar/README.md`](sidecar/README.md). Das Radar
nutzt das Sidecar nicht.

### Entitäten

Die Entity-IDs tragen als Präfix den konfigurierten Gerätenamen. Die Liste unten
verwendet `myplace` als Platzhalter für diesen Namen.

**Immer vorhanden**

- `weather.myplace` — Zustand, Temperatur, Luftfeuchte, Luftdruck, Wind und
  Böen, Bewölkung, Sicht, Taupunkt sowie Tages- und Stundenvorhersage.
- Aktuellwert-Sensoren von Open-Meteo:
  `sensor.myplace_temperature`, `..._apparent_temperature`, `..._dew_point`,
  `..._humidity`, `..._pressure`, `..._wind_speed`, `..._wind_gust`,
  `..._wind_bearing`, `..._cloud_cover`, `..._visibility`,
  `..._precipitation`, `..._significant_weather` (deutsche Bezeichnung, mit
  `wmo_code`, `category` und `english` in den Attributen).
- `image.myplace_significant_weather_map` — die ICON-D2-Modellkarte, mit
  `select.myplace_map_layer`, `select.myplace_map_area`,
  `number.myplace_map_forecast_hour` (0 bis 24 h) und
  `switch.myplace_map_auto_hour`.

**Mit `enable_dwd_direct` (rohes ICON-D2 am Gitterpunkt)**

`sensor.myplace_icon_d2_significant_weather` sowie `..._icon_d2_temperature`,
`..._icon_d2_dew_point`, `..._icon_d2_humidity`, `..._icon_d2_pressure`,
`..._icon_d2_cloud_cover`, `..._icon_d2_precipitation`, `..._icon_d2_wind_speed`,
`..._icon_d2_wind_gust`, `..._icon_d2_wind_bearing`. Jeder trägt die Attribute
`model_run`, `forecast_hour` und `valid_time`.

**Mit `ruc_mode` `sidecar` oder `builtin` (stündliches ICON-D2-RUC)**

Dieselben Punktwerte als `..._ruc_significant_weather`, `..._ruc_temperature`
und so weiter, stündlich aktualisiert, jeweils mit dem Attribut
`grid_distance_km`, das die Entfernung des nächsten RUC-Gitterpunkts vom
konfigurierten Ort angibt. Dazu gehört auch
`sensor.myplace_ruc_lightning_potential` — der Lightning Potential Index des
Modells (J/kg), eine Vorhersage, wo sich Gewitter elektrisch aufladen dürften
(ein Modellpotenzial, keine Beobachtung von Blitzen). Dazu die stündliche Karte
`image.myplace_ruc_map` mit
`select.myplace_ruc_map_layer`, `select.myplace_ruc_map_area`,
`number.myplace_ruc_map_forecast_hour` (0 bis 27 h) und
`switch.myplace_ruc_map_auto_hour`. Entitäten und Werte sind in beiden Modi
identisch; nur der Ort der Dekodierung unterscheidet sich.

**Mit `enable_radar` (RADOLAN-RV-Regennowcast)**

- `image.myplace_radar_nowcast` — die Radarechos über der Karte, mit
  mm/h-Legende, gesteuert über `number.myplace_radar_forecast_minute`
  (0 bis 120 min, 5-Minuten-Schritte) und `select.myplace_radar_area`.
- `sensor.myplace_radar_rain_now` (mm/h am Ort jetzt),
  `sensor.myplace_radar_rain_starts_in` (Minuten bis Regenbeginn;
  *unbekannt*, wenn es die vollen zwei Stunden trocken bleibt) und
  `sensor.myplace_radar_precipitation_next_2_h` (Summe in mm). Jeder Sensor hält
  die vollständige 5-Minuten-Reihe im Attribut `forecast` bereit, für Diagramme
  und Automationen.

Die Radarabdeckung umfasst Deutschland plus einen Randbereich (die Reichweite des
DWD-Radarverbunds). Ein Ort außerhalb dieser Reichweite liefert keinen Radarwert.

**Mit `enable_konrad` (KONRAD3D-Gewitterzellen-Nowcast)**

- `sensor.myplace_storm_cell_distance` — Entfernung zur nächsten erkannten Zelle
  (innerhalb 150 km). Die Attribute enthalten Schweregrad, Bewegung, Hagel-,
  Böen- und Mesozyklonen-Kennung, die beobachtete `lightning_rate` (Blitze pro
  Minute) sowie den Vorhersage-Track dieser Zelle.
- `sensor.myplace_storm_cell_arrives_in` — Minuten, bis der Vorhersage-Track
  einer Zelle erstmals auf 25 km an den Ort herankommt; *unbekannt*, wenn keine
  Zelle naht.
- `sensor.myplace_storm_cell_severity` und `sensor.myplace_storm_cells_nearby` —
  der Schweregrad der nächsten Zelle und die Zahl der Zellen innerhalb 150 km.
- `binary_sensor.myplace_storm_cell_nearby`, `..._hail_nearby` und
  `..._mesocyclone_nearby` — Unwetter-Kennungen für Automationen, nur an, solange
  die jeweilige Bedingung in der Nähe erkannt wird.
- `image.myplace_storm_cells` — die Zellen über der Karte, nach Schweregrad
  eingefärbt, mit Bewegungspfeilen, Vorhersage-Tracks und Hagel-/Mesozyklonen-
  Markern; `select.myplace_storm_cells_area` wählt den Ausschnitt.

Zellen gibt es nur, wo Konvektion stattfindet; die meiste Zeit stehen diese
Entitäten daher auf „keine Zelle" bzw. aus. Das ist kurzfristige Nowcast-Hilfe,
kein Ersatz für die amtlichen Warnungen des DWD.

**Mit `enable_combined` (Radar-Hintergrund + KONRAD3D-Zellen)**

- `image.myplace_radar_storm_cells` — eine einzelne Karte, die das Regenradar
  als Hintergrund und die KONRAD3D-Zellen (Bewegung, Hagel- und
  Mesozyklonen-Marker) darüber zeichnet, für ein kombiniertes „Was passiert
  gerade"-Bild. `select.myplace_radar_storm_cells_area` wählt den Ausschnitt.
  Diese Karte holt beide Datenquellen selbst und funktioniert daher unabhängig
  davon, ob die einzelnen Radar- und Zellkarten ebenfalls aktiv sind.

  *Verwendung:* `enable_combined` im Einrichtungsdialog aktivieren (oder später
  unter *Einstellungen, Geräte & Dienste, DWD ICON-D2, Konfigurieren, Nowcasts*),
  dann `image.myplace_radar_storm_cells` auf einer Picture-Entity-Karte anzeigen
  — siehe das Dashboard-Beispiel *Kombikarte* weiter unten.

Die Karten teilen sich dieselben drei Ausschnitte: **Nah**, **Mittel**,
**Weit**. Die beiden Modellkarten teilen sich fünf Ebenen:
*Signifikantes Wetter* (Bewölkung, Wetterkategorien und Wind), *Niederschlag*,
*Temperatur (2 m)*, *Bewölkung* und *Wind (10 m)*. Die RUC-Karte hat zusätzlich
*Blitzpotenzial (LPI)*, das nur auf dem nativen Gitter existiert.

### Dashboard-Beispiele

In Lovelace gibt es keine `image`-Karte; für die gerenderten Karten dient eine
**Picture-Entity**-Karte. Die Beispiele verwenden `myplace` als Gerätenamen — die
echten Entity-IDs nutzen den bei der Einrichtung gewählten Namen. Die
Picture-Karten setzen `show_name: false` und `show_state: false`: Jede Karte trägt
oben bereits eine eigene Titelzeile und unten am Rand eine Farblegende, sodass die
Namens-/Zeit-Einblendung von Home Assistant sonst nur die Legende verdecken würde.

**Wetter und aktuelle Bedingungen**

```yaml
type: vertical-stack
cards:
  - type: weather-forecast
    entity: weather.myplace
    forecast_type: daily
  - type: glance
    title: Jetzt
    entities:
      - sensor.myplace_temperature
      - sensor.myplace_humidity
      - sensor.myplace_wind_speed
      - sensor.myplace_precipitation
      - sensor.myplace_significant_weather
```

**ICON-D2-Modellkarte**

```yaml
type: vertical-stack
cards:
  - type: picture-entity
    entity: image.myplace_significant_weather_map
    show_name: false
    show_state: false
    camera_view: auto
  - type: entities
    title: ICON-D2-Karte (Modelllauf)
    entities:
      - entity: select.myplace_map_layer
        name: Parameter
      - entity: switch.myplace_map_auto_hour
        name: Auto (jetzt)
      - entity: number.myplace_map_forecast_hour
        name: Vorhersagestunde
      - entity: select.myplace_map_area
        name: Ausschnitt
```

**ICON-D2-RUC-Karte (stündlich)**

```yaml
type: vertical-stack
cards:
  - type: picture-entity
    entity: image.myplace_ruc_map
    show_name: false
    show_state: false
    camera_view: auto
  - type: entities
    title: RUC-Karte (stündlich)
    entities:
      - entity: select.myplace_ruc_map_layer
        name: Parameter
      - entity: switch.myplace_ruc_map_auto_hour
        name: Auto (jetzt)
      - entity: number.myplace_ruc_map_forecast_hour
        name: Vorhersagestunde
      - entity: select.myplace_ruc_map_area
        name: Ausschnitt
```

**Regenradar-Nowcast**

```yaml
type: vertical-stack
cards:
  - type: picture-entity
    entity: image.myplace_radar_nowcast
    show_name: false
    show_state: false
    camera_view: auto
  - type: entities
    title: Regenradar (5-Minuten-Nowcast)
    entities:
      - entity: number.myplace_radar_forecast_minute
        name: Vorhersage (Minuten)
      - entity: select.myplace_radar_area
        name: Ausschnitt
      - entity: sensor.myplace_radar_rain_now
        name: Regen jetzt
      - entity: sensor.myplace_radar_rain_starts_in
        name: Regenbeginn in
      - entity: sensor.myplace_radar_precipitation_next_2_h
        name: Regen nächste 2 h
```

**Gewitterzellen (KONRAD3D)**

```yaml
type: vertical-stack
cards:
  - type: picture-entity
    entity: image.myplace_storm_cells
    show_name: false
    show_state: false
    camera_view: auto
  - type: entities
    title: KONRAD3D
    entities:
      - select.myplace_storm_cells_area
      - sensor.myplace_storm_cell_distance
      - sensor.myplace_storm_cell_arrives_in
      - binary_sensor.myplace_hail_nearby
      - binary_sensor.myplace_mesocyclone_nearby
```

Die Zeilen tragen keine `name:`-Überschreibung, daher folgt jede Beschriftung
automatisch der Home-Assistant-Sprache (deutsch auf einer deutschen Instanz,
sonst englisch).

**Kombikarte (Radar + Gewitterzellen)**

```yaml
type: vertical-stack
cards:
  - type: picture-entity
    entity: image.myplace_radar_storm_cells
    show_name: false
    show_state: false
    camera_view: auto
  - type: entities
    entities:
      - select.myplace_radar_storm_cells_area
```

**DWD-Direct- und RUC-Punktsensoren**

```yaml
type: entities
title: ICON-D2-Gitterpunkt
entities:
  - sensor.myplace_icon_d2_temperature
  - sensor.myplace_icon_d2_precipitation
  - sensor.myplace_icon_d2_wind_speed
  - sensor.myplace_icon_d2_significant_weather
  # RUC-Pendants, falls aktiviert:
  - sensor.myplace_ruc_temperature
  - sensor.myplace_ruc_precipitation
```

**Automation: vor dem Regen warnen**

```yaml
alias: Regenwarnung
trigger:
  - platform: numeric_state
    entity_id: sensor.myplace_radar_rain_starts_in
    below: 15
condition:
  - condition: template
    value_template: "{{ states('sensor.myplace_radar_rain_starts_in') not in ['unknown', 'unavailable'] }}"
action:
  - service: notify.mobile_app
    data:
      message: >
        Regen in etwa {{ states('sensor.myplace_radar_rain_starts_in') }} Minuten.
```

**Automation: warnen, wenn eine Gewitterzelle naht**

```yaml
alias: Gewitterzellen-Warnung
trigger:
  - platform: state
    entity_id: binary_sensor.myplace_storm_cell_nearby
    to: "on"
action:
  - service: notify.mobile_app
    data:
      message: >
        Gewitterzelle naht
        ({{ state_attr('sensor.myplace_storm_cell_distance', 'severity_label') }}),
        etwa {{ states('sensor.myplace_storm_cell_arrives_in') }} Minuten entfernt.
```

### Hinweise

- `myplace` ist nur ein Platzhalter für den gewählten Gerätenamen; die echten
  Entity-IDs nutzen diesen Namen. Die genauen IDs stehen unter
  *Entwicklerwerkzeuge, Zustände*, gefiltert nach `significant_weather_map`,
  `radar` oder `ruc`.
- Die Anzeigenamen der Entitäten richten sich nach der Home-Assistant-Sprache:
  Steht die Oberfläche auf Deutsch, sind alle Sensoren, Bedienelemente und Karten
  deutsch beschriftet (Temperatur, Windböen, Regenradar …), sonst englisch. Die
  Entity-ID ist davon getrennt und nutzt immer den kanonischen englischen Namen
  aus diesem Dokument (etwa `sensor.myplace_storm_cell_distance`), unabhängig von
  der Oberflächensprache — die Beispiele hier lassen sich also wörtlich
  übernehmen und Dashboards bleiben portabel. Auch eine neue Installation auf
  einer deutschen Instanz bekommt genau diese IDs.
- Der gewählte Kartenparameter und Ausschnitt bleiben über Neustarts erhalten.
  Was in den Auswahlfeldern *Parameter* und *Ausschnitt* (bei jeder Karte)
  eingestellt ist, wird zum Standard und nach einem Neustart wiederhergestellt —
  es muss also nicht neu gewählt werden. Die ausgelieferten Startwerte
  (*Signifikantes Wetter*, *Mittel*) gelten nur bis zur ersten Auswahl.
- Die Kartenkanten bleiben bewusst scharf. ICON-D2 zeichnet ein Rechteck pro
  2,2-km-Gitterzelle, das Radar ein Quadrat pro 1-km-Zelle; das ist die echte
  Auflösung der Daten, kein Darstellungsfehler.
- Jede Radaraktualisierung (und jede Schiebereglerbewegung) entpackt kurz das
  rund 500 KB große Archiv auf etwa 66 MB in einem Worker-Thread und gibt den
  Speicher danach wieder frei. Für einen Raspberry Pi 4 ist das leicht genug,
  weshalb das Radar optional statt dauerhaft aktiv ist.

### Daten und Namensnennung

Wetterdaten vom **Deutschen Wetterdienst (DWD)**, bezogen über
[opendata.dwd.de](https://opendata.dwd.de/) und
[Open-Meteo](https://open-meteo.com/en/docs/dwd-api). DWD-Open-Data darf gemäß
[GeoNutzV](https://www.dwd.de/DE/service/copyright/copyright_node.html)
weiterverwendet werden. Die Kartenhintergründe stammen von
© [OpenStreetMap](https://www.openstreetmap.org/copyright)-Mitwirkenden; die
Kartenteile werden lokal zwischengespeichert und in geringem Umfang abgerufen. Dieses
Projekt ist für den privaten, nicht kommerziellen Gebrauch gedacht und steht in
keiner Verbindung zu DWD oder OpenStreetMap.

### Haftungsausschluss

Große Teile dieses Projekts sind mit Hilfe von KI entstanden. Es ist ein privates,
nicht kommerzielles Projekt ohne Gewähr: Ich kann nicht garantieren, dass alles zu
100 % richtig ist und funktioniert, und übernehme keine Verantwortung für Nutzung
oder Ergebnisse. Für sicherheitsrelevante Entscheidungen gelten stets die
amtlichen Warnungen des DWD.

Diese README wurde vollständig von einer KI erstellt. Ich habe sie nach bestem
Wissen und Gewissen auf Richtigkeit und Korrektheit geprüft, übernehme jedoch
keine Haftung für etwaige verbliebene Fehler oder Auslassungen.
