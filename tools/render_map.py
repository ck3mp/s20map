#!/usr/bin/env python3
"""Render a dumped map folder (from tools/dump_map.py) to a PNG using only the raw files.

uv run python tools/render_map.py [map_folder] [--out map_dump/render.png] [--scale 3]
"""

from __future__ import annotations

import argparse
from pathlib import Path

from s20map.mapdata import parse_package
from s20map.render import render_png
from s20map.switchbot.storage import MAP_FILES

ROOT = Path(__file__).resolve().parent.parent


def newest_map_folder() -> Path:
    folders = [p for p in (ROOT / "map_dump" / "s3").glob("*") if (p / "refined_map.png").exists()]
    if not folders:
        raise SystemExit("No map folder under map_dump/s3/. Run tools/dump_map.py first.")
    return max(folders, key=lambda p: p.stat().st_mtime)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("folder", nargs="?", type=Path)
    parser.add_argument("--out", type=Path, default=ROOT / "map_dump" / "render.png")
    parser.add_argument("--scale", type=int, default=3)
    args = parser.parse_args()

    folder = args.folder or newest_map_folder()
    files = {name: (folder / name).read_bytes() for name in MAP_FILES if (folder / name).exists()}
    package = parse_package(folder.name, files)
    png = render_png(package, scale=args.scale)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_bytes(png)
    print(
        f"grid {package.meta.width}x{package.meta.height}, {len(package.rooms)} rooms, {len(package.zones)} zones"
    )
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
