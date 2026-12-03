#!/usr/bin/env python3
"""Render the static warehouse map image for the home page.

Stitches OpenStreetMap tiles around the warehouse coordinates once,
crops to the target size and draws the brand pin. Output:
``frontend/public/home/warehouse-map.webp`` — committed to the repo,
so the site serves a same-origin static image (no runtime tile/CDN
dependency, no CSP changes, no third-party trackers).

OSM tile policy: this downloads ~30 tiles once per regeneration with an
identifying User-Agent — regular re-renders only when the address changes.
The rendered image is a produced work under ODbL; the «© OpenStreetMap»
credit next to the map on the page is a licence requirement, do not remove.

Usage:
    backend/.venv/bin/python scripts/render-warehouse-map.py
"""

from __future__ import annotations

import io
import math
import time
import urllib.request
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

# Warehouse coords — mirror of frontend/src/content/warehouseLocation.ts
# (WAREHOUSE_COORDS). Kept as literals: the script must render even without
# the frontend toolchain.
LAT = 55.86629
LON = 37.40084

ZOOM = 16
TILE_SIZE = 256
# 2x retina for the ~620px wide desktop map column; object-fit: cover crops.
WIDTH = 1240
HEIGHT = 920
TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
USER_AGENT = "hoocon-cms-static-map-render/1.0 (https://hoocon.ru; one-time render)"
OUT_PATH = Path(__file__).resolve().parent.parent / "frontend" / "public" / "home" / "warehouse-map.webp"

PIN_COLOR = (218, 14, 43, 255)  # --color-brand light #da0e2b
PIN_HEIGHT = 92
PIN_RADIUS = 32
PIN_HOLE_RADIUS = 13


def tile_xy(lat: float, lon: float, zoom: int) -> tuple[float, float]:
    """Fractional tile coordinates for a lat/lon point (Web Mercator)."""
    lat_rad = math.radians(lat)
    n = 2**zoom
    x = (lon + 180.0) / 360.0 * n
    y = (1.0 - math.log(math.tan(lat_rad) + 1.0 / math.cos(lat_rad)) / math.pi) / 2.0 * n
    return x, y


def fetch_tile(zoom: int, x: int, y: int) -> Image.Image:
    """Download one OSM tile with an identifying User-Agent."""
    url = TILE_URL.format(z=zoom, x=x, y=y)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=20) as response:
        return Image.open(io.BytesIO(response.read())).convert("RGB")


def stitch_tiles() -> tuple[Image.Image, float, float]:
    """Stitch the tile grid covering the target crop; return canvas + center pixel."""
    frac_x, frac_y = tile_xy(LAT, LON, ZOOM)
    center_px_x = frac_x * TILE_SIZE
    center_px_y = frac_y * TILE_SIZE

    left = center_px_x - WIDTH / 2
    top = center_px_y - HEIGHT / 2
    x0 = math.floor(left / TILE_SIZE)
    y0 = math.floor(top / TILE_SIZE)
    x1 = math.floor((left + WIDTH) / TILE_SIZE)
    y1 = math.floor((top + HEIGHT) / TILE_SIZE)

    canvas = Image.new("RGB", ((x1 - x0 + 1) * TILE_SIZE, (y1 - y0 + 1) * TILE_SIZE))
    for tx in range(x0, x1 + 1):
        for ty in range(y0, y1 + 1):
            tile = fetch_tile(ZOOM, tx, ty)
            canvas.paste(tile, ((tx - x0) * TILE_SIZE, (ty - y0) * TILE_SIZE))
            time.sleep(0.15)  # вежливая пауза — тайловый сервер OSM donation-funded

    crop_x = int(round(left - x0 * TILE_SIZE))
    crop_y = int(round(top - y0 * TILE_SIZE))
    cropped = canvas.crop((crop_x, crop_y, crop_x + WIDTH, crop_y + HEIGHT))
    pin_x = center_px_x - left
    pin_y = center_px_y - top
    return cropped, pin_x, pin_y


def draw_pin(image: Image.Image, x: float, y: float) -> Image.Image:
    """Draw the brand teardrop pin with its tip at (x, y), with soft shadow."""
    image = image.convert("RGBA")
    overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    # Мягкая тень под остриём.
    shadow = Image.new("RGBA", image.size, (0, 0, 0, 0))
    shadow_draw = ImageDraw.Draw(shadow)
    shadow_draw.ellipse(
        (x - PIN_RADIUS * 0.7, y - 8, x + PIN_RADIUS * 0.7, y + 8),
        fill=(0, 0, 0, 110),
    )
    overlay = Image.alpha_composite(overlay, shadow.filter(ImageFilter.GaussianBlur(6)))
    draw = ImageDraw.Draw(overlay)

    circle_cy = y - PIN_HEIGHT + PIN_RADIUS
    # Соединительный треугольник от окружности к острию.
    spread = PIN_RADIUS * 0.72
    neck_y = circle_cy + PIN_RADIUS * 0.66
    draw.polygon(
        [(x - spread, neck_y), (x + spread, neck_y), (x, y)],
        fill=PIN_COLOR,
    )
    draw.ellipse(
        (x - PIN_RADIUS, circle_cy - PIN_RADIUS, x + PIN_RADIUS, circle_cy + PIN_RADIUS),
        fill=PIN_COLOR,
    )
    # Белое центральное отверстие.
    draw.ellipse(
        (
            x - PIN_HOLE_RADIUS,
            circle_cy - PIN_HOLE_RADIUS,
            x + PIN_HOLE_RADIUS,
            circle_cy + PIN_HOLE_RADIUS,
        ),
        fill=(255, 255, 255, 255),
    )
    return Image.alpha_composite(image, overlay)


def main() -> None:
    """Render tiles, draw pin, write webp next to other home images."""
    base, pin_x, pin_y = stitch_tiles()
    pinned = draw_pin(base, pin_x, pin_y)
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    pinned.convert("RGB").save(OUT_PATH, "WEBP", quality=84, method=6)
    print(f"saved {OUT_PATH} ({WIDTH}x{HEIGHT}, pin at {pin_x:.0f},{pin_y:.0f})")


if __name__ == "__main__":
    main()
