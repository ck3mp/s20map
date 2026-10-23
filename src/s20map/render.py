"""Render a MapPackage to a PNG with Pillow, from the raw grid and vector data only."""

from __future__ import annotations

import io
import math

from PIL import Image, ImageDraw, ImageFont

from s20map.mapdata import MapPackage, world_to_pixel

FLOOR = (146, 196, 255)
WALL = (120, 141, 161)
UNKNOWN = (255, 255, 255)
ZONE_FILL = {"nogo": (229, 72, 77, 70), "nomop": (240, 160, 40, 70)}


def _hex(color: str) -> tuple[int, int, int]:
    return tuple(int(color[i : i + 2], 16) for i in (1, 3, 5))  # type: ignore[return-value]


def recolour_grid(grid_png: bytes) -> Image.Image:
    """Observed levels: 0 wall, 254 free, 247 unknown. Returns an RGB image at grid size."""
    gray = Image.open(io.BytesIO(grid_png)).convert("L")
    width, height = gray.size
    out = Image.new("RGB", (width, height), UNKNOWN)
    src, dst = gray.load(), out.load()
    for j in range(height):
        for i in range(width):
            value = src[i, j]
            dst[i, j] = WALL if value < 100 else (FLOOR if value >= 250 else UNKNOWN)
    return out


def render_png(package: MapPackage, scale: int = 3, show_path: bool = True) -> bytes:
    meta = package.meta
    base = recolour_grid(package.grid_png).resize((meta.width * scale, meta.height * scale), Image.NEAREST)
    base = base.convert("RGBA")
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    def to_px(x: float, y: float) -> tuple[float, float]:
        px, py = world_to_pixel(meta, x, y)
        return px * scale, py * scale

    for room in package.rooms:
        draw.polygon(
            [to_px(*p) for p in room.polygon], fill=_hex(room.color) + (120,), outline=(60, 90, 140, 255)
        )

    if show_path:
        for run in package.path:
            draw.line([to_px(*p) for p in run], fill=(255, 255, 255, 200), width=max(1, scale // 2))

    for zone in package.zones:
        fill = ZONE_FILL[zone.kind]
        draw.polygon([to_px(*p) for p in zone.polygon], fill=fill, outline=fill[:3] + (255,))

    for marker in package.markers:
        if marker.kind == "SILL" and len(marker.geometry) >= 4:
            pts = [
                to_px(marker.geometry[i], marker.geometry[i + 1])
                for i in range(0, len(marker.geometry) - 1, 2)
            ]
            draw.line(pts, fill=(255, 200, 0, 255), width=scale)

    if package.dock:
        x, y = to_px(package.dock.x, package.dock.y)
        r = 4 * scale
        draw.ellipse([x - r, y - r, x + r, y + r], fill=(47, 111, 62, 255), outline=(255, 255, 255, 255))
        hx = x + math.cos(package.dock.heading) * 3 * r
        hy = y - math.sin(package.dock.heading) * 3 * r
        draw.line([(x, y), (hx, hy)], fill=(47, 111, 62, 255), width=scale)

    try:
        font = ImageFont.truetype("DejaVuSans.ttf", max(8, 6 * scale))
    except OSError:
        try:
            font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", max(8, 6 * scale))
        except OSError:
            font = ImageFont.load_default()
    for room in package.rooms:
        pts = [to_px(*p) for p in room.polygon]
        cx = sum(p[0] for p in pts) / len(pts)
        cy = sum(p[1] for p in pts) / len(pts)
        text = f"{room.name} ({room.id[-3:]})"
        draw.text((cx + 1, cy + 1), text, fill=(255, 255, 255, 255), font=font, anchor="mm")
        draw.text((cx, cy), text, fill=(27, 58, 92, 255), font=font, anchor="mm")

    out = io.BytesIO()
    Image.alpha_composite(base, overlay).convert("RGB").save(out, format="PNG")
    return out.getvalue()
