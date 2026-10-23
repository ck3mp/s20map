"""Parse the S20 map package and convert between its representations.

World coordinates are metres; the grid is a ROS map_server style occupancy raster whose
`origin` is the world position of the bottom-left pixel. See docs/protocol.md section 4.
"""

from __future__ import annotations

import json
import math
import struct
from typing import Literal

from pydantic import BaseModel, Field

ROOM_PREFIX = "ROOM_"
ZONE_NAME = "禁行区"  # what the app names every no-go / no-mop zone
SILL_NAME = "门槛"
ZONE_PREFIXES: dict[str, str] = {"nogo": "PROHIBIT", "nomop": "NOWASH"}
ZONE_KINDS: dict[str, str] = {v: k for k, v in ZONE_PREFIXES.items()}
ROOM_COLORS = ("#C8DBF7", "#92C9FF", "#D2C2F2", "#AAAFF7", "#A9EBE7")
PATH_TYPE_GO_TO_BASE = 5
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

Point = tuple[float, float]
ZoneKind = Literal["nogo", "nomop"]


class GridMeta(BaseModel):
    width: int
    height: int
    origin: Point
    resolution: float
    rotation_deg: int = 0


class Room(BaseModel):
    id: str
    name: str
    color_type: int = 0
    color: str = ROOM_COLORS[0]
    polygon: list[Point]
    neighbours: list[int] = Field(default_factory=list)


class Marker(BaseModel):
    id: str
    kind: str
    name: str | None = None
    type: str | None = None
    geometry: list[float] = Field(default_factory=list)


class Zone(BaseModel):
    kind: ZoneKind
    polygon: list[Point] = Field(min_length=3)


class Pose(BaseModel):
    x: float
    y: float
    heading: float = 0.0


class MapPackage(BaseModel):
    map_id: str
    meta: GridMeta
    rooms: list[Room]
    markers: list[Marker]
    zones: list[Zone]
    dock: Pose | None = None
    path: list[list[Point]] = Field(default_factory=list)
    raw_labels: dict = Field(default_factory=dict, exclude=True)
    raw_markers: dict = Field(default_factory=dict, exclude=True)
    grid_png: bytes = Field(default=b"", exclude=True)


# ----------------------------------------------------------------------------- helpers
def marker_kind(marker_id: str) -> str:
    """'COMBINED_BASE_001' -> 'COMBINED_BASE', 'PROHIBIT_000' -> 'PROHIBIT'."""
    head, sep, tail = marker_id.rpartition("_")
    return head if sep and tail.isdigit() else marker_id


def pairs(flat: list[float]) -> list[Point]:
    return [(float(flat[i]), float(flat[i + 1])) for i in range(0, len(flat) - 1, 2)]


def flatten(points: list[Point]) -> list[float]:
    return [float(c) for p in points for c in p]


def png_size(data: bytes) -> tuple[int, int]:
    if not data.startswith(PNG_SIGNATURE):
        raise ValueError("grid image is not a PNG")
    return struct.unpack(">II", data[16:24])


def world_to_pixel(meta: GridMeta, x: float, y: float) -> Point:
    """Metres to pixel coordinates of the unrotated grid (y grows downwards)."""
    return ((x - meta.origin[0]) / meta.resolution, meta.height - (y - meta.origin[1]) / meta.resolution - 1)


def pixel_to_world(meta: GridMeta, px: float, py: float) -> Point:
    return (px * meta.resolution + meta.origin[0], (meta.height - 1 - py) * meta.resolution + meta.origin[1])


def rect_polygon(x0: float, y0: float, x1: float, y1: float) -> list[Point]:
    """Four corners in the order the app uses: top-left, top-right, bottom-right, bottom-left (y up)."""
    left, right = min(x0, x1), max(x0, x1)
    bottom, top = min(y0, y1), max(y0, y1)
    return [(left, top), (right, top), (right, bottom), (left, bottom)]


# ----------------------------------------------------------------------------- parsing
def parse_rooms(labels: dict) -> list[Room]:
    rooms = []
    for entry in labels.get("data", []):
        room_id = str(entry.get("id", ""))
        if not room_id.startswith(ROOM_PREFIX):
            continue
        polygon = pairs(entry.get("geometry") or [])
        if len(polygon) < 3:
            continue
        color_type = int(entry.get("colorType") or 0)
        rooms.append(
            Room(
                id=room_id,
                name=entry.get("name") or room_id,
                color_type=color_type,
                color=ROOM_COLORS[color_type % len(ROOM_COLORS)],
                polygon=polygon,
                neighbours=[int(i) for i in (entry.get("graph") or [])],
            )
        )
    return rooms


def parse_markers(markers: dict) -> list[Marker]:
    result = []
    for entry in markers.get("data", []):
        marker_id = str(entry.get("id", ""))
        if not marker_id:
            continue
        result.append(
            Marker(
                id=marker_id,
                kind=marker_kind(marker_id),
                name=entry.get("name"),
                type=entry.get("type"),
                geometry=[float(v) for v in (entry.get("geometry") or [])],
            )
        )
    return result


def is_zone_entry(entry: dict) -> bool:
    return entry.get("name") == ZONE_NAME or marker_kind(str(entry.get("id", ""))) in ZONE_KINDS


def zones_from_markers(markers: dict) -> list[Zone]:
    zones = []
    for entry in markers.get("data", []):
        prefix = marker_kind(str(entry.get("id", "")))
        if prefix not in ZONE_KINDS:
            continue
        polygon = pairs(entry.get("geometry") or [])
        if len(polygon) >= 3:
            zones.append(Zone(kind=ZONE_KINDS[prefix], polygon=polygon))
    return zones


def dock_from_markers(markers: list[Marker]) -> Pose | None:
    for marker in markers:
        if marker.kind in ("COMBINED_BASE", "CHARGE") and len(marker.geometry) >= 2:
            heading = marker.geometry[2] if len(marker.geometry) > 2 else 0.0
            return Pose(x=marker.geometry[0], y=marker.geometry[1], heading=heading)
    return None


def parse_path(track: list) -> list[list[Point]]:
    """Split the track into runs, dropping the return-to-dock leg."""
    runs: list[list[Point]] = [[]]
    for point in track:
        if not isinstance(point, list) or len(point) < 2:
            continue
        if len(point) > 5 and point[5] == PATH_TYPE_GO_TO_BASE:
            if runs[-1]:
                runs.append([])
            continue
        runs[-1].append((float(point[0]), float(point[1])))
    return [run for run in runs if len(run) > 1]


def parse_package(map_id: str, files: dict[str, bytes]) -> MapPackage:
    """Build a MapPackage from the raw objects of one map directory."""
    grid_png = files.get("refined_map.png", b"")
    width, height = png_size(grid_png) if grid_png else (0, 0)
    meta_raw = json.loads(files.get("refined_map.json") or b"{}")
    info = json.loads(files.get("mapinfo.json") or b"{}")
    labels = json.loads(files.get("labels.json") or b'{"data": []}')
    markers = json.loads(files.get("markers.json") or b'{"data": []}')
    track = json.loads(files.get("track.json") or b"[]")
    origin = meta_raw.get("origin") or [0.0, 0.0]

    meta = GridMeta(
        width=width,
        height=height,
        origin=(float(origin[0]), float(origin[1])),
        resolution=float(meta_raw.get("resolution") or 0.05),
        rotation_deg=int(round(math.degrees(float(info.get("rotation") or 0.0)))),
    )
    marker_list = parse_markers(markers)
    return MapPackage(
        map_id=map_id,
        meta=meta,
        rooms=parse_rooms(labels),
        markers=marker_list,
        zones=zones_from_markers(markers),
        dock=dock_from_markers(marker_list),
        path=parse_path(track if isinstance(track, list) else []),
        raw_labels=labels,
        raw_markers=markers,
        grid_png=grid_png,
    )


# ----------------------------------------------------------------------------- geometry
def point_in_polygon(point: Point, polygon: list[Point]) -> bool:
    x, y = point
    inside = False
    j = len(polygon) - 1
    for i in range(len(polygon)):
        xi, yi = polygon[i]
        xj, yj = polygon[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def _intersect(a: Point, b: Point, c: Point, d: Point) -> tuple[float, Point] | None:
    """Intersection of line a-b (parameter t along it) with segment c-d, or None."""
    rx, ry = b[0] - a[0], b[1] - a[1]
    sx, sy = d[0] - c[0], d[1] - c[1]
    denom = rx * sy - ry * sx
    if abs(denom) < 1e-12:
        return None
    qx, qy = c[0] - a[0], c[1] - a[1]
    t = (qx * sy - qy * sx) / denom
    u = (qx * ry - qy * rx) / denom
    if u < 0.0 or u > 1.0:
        return None
    return t, (a[0] + t * rx, a[1] + t * ry)


def split_segment_through_room(polygon: list[Point], p: Point, q: Point) -> tuple[Point, Point]:
    """Where a user-drawn line p-q crosses the room: the two boundary points the app sends as A/B.

    Mirrors the app's getCrossPoint: extend the line, intersect it with the room outline,
    keep the pieces whose midpoint lies inside the room, and prefer the piece the user's
    stroke passed through (else the longest). Points are rounded to centimetres.
    """
    dx, dy = q[0] - p[0], q[1] - p[1]
    length = math.hypot(dx, dy)
    if length < 1e-6:
        raise ValueError("the split line has no length")
    ux, uy = dx / length, dy / length
    far = 1000.0
    a = (p[0] - ux * far, p[1] - uy * far)
    b = (p[0] + ux * far, p[1] + uy * far)

    # distance along the line from `a`, in metres, for every crossing of the outline
    hits: list[tuple[float, Point]] = []
    n = len(polygon)
    for i in range(n):
        hit = _intersect(a, b, polygon[i], polygon[(i + 1) % n])
        if hit is not None:
            t, pt = hit
            hits.append((t * 2 * far, (round(pt[0], 3), round(pt[1], 3))))
    hits.sort(key=lambda h: h[0])
    unique: list[tuple[float, Point]] = []
    for s, pt in hits:
        if not unique or unique[-1][1] != pt:
            unique.append((s, pt))

    pieces = []
    for (s1, p1), (s2, p2) in zip(unique, unique[1:], strict=False):
        mid = ((p1[0] + p2[0]) / 2, (p1[1] + p2[1]) / 2)
        if s2 - s1 > 0.05 and point_in_polygon(mid, polygon):
            pieces.append((s1, s2, p1, p2))
    if not pieces:
        raise ValueError("the line does not cross the room")

    stroke_mid = ((p[0] + q[0]) / 2 - a[0]) * ux + ((p[1] + q[1]) / 2 - a[1]) * uy
    for s1, s2, p1, p2 in pieces:
        if s1 <= stroke_mid <= s2:
            return p1, p2
    _, _, p1, p2 = max(pieces, key=lambda piece: piece[1] - piece[0])
    return p1, p2


# ----------------------------------------------------------------------------- edits
def rename_room(raw_labels: dict, room_id: str, name: str) -> dict:
    """Return a copy of labels.json with one room renamed."""
    found = False
    data = []
    for entry in raw_labels.get("data", []):
        entry = dict(entry)
        if entry.get("id") == room_id:
            entry["name"] = name
            found = True
        data.append(entry)
    if not found:
        raise KeyError(room_id)
    return {**raw_labels, "data": data}


def apply_zones(raw_markers: dict, zones: list[Zone]) -> dict:
    """Return a copy of markers.json with all zones replaced, the way the app saves them.

    Existing no-go / no-mop entries are dropped and the new list appended with ids numbered
    by position (`PROHIBIT_000`, `NOWASH_001`, ...). Other markers (dock, sills, carpets,
    furniture) are kept untouched.
    """
    kept = [dict(entry) for entry in raw_markers.get("data", []) if not is_zone_entry(entry)]
    added = [
        {
            "geometry": flatten(zone.polygon),
            "id": f"{ZONE_PREFIXES[zone.kind]}_{index:03d}",
            "name": ZONE_NAME,
            "rotateAngle": None,
            "type": "polygon",
        }
        for index, zone in enumerate(zones)
    ]
    return {**raw_markers, "data": kept + added}
