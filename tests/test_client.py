"""Client tests against an in-memory transport that mimics the cloud's envelopes."""

from __future__ import annotations

import json

import httpx
import pytest

from s20map.switchbot.client import (
    AUTH_HOST,
    RELOGIN_STATUS,
    AuthError,
    SwitchBotClient,
    SwitchBotError,
    redact,
)

WONDER = "https://wonderlabs.eu.api.switchbot.net"


class FakeCloud:
    def __init__(self) -> None:
        self.requests: list[tuple[str, dict, dict]] = []
        self.logins = 0
        self.reject_next_call = False
        self.login_ok = True

    def handler(self, request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content or b"{}")
        self.requests.append((request.url.path, payload, dict(request.headers)))
        path = request.url.path
        if path == "/account/api/v1/user/login":
            self.logins += 1
            if not self.login_ok:
                return httpx.Response(200, json={"statusCode": 10001, "message": "bad password"})
            return httpx.Response(
                200,
                json={
                    "statusCode": 100,
                    "body": {"access_token": f"tok{self.logins}", "refresh_token": "r", "expires_in": 7200},
                },
            )
        if path == "/account/api/v1/user/userinfo":
            return httpx.Response(200, json={"statusCode": 100, "body": {"botRegion": "eu", "userID": "u1"}})
        if path == "/admin/admin/api/v1/botregion/endpoint":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"name": "wonderlabs", "host": WONDER},
                        {"name": "publish", "host": "https://publish"},
                    ]
                },
            )
        if self.reject_next_call:
            self.reject_next_call = False
            return httpx.Response(200, json={"statusCode": RELOGIN_STATUS})
        if path == "/wonder/device/v3/getdevice":
            return httpx.Response(
                200,
                json={
                    "resultCode": 100,
                    "body": {
                        "Items": [
                            {
                                "device_mac": "AABBCC",
                                "device_name": "Consuela",
                                "device_detail": {"device_type": "W1106000"},
                            },
                            {
                                "device_mac": "112233",
                                "device_name": "Hub",
                                "device_detail": {"device_type": "Hub2"},
                            },
                        ]
                    },
                },
            )
        if path == "/device/device/v1/shadow/getByIDs":
            return httpx.Response(
                200,
                json={"resultCode": 100, "data": {"1023": {"value": "map-1"}, "1028": {"value": "bucket"}}},
            )
        if path == "/sweeper/v1/task/getPolicy":
            return httpx.Response(
                200,
                json={
                    "resultCode": 100,
                    "data": {
                        "AccessKeyId": "A",
                        "SecretAccessKey": "S",
                        "SessionToken": "T",
                        "Expiration": "2026-10-23T11:06:41Z",
                    },
                },
            )
        if path == "/sweeper/v1/map/updateMap":
            return httpx.Response(
                200, json={"resultCode": 100, "data": {"uploadUrl": "https://x", "roomMapInfo": []}}
            )
        if path == "/sweeper/v1/map/listMapv2":
            return httpx.Response(200, json={"resultCode": 3301, "data": None, "message": ""})
        return httpx.Response(404)


@pytest.fixture
def cloud() -> FakeCloud:
    return FakeCloud()


@pytest.fixture
async def client(cloud, tmp_path):
    c = SwitchBotClient(
        "me@example.com",
        "pw",
        session_path=tmp_path / "session.json",
        transport=httpx.MockTransport(cloud.handler),
    )
    yield c
    await c.aclose()


async def test_login_shapes_and_session_persistence(client, cloud, tmp_path):
    session = await client.login()
    assert session.host == WONDER and session.region == "eu" and session.token == "tok1"
    path, payload, headers = cloud.requests[0]
    assert path == "/account/api/v1/user/login"
    assert (
        payload["grantType"] == "password"
        and payload["verifyCode"] == ""
        and payload["deviceInfo"]["deviceId"]
    )
    assert headers["appversion"] and headers["uuid"] == session.device_uuid
    assert (tmp_path / "session.json").exists()
    # a new client with the same session file reuses token and device uuid without logging in
    c2 = SwitchBotClient(
        "me@example.com",
        "pw",
        session_path=tmp_path / "session.json",
        transport=httpx.MockTransport(cloud.handler),
    )
    assert (await c2.ensure_session()).token == "tok1" and cloud.logins == 1
    assert c2._device_uuid == session.device_uuid
    await c2.aclose()


async def test_login_failure_raises(client, cloud):
    cloud.login_ok = False
    with pytest.raises(AuthError, match="bad password"):
        await client.login()


async def test_vacuum_picks_s10_family(client):
    device = await client.vacuum()
    assert device["device_mac"] == "AABBCC"
    assert (await client.vacuum("aa:bb:cc"))["device_name"] == "Consuela"
    with pytest.raises(SwitchBotError):
        await client.vacuum("000000")


async def test_shadow_and_policy(client, cloud):
    assert await client.shadow("AABBCC", [1023, 1028]) == {1023: "map-1", 1028: "bucket"}
    _, payload, _ = cloud.requests[-1]
    assert payload == {"deviceID": "AABBCC", "propertyIDs": [1023, 1028]}
    policy = await client.get_policy("AABBCC")
    assert policy["AccessKeyId"] == "A"


async def test_update_map_payload(client, cloud):
    content = {"data": [{"id": "ROOM_001", "name": "Küche", "geometry": [1.5, -2.25]}]}
    result = await client.update_map("AABBCC", "label", content, "map-1")
    assert result["roomMapInfo"] == []
    _, payload, _ = cloud.requests[-1]
    assert payload["target"] == "label" and payload["mapID"] == "map-1"
    assert payload["data"] == '{"data":[{"id":"ROOM_001","name":"Küche","geometry":[1.5,-2.25]}]}'
    with pytest.raises(ValueError):
        await client.update_map("AABBCC", "rooms", content, "map-1")


async def test_relogin_on_rejected_session(client, cloud):
    await client.login()
    cloud.reject_next_call = True
    assert await client.shadow("AABBCC", [1023]) == {1023: "map-1", 1028: "bucket"}
    assert cloud.logins == 2 and client.session.token == "tok2"


async def test_non_ok_result_raises(client):
    with pytest.raises(SwitchBotError, match="3301"):
        await client.list_maps("AABBCC")


def test_redact_hides_secrets():
    shadow = {
        "1098": {"wifi_ssid": "x", "wifi_passwd": "hunter2"},
        "1139": {"accessKeyId": "A", "sessionToken": "T"},
    }
    out = redact(shadow)
    assert out["1098"]["wifi_passwd"] == "<redacted>" and out["1098"]["wifi_ssid"] == "x"
    assert out["1139"] == {"accessKeyId": "<redacted>", "sessionToken": "<redacted>"}
    assert AUTH_HOST.startswith("https://")
