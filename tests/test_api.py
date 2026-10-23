"""API tests: FastAPI app with a fake cloud and fake S3 behind the real service layer."""

from __future__ import annotations

import base64
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from s20map import auth as auth_module
from s20map.auth import hash_password
from s20map.config import Settings
from s20map.main import create_app
from s20map.service import MapService, ServiceError
from s20map.switchbot.client import SwitchBotClient

from .fakes import MAP_ID, FakeCloud, FakeStorage

AUTH = {"Authorization": "Basic " + base64.b64encode(b"chris:pw").decode()}


@pytest.fixture(autouse=True)
def fast_auth_failures(monkeypatch):
    monkeypatch.setattr(auth_module, "FAILURE_DELAY", 0)


@pytest.fixture
def cloud():
    return FakeCloud()


def make_app(tmp_path, cloud, package_files, **overrides):
    values = {
        "switchbot_username": "me@example.com",
        "switchbot_password": "pw",
        "app_auth_user": "chris",
        "app_auth_password": "pw",
        "data_dir": tmp_path,
        "write_settle_seconds": 0,
        "map_cache_ttl": 60,
        **overrides,
    }
    settings = Settings(_env_file=None, **values)
    client = SwitchBotClient("me@example.com", "pw", transport=httpx.MockTransport(cloud.handler))
    service = MapService(settings, client=client)
    storage = FakeStorage(package_files, cloud)

    async def fake_storage(bucket, region):
        return storage

    service.storage = fake_storage  # type: ignore[method-assign]
    return create_app(settings, service)


@pytest.fixture
def app(tmp_path, cloud, package_files):
    return make_app(tmp_path, cloud, package_files)


def test_health_is_open_but_everything_else_needs_auth(app):
    with TestClient(app) as client:
        assert client.get("/api/health").json()["status"] == "ok"
        unauth = client.get("/api/map")
        assert unauth.status_code == 401 and "Basic" in unauth.headers["www-authenticate"]
        bad = client.get(
            "/api/map", headers={"Authorization": "Basic " + base64.b64encode(b"chris:nope").decode()}
        )
        assert bad.status_code == 401
        assert client.get("/api/map", headers=AUTH).status_code == 200


def test_bcrypt_hash_auth(tmp_path, cloud, package_files):
    app = make_app(
        tmp_path, cloud, package_files, app_auth_password=None, app_auth_password_hash=hash_password("pw")
    )
    with TestClient(app) as client:
        assert client.get("/api/device", headers=AUTH).status_code == 200
        assert client.get("/api/device", headers=AUTH).status_code == 200  # cached verification
        wrong = {"Authorization": "Basic " + base64.b64encode(b"chris:pw2").decode()}
        assert client.get("/api/device", headers=wrong).status_code == 401


def test_refuses_to_start_without_auth_config(tmp_path):
    with pytest.raises(RuntimeError, match="APP_AUTH_USER"):
        create_app(Settings(_env_file=None, data_dir=tmp_path))
    create_app(Settings(_env_file=None, data_dir=tmp_path, app_auth_disabled=True))


def test_device_and_map(app):
    with TestClient(app) as client:
        device = client.get("/api/device", headers=AUTH).json()
        assert (
            device["name"] == "Consuela"
            and device["battery"] == 100
            and device["working_status"] == "charge_done"
        )
        state = client.get("/api/map", headers=AUTH).json()
        assert state["version"] == "v1" and state["map"]["map_id"] == MAP_ID
        assert [r["name"] for r in state["map"]["rooms"]] == ["Kitchen", "Hall"]
        assert state["map"]["zones"][0]["kind"] == "nogo"
        assert "raw_labels" not in state["map"] and "grid_png" not in state["map"]
        png = client.get("/api/map/grid.png", headers=AUTH)
        assert png.headers["content-type"] == "image/png" and png.content.startswith(b"\x89PNG")
        assert client.get("/api/map/render.png?scale=1", headers=AUTH).content.startswith(b"\x89PNG")
        assert client.get("/api/map", headers=AUTH).headers["x-frame-options"] == "DENY"


def test_rename_round_trip_and_backup(app, cloud, tmp_path):
    with TestClient(app) as client:
        state = client.get("/api/map", headers=AUTH).json()
        resp = client.post(
            "/api/map/rooms/ROOM_002/name",
            json={"name": "Landing", "version": state["version"]},
            headers=AUTH,
        )
        assert resp.status_code == 200, resp.text
        new_state = resp.json()
        assert [r["name"] for r in new_state["map"]["rooms"]] == ["Kitchen", "Landing"]
        assert new_state["version"] == "v2"
        sent = cloud.updates[-1]
        assert sent["target"] == "label" and sent["mapID"] == MAP_ID
        assert json.loads(sent["data"])["data"][1]["name"] == "Landing"
        backups = client.get("/api/backups", headers=AUTH).json()
        assert len(backups) == 1 and backups[0]["kind"] == "labels"
        # unknown room and bad names are rejected before any write
        assert (
            client.post("/api/map/rooms/ROOM_999/name", json={"name": "x"}, headers=AUTH).status_code == 400
        )
        assert client.post("/api/map/rooms/ROOM_001/name", json={"name": ""}, headers=AUTH).status_code == 422
        assert len(cloud.updates) == 1


def test_version_conflict(app, cloud):
    with TestClient(app) as client:
        state = client.get("/api/map", headers=AUTH).json()
        cloud.md5 = "changed-elsewhere"
        resp = client.post(
            "/api/map/rooms/ROOM_001/name", json={"name": "Pantry", "version": state["version"]}, headers=AUTH
        )
        assert resp.status_code == 409
        assert resp.json()["state"]["version"] == "changed-elsewhere"
        assert cloud.updates == []


def test_zones_replace_and_validate(app, cloud):
    with TestClient(app) as client:
        state = client.get("/api/map", headers=AUTH).json()
        # the synthetic grid spans x -4.2..-2.2 and y -7.45..-5.95 (40x30 px at 5 cm)
        zones = [
            {"kind": "nomop", "polygon": [[-3.5, -6.2], [-3.0, -6.2], [-3.0, -6.8], [-3.5, -6.8]]},
            {"kind": "nogo", "polygon": [[-4.0, -6.9], [-3.9, -6.9], [-3.9, -7.0], [-4.0, -7.0]]},
        ]
        resp = client.put("/api/map/zones", json={"zones": zones, "version": state["version"]}, headers=AUTH)
        assert resp.status_code == 200, resp.text
        new_zones = resp.json()["map"]["zones"]
        assert [z["kind"] for z in new_zones] == ["nomop", "nogo"]
        sent = json.loads(cloud.updates[-1]["data"])
        assert [e["id"] for e in sent["data"]] == [
            "COMBINED_BASE_001",
            "SILL_000",
            "NOWASH_000",
            "PROHIBIT_001",
        ]
        # outside the grid -> 400, wrong corner count -> 400, nothing written
        bad = [{"kind": "nogo", "polygon": [[50.0, 50.0], [51.0, 50.0], [51.0, 51.0], [50.0, 51.0]]}]
        assert client.put("/api/map/zones", json={"zones": bad}, headers=AUTH).status_code == 400
        tri = [{"kind": "nogo", "polygon": [[-3.5, -6.2], [-3.0, -6.2], [-3.0, -6.8]]}]
        assert client.put("/api/map/zones", json={"zones": tri}, headers=AUTH).status_code == 400
        assert len(cloud.updates) == 1


def test_restore_backup(app, cloud):
    with TestClient(app) as client:
        client.post("/api/map/rooms/ROOM_002/name", json={"name": "Landing"}, headers=AUTH)
        backup_id = client.get("/api/backups", headers=AUTH).json()[0]["id"]
        resp = client.post(f"/api/backups/{backup_id}/restore", json={}, headers=AUTH)
        assert resp.status_code == 200, resp.text
        assert [r["name"] for r in resp.json()["map"]["rooms"]] == ["Kitchen", "Hall"]
        # traversal attempts never reach the filesystem: raw '..' is normalised away by the
        # router (405/404), encoded '..%2F' reaches the handler and is rejected by the guard
        assert client.post("/api/backups/../etc/restore", json={}, headers=AUTH).status_code in (
            400,
            404,
            405,
        )
        with pytest.raises(ServiceError):
            app.state.service.read_backup("../etc")


def test_merge_split_rotate(app, cloud):
    with TestClient(app) as client:
        state = client.get("/api/map", headers=AUTH).json()
        # merge
        resp = client.post(
            "/api/map/rooms/merge",
            json={"room_ids": ["ROOM_001", "ROOM_002"], "version": state["version"]},
            headers=AUTH,
        )
        assert resp.status_code == 200, resp.text
        sent = cloud.partitions[-1]
        assert sent == {
            "operation": "merge",
            "roomMergeList": ["ROOM_001", "ROOM_002"],
            "deviceID": "AABBCC",
            "version": 2,
            "mapID": MAP_ID,
        }
        assert [r["name"] for r in resp.json()["map"]["rooms"]] == ["Merged"]
        # split the remaining room with a vertical stroke through it (room spans x -4.0..-3.0, y -7.0..-6.5)
        resp = client.post(
            "/api/map/rooms/ROOM_001/split", json={"a": [-3.5, -6.9], "b": [-3.5, -6.6]}, headers=AUTH
        )
        assert resp.status_code == 200, resp.text
        sent = cloud.partitions[-1]
        assert sent["operation"] == "division" and sent["divisionCroodsDict"]["id"] == "ROOM_001"
        a, b = sent["divisionCroodsDict"]["A"], sent["divisionCroodsDict"]["B"]
        assert sorted([a, b]) == [[-3.5, -7.0], [-3.5, -6.5]]
        assert [r["id"] for r in resp.json()["map"]["rooms"]] == ["ROOM_001", "ROOM_002"]
        # rotate
        resp = client.post("/api/map/rotate", json={"degrees": 90}, headers=AUTH)
        assert resp.status_code == 200, resp.text
        assert cloud.invocations[-1]["functionID"] == 1031
        assert abs(cloud.invocations[-1]["params"]["0"] - 1.5707963) < 1e-5
        assert resp.json()["map"]["meta"]["rotation_deg"] == 90
        # validation and cloud rejections, none of which write
        before = len(cloud.partitions) + len(cloud.invocations)
        assert (
            client.post("/api/map/rooms/merge", json={"room_ids": ["ROOM_001"]}, headers=AUTH).status_code
            == 422
        )
        assert (
            client.post(
                "/api/map/rooms/merge", json={"room_ids": ["ROOM_001", "ROOM_999"]}, headers=AUTH
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/api/map/rooms/ROOM_001/split", json={"a": [10, 10], "b": [11, 11]}, headers=AUTH
            ).status_code
            == 400
        )
        assert client.post("/api/map/rotate", json={"degrees": 45}, headers=AUTH).status_code == 400
        assert len(cloud.partitions) + len(cloud.invocations) == before
        cloud.partition_error = "8"
        resp = client.post("/api/map/rooms/merge", json={"room_ids": ["ROOM_001", "ROOM_002"]}, headers=AUTH)
        assert resp.status_code == 502 and "not adjacent" in resp.json()["detail"]


def test_merge_all(app, cloud):
    with TestClient(app) as client:
        state = client.get("/api/map", headers=AUTH).json()
        resp = client.post("/api/map/rooms/merge-all", json={"version": state["version"]}, headers=AUTH)
        assert resp.status_code == 200, resp.text
        assert [r["name"] for r in resp.json()["map"]["rooms"]] == ["Merged"]
        assert sorted(cloud.partitions[-1]["roomMergeList"]) == ["ROOM_001", "ROOM_002"]
        assert len(client.get("/api/backups", headers=AUTH).json()) == 1
        # only one room left -> refused before any call
        assert client.post("/api/map/rooms/merge-all", json={}, headers=AUTH).status_code == 400


def test_merge_all_falls_back_to_pairwise(app, cloud):
    with TestClient(app) as client:
        cloud.partition_error = "8"  # first, multi-room request is rejected as not adjacent
        resp = client.post("/api/map/rooms/merge-all", json={}, headers=AUTH)
        assert resp.status_code == 200, resp.text
        assert len(resp.json()["map"]["rooms"]) == 1
        assert len(cloud.partitions) == 1 and len(cloud.partitions[0]["roomMergeList"]) == 2
