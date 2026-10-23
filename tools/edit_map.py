#!/usr/bin/env python3
"""Inspect and edit the live map through the same service the web app uses.

    uv run python tools/edit_map.py show                  # rooms, zones, version; no write
    uv run python tools/edit_map.py rename ROOM_006 "I"   # rename a room
    uv run python tools/edit_map.py noop-labels           # push labels.json back unchanged
    uv run python tools/edit_map.py backups               # list backups in data/backups
    uv run python tools/edit_map.py restore <backup-id>   # push a backup back

Every write backs up the live file first and re-reads the cloud afterwards.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path

from s20map.config import Settings
from s20map.service import MapService, MapState

ROOT = Path(__file__).resolve().parent.parent


def show(state: MapState) -> None:
    pkg = state.map
    print(
        f"map {pkg.map_id} version={state.version} fetched={time.strftime('%H:%M:%S', time.localtime(state.fetched_at))}"
    )
    print("rooms:", {r.id: r.name for r in pkg.rooms})
    print("zones:", [(z.kind, [tuple(round(c, 2) for c in p) for p in z.polygon]) for z in pkg.zones])
    print("markers:", [(m.id, m.type) for m in pkg.markers])


async def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("show")
    sub.add_parser("noop-labels")
    sub.add_parser("backups")
    rename = sub.add_parser("rename")
    rename.add_argument("room_id")
    rename.add_argument("new_name")
    restore = sub.add_parser("restore")
    restore.add_argument("backup_id")
    args = parser.parse_args()

    service = MapService(Settings(data_dir=ROOT / "data"))
    try:
        info = await service.device_info()
        print(f"{info.model} '{info.name}' battery={info.battery} {info.working_status}")
        if args.cmd == "show":
            show(await service.state(force=True))
        elif args.cmd == "rename":
            show(await service.rename_room(args.room_id, args.new_name))
        elif args.cmd == "noop-labels":
            current = await service.state(force=True)
            show(await service.push_labels(current.map.raw_labels))
        elif args.cmd == "backups":
            for b in service.list_backups():
                print(f"  {b.id}  {b.kind}  map={b.map_id}")
        elif args.cmd == "restore":
            show(await service.restore_backup(args.backup_id))
    finally:
        await service.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:  # noqa: BLE001
        sys.exit(f"error: {exc}")
