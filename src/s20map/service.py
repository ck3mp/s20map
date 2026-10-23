"""MapService: one place that owns the cloud session, map cache, backups and write lock.

The API routes and the CLI tools both go through this so the safety rules hold everywhere:
fetch the live file before every write, back it up, send, re-fetch, and refuse to write
over a map version the caller has not seen.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel

from s20map.config import Settings
from s20map.mapdata import (
    MapPackage,
    Point,
    Zone,
    apply_zones,
    parse_package,
    rename_room,
    split_segment_through_room,
)
from s20map.switchbot.client import FUNC_SET_MAP_ROTATION, SwitchBotClient, SwitchBotError, redact
from s20map.switchbot.storage import MapStorage, S3Credentials

log = logging.getLogger(__name__)

PROP_ONLINE = 66
PROP_FIRMWARE = 1002
PROP_BATTERY = 1004
PROP_WORK_STATUS = 1010
PROP_MAP_ID = 1023
PROP_S3_BUCKET = 1028
PROP_S3_PREFIX = 1029
PROP_AWS_REGION = 1031
PROP_MAP_STATUS = 1055

WORKING_STATUS = {
    0: "none", 1: "standby", 2: "charging", 3: "charge_done", 4: "launching", 5: "wetting_mop",
    6: "exploring", 7: "relocating", 8: "sweeping_mopping", 9: "sweeping", 10: "mopping", 11: "paused",
    12: "escaping_trap", 13: "fault", 14: "backing_to_wash", 15: "backing_to_charge", 16: "deep_washing",
    17: "collecting_sewage", 18: "filling_water", 19: "collecting_dust", 20: "drying", 21: "sleeping",
    22: "configuring", 23: "remote_control", 24: "backing_to_base", 25: "shutdown", 26: "marking",
    27: "flushing_strainer", 28: "marking_humidifier", 29: "backing_to_humidifier", 30: "filling_humidifier",
    31: "updating_firmware", 32: "charge_paused", 35: "digit_map_scanning", 36: "water_base_charging",
    37: "going_to_water_base",
}  # fmt: skip


class ServiceError(Exception):
    """A request the service could not carry out; message is safe to show the user."""


class VersionConflict(ServiceError):
    """The cloud map changed since the caller last fetched it."""


class DeviceInfo(BaseModel):
    name: str
    mac: str
    model: str
    firmware: str | None = None
    online: bool = False
    battery: int | None = None
    working_status: str = "unknown"
    map_id: str | None = None
    map_name: str | None = None


class MapState(BaseModel):
    """What the UI needs in one round trip: the map plus the version to send back on writes."""

    version: str | None
    fetched_at: float
    map: MapPackage


class BackupInfo(BaseModel):
    id: str
    kind: str
    created_at: float
    map_id: str | None = None


@dataclass
class Pointers:
    map_id: str
    bucket: str
    prefix: str
    region: str
    map_name: str | None


class MapService:
    def __init__(self, settings: Settings, client: SwitchBotClient | None = None) -> None:
        self.settings = settings
        settings.ensure_dirs()
        self.backup_dir: Path = settings.data_dir / "backups"
        self._client = client
        self._device: dict | None = None
        self._creds: S3Credentials | None = None
        self._state: MapState | None = None
        self._write_lock = asyncio.Lock()
        self._fetch_lock = asyncio.Lock()

    # ------------------------------------------------------------------ lifecycle
    @property
    def client(self) -> SwitchBotClient:
        if self._client is None:
            username, password = self.settings.switchbot_credentials
            self._client = SwitchBotClient(
                username, password, session_path=self.settings.data_dir / "session.json"
            )
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()

    async def device(self) -> dict:
        if self._device is None:
            self._device = await self.client.vacuum(self.settings.s20_device_mac)
            log.info(
                "using %s '%s'",
                self._device.get("device_detail", {}).get("device_type"),
                self._device.get("device_name"),
            )
        return self._device

    @property
    def mac(self) -> str:
        if self._device is None:
            raise ServiceError("device not resolved yet")
        return self._device["device_mac"]

    # ------------------------------------------------------------------ reads
    async def device_info(self) -> DeviceInfo:
        device = await self.device()
        props = await self.client.shadow(
            self.mac,
            [PROP_ONLINE, PROP_FIRMWARE, PROP_BATTERY, PROP_WORK_STATUS, PROP_MAP_ID, PROP_MAP_STATUS],
        )
        status = props.get(PROP_MAP_STATUS) or {}
        return DeviceInfo(
            name=device.get("device_name") or "S20",
            mac=self.mac,
            model=device.get("device_detail", {}).get("device_type", ""),
            firmware=props.get(PROP_FIRMWARE),
            online=props.get(PROP_ONLINE) == 1,
            battery=props.get(PROP_BATTERY),
            working_status=WORKING_STATUS.get(props.get(PROP_WORK_STATUS), "unknown"),
            map_id=props.get(PROP_MAP_ID),
            map_name=status.get("mapName") if isinstance(status, dict) else None,
        )

    async def pointers(self) -> Pointers:
        await self.device()
        props = await self.client.shadow(
            self.mac, [PROP_MAP_ID, PROP_S3_BUCKET, PROP_S3_PREFIX, PROP_AWS_REGION, PROP_MAP_STATUS]
        )
        if not props.get(PROP_MAP_ID) or not props.get(PROP_S3_PREFIX) or not props.get(PROP_S3_BUCKET):
            raise ServiceError("the robot has not published a map yet; run a mapping clean first")
        status = props.get(PROP_MAP_STATUS)
        return Pointers(
            map_id=props[PROP_MAP_ID],
            bucket=props[PROP_S3_BUCKET],
            prefix=props[PROP_S3_PREFIX],
            region=props.get(PROP_AWS_REGION) or "eu-central-1",
            map_name=status.get("mapName") if isinstance(status, dict) else None,
        )

    async def storage(self, bucket: str, region: str) -> MapStorage:
        if self._creds is None or not self._creds.fresh:
            policy = await self.client.get_policy(self.mac)
            self._creds = S3Credentials.from_policy(policy, region)
            log.debug("fresh S3 credentials, expire at %s", self._creds.expires_at)
        return MapStorage(self._creds, bucket)

    async def version(self, map_id: str) -> str | None:
        """The cloud's checksum for the current map, from listMapv2."""
        try:
            maps = await self.client.list_maps(self.mac)
        except SwitchBotError as exc:
            log.warning("listMapv2 failed, continuing without a version: %s", exc)
            return None
        for entry in maps.get("mapList", []):
            if entry.get("mapID") == map_id:
                return (entry.get("data") or {}).get("md5") or str(entry.get("updateTime"))
        return None

    async def fetch_package(self, pointers: Pointers | None = None) -> MapPackage:
        pointers = pointers or await self.pointers()
        storage = await self.storage(pointers.bucket, pointers.region)
        files = await storage.fetch_package(pointers.prefix, pointers.map_id)
        if "refined_map.png" not in files or "labels.json" not in files:
            raise ServiceError(f"map {pointers.map_id} is missing files in S3: have {sorted(files)}")
        return parse_package(pointers.map_id, files)

    async def state(self, force: bool = False) -> MapState:
        """The current map, cached for `map_cache_ttl` seconds."""
        async with self._fetch_lock:
            if (
                self._state
                and not force
                and time.time() - self._state.fetched_at < self.settings.map_cache_ttl
            ):
                return self._state
            pointers = await self.pointers()
            package = await self.fetch_package(pointers)
            self._state = MapState(
                version=await self.version(pointers.map_id), fetched_at=time.time(), map=package
            )
            return self._state

    def invalidate(self) -> None:
        self._state = None

    # ------------------------------------------------------------------ writes
    def _backup(self, kind: str, content: dict, map_id: str) -> Path:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        path = self.backup_dir / f"{stamp}-{kind}.json"
        suffix = 1
        while path.exists():
            path = self.backup_dir / f"{stamp}-{suffix}-{kind}.json"
            suffix += 1
        path.write_text(
            json.dumps({"map_id": map_id, "kind": kind, "content": content}, ensure_ascii=False, indent=1)
        )
        return path

    async def _guarded(
        self, expected_version: str | None, action: Callable[[Pointers], Awaitable[None]]
    ) -> MapState:
        """Serialise writes, refuse to clobber a changed map, let the cloud settle, re-read."""
        async with self._write_lock:
            pointers = await self.pointers()
            if expected_version is not None:
                current = await self.version(pointers.map_id)
                if current is not None and current != expected_version:
                    self.invalidate()
                    raise VersionConflict("the map changed in the cloud since you loaded it; reloaded")
            await action(pointers)
            await asyncio.sleep(self.settings.write_settle_seconds)
            return await self.state(force=True)

    async def _write(self, target: str, content: dict, expected_version: str | None) -> MapState:
        async def action(pointers: Pointers) -> None:
            await self.client.update_map(self.mac, target, content, pointers.map_id)
            log.info("updateMap target=%s map=%s ok", target, pointers.map_id)

        return await self._guarded(expected_version, action)

    async def _partition(self, payload: dict, expected_version: str | None) -> MapState:
        async def action(pointers: Pointers) -> None:
            await self.client.room_merge_or_division(self.mac, pointers.map_id, payload)
            log.info("roomMergeOrDivision %s map=%s ok", payload.get("operation"), pointers.map_id)

        return await self._guarded(expected_version, action)

    async def rename_room(self, room_id: str, name: str, expected_version: str | None = None) -> MapState:
        name = name.strip()
        if not name or len(name) > 32:
            raise ServiceError("room name must be 1 to 32 characters")
        current = await self.state(force=True)
        try:
            labels = rename_room(current.map.raw_labels, room_id, name)
        except KeyError as exc:
            raise ServiceError(f"unknown room {room_id}") from exc
        self._backup("labels", current.map.raw_labels, current.map.map_id)
        return await self._write("label", labels, expected_version)

    async def set_zones(self, zones: list[Zone], expected_version: str | None = None) -> MapState:
        current = await self.state(force=True)
        meta = current.map.meta
        for zone in zones:
            if len(zone.polygon) != 4:
                raise ServiceError("zones must have exactly four corners")
            for x, y in zone.polygon:
                px, py = (x - meta.origin[0]) / meta.resolution, (y - meta.origin[1]) / meta.resolution
                if not (-1 <= px <= meta.width + 1 and -1 <= py <= meta.height + 1):
                    raise ServiceError("zone corner lies outside the map")
        markers = apply_zones(current.map.raw_markers, zones)
        self._backup("markers", current.map.raw_markers, current.map.map_id)
        return await self._write("marker", markers, expected_version)

    async def merge_rooms(self, room_ids: list[str], expected_version: str | None = None) -> MapState:
        ids = list(dict.fromkeys(room_ids))
        if len(ids) < 2:
            raise ServiceError("pick at least two rooms to merge")
        current = await self.state(force=True)
        known = {room.id for room in current.map.rooms}
        missing = [room_id for room_id in ids if room_id not in known]
        if missing:
            raise ServiceError(f"unknown rooms: {', '.join(missing)}")
        self._backup("labels", current.map.raw_labels, current.map.map_id)
        return await self._partition({"operation": "merge", "roomMergeList": ids}, expected_version)

    @staticmethod
    def _adjacency(raw_labels: dict) -> dict[str, list[str]]:
        rooms = [e for e in raw_labels.get("data", []) if str(e.get("id", "")).startswith("ROOM_")]
        ids = [r["id"] for r in rooms]
        return {r["id"]: [ids[j] for j in (r.get("graph") or []) if 0 <= j < len(ids)] for r in rooms}

    async def merge_all_rooms(self, expected_version: str | None = None) -> MapState:
        """Collapse every room into one, so the map can be re-cut by hand with the split tool.

        One request with all ids is tried first (the app allows multi-select). If the cloud
        answers 'not adjacent', rooms are merged pairwise along the adjacency graph instead.
        """
        current = await self.state(force=True)
        adjacency = self._adjacency(current.map.raw_labels)
        if len(adjacency) < 2:
            raise ServiceError("there is only one room")
        start = max(adjacency, key=lambda rid: len(adjacency[rid]))
        order, queue = [start], [start]
        while queue:
            for nxt in adjacency[queue.pop(0)]:
                if nxt not in order:
                    order.append(nxt)
                    queue.append(nxt)
        if len(order) < len(adjacency):
            missing = sorted(set(adjacency) - set(order))
            raise ServiceError(f"rooms are not all connected to each other: {', '.join(missing)}")
        self._backup("labels", current.map.raw_labels, current.map.map_id)

        try:
            return await self._partition({"operation": "merge", "roomMergeList": order}, expected_version)
        except SwitchBotError as exc:
            if "not adjacent" not in str(exc):
                raise
            log.info("multi-room merge rejected by the cloud; merging pairwise")

        state = current
        for _ in range(len(adjacency)):
            adjacency = self._adjacency(state.map.raw_labels)
            if len(adjacency) <= 1:
                return state
            pair = next(((rid, nbs[0]) for rid, nbs in adjacency.items() if nbs), None)
            if pair is None:
                raise ServiceError("no adjacent rooms left to merge")
            state = await self._partition({"operation": "merge", "roomMergeList": list(pair)}, None)
        return state

    async def split_room(
        self, room_id: str, p: Point, q: Point, expected_version: str | None = None
    ) -> MapState:
        current = await self.state(force=True)
        room = next((room for room in current.map.rooms if room.id == room_id), None)
        if room is None:
            raise ServiceError(f"unknown room {room_id}")
        try:
            a, b = split_segment_through_room(room.polygon, p, q)
        except ValueError as exc:
            raise ServiceError(str(exc)) from exc
        self._backup("labels", current.map.raw_labels, current.map.map_id)
        payload = {
            "operation": "division",
            "divisionCroodsDict": {"id": room_id, "A": [a[0], a[1]], "B": [b[0], b[1]]},
        }
        return await self._partition(payload, expected_version)

    async def rotate_map(self, degrees: int, expected_version: str | None = None) -> MapState:
        if degrees not in (0, 90, 180, 270):
            raise ServiceError("rotation must be 0, 90, 180 or 270 degrees")

        async def action(pointers: Pointers) -> None:
            await self.client.invoke(self.mac, FUNC_SET_MAP_ROTATION, {"0": math.radians(degrees)})
            log.info("setMapRotation %s deg map=%s ok", degrees, pointers.map_id)

        return await self._guarded(expected_version, action)

    async def push_labels(self, labels: dict, expected_version: str | None = None) -> MapState:
        """Push a whole labels.json (used by the no-op test and by backup restore)."""
        current = await self.state(force=True)
        self._backup("labels", current.map.raw_labels, current.map.map_id)
        return await self._write("label", labels, expected_version)

    async def push_markers(self, markers: dict, expected_version: str | None = None) -> MapState:
        current = await self.state(force=True)
        self._backup("markers", current.map.raw_markers, current.map.map_id)
        return await self._write("marker", markers, expected_version)

    # ------------------------------------------------------------------ backups
    def list_backups(self) -> list[BackupInfo]:
        items = []
        for path in sorted(self.backup_dir.glob("*.json"), reverse=True):
            try:
                meta = json.loads(path.read_text())
            except ValueError:
                continue
            items.append(
                BackupInfo(
                    id=path.stem,
                    kind=meta.get("kind", "unknown"),
                    created_at=path.stat().st_mtime,
                    map_id=meta.get("map_id"),
                )
            )
        return items

    def read_backup(self, backup_id: str) -> dict:
        if "/" in backup_id or ".." in backup_id:
            raise ServiceError("invalid backup id")
        path = self.backup_dir / f"{backup_id}.json"
        if not path.is_file():
            raise ServiceError(f"no backup {backup_id}")
        return json.loads(path.read_text())

    async def restore_backup(self, backup_id: str, expected_version: str | None = None) -> MapState:
        backup = self.read_backup(backup_id)
        kind, content = backup.get("kind"), backup.get("content")
        if kind == "labels":
            return await self.push_labels(content, expected_version)
        if kind == "markers":
            return await self.push_markers(content, expected_version)
        raise ServiceError(f"backup {backup_id} has unknown kind {kind}")

    # ------------------------------------------------------------------ diagnostics
    async def shadow_redacted(self, property_ids: list[int]) -> dict:
        await self.device()
        return redact(await self.client.shadow(self.mac, property_ids))
