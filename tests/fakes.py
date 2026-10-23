"""In-memory stand-ins for the SwitchBot cloud and S3, shared by client and API tests."""

from __future__ import annotations

import json
import math

import httpx

from s20map.switchbot.client import RELOGIN_STATUS

WONDER = "https://wonderlabs.eu.api.switchbot.net"
MAC = "AABBCC"
MAP_ID = "11111111-2222-3333-4444-555555555555"


class FakeCloud:
    def __init__(self) -> None:
        self.requests: list[tuple[str, dict, dict]] = []
        self.logins = 0
        self.reject_next_call = False
        self.login_ok = True
        self.md5 = "v1"
        self.updates: list[dict] = []
        self.partitions: list[dict] = []
        self.invocations: list[dict] = []
        self.partition_error: str | None = None  # errorInfo code to fail the next partition with
        self.storage: FakeStorage | None = None

    def last(self, path: str) -> dict:
        return next(p for q, p, _ in reversed(self.requests) if q == path)

    def _bump(self) -> None:
        self.md5 = f"v{len(self.updates) + len(self.partitions) + len(self.invocations) + 1}"

    def handler(self, request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content or b"{}")
        self.requests.append((request.url.path, payload, dict(request.headers)))
        path = request.url.path
        if path == "/account/api/v1/user/login":
            self.logins += 1
            if not self.login_ok:
                return httpx.Response(200, json={"statusCode": 10001, "message": "bad password"})
            body = {"access_token": f"tok{self.logins}", "refresh_token": "r", "expires_in": 7200}
            return httpx.Response(200, json={"statusCode": 100, "body": body})
        if path == "/account/api/v1/user/userinfo":
            return httpx.Response(200, json={"statusCode": 100, "body": {"botRegion": "eu", "userID": "u1"}})
        if path == "/admin/admin/api/v1/botregion/endpoint":
            data = [{"name": "wonderlabs", "host": WONDER}, {"name": "publish", "host": "https://publish"}]
            return httpx.Response(200, json={"data": data})
        if self.reject_next_call:
            self.reject_next_call = False
            return httpx.Response(200, json={"statusCode": RELOGIN_STATUS})
        if path == "/wonder/device/v3/getdevice":
            items = [
                {"device_mac": MAC, "device_name": "Consuela", "device_detail": {"device_type": "W1106000"}},
                {"device_mac": "112233", "device_name": "Hub", "device_detail": {"device_type": "Hub2"}},
            ]
            return httpx.Response(200, json={"resultCode": 100, "body": {"Items": items}})
        if path == "/device/device/v1/shadow/getByIDs":
            values = {
                "66": 1, "1002": "1.1.074", "1004": 100, "1010": 3, "1023": MAP_ID, "1028": "bucket",
                "1029": f"Thing_u1_{MAC}/current_map", "1031": "eu-central-1",
                "1055": {"mapID": MAP_ID, "mapName": "Home"},
            }  # fmt: skip
            wanted = [str(i) for i in payload.get("propertyIDs", [])]
            data = {k: {"value": v} for k, v in values.items() if k in wanted}
            return httpx.Response(200, json={"resultCode": 100, "data": data})
        if path == "/sweeper/v1/task/getPolicy":
            creds = {
                "AccessKeyId": "A",
                "SecretAccessKey": "S",
                "SessionToken": "T",
                "Expiration": "2099-01-01T00:00:00Z",
            }
            return httpx.Response(200, json={"resultCode": 100, "data": creds})
        if path == "/sweeper/v1/map/updateMap":
            self.updates.append(payload)
            self._bump()
            if self.storage:
                name = "labels.json" if payload["target"] == "label" else "markers.json"
                self.storage.files[name] = payload["data"].encode()
            return httpx.Response(
                200, json={"resultCode": 100, "data": {"uploadUrl": "https://x", "roomMapInfo": []}}
            )
        if path == "/sweeper/v1/map/roomMergeOrDivision":
            if self.partition_error:
                code, self.partition_error = self.partition_error, None
                return httpx.Response(
                    200, json={"resultCode": 3302, "data": {"errorInfo": code}, "message": ""}
                )
            self.partitions.append(payload)
            self._bump()
            labels = self._partition(payload)
            return httpx.Response(
                200,
                json={
                    "resultCode": 100,
                    "data": {"splitResult": json.dumps(labels), "uploadUrl": "https://x"},
                },
            )
        if path == "/command/cmd/api/v1/func/invoke":
            self.invocations.append(payload)
            self._bump()
            if payload.get("functionID") == 1031 and self.storage:
                info = json.loads(self.storage.files.get("mapinfo.json") or b"{}")
                info["rotation"] = float(payload["params"]["0"])
                self.storage.files["mapinfo.json"] = json.dumps(info).encode()
            return httpx.Response(200, json={"resultCode": 100, "data": {}})
        if path == "/sweeper/v1/map/listMapv2":
            entry = {"mapID": MAP_ID, "mapName": "Home", "data": {"md5": self.md5}, "updateTime": 1}
            return httpx.Response(200, json={"resultCode": 100, "data": {"mapList": [entry]}})
        return httpx.Response(404)

    def _partition(self, payload: dict) -> dict:
        """Crude stand-in for the cloud's room editing: merge keeps the first room, split clones."""
        assert self.storage is not None
        labels = json.loads(self.storage.files["labels.json"])
        if payload["operation"] == "merge":
            keep, *drop = payload["roomMergeList"]
            labels["data"] = [e for e in labels["data"] if e.get("id") not in drop]
            for entry in labels["data"]:
                if entry.get("id") == keep:
                    entry["name"] = "Merged"
        elif payload["operation"] == "division":
            room_id = payload["divisionCroodsDict"]["id"]
            source = next(e for e in labels["data"] if e.get("id") == room_id)
            n = 1 + sum(1 for e in labels["data"] if str(e.get("id", "")).startswith("ROOM_"))
            labels["data"].append({**source, "id": f"ROOM_{n:03d}", "name": f"{source.get('name')} 2"})
        self.storage.files["labels.json"] = json.dumps(labels, ensure_ascii=False).encode()
        return labels


class FakeStorage:
    """Serves one in-memory map package that the fake cloud mutates on writes."""

    def __init__(self, files: dict[str, bytes], cloud: FakeCloud) -> None:
        self.files = dict(files)
        self.cloud = cloud
        cloud.storage = self

    async def fetch_package(self, prefix: str, map_id: str) -> dict[str, bytes]:
        return dict(self.files)

    async def get(self, key: str) -> bytes | None:
        return self.files.get(key.rsplit("/", 1)[-1])


def rotation_deg(storage: FakeStorage) -> int:
    return round(math.degrees(json.loads(storage.files["mapinfo.json"]).get("rotation", 0.0)))
