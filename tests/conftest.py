"""Synthetic fixtures shaped like the real S20 map package (see docs/protocol.md)."""

from __future__ import annotations

import io
import json

import pytest
from PIL import Image

MAP_ID = "11111111-2222-3333-4444-555555555555"
ORIGIN = [-4.2, -7.45, 0.0]
RES = 0.05
WIDTH, HEIGHT = 40, 30


def _rect(x0: float, y0: float, x1: float, y1: float) -> list[float]:
    return [x0, y1, x1, y1, x1, y0, x0, y0]  # top-left, top-right, bottom-right, bottom-left


@pytest.fixture
def labels() -> dict:
    return {
        "version": 1,
        "data": [
            {
                "id": "ROOM_001",
                "name": "Kitchen",
                "type": "polygon",
                "colorType": 1,
                "geometry": _rect(-4.0, -7.0, -3.0, -6.5),
                "graph": [1],
                "groundMaterial": None,
            },
            {
                "id": "ROOM_002",
                "name": "Hall",
                "type": "polygon",
                "colorType": 3,
                "geometry": _rect(-3.0, -7.0, -2.5, -6.0),
                "graph": [0],
                "groundMaterial": None,
            },
            {
                "id": "CARPET_001",
                "name": "carpet",
                "type": "polygon",
                "geometry": _rect(-3.9, -6.9, -3.5, -6.7),
            },
        ],
    }


@pytest.fixture
def markers() -> dict:
    return {
        "data": [
            {
                "id": "COMBINED_BASE_001",
                "name": "COMBINED_BASE",
                "type": "pose",
                "geometry": [-3.5, -6.8, 1.57],
            },
            {
                "id": "PROHIBIT_000",
                "name": "禁行区",
                "type": "polygon",
                "rotateAngle": None,
                "geometry": _rect(-2.9, -6.9, -2.7, -6.6),
            },
            {"id": "SILL_000", "name": "门槛", "type": "line", "geometry": [-3.0, -6.8, -3.0, -6.6]},
        ]
    }


@pytest.fixture
def track() -> list:
    return [
        [-3.9, -6.9, 0.1, 1, 0, 0],
        [-3.8, -6.8, 0.2, 2, 1, 8],
        [-3.7, -6.7, 0.3, 3, 1, 5],
        [-3.6, -6.6, 0.4, 4, 1, 8],
    ]


@pytest.fixture
def grid_png() -> bytes:
    image = Image.new("L", (WIDTH, HEIGHT), 247)
    px = image.load()
    for i in range(5, 35):
        for j in range(5, 25):
            px[i, j] = 254
    for i in range(5, 35):
        px[i, 5] = 0
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


@pytest.fixture
def package_files(labels, markers, track, grid_png) -> dict[str, bytes]:
    return {
        "refined_map.png": grid_png,
        "refined_map.json": json.dumps(
            {"image": "refined_map.png", "origin": ORIGIN, "resolution": RES}
        ).encode(),
        "mapinfo.json": json.dumps({"rotation": 0.0, "uuid": MAP_ID}).encode(),
        "labels.json": json.dumps(labels, ensure_ascii=False).encode(),
        "markers.json": json.dumps(markers, ensure_ascii=False).encode(),
        "ai_objects.json": b"{}",
        "track.json": json.dumps(track).encode(),
    }
