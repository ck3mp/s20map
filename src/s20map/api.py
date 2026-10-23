"""JSON API under /api. Auth is enforced by the middleware in auth.py."""

from __future__ import annotations

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from s20map import __version__
from s20map.mapdata import Zone
from s20map.render import render_png
from s20map.service import BackupInfo, DeviceInfo, MapService, MapState, ServiceError, VersionConflict
from s20map.switchbot.client import SwitchBotError

router = APIRouter(prefix="/api")


def service(request: Request) -> MapService:
    return request.app.state.service


class RenameBody(BaseModel):
    name: str = Field(min_length=1, max_length=32)
    version: str | None = None


class ZonesBody(BaseModel):
    zones: list[Zone]
    version: str | None = None


class VersionBody(BaseModel):
    version: str | None = None


class MergeBody(BaseModel):
    room_ids: list[str] = Field(min_length=2)
    version: str | None = None


class SplitBody(BaseModel):
    a: tuple[float, float]
    b: tuple[float, float]
    version: str | None = None


class RotateBody(BaseModel):
    degrees: int
    version: str | None = None


@router.get("/health")
async def health() -> dict:
    return {"status": "ok", "version": __version__}


@router.get("/device")
async def device(request: Request) -> DeviceInfo:
    return await service(request).device_info()


@router.get("/map")
async def get_map(request: Request, refresh: bool = Query(default=False)) -> MapState:
    return await service(request).state(force=refresh)


@router.post("/map/refresh")
async def refresh_map(request: Request) -> MapState:
    return await service(request).state(force=True)


@router.get("/map/grid.png")
async def grid_png(request: Request) -> Response:
    state = await service(request).state()
    return Response(
        content=state.map.grid_png,
        media_type="image/png",
        headers={"Cache-Control": "no-cache", "ETag": f'"{state.version or state.fetched_at}"'},
    )


@router.get("/map/render.png")
async def render(request: Request, scale: int = Query(default=3, ge=1, le=8)) -> Response:
    state = await service(request).state()
    return Response(content=render_png(state.map, scale=scale), media_type="image/png")


@router.post("/map/rooms/{room_id}/name")
async def rename_room(request: Request, room_id: str, body: RenameBody) -> MapState:
    return await service(request).rename_room(room_id, body.name, body.version)


@router.put("/map/zones")
async def set_zones(request: Request, body: ZonesBody) -> MapState:
    return await service(request).set_zones(body.zones, body.version)


@router.post("/map/rooms/merge")
async def merge_rooms(request: Request, body: MergeBody) -> MapState:
    return await service(request).merge_rooms(body.room_ids, body.version)


@router.post("/map/rooms/merge-all")
async def merge_all_rooms(request: Request, body: VersionBody | None = None) -> MapState:
    return await service(request).merge_all_rooms(body.version if body else None)


@router.post("/map/rooms/{room_id}/split")
async def split_room(request: Request, room_id: str, body: SplitBody) -> MapState:
    return await service(request).split_room(room_id, body.a, body.b, body.version)


@router.post("/map/rotate")
async def rotate_map(request: Request, body: RotateBody) -> MapState:
    return await service(request).rotate_map(body.degrees, body.version)


@router.get("/backups")
async def backups(request: Request) -> list[BackupInfo]:
    return service(request).list_backups()


@router.post("/backups/{backup_id}/restore")
async def restore(request: Request, backup_id: str, body: VersionBody | None = None) -> MapState:
    return await service(request).restore_backup(backup_id, body.version if body else None)


# ----------------------------------------------------------------------------- errors
async def version_conflict_handler(request: Request, exc: VersionConflict) -> JSONResponse:
    state = await service(request).state(force=True)
    return JSONResponse(status_code=409, content={"detail": str(exc), "state": state.model_dump(mode="json")})


async def service_error_handler(request: Request, exc: ServiceError) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": str(exc)})


async def switchbot_error_handler(request: Request, exc: SwitchBotError) -> JSONResponse:
    return JSONResponse(status_code=502, content={"detail": f"SwitchBot cloud error: {exc}"})
