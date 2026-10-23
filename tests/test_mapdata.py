import json

import pytest

from s20map import mapdata
from s20map.mapdata import (
    Zone,
    apply_zones,
    parse_package,
    pixel_to_world,
    rect_polygon,
    rename_room,
    world_to_pixel,
)
from s20map.render import render_png
from s20map.switchbot.client import js_stringify

from .conftest import HEIGHT, MAP_ID, WIDTH


def test_parse_package(package_files):
    pkg = parse_package(MAP_ID, package_files)
    assert pkg.meta.width == WIDTH and pkg.meta.height == HEIGHT
    assert pkg.meta.origin == (-4.2, -7.45)
    assert [r.id for r in pkg.rooms] == ["ROOM_001", "ROOM_002"]  # carpet label skipped
    assert pkg.rooms[0].name == "Kitchen" and pkg.rooms[0].color == mapdata.ROOM_COLORS[1]
    assert pkg.rooms[0].neighbours == [1]
    assert [m.kind for m in pkg.markers] == ["COMBINED_BASE", "PROHIBIT", "SILL"]
    assert len(pkg.zones) == 1 and pkg.zones[0].kind == "nogo"
    assert pkg.dock is not None and pkg.dock.heading == pytest.approx(1.57)
    # the go-to-base point splits the path into two runs; the single-point run is dropped
    assert pkg.path == [[(-3.9, -6.9), (-3.8, -6.8)]]


def test_transform_round_trip(package_files):
    meta = parse_package(MAP_ID, package_files).meta
    px, py = world_to_pixel(meta, -4.2, -7.45)
    assert (px, py) == (0.0, HEIGHT - 1)  # origin is the bottom-left pixel
    x, y = pixel_to_world(meta, 10.0, 10.0)
    assert world_to_pixel(meta, x, y) == pytest.approx((10.0, 10.0))


def test_rename_room(labels):
    renamed = rename_room(labels, "ROOM_002", "Landing")
    assert [e["name"] for e in renamed["data"]][:2] == ["Kitchen", "Landing"]
    assert labels["data"][1]["name"] == "Hall"  # input untouched
    with pytest.raises(KeyError):
        rename_room(labels, "ROOM_999", "x")


def test_apply_zones_replaces_zones_and_keeps_other_markers(markers):
    zones = [
        Zone(kind="nomop", polygon=rect_polygon(-3.0, -7.0, -2.0, -6.0)),
        Zone(kind="nogo", polygon=rect_polygon(-4.0, -7.0, -3.9, -6.9)),
    ]
    updated = apply_zones(markers, zones)
    ids = [e["id"] for e in updated["data"]]
    assert ids == ["COMBINED_BASE_001", "SILL_000", "NOWASH_000", "PROHIBIT_001"]
    nomop = updated["data"][2]
    assert nomop["name"] == mapdata.ZONE_NAME and nomop["type"] == "polygon" and nomop["rotateAngle"] is None
    assert nomop["geometry"] == [-3.0, -6.0, -2.0, -6.0, -2.0, -7.0, -3.0, -7.0]
    assert len(markers["data"]) == 3  # input untouched
    assert apply_zones(markers, [])["data"][-1]["id"] == "SILL_000"


def test_js_stringify_matches_javascript(markers):
    text = js_stringify(markers)
    assert " " not in text.split('"geometry"')[0]
    assert "禁行区" in text and "\\u" not in text
    assert json.loads(text) == markers


def test_render_png(package_files):
    png = render_png(parse_package(MAP_ID, package_files), scale=2)
    assert png.startswith(b"\x89PNG")
    import struct

    assert struct.unpack(">II", png[16:24]) == (WIDTH * 2, HEIGHT * 2)


def test_split_segment_through_room():
    from s20map.mapdata import split_segment_through_room

    square = [(0.0, 0.0), (2.0, 0.0), (2.0, 1.0), (0.0, 1.0)]
    # a short vertical stroke inside the room extends to the top and bottom edges
    a, b = split_segment_through_room(square, (1.0, 0.4), (1.0, 0.6))
    assert sorted([a, b]) == [(1.0, 0.0), (1.0, 1.0)]
    # a stroke outside the room but on a line that crosses it still works (the app extends it too)
    a, b = split_segment_through_room(square, (0.5, 5.0), (0.5, 6.0))
    assert sorted([a, b]) == [(0.5, 0.0), (0.5, 1.0)]
    # a line that misses the room is rejected
    with pytest.raises(ValueError):
        split_segment_through_room(square, (3.0, 5.0), (3.0, 6.0))
    with pytest.raises(ValueError):
        split_segment_through_room(square, (1.0, 0.5), (1.0, 0.5))
    # U shape: a horizontal line crosses both arms; the arm the stroke passed through wins
    u_shape = [(0.0, 0.0), (3.0, 0.0), (3.0, 2.0), (2.0, 2.0), (2.0, 1.0), (1.0, 1.0), (1.0, 2.0), (0.0, 2.0)]
    a, b = split_segment_through_room(u_shape, (2.2, 1.5), (2.8, 1.5))
    assert sorted([a, b]) == [(2.0, 1.5), (3.0, 1.5)]
    a, b = split_segment_through_room(u_shape, (0.2, 1.5), (0.8, 1.5))
    assert sorted([a, b]) == [(0.0, 1.5), (1.0, 1.5)]
