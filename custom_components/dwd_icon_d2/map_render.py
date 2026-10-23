"""Render ICON-D2 model maps (numpy + Pillow).

All functions here are blocking (GRIB decode, tile I/O, image compositing) and
are meant to be called from an executor, never the event loop.
"""
from __future__ import annotations

import bz2
import io
import math
import os
import struct
import urllib.request
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from PIL import Image, ImageDraw, ImageFont

TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
TILE_UA = "ha-dwd-iconrad/0.1 (Home Assistant custom integration)"

# WMO ww code -> RGB for the significant-weather overlay.
SIG_COLORS: dict[int, tuple[int, int, int]] = {
    45: (238, 226, 66), 48: (238, 226, 66),
    51: (158, 222, 84), 53: (74, 184, 74), 55: (22, 122, 22),
    61: (158, 222, 84), 63: (74, 184, 74), 65: (22, 122, 22),
    80: (158, 222, 84), 81: (74, 184, 74), 82: (22, 122, 22),
    56: (246, 170, 210), 57: (246, 170, 210),
    66: (226, 72, 160), 67: (226, 72, 160),
    68: (128, 214, 230), 69: (128, 214, 230),
    83: (128, 214, 230), 84: (128, 214, 230),
    71: (176, 202, 255), 77: (176, 202, 255), 85: (176, 202, 255),
    73: (92, 140, 255),
    75: (32, 72, 200), 86: (32, 72, 200),
    95: (226, 84, 226), 96: (150, 32, 180), 99: (150, 32, 180),
}
SIG_LEGEND = [
    ("Nebel", (238, 226, 66)), ("Regen", (74, 184, 74)),
    ("gefr. Regen", (226, 72, 160)), ("Schneeregen", (128, 214, 230)),
    ("Schnee", (92, 140, 255)), ("Gewitter", (226, 84, 226)),
]

# Continuous colour scales: (value, (r, g, b)) control points, ascending.
TEMP_PTS = [(-15, (70, 0, 120)), (-5, (0, 70, 190)), (0, (0, 150, 215)),
            (5, (0, 200, 150)), (10, (130, 215, 90)), (15, (225, 225, 70)),
            (20, (240, 175, 45)), (25, (240, 120, 35)), (30, (220, 50, 45)),
            (37, (150, 0, 60))]
PRECIP_PTS = [(0.1, (190, 225, 250)), (1, (120, 180, 235)), (2, (60, 120, 220)),
              (5, (70, 180, 95)), (10, (225, 215, 70)), (20, (240, 150, 45)),
              (40, (220, 55, 45)), (80, (150, 20, 120))]
WIND_PTS = [(2, (140, 205, 140)), (10, (95, 200, 95)), (20, (225, 225, 70)),
            (35, (240, 165, 45)), (50, (240, 95, 45)), (70, (210, 45, 120)),
            (100, (140, 20, 150))]
CLOUD_PTS = [(0, (255, 255, 255)), (50, (150, 150, 155)), (100, (70, 70, 75))]
# Radar rain-rate palette (mm/h), light drizzle -> torrential.
RADAR_PTS = [(0.1, (180, 220, 250)), (0.5, (120, 175, 235)), (1, (70, 120, 220)),
             (2, (70, 180, 95)), (5, (225, 215, 70)), (10, (240, 150, 45)),
             (20, (220, 55, 45)), (50, (170, 20, 120)), (100, (120, 10, 120))]
# Lightning Potential Index palette (J/kg): faint yellow -> electric violet.
LPI_PTS = [(0.5, (255, 244, 150)), (2, (255, 210, 70)), (6, (250, 150, 40)),
           (15, (232, 70, 45)), (40, (176, 24, 120)), (100, (120, 8, 150))]


@dataclass
class MapConfig:
    center_lat: float
    center_lon: float
    half_lat: float = 0.66
    half_lon: float = 1.12
    zoom: int = 9
    tile_dir: str = "/tmp"


# --------------------------------------------------------------------------- #
# GRIB2 full-field decode (first message only)
# --------------------------------------------------------------------------- #
def _smint(raw: int, bits: int) -> int:
    return -(raw & ((1 << (bits - 1)) - 1)) if raw >> (bits - 1) else raw


def _sections(buf: bytes) -> dict[int, bytes]:
    total = int.from_bytes(buf[8:16], "big")
    pos, secs = 16, {}
    while pos < total - 4:
        if buf[pos:pos + 4] == b"7777":
            break
        ln = int.from_bytes(buf[pos:pos + 4], "big")
        secs[buf[pos + 4]] = buf[pos:pos + ln]
        pos += ln
    return secs


class Field:
    def __init__(self, grid, la1, lo1, di, dj):
        self.grid = grid
        self.nj, self.ni = grid.shape
        self.la1, self.lo1, self.di, self.dj = la1, lo1, di, dj

    def sample(self, lat, lon):
        q = np.where(lon < self.lo1, lon + 360.0, lon)
        i = np.round((q - self.lo1) / self.di).astype(np.int64)
        j = np.round((lat - self.la1) / self.dj).astype(np.int64)
        valid = (i >= 0) & (i < self.ni) & (j >= 0) & (j < self.nj)
        out = self.grid[np.clip(j, 0, self.nj - 1), np.clip(i, 0, self.ni - 1)].astype(float)
        out[~valid] = np.nan
        return out


def decode_field(grib: bytes) -> Field:
    s = _sections(grib)
    s3, s5, s6, s7 = s[3], s[5], s[6], s[7]
    ni = int.from_bytes(s3[30:34], "big")
    nj = int.from_bytes(s3[34:38], "big")
    la1 = _smint(int.from_bytes(s3[46:50], "big"), 32) * 1e-6
    lo1 = _smint(int.from_bytes(s3[50:54], "big"), 32) * 1e-6
    di = int.from_bytes(s3[63:67], "big") * 1e-6
    dj = int.from_bytes(s3[67:71], "big") * 1e-6

    ref = struct.unpack(">f", s5[11:15])[0]
    binscale = _smint(int.from_bytes(s5[15:17], "big"), 16)
    decscale = _smint(int.from_bytes(s5[17:19], "big"), 16)
    nbits = s5[19]
    npts = ni * nj

    mask = (np.unpackbits(np.frombuffer(s6[6:], dtype=np.uint8))[:npts].astype(bool)
            if s6[5] == 0 else None)
    n_present = int(mask.sum()) if mask is not None else npts

    if nbits == 0:
        vals = np.full(n_present, ref)
    else:
        if nbits == 8:
            raw = np.frombuffer(s7[5:], dtype=np.uint8)[:n_present].astype(np.int64)
        elif nbits == 16:
            raw = np.frombuffer(s7[5:], dtype=">u2")[:n_present].astype(np.int64)
        else:
            bits = np.unpackbits(np.frombuffer(s7[5:], dtype=np.uint8))
            bits = bits[: n_present * nbits].reshape(n_present, nbits)
            raw = bits.astype(np.int64) @ (1 << np.arange(nbits - 1, -1, -1)).astype(np.int64)
        vals = (ref + raw * (2.0 ** binscale)) / (10.0 ** decscale)

    full = np.full(npts, np.nan)
    if mask is not None:
        full[mask] = vals
    else:
        full = vals
    return Field(full.reshape(nj, ni), la1, lo1, di, dj)


def decode_field_bz2(raw_bz2: bytes) -> Field:
    return decode_field(bz2.decompress(raw_bz2))


# --------------------------------------------------------------------------- #
# Web-Mercator + OSM tiles
# --------------------------------------------------------------------------- #
def _px(lon, lat, z):
    n = 2 ** z
    x = (lon + 180.0) / 360.0 * n * 256.0
    s = math.sin(math.radians(lat))
    y = (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n * 256.0
    return x, y


def _tile(z, x, y, tile_dir):
    path = os.path.join(tile_dir, f"{z}_{x}_{y}.png")
    if not os.path.exists(path):
        req = urllib.request.Request(TILE_URL.format(z=z, x=x, y=y),
                                     headers={"User-Agent": TILE_UA})
        with urllib.request.urlopen(req, timeout=30) as r:
            data = r.read()
        with open(path, "wb") as f:
            f.write(data)
    try:
        return Image.open(path).convert("RGB")
    except Exception:
        return Image.new("RGB", (256, 256), (222, 222, 222))


def _base(cfg: MapConfig):
    os.makedirs(cfg.tile_dir, exist_ok=True)
    lat_max, lat_min = cfg.center_lat + cfg.half_lat, cfg.center_lat - cfg.half_lat
    lon_min, lon_max = cfg.center_lon - cfg.half_lon, cfg.center_lon + cfg.half_lon
    x0, y0 = _px(lon_min, lat_max, cfg.zoom)
    x1, y1 = _px(lon_max, lat_min, cfg.zoom)
    tx0, tx1 = int(x0 // 256), int(x1 // 256)
    ty0, ty1 = int(y0 // 256), int(y1 // 256)
    big = Image.new("RGB", ((tx1 - tx0 + 1) * 256, (ty1 - ty0 + 1) * 256))
    for tx in range(tx0, tx1 + 1):
        for ty in range(ty0, ty1 + 1):
            big.paste(_tile(cfg.zoom, tx, ty, cfg.tile_dir), ((tx - tx0) * 256, (ty - ty0) * 256))
    base = big.crop((int(x0 - tx0 * 256), int(y0 - ty0 * 256),
                     int(x1 - tx0 * 256), int(y1 - ty0 * 256)))
    return base, (x0, y0)


def _pixel_lonlat(x0, y0, W, H, z):
    n = 2 ** z
    lon = (x0 + np.arange(W)) / (n * 256.0) * 360.0 - 180.0
    yy = 1 - 2 * (y0 + np.arange(H)) / (n * 256.0)
    lat = np.degrees(np.arctan(np.sinh(np.pi * yy)))
    return np.meshgrid(lon, lat)


# --------------------------------------------------------------------------- #
# Colour helpers
# --------------------------------------------------------------------------- #
def _sig_lut() -> np.ndarray:
    lut = np.zeros((100, 4), dtype=np.uint8)
    for code, (r, g, b) in SIG_COLORS.items():
        lut[code] = (r, g, b, 205)
    return lut


def _colormap(vals, pts):
    xs = [p[0] for p in pts]
    v = np.nan_to_num(vals, nan=xs[0])
    r = np.interp(v, xs, [p[1][0] for p in pts])
    g = np.interp(v, xs, [p[1][1] for p in pts])
    b = np.interp(v, xs, [p[1][2] for p in pts])
    return np.stack([r, g, b], axis=-1)


def _color_at(val, pts):
    xs = [p[0] for p in pts]
    return tuple(int(np.interp(val, xs, [p[1][k] for p in pts])) for k in range(3)) + (255,)


def _blend(canvas, color, alpha):
    a = alpha[..., None] if hasattr(alpha, "ndim") and alpha.ndim == 2 else alpha
    return canvas * (1 - a) + np.asarray(color, dtype=np.float32) * a


# Ship a full-coverage TTF with the integration. The Home Assistant container
# has no guaranteed system font, and Pillow's built-in fallback lacks ä/ö/ü/ß
# glyphs (they render as .notdef boxes), so the bundled font is tried first to
# keep the German legends correct everywhere.
_BUNDLED_FONT = os.path.join(os.path.dirname(__file__), "fonts", "DejaVuSans.ttf")


@lru_cache(maxsize=None)
def _font(size):
    for p in (_BUNDLED_FONT,
              "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
              "/usr/share/fonts/dejavu/DejaVuSans.ttf"):
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    try:
        return ImageFont.load_default(size)
    except TypeError:
        return ImageFont.load_default()


# --------------------------------------------------------------------------- #
# Rendering
# --------------------------------------------------------------------------- #
def render_map(fields: dict[str, Field], cfg: MapConfig, label: str,
               layer: str = "sigwx", place: str = "") -> bytes:
    base, (x0, y0) = _base(cfg)
    W, H = base.size
    lon2d, lat2d = _pixel_lonlat(x0, y0, W, H, cfg.zoom)
    canvas = np.asarray(base).astype(np.float32)
    arrows = False
    legend: tuple = ("sig",)

    if layer == "sigwx":
        if "clct" in fields:
            cf = np.clip(np.nan_to_num(fields["clct"].sample(lat2d, lon2d)) / 100.0, 0, 1)
            canvas = _blend(canvas, (120, 120, 120), cf * 0.5)
        if "ww" in fields:
            ww = np.clip(np.nan_to_num(fields["ww"].sample(lat2d, lon2d)).astype(int), 0, 99)
            rgba = _sig_lut()[ww]
            canvas = _blend(canvas, rgba[..., :3].astype(np.float32),
                            rgba[..., 3].astype(np.float32) / 255.0)
        arrows = True
    elif layer == "clouds":
        cf = np.clip(np.nan_to_num(fields["clct"].sample(lat2d, lon2d)) / 100.0, 0, 1)
        canvas = _blend(canvas, (110, 110, 115), cf * 0.8)
        legend = ("bar", CLOUD_PTS, "%", "Bewölkung")
    elif layer == "precip":
        pr = np.nan_to_num(fields["precip"].sample(lat2d, lon2d))
        canvas = _blend(canvas, _colormap(pr, PRECIP_PTS), np.clip(pr / 0.3, 0, 1) * 0.8)
        arrows = True
        legend = ("bar", PRECIP_PTS, "mm", "Niederschlag (summiert seit Lauf)")
    elif layer == "temp":
        t = np.nan_to_num(fields["t2m"].sample(lat2d, lon2d) - 273.15, nan=-15.0)
        canvas = _blend(canvas, _colormap(t, TEMP_PTS), 0.55)
        legend = ("bar", TEMP_PTS, "°C", "Temperatur 2 m")
    elif layer == "wind":
        spd = np.nan_to_num(np.hypot(fields["u"].sample(lat2d, lon2d),
                                     fields["v"].sample(lat2d, lon2d))) * 3.6
        canvas = _blend(canvas, _colormap(spd, WIND_PTS), 0.6)
        arrows = True
        legend = ("bar", WIND_PTS, "km/h", "Wind 10 m")

    img = Image.fromarray(np.clip(canvas, 0, 255).astype(np.uint8), "RGB")
    draw = ImageDraw.Draw(img, "RGBA")

    if arrows and "u" in fields and "v" in fields:
        _wind_arrows(draw, fields["u"], fields["v"], lat2d, lon2d, W, H)

    mx, my = _px(cfg.center_lon, cfg.center_lat, cfg.zoom)
    mx, my = mx - x0, my - y0
    draw.ellipse([mx - 5, my - 5, mx + 5, my + 5], fill=(200, 0, 0, 255),
                 outline=(255, 255, 255, 255))
    if place:
        draw.text((mx + 8, my - 8), place, fill=(0, 0, 0, 255), font=_font(15),
                  stroke_width=2, stroke_fill=(255, 255, 255, 220))

    draw.rectangle([0, 0, W, 22], fill=(0, 0, 0, 150))
    draw.text((6, 3), label, fill=(255, 255, 255, 255), font=_font(15))

    if legend[0] == "sig":
        _legend_categorical(draw, W, H)
    else:
        _colorbar(draw, W, H, legend[1], legend[2], legend[3])

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _wind_arrows(draw, uf, vf, lat2d, lon2d, W, H, step=40):
    for py in range(step // 2, H, step):
        for pxx in range(step // 2, W, step):
            la = np.array([[lat2d[py, pxx]]])
            lo = np.array([[lon2d[py, pxx]]])
            u = uf.sample(la, lo)[0, 0]
            v = vf.sample(la, lo)[0, 0]
            if np.isnan(u) or np.isnan(v) or math.hypot(u, v) < 0.5:
                continue
            dx, dy = u * 1.6, -v * 1.6
            draw.line([(pxx, py), (pxx + dx, py + dy)], fill=(30, 30, 30, 150), width=1)
            ang = math.atan2(dy, dx)
            for da in (2.6, -2.6):
                draw.line([(pxx + dx, py + dy),
                           (pxx + dx + 4 * math.cos(ang + da), py + dy + 4 * math.sin(ang + da))],
                          fill=(30, 30, 30, 150), width=1)


# The colour key sits flush against the bottom edge, with its title directly
# above it. Sizes come from the font metrics so the title and the key never
# overlap, and the swatches wrap onto extra rows on narrow maps so no label is
# ever clipped — the panel stays fully visible and legible at any rendered size.
LEGEND_PAD = 5
LEGEND_SWATCH = 14
LEGEND_ROW_H = 19


def _legend_rows(draw, items, font, max_w):
    """Greedy-wrap ``(label, kind, colour)`` items into rows no wider than max_w."""
    rows: list[list] = []
    row: list = []
    x = 0
    for label, kind, color in items:
        w = LEGEND_SWATCH + 4 + int(draw.textlength(label, font=font)) + 14
        if row and x + w > max_w:
            rows.append(row)
            row, x = [], 0
        row.append((label, kind, color, x))
        x += w
    if row:
        rows.append(row)
    return rows


def _legend_items(draw, W, H, title, items, bottom=None):
    """Draw a titled colour key anchored to ``bottom`` (default: the map's
    bottom edge). Returns the panel height so panels can be stacked."""
    if bottom is None:
        bottom = H
    f = _font(12)
    tf = _font(13)
    rows = _legend_rows(draw, items, f, W - 2 * LEGEND_PAD)
    th = draw.textbbox((0, 0), "Ag", font=tf)[3] + 3
    panel_h = LEGEND_PAD + th + len(rows) * LEGEND_ROW_H + LEGEND_PAD
    top = bottom - panel_h
    draw.rectangle([0, top, W, bottom], fill=(0, 0, 0, 190))
    draw.text((LEGEND_PAD, top + LEGEND_PAD), title,
              fill=(255, 255, 255, 255), font=tf)
    y0 = top + LEGEND_PAD + th
    for ri, row in enumerate(rows):
        for label, kind, color, x in row:
            sx = LEGEND_PAD + x
            sy = y0 + ri * LEGEND_ROW_H + 2
            if kind == "swatch":
                draw.rectangle([sx, sy, sx + LEGEND_SWATCH, sy + LEGEND_SWATCH],
                               fill=color + (255,))
                draw.text((sx + LEGEND_SWATCH + 4, sy), label,
                          fill=(255, 255, 255, 255), font=f)
            elif kind == "ring":
                draw.ellipse([sx, sy, sx + LEGEND_SWATCH, sy + LEGEND_SWATCH],
                             outline=color + (255,), width=2)
                draw.text((sx + LEGEND_SWATCH + 4, sy), label,
                          fill=(255, 255, 255, 255), font=f)
            else:  # coloured text marker, e.g. "H = Hagel"
                draw.text((sx, sy), label, fill=color + (255,), font=f)
    return panel_h


def _legend_categorical(draw, W, H):
    _legend_items(draw, W, H, "Signifikantes Wetter",
                  [(name, "swatch", col) for name, col in SIG_LEGEND])


def _colorbar(draw, W, H, pts, unit, title, bottom=None):
    """Draw a titled colour bar anchored to ``bottom`` (default: the map's
    bottom edge). Returns the panel height so panels can be stacked."""
    if bottom is None:
        bottom = H
    tf = _font(13)
    sf = _font(10)
    th = draw.textbbox((0, 0), "Ag", font=tf)[3] + 3
    tick_h = draw.textbbox((0, 0), "0", font=sf)[3] + 2
    bar_h = 10
    panel_h = LEGEND_PAD + th + bar_h + 2 + tick_h + LEGEND_PAD
    top = bottom - panel_h
    draw.rectangle([0, top, W, bottom], fill=(0, 0, 0, 190))
    draw.text((LEGEND_PAD, top + LEGEND_PAD), f"{title}  [{unit}]",
              fill=(255, 255, 255, 255), font=tf)
    bx0, bx1 = LEGEND_PAD, W - LEGEND_PAD
    by = top + LEGEND_PAD + th
    barw = bx1 - bx0
    vmin, vmax = pts[0][0], pts[-1][0]
    for px in range(barw):
        val = vmin + (vmax - vmin) * px / barw
        draw.line([(bx0 + px, by), (bx0 + px, by + bar_h)], fill=_color_at(val, pts))
    for val, _c in pts:
        xp = bx0 + int((val - vmin) / (vmax - vmin) * barw)
        draw.line([(xp, by), (xp, by + bar_h)], fill=(0, 0, 0, 200))
        lab = f"{val:g}"
        lw = int(draw.textlength(lab, font=sf))
        lx = min(max(xp - lw // 2, bx0), bx1 - lw)
        draw.text((lx, by + bar_h + 1), lab, fill=(255, 255, 255, 255), font=sf)
    return panel_h


# --------------------------------------------------------------------------- #
# DWD RADOLAN RV radar nowcast (DE1200 grid)
# --------------------------------------------------------------------------- #
# Grid constants mirror dwd_radar.py, vectorised here for the pull-resample.
_RAD_ER = 6370.040
_RAD_PHI0 = math.radians(60.0)
_RAD_LAM0 = 10.0
_RAD_J0, _RAD_I0 = 470, 600
_RAD_RES = 1.0
_RAD_NROWS, _RAD_NCOLS = 1200, 1100


def _rad_xy(lon, lat):
    """Vectorised RADOLAN forward projection: (lon, lat) -> (x, y) km."""
    phi = np.radians(lat)
    lam = np.radians(lon - _RAD_LAM0)
    m = (1.0 + math.sin(_RAD_PHI0)) / (1.0 + np.sin(phi))
    return (_RAD_ER * m * np.cos(phi) * np.sin(lam),
            -_RAD_ER * m * np.cos(phi) * np.cos(lam))


_RAD_XLL = float(_rad_xy(9.0, 51.0)[0]) - _RAD_J0
_RAD_YLL = float(_rad_xy(9.0, 51.0)[1]) - _RAD_I0


def decode_radar_grid(grid) -> np.ndarray:
    """Turn one RV step (dwd_radar.RadarGrid) into an mm/h grid (nan = no coverage)."""
    s = grid.samples
    # ODIM stores the north row first; flip to the south->north row order above.
    a = np.frombuffer(s.data, dtype=s.dtype).reshape(s.shape)[::-1]
    # raw * gain + offset is the 5-minute accumulation in mm -> * 12 = mm/h.
    mmh = (a.astype(np.float32) * grid.gain + grid.offset) * 12.0
    mmh[a == grid.undetect] = 0.0
    return np.where(a == grid.nodata, np.nan, mmh)


def _radar_sample(grid: np.ndarray, lat2d, lon2d) -> np.ndarray:
    """Nearest-cell pull of the radar grid onto the output raster."""
    x, y = _rad_xy(lon2d, lat2d)
    col = np.round((x - _RAD_XLL) / _RAD_RES).astype(np.int64)
    row = np.round((y - _RAD_YLL) / _RAD_RES).astype(np.int64)
    valid = (col >= 0) & (col < _RAD_NCOLS) & (row >= 0) & (row < _RAD_NROWS)
    out = grid[np.clip(row, 0, _RAD_NROWS - 1), np.clip(col, 0, _RAD_NCOLS - 1)]
    return np.where(valid, out, np.nan)


# --------------------------------------------------------------------------- #
# ICON-D2-RUC on the native icosahedral grid (builtin mode, no scipy)
# --------------------------------------------------------------------------- #
class NativeResampler:
    """Nearest-point lookup from raster pixels to the native grid, scipy-free.

    The sidecar uses a cKDTree for this; Home Assistant's container has no
    scipy, so instead the ~542k native points are rasterised once into a fine
    lat/lon bin grid (~2 km bins, i.e. the model's own cell size), small gaps
    are closed by a few neighbour-propagation passes, and pixel lookups become
    O(1). At ICON-D2-RUC's 2.2 km resolution the result is visually identical
    to a true nearest-neighbour query.
    """

    BIN_DEG_LAT = 0.018  # ~2.0 km
    BIN_DEG_LON = 0.028  # ~2.0 km at 50N

    def __init__(self, clat: np.ndarray, clon: np.ndarray) -> None:
        ok = np.isfinite(clat) & np.isfinite(clon)
        self._lat0 = float(np.min(clat[ok])) - self.BIN_DEG_LAT
        self._lon0 = float(np.min(clon[ok])) - self.BIN_DEG_LON
        nrow = int((float(np.max(clat[ok])) - self._lat0) / self.BIN_DEG_LAT) + 2
        ncol = int((float(np.max(clon[ok])) - self._lon0) / self.BIN_DEG_LON) + 2
        idx = np.full((nrow, ncol), -1, dtype=np.int32)
        r = ((clat[ok] - self._lat0) / self.BIN_DEG_LAT).astype(np.int64)
        c = ((clon[ok] - self._lon0) / self.BIN_DEG_LON).astype(np.int64)
        idx[r, c] = np.flatnonzero(ok).astype(np.int32)
        # Close single-bin gaps (grid points don't land in every bin). Three
        # passes ≈ 6 km reach; bins further outside the model domain stay -1
        # and render as "no data". np.roll wrap-around only touches the
        # outermost border bins, which lie outside the domain anyway.
        for _ in range(3):
            empty = idx < 0
            if not empty.any():
                break
            for axis, shift in ((0, 1), (0, -1), (1, 1), (1, -1)):
                cand = np.roll(idx, shift, axis=axis)
                fill = empty & (idx < 0) & (cand >= 0)
                idx[fill] = cand[fill]
        self._idx = idx

    def indices(self, lat2d: np.ndarray, lon2d: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Return (point index, validity mask) for every raster pixel."""
        r = ((lat2d - self._lat0) / self.BIN_DEG_LAT).astype(np.int64)
        c = ((lon2d - self._lon0) / self.BIN_DEG_LON).astype(np.int64)
        inside = (r >= 0) & (r < self._idx.shape[0]) & (c >= 0) & (c < self._idx.shape[1])
        idx = self._idx[np.clip(r, 0, self._idx.shape[0] - 1),
                        np.clip(c, 0, self._idx.shape[1] - 1)]
        valid = inside & (idx >= 0)
        return np.where(valid, idx, 0), valid


def render_ruc_native(fields: dict[str, np.ndarray], resampler: NativeResampler,
                      cfg: MapConfig, label: str, layer: str, place: str = "") -> bytes:
    """Render a RUC layer from native-grid fields (mirrors the sidecar map)."""
    base, (x0, y0) = _base(cfg)
    W, H = base.size
    lon2d, lat2d = _pixel_lonlat(x0, y0, W, H, cfg.zoom)
    idx, valid = resampler.indices(lat2d, lon2d)

    def grid(param):
        return np.where(valid, fields[param][idx], np.nan)

    canvas = np.asarray(base).astype(np.float32)
    arrows = False
    legend: tuple = ("sig",)

    if layer == "sigwx":
        if "CLCT" in fields:
            cf = np.clip(np.nan_to_num(grid("CLCT")) / 100.0, 0, 1)
            canvas = _blend(canvas, (120, 120, 120), cf * 0.5)
        if "WW" in fields:
            ww = np.clip(np.nan_to_num(grid("WW")).astype(int), 0, 99)
            rgba = _sig_lut()[ww]
            canvas = _blend(canvas, rgba[..., :3].astype(np.float32),
                            rgba[..., 3].astype(np.float32) / 255.0)
        arrows = True
    elif layer == "clouds":
        cf = np.clip(np.nan_to_num(grid("CLCT")) / 100.0, 0, 1)
        canvas = _blend(canvas, (110, 110, 115), cf * 0.8)
        legend = ("bar", CLOUD_PTS, "%", "Bewölkung")
    elif layer == "precip":
        pr = np.nan_to_num(grid("TOT_PREC"))
        canvas = _blend(canvas, _colormap(pr, PRECIP_PTS), np.clip(pr / 0.3, 0, 1) * 0.8)
        arrows = True
        legend = ("bar", PRECIP_PTS, "mm", "Niederschlag (summiert seit Lauf)")
    elif layer == "temp":
        t = np.nan_to_num(grid("T_2M") - 273.15, nan=-15.0)
        canvas = _blend(canvas, _colormap(t, TEMP_PTS), 0.55)
        legend = ("bar", TEMP_PTS, "°C", "Temperatur 2 m")
    elif layer == "wind":
        spd = np.nan_to_num(np.hypot(grid("U_10M"), grid("V_10M"))) * 3.6
        canvas = _blend(canvas, _colormap(spd, WIND_PTS), 0.6)
        arrows = True
        legend = ("bar", WIND_PTS, "km/h", "Wind 10 m")
    elif layer == "lightning":
        lpi = np.nan_to_num(grid("LPI"))
        canvas = _blend(canvas, _colormap(lpi, LPI_PTS),
                        np.clip(lpi / 2.0, 0, 1) * 0.85)
        legend = ("bar", LPI_PTS, "J/kg", "Blitzpotenzial (LPI)")

    img = Image.fromarray(np.clip(canvas, 0, 255).astype(np.uint8), "RGB")
    draw = ImageDraw.Draw(img, "RGBA")

    if arrows and "U_10M" in fields and "V_10M" in fields:
        _wind_arrows_grid(draw, grid("U_10M"), grid("V_10M"), W, H)

    mx, my = _px(cfg.center_lon, cfg.center_lat, cfg.zoom)
    mx, my = mx - x0, my - y0
    draw.ellipse([mx - 5, my - 5, mx + 5, my + 5], fill=(200, 0, 0, 255),
                 outline=(255, 255, 255, 255))
    if place:
        draw.text((mx + 8, my - 8), place, fill=(0, 0, 0, 255), font=_font(15),
                  stroke_width=2, stroke_fill=(255, 255, 255, 220))

    draw.rectangle([0, 0, W, 22], fill=(0, 0, 0, 150))
    draw.text((6, 3), label, fill=(255, 255, 255, 255), font=_font(15))
    if legend[0] == "sig":
        _legend_categorical(draw, W, H)
    else:
        _colorbar(draw, W, H, legend[1], legend[2], legend[3])

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _wind_arrows_grid(draw, u_grid, v_grid, W, H, step=40):
    """Wind arrows sampled from already-resampled pixel grids."""
    for py in range(step // 2, H, step):
        for pxx in range(step // 2, W, step):
            u = float(u_grid[py, pxx])
            v = float(v_grid[py, pxx])
            if not np.isfinite(u) or not np.isfinite(v) or math.hypot(u, v) < 0.5:
                continue
            dx, dy = u * 1.6, -v * 1.6
            draw.line([(pxx, py), (pxx + dx, py + dy)], fill=(30, 30, 30, 150), width=1)
            ang = math.atan2(dy, dx)
            for da in (2.6, -2.6):
                draw.line([(pxx + dx, py + dy),
                           (pxx + dx + 4 * math.cos(ang + da), py + dy + 4 * math.sin(ang + da))],
                          fill=(30, 30, 30, 150), width=1)


# --------------------------------------------------------------------------- #
# DWD KONRAD3D convective-cell overlay
# --------------------------------------------------------------------------- #
# Severity band key -> outline RGB. Bands come from const.konrad_severity_band;
# the fill reuses the outline at low alpha.
KONRAD_SEV_COLORS: dict[str, tuple[int, int, int]] = {
    "weak": (245, 178, 10),      # deeper amber than pure yellow, for map contrast
    "moderate": (245, 140, 35),
    "strong": (225, 55, 45),
    "severe": (170, 20, 120),
    "none": (150, 150, 155),
}
_KONRAD_HAIL_COLOR = (60, 190, 230)
_KONRAD_MESO_COLOR = (150, 40, 200)
# Every coloured stroke is drawn over a dark casing so it stays visible on any
# map background — a light "weak" amber would otherwise vanish on light terrain.
_KONRAD_CASING = (25, 25, 25, 210)


def _cased_line(draw, pts, color, width=2, grow=3):
    """Draw a polyline as a dark casing with the colour on top."""
    draw.line(pts, fill=_KONRAD_CASING, width=width + grow, joint="curve")
    draw.line(pts, fill=color + (255,), width=width, joint="curve")


def _konrad_band(sev: float | None) -> str:
    if sev is None:
        return "none"
    if sev < 1.0:
        return "weak"
    if sev < 2.0:
        return "moderate"
    if sev < 3.0:
        return "strong"
    return "severe"


_KONRAD_LEGEND_ITEMS = [
    ("Schwach", "swatch", KONRAD_SEV_COLORS["weak"]),
    ("Mäßig", "swatch", KONRAD_SEV_COLORS["moderate"]),
    ("Kräftig", "swatch", KONRAD_SEV_COLORS["strong"]),
    ("Schwer", "swatch", KONRAD_SEV_COLORS["severe"]),
    ("H = Hagel", "text", _KONRAD_HAIL_COLOR),
    ("Mesozyklone", "ring", _KONRAD_MESO_COLOR),
]


def _draw_konrad_cells(draw, cells, project) -> None:
    """Draw the KONRAD3D cells (filled polygon, cased track + arrow, markers).

    ``project(lat, lon) -> (x, y)`` maps geo coordinates to pixels, so this is
    shared by the standalone cell map and the combined radar+cell map.
    """
    for cell in cells:
        band = _konrad_band(cell.get("severity"))
        color = KONRAD_SEV_COLORS[band]
        poly = cell.get("polygon") or []
        pts = [project(la, lo) for la, lo in poly]
        if len(pts) >= 3:
            # Fill for area, then a cased boundary so the outline reads clearly.
            draw.polygon(pts, fill=color + (95,))
            _cased_line(draw, [*pts, pts[0]], color, width=2, grow=2)
        cx, cy = project(cell["lat"], cell["lon"])

        # Forecast track: a line from the centroid through the extrapolated
        # centroids, with an arrowhead marking where the cell is heading.
        track = [project(la, lo) for la, lo in (cell.get("track") or [])]
        if track:
            _cased_line(draw, [(cx, cy), *track], color, width=3)
            ex, ey = track[-1]
            pxprev, pyprev = track[-2] if len(track) >= 2 else (cx, cy)
            ang = math.atan2(ey - pyprev, ex - pxprev)
            for da in (2.6, -2.6):
                _cased_line(draw, [(ex, ey),
                                   (ex + 10 * math.cos(ang + da),
                                    ey + 10 * math.sin(ang + da))],
                            color, width=3)

        draw.ellipse([cx - 5, cy - 5, cx + 5, cy + 5],
                     fill=color + (255,), outline=_KONRAD_CASING, width=2)
        if cell.get("has_meso"):
            draw.ellipse([cx - 10, cy - 10, cx + 10, cy + 10],
                         outline=_KONRAD_MESO_COLOR + (255,), width=2)
        if cell.get("has_hail"):
            draw.text((cx + 6, cy - 8), "H", fill=_KONRAD_HAIL_COLOR + (255,),
                      font=_font(14), stroke_width=2, stroke_fill=(0, 0, 0, 200))


def render_konrad(cells: list[dict], cfg: MapConfig, label: str,
                  place: str = "") -> bytes:
    """Render KONRAD3D cells (outline, motion, forecast track) over OSM tiles.

    ``cells`` are plain dicts (lat, lon, severity, has_hail, has_meso, polygon,
    track) so this stays decoupled from the parser. An empty list still renders
    the base map with a note, so the entity never shows a broken image.
    """
    base, (x0, y0) = _base(cfg)
    W, H = base.size
    img = base.convert("RGB")
    draw = ImageDraw.Draw(img, "RGBA")

    def project(lat: float, lon: float) -> tuple[float, float]:
        px, py = _px(lon, lat, cfg.zoom)
        return px - x0, py - y0

    _draw_konrad_cells(draw, cells, project)

    mx, my = project(cfg.center_lat, cfg.center_lon)
    draw.ellipse([mx - 5, my - 5, mx + 5, my + 5], fill=(200, 0, 0, 255),
                 outline=(255, 255, 255, 255))
    if place:
        draw.text((mx + 8, my - 8), place, fill=(0, 0, 0, 255), font=_font(15),
                  stroke_width=2, stroke_fill=(255, 255, 255, 220))

    if not cells:
        draw.text((W // 2 - 90, H // 2), "Keine Gewitterzellen erkannt",
                  fill=(255, 255, 255, 255), font=_font(14),
                  stroke_width=2, stroke_fill=(0, 0, 0, 180))

    draw.rectangle([0, 0, W, 22], fill=(0, 0, 0, 150))
    draw.text((6, 3), label, fill=(255, 255, 255, 255), font=_font(15))
    _legend_items(draw, W, H, "Gewitterzellen (KONRAD3D)", _KONRAD_LEGEND_ITEMS)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def render_radar(grid: np.ndarray, cfg: MapConfig, label: str, place: str = "") -> bytes:
    """Render the radar nowcast over OSM tiles for the configured extent."""
    base, (x0, y0) = _base(cfg)
    W, H = base.size
    lon2d, lat2d = _pixel_lonlat(x0, y0, W, H, cfg.zoom)
    canvas = np.asarray(base).astype(np.float32)

    rr = _radar_sample(grid, lat2d, lon2d)
    rain = np.nan_to_num(rr)
    # Drizzle stays translucent so the map reads through; downpours go opaque.
    alpha = np.clip(rain / 0.5, 0, 1) * 0.78 * (rain > 0)
    canvas = _blend(canvas, _colormap(rr, RADAR_PTS), alpha)

    img = Image.fromarray(np.clip(canvas, 0, 255).astype(np.uint8), "RGB")
    draw = ImageDraw.Draw(img, "RGBA")

    mx, my = _px(cfg.center_lon, cfg.center_lat, cfg.zoom)
    mx, my = mx - x0, my - y0
    draw.ellipse([mx - 5, my - 5, mx + 5, my + 5], fill=(200, 0, 0, 255),
                 outline=(255, 255, 255, 255))
    if place:
        draw.text((mx + 8, my - 8), place, fill=(0, 0, 0, 255), font=_font(15),
                  stroke_width=2, stroke_fill=(255, 255, 255, 220))

    draw.rectangle([0, 0, W, 22], fill=(0, 0, 0, 150))
    draw.text((6, 3), label, fill=(255, 255, 255, 255), font=_font(15))
    _colorbar(draw, W, H, RADAR_PTS, "mm/h", "Niederschlagsintensität (Radar)")

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def render_radar_konrad(grid: np.ndarray, cells: list[dict], cfg: MapConfig,
                        label: str, place: str = "") -> bytes:
    """Combined view: RADOLAN RV rain radar as the background, KONRAD3D
    convective cells (motion, hail, mesocyclone) drawn on top.

    Both feeds are on the same 5-minute cadence and share the base map, so this
    is one coherent "what is happening now" picture. Legends are stacked at the
    bottom: the radar colour bar flush to the edge, the cell key just above it.
    """
    base, (x0, y0) = _base(cfg)
    W, H = base.size
    lon2d, lat2d = _pixel_lonlat(x0, y0, W, H, cfg.zoom)
    canvas = np.asarray(base).astype(np.float32)

    # Radar background — same blend as render_radar so the two maps match.
    rr = _radar_sample(grid, lat2d, lon2d)
    rain = np.nan_to_num(rr)
    alpha = np.clip(rain / 0.5, 0, 1) * 0.78 * (rain > 0)
    canvas = _blend(canvas, _colormap(rr, RADAR_PTS), alpha)

    img = Image.fromarray(np.clip(canvas, 0, 255).astype(np.uint8), "RGB")
    draw = ImageDraw.Draw(img, "RGBA")

    def project(lat: float, lon: float) -> tuple[float, float]:
        px, py = _px(lon, lat, cfg.zoom)
        return px - x0, py - y0

    _draw_konrad_cells(draw, cells, project)

    mx, my = project(cfg.center_lat, cfg.center_lon)
    draw.ellipse([mx - 5, my - 5, mx + 5, my + 5], fill=(200, 0, 0, 255),
                 outline=(255, 255, 255, 255))
    if place:
        draw.text((mx + 8, my - 8), place, fill=(0, 0, 0, 255), font=_font(15),
                  stroke_width=2, stroke_fill=(255, 255, 255, 220))

    draw.rectangle([0, 0, W, 22], fill=(0, 0, 0, 150))
    draw.text((6, 3), label, fill=(255, 255, 255, 255), font=_font(15))
    # Stack the two legends: radar bar at the very bottom, cell key above it.
    h_bar = _colorbar(draw, W, H, RADAR_PTS, "mm/h", "Niederschlag (Radar)")
    _legend_items(draw, W, H, "Gewitterzellen (KONRAD3D)", _KONRAD_LEGEND_ITEMS,
                  bottom=H - h_bar)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()
