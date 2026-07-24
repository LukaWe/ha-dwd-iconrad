"""Render ICON-D2-RUC maps from the native icosahedral grid.

RUC fields come as ~542k scattered points (CLAT/CLON give each point's lat/lon).
We resample them onto the OSM raster with a KDTree nearest-neighbour lookup, then
colorize + composite. Blocking; call from a worker thread.
"""
from __future__ import annotations

import io
import math
import os
import urllib.request
from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy.spatial import cKDTree

TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
TILE_UA = "ha-dwd-iconrad-ruc/1.0 (Home Assistant sidecar)"
TILE_DIR = os.environ.get("RUC_TILE_DIR", "/tmp/ruc_tiles")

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
LPI_PTS = [(0.5, (255, 244, 150)), (2, (255, 210, 70)), (6, (250, 150, 40)),
           (15, (232, 70, 45)), (40, (176, 24, 120)), (100, (120, 8, 150))]

# layer key -> (German label, set of GRIB params it needs)
LAYERS: dict[str, tuple[str, tuple[str, ...]]] = {
    "sigwx": ("Signifikantes Wetter", ("CLCT", "WW", "U_10M", "V_10M")),
    "precip": ("Niederschlag", ("TOT_PREC", "U_10M", "V_10M")),
    "temp": ("Temperatur (2 m)", ("T_2M",)),
    "clouds": ("Bewölkung", ("CLCT",)),
    "wind": ("Wind (10 m)", ("U_10M", "V_10M")),
    "lightning": ("Blitzpotenzial (LPI)", ("LPI",)),
}
AREAS: dict[str, tuple[float, float, int]] = {
    "Nah": (0.45, 0.72, 10),
    "Mittel": (0.66, 1.12, 9),
    "Weit": (1.5, 2.5, 8),
}


@dataclass
class MapConfig:
    center_lat: float
    center_lon: float
    half_lat: float
    half_lon: float
    zoom: int


class Resampler:
    """Nearest-neighbour lookup from raster pixels to native grid points."""

    def __init__(self, clat: np.ndarray, clon: np.ndarray) -> None:
        self._clat = clat
        self._coslat = math.cos(math.radians(float(np.nanmean(clat))))
        pts = np.column_stack([clat, clon * self._coslat])
        self._tree = cKDTree(pts)

    def indices(self, lat2d: np.ndarray, lon2d: np.ndarray) -> np.ndarray:
        q = np.column_stack([lat2d.ravel(), lon2d.ravel() * self._coslat])
        _d, idx = self._tree.query(q, workers=-1)
        return idx.reshape(lat2d.shape)


# --- Web-Mercator + OSM tiles ---------------------------------------------- #
def _px(lon, lat, z):
    n = 2 ** z
    x = (lon + 180.0) / 360.0 * n * 256.0
    s = math.sin(math.radians(lat))
    y = (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n * 256.0
    return x, y


def _tile(z, x, y):
    path = os.path.join(TILE_DIR, f"{z}_{x}_{y}.png")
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
    os.makedirs(TILE_DIR, exist_ok=True)
    lat_max, lat_min = cfg.center_lat + cfg.half_lat, cfg.center_lat - cfg.half_lat
    lon_min, lon_max = cfg.center_lon - cfg.half_lon, cfg.center_lon + cfg.half_lon
    x0, y0 = _px(lon_min, lat_max, cfg.zoom)
    x1, y1 = _px(lon_max, lat_min, cfg.zoom)
    tx0, tx1 = int(x0 // 256), int(x1 // 256)
    ty0, ty1 = int(y0 // 256), int(y1 // 256)
    big = Image.new("RGB", ((tx1 - tx0 + 1) * 256, (ty1 - ty0 + 1) * 256))
    for tx in range(tx0, tx1 + 1):
        for ty in range(ty0, ty1 + 1):
            big.paste(_tile(cfg.zoom, tx, ty), ((tx - tx0) * 256, (ty - ty0) * 256))
    base = big.crop((int(x0 - tx0 * 256), int(y0 - ty0 * 256),
                     int(x1 - tx0 * 256), int(y1 - ty0 * 256)))
    return base, (x0, y0)


def _pixel_lonlat(x0, y0, W, H, z):
    n = 2 ** z
    lon = (x0 + np.arange(W)) / (n * 256.0) * 360.0 - 180.0
    yy = 1 - 2 * (y0 + np.arange(H)) / (n * 256.0)
    lat = np.degrees(np.arctan(np.sinh(np.pi * yy)))
    return np.meshgrid(lon, lat)


# --- colour helpers -------------------------------------------------------- #
def _sig_lut():
    lut = np.zeros((100, 4), dtype=np.uint8)
    for code, (r, g, b) in SIG_COLORS.items():
        lut[code] = (r, g, b, 205)
    return lut


def _colormap(vals, pts):
    xs = [p[0] for p in pts]
    v = np.nan_to_num(vals, nan=xs[0])
    return np.stack([np.interp(v, xs, [p[1][k] for p in pts]) for k in range(3)], axis=-1)


def _color_at(val, pts):
    xs = [p[0] for p in pts]
    return tuple(int(np.interp(val, xs, [p[1][k] for p in pts])) for k in range(3)) + (255,)


def _blend(canvas, color, alpha):
    a = alpha[..., None] if getattr(alpha, "ndim", 0) == 2 else alpha
    return canvas * (1 - a) + np.asarray(color, dtype=np.float32) * a


def _font(size):
    for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
              "/usr/share/fonts/dejavu/DejaVuSans.ttf"):
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    try:
        return ImageFont.load_default(size)
    except TypeError:
        return ImageFont.load_default()


# --- rendering ------------------------------------------------------------- #
def render_map(fields: dict[str, np.ndarray], resampler: Resampler,
               cfg: MapConfig, label: str, layer: str, place: str) -> bytes:
    base, (x0, y0) = _base(cfg)
    W, H = base.size
    lon2d, lat2d = _pixel_lonlat(x0, y0, W, H, cfg.zoom)
    idx = resampler.indices(lat2d, lon2d)

    def grid(param):
        return fields[param][idx]

    canvas = np.asarray(base).astype(np.float32)
    arrows = False
    legend = ("sig",)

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
        _wind_arrows(draw, fields["U_10M"][idx], fields["V_10M"][idx], W, H)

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


def _wind_arrows(draw, u_grid, v_grid, W, H, step=40):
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


def _legend_items(draw, W, H, title, items):
    """Draw a titled colour key anchored to the bottom edge of the map."""
    f = _font(12)
    tf = _font(13)
    rows = _legend_rows(draw, items, f, W - 2 * LEGEND_PAD)
    th = draw.textbbox((0, 0), "Ag", font=tf)[3] + 3
    panel_h = LEGEND_PAD + th + len(rows) * LEGEND_ROW_H + LEGEND_PAD
    top = H - panel_h
    draw.rectangle([0, top, W, H], fill=(0, 0, 0, 190))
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


def _legend_categorical(draw, W, H):
    _legend_items(draw, W, H, "Signifikantes Wetter",
                  [(name, "swatch", col) for name, col in SIG_LEGEND])


def _colorbar(draw, W, H, pts, unit, title):
    tf = _font(13)
    sf = _font(10)
    th = draw.textbbox((0, 0), "Ag", font=tf)[3] + 3
    tick_h = draw.textbbox((0, 0), "0", font=sf)[3] + 2
    bar_h = 10
    panel_h = LEGEND_PAD + th + bar_h + 2 + tick_h + LEGEND_PAD
    top = H - panel_h
    draw.rectangle([0, top, W, H], fill=(0, 0, 0, 190))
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
