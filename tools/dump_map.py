#!/usr/bin/env python3
"""Download the S20's map package(s) from SwitchBot's cloud into map_dump/.

Loose files of the current map, the zipped current/origin/operation copies, the app's
snapshot and a redacted copy of the map-related shadow properties. Credentials come from
.env or the environment (see .env.example). Output is gitignored: it is your floor plan.

    uv run python tools/dump_map.py
"""

from __future__ import annotations

import asyncio
import json
import sys
import zipfile
from pathlib import Path

from s20map.config import Settings
from s20map.service import PROP_MAP_STATUS, MapService
from s20map.switchbot.storage import MAP_FILES

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "map_dump"


async def main() -> None:
    settings = Settings(data_dir=ROOT / "data")
    service = MapService(settings)
    try:
        info = await service.device_info()
        print(
            f"{info.model} '{info.name}' mac={info.mac} fw={info.firmware} battery={info.battery} {info.working_status}"
        )
        pointers = await service.pointers()
        print(
            f"bucket={pointers.bucket} prefix={pointers.prefix} mapID={pointers.map_id} name={pointers.map_name}"
        )

        OUT.mkdir(exist_ok=True)
        shadow = await service.shadow_redacted([1023, 1028, 1029, 1031, 1037, 1038, 1055, 1081, 1108])
        (OUT / "shadow.json").write_text(json.dumps(shadow, indent=1, ensure_ascii=False))

        storage = await service.storage(pointers.bucket, pointers.region)
        folder = OUT / "s3" / pointers.map_id
        folder.mkdir(parents=True, exist_ok=True)
        for name in MAP_FILES:
            body = await storage.get(f"{pointers.prefix}/{pointers.map_id}/{name}")
            if body is None:
                print(f"  {name}: missing")
                continue
            (folder / name).write_bytes(body)
            print(f"  {name}  {len(body):,} bytes")

        status = shadow.get(PROP_MAP_STATUS) or {}
        keys = {"current_map": status.get("resource"), "snapshot.png": status.get("snapshootUrl")}
        for kind, entry in (status.get("backup") or {}).items():
            keys[f"backup_{kind}"] = entry.get("resource") if isinstance(entry, dict) else None
        for label, key in keys.items():
            if not key:
                continue
            body = await storage.get(key)
            if body is None:
                print(f"  {label}: not readable")
                continue
            if label.endswith(".png"):
                (OUT / label).write_bytes(body)
                print(f"  {label}  {len(body):,} bytes")
                continue
            zpath = OUT / f"{label}.zip"
            zpath.write_bytes(body)
            with zipfile.ZipFile(zpath) as zf:
                zf.extractall(OUT / label)
                print(f"  {label}.zip  {len(body):,} bytes  -> {sorted(zf.namelist())}")

        package = await service.fetch_package(pointers)
        print("\nrooms:", {r.id: r.name for r in package.rooms})
        print("zones:", [(z.kind, len(z.polygon)) for z in package.zones])
        print(
            f"grid {package.meta.width}x{package.meta.height} @ {package.meta.resolution} m/px; done -> {OUT}"
        )
    finally:
        await service.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:  # noqa: BLE001
        sys.exit(f"error: {exc}")
