"""ICON-D2-RUC decoder sidecar.

Fetches hourly ICON-D2-RUC from DWD Open Data (native icosahedral grid, CCSDS/AEC
compression), decodes it with the proven libaec (via ``imagecodecs``), extracts the
value at the grid point nearest a requested lat/lon, and serves it as JSON.

Runs on a glibc base image (python:3.12-slim) where ``imagecodecs`` installs from a
prebuilt wheel — no compiler needed. Home Assistant's Alpine container cannot build
imagecodecs, which is why this decoding lives here instead of in the integration.

Endpoint:  GET /?lat=<lat>&lon=<lon>   ->  {"values": {...}, "run": ..., ...}
           GET /health                ->  {"status": "ok"}
"""
from __future__ import annotations

import json
import math
import os
import re
import struct
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import imagecodecs
import numpy as np

import map_render

BASE_URL = os.environ.get(
    "RUC_BASE_URL", "https://opendata.dwd.de/weather/nwp/v1/m/icon-d2-ruc/p"
)
PORT = int(os.environ.get("RUC_PORT", "8092"))
MAX_FORECAST_HOUR = 27
HTTP_TIMEOUT = 60
UA = "ha-dwd-iconrad-ruc-sidecar/1.0"

# GRIB parameter -> (unit, transform)
PARAMS: dict[str, tuple[str, str]] = {
    "T_2M": ("°C", "kelvin_to_c"),
    "TD_2M": ("°C", "kelvin_to_c"),
    "RELHUM_2M": ("%", "identity"),
    "PMSL": ("hPa", "pa_to_hpa"),
    "CLCT": ("%", "identity"),
    "TOT_PREC": ("mm", "identity"),
    "U_10M": ("km/h", "ms_to_kmh"),
    "V_10M": ("km/h", "ms_to_kmh"),
    "VMAX_10M": ("km/h", "ms_to_kmh"),
    "WW": ("code", "identity"),
    "LPI": ("J/kg", "identity"),
}

_RUN_RE = re.compile(r'href="(\d{4}-\d{2}-\d{2}T\d{2})%3A(\d{2})/"')


def _transform(kind: str, v: float) -> float:
    if kind == "kelvin_to_c":
        return v - 273.15
    if kind == "pa_to_hpa":
        return v / 100.0
    if kind == "ms_to_kmh":
        return v * 3.6
    return v


# --------------------------------------------------------------------------- #
# HTTP fetch
# --------------------------------------------------------------------------- #
def _get(url: str) -> bytes | None:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def _get_text(url: str) -> str:
    data = _get(url)
    return data.decode("utf-8", "replace") if data else ""


def _latest_run() -> datetime:
    text = _get_text(f"{BASE_URL}/T_2M/r/")
    runs = sorted(
        {
            datetime.strptime(f"{m.group(1)}:{m.group(2)}", "%Y-%m-%dT%H:%M").replace(
                tzinfo=timezone.utc
            )
            for m in _RUN_RE.finditer(text)
        }
    )
    if not runs:
        raise RuntimeError("no ICON-D2-RUC runs published")
    return runs[-1]


def _step_url(param: str, run: datetime, fhr: int) -> str:
    run_enc = run.strftime("%Y-%m-%dT%H") + "%3A00"
    return f"{BASE_URL}/{param}/r/{run_enc}/s/PT{fhr:03d}H00M.grib2"


# --------------------------------------------------------------------------- #
# CCSDS GRIB2 decode (imagecodecs / libaec)
# --------------------------------------------------------------------------- #
def _u(b: bytes) -> int:
    return int.from_bytes(b, "big")


def _smint(raw: int, bits: int) -> int:
    return -(raw & ((1 << (bits - 1)) - 1)) if raw >> (bits - 1) else raw


def _sections(buf: bytes) -> dict[int, bytes]:
    total = _u(buf[8:16])
    pos, secs = 16, {}
    while pos < total - 4:
        if buf[pos:pos + 4] == b"7777":
            break
        ln = _u(buf[pos:pos + 4])
        secs[buf[pos + 4]] = buf[pos:pos + ln]
        pos += ln
    return secs


def decode_field(grib: bytes) -> np.ndarray:
    """Decode a CCSDS-packed GRIB2 message to a full numpy field (NaN = missing)."""
    s = _sections(grib)
    s3, s5, s6, s7 = s[3], s[5], s[6], s[7]
    gridpts = _u(s3[6:10])
    ndp = _u(s5[5:9])
    ref = struct.unpack(">f", s5[11:15])[0]
    binscale = _smint(_u(s5[15:17]), 16)
    decscale = _smint(_u(s5[17:19]), 16)
    nbits = s5[19]
    block = s5[22]
    rsi = _u(s5[23:25])
    bmind = s6[5]

    if nbits == 0:
        # Constant field (e.g. TOT_PREC at forecast hour 0): no coded payload,
        # every present point equals the reference value.
        n = ndp if bmind == 0 else gridpts
        vals = np.full(n, ref / (10.0**decscale))
        if bmind == 0:
            mask = np.unpackbits(np.frombuffer(s6[6:], dtype=np.uint8))[:gridpts].astype(bool)
            full = np.full(gridpts, np.nan)
            full[mask] = vals
            return full
        return vals

    bps = (nbits + 7) // 8
    out = np.zeros(gridpts + 256, dtype=f"u{bps}")
    raw = np.asarray(
        imagecodecs.aec_decode(
            s7[5:], bitspersample=nbits, flags=8, blocksize=block, rsi=rsi, out=out
        )
    ).ravel()
    n = ndp if bmind == 0 else gridpts
    vals = (ref + raw[:n].astype(np.float64) * (2.0**binscale)) / (10.0**decscale)

    if bmind == 0:
        mask = np.unpackbits(np.frombuffer(s6[6:], dtype=np.uint8))[:gridpts].astype(bool)
        full = np.full(gridpts, np.nan)
        full[mask] = vals
        return full
    return vals


# --------------------------------------------------------------------------- #
# Decode orchestration with caching
# --------------------------------------------------------------------------- #
_LOCK = threading.Lock()
_grid: tuple[np.ndarray, np.ndarray] | None = None  # (clat, clon)
_resampler: map_render.Resampler | None = None
_field_cache: dict[tuple, np.ndarray] = {}
_cache_run: datetime | None = None
_idx_cache: dict[tuple[float, float], tuple[int, float, float, float]] = {}


def _forecast_hour(run: datetime) -> int:
    return max(
        0,
        min(round((datetime.now(timezone.utc) - run).total_seconds() / 3600.0),
            MAX_FORECAST_HOUR),
    )


def _runs_desc() -> list[datetime]:
    """All published runs, newest first."""
    text = _get_text(f"{BASE_URL}/T_2M/r/")
    runs = {
        datetime.strptime(f"{m.group(1)}:{m.group(2)}", "%Y-%m-%dT%H:%M").replace(
            tzinfo=timezone.utc
        )
        for m in _RUN_RE.finditer(text)
    }
    return sorted(runs, reverse=True)


def _run_has_step(run: datetime, fhr: int, sample_param: str = "T_2M") -> bool:
    run_enc = run.strftime("%Y-%m-%dT%H") + "%3A00"
    listing = _get_text(f"{BASE_URL}/{sample_param}/r/{run_enc}/s/")
    return f"PT{fhr:03d}H00M.grib2" in listing


def _run_for_step(fhr: int, tries: int = 4) -> datetime:
    """Newest published run that actually has forecast step `fhr`.

    Runs publish their steps incrementally, so a just-started run may not have a
    requested future step yet — fall back to an older, complete run.
    """
    runs = _runs_desc()
    if not runs:
        raise RuntimeError("no ICON-D2-RUC runs published")
    for run in runs[:tries]:
        if _run_has_step(run, fhr):
            return run
    return runs[0]


def _field(run: datetime, param: str, fhr: int) -> np.ndarray | None:
    """Decode a parameter field, caching per (run, param, forecast hour)."""
    ck = (run.isoformat(), param, fhr)
    field = _field_cache.get(ck)
    if field is None:
        raw = _get(_step_url(param, run, fhr))
        if raw is None:
            return None
        field = decode_field(raw)
        _field_cache[ck] = field
    return field


def _ensure_grid(run: datetime) -> None:
    global _grid
    if _grid is not None:
        return
    clat_raw = _get(_step_url("CLAT", run, 0))
    clon_raw = _get(_step_url("CLON", run, 0))
    if clat_raw is None or clon_raw is None:
        raise RuntimeError("RUC coordinate fields (CLAT/CLON) unavailable")
    clat = decode_field(clat_raw)
    clon = decode_field(clon_raw)
    if np.nanmax(np.abs(clat)) < 7:  # radians -> degrees, just in case
        clat, clon = np.degrees(clat), np.degrees(clon)
    _grid = (clat, clon)


def _ensure_resampler() -> map_render.Resampler:
    global _resampler
    if _resampler is None:
        clat, clon = _grid
        _resampler = map_render.Resampler(clat, clon)
    return _resampler


def _nearest(lat: float, lon: float) -> tuple[int, float, float, float]:
    key = (round(lat, 5), round(lon, 5))
    if key in _idx_cache:
        return _idx_cache[key]
    clat, clon = _grid
    d2 = (clat - lat) ** 2 + (math.cos(math.radians(lat)) * (clon - lon)) ** 2
    idx = int(np.nanargmin(d2))
    res = (idx, float(clat[idx]), float(clon[idx]), float(math.sqrt(d2[idx]) * 111.0))
    _idx_cache[key] = res
    return res


def _prune_cache(keep_runs: set[str]) -> None:
    """Drop cached fields for runs other than the ones we still care about."""
    for key in [k for k in _field_cache if k[0] not in keep_runs]:
        del _field_cache[key]


def _select_run(fhr: int) -> datetime:
    """Choose a run that has step `fhr`, ensure the grid, and bound the cache."""
    global _cache_run
    run = _run_for_step(fhr)
    if _cache_run != run:
        _cache_run = run
    _prune_cache({run.isoformat()})
    _ensure_grid(run)
    return run


def query(lat: float, lon: float) -> dict:
    with _LOCK:
        fhr = _forecast_hour(_runs_desc()[0])
        run = _select_run(fhr)
        idx, glat, glon, dist = _nearest(lat, lon)

        values: dict[str, float] = {}
        for param, (_unit, kind) in PARAMS.items():
            field = _field(run, param, fhr)
            if field is None:
                continue
            v = field[idx]
            if v == v:  # not NaN
                values[param] = round(_transform(kind, float(v)), 3)

        return {
            "values": values,
            "run": run.isoformat(),
            "forecast_hour": fhr,
            "valid_time": (run + timedelta(hours=fhr)).isoformat(),
            "grid_lat": round(glat, 4),
            "grid_lon": round(glon, 4),
            "grid_distance_km": round(dist, 2),
        }


def map_query(lat: float, lon: float, layer: str, hour, area: str, place: str) -> bytes:
    """Render and return the RUC map PNG for the given controls."""
    if layer not in map_render.LAYERS:
        layer = "sigwx"
    if area not in map_render.AREAS:
        area = "Mittel"
    with _LOCK:
        if hour in (None, "auto", ""):
            fhr = _forecast_hour(_runs_desc()[0])
        else:
            fhr = max(0, min(int(hour), MAX_FORECAST_HOUR))
        run = _select_run(fhr)
        resampler = _ensure_resampler()

        _label, params = map_render.LAYERS[layer]
        fields: dict[str, np.ndarray] = {}
        for param in params:
            f = _field(run, param, fhr)
            if f is not None:
                fields[param] = f
        if not fields:
            raise RuntimeError("no RUC fields available for this layer/step")

        half_lat, half_lon, zoom = map_render.AREAS[area]
        cfg = map_render.MapConfig(lat, lon, half_lat, half_lon, zoom)
        # Show local time (set TZ, e.g. Europe/Berlin, on the container) to match
        # the ICON-D2 map's "… Uhr" labels.
        valid_local = (run + timedelta(hours=fhr)).astimezone()
        run_local = run.astimezone()
        label = (
            f"ICON-D2-RUC · {map_render.LAYERS[layer][0]} · "
            f"{valid_local:%d.%m. %H:%M} Uhr · Lauf {run_local:%H} Uhr +{fhr} h"
        )
        return map_render.render_map(fields, resampler, cfg, label, layer, place)


# --------------------------------------------------------------------------- #
# HTTP server
# --------------------------------------------------------------------------- #
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_png(self, body: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path == "/health":
            self._send(200, {"status": "ok"})
            return
        qs = parse_qs(parsed.query)
        try:
            lat = float(qs["lat"][0])
            lon = float(qs["lon"][0])
        except (KeyError, ValueError):
            self._send(400, {"error": "lat and lon query params required"})
            return

        if parsed.path == "/map":
            try:
                png = map_query(
                    lat, lon,
                    qs.get("layer", ["sigwx"])[0],
                    qs.get("hour", ["auto"])[0],
                    qs.get("area", ["Mittel"])[0],
                    qs.get("name", [""])[0],
                )
                self._send_png(png)
            except Exception as err:  # noqa: BLE001
                self._send(502, {"error": f"{type(err).__name__}: {err}"})
            return

        try:
            t0 = time.time()
            result = query(lat, lon)
            result["decode_seconds"] = round(time.time() - t0, 2)
            self._send(200, result)
        except Exception as err:  # noqa: BLE001
            self._send(502, {"error": f"{type(err).__name__}: {err}"})

    def log_message(self, *args) -> None:  # quieter logs
        pass


def main() -> None:
    print(f"RUC sidecar listening on :{PORT}  (base={BASE_URL})", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
