"""Async client for the SwitchBot app's internal cloud API (the "wonderlabs" host).

Endpoints and payload shapes are documented in docs/protocol.md. Only what the map editor
needs is implemented. All calls are plain JSON POSTs with the app's headers.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import httpx

log = logging.getLogger(__name__)

AUTH_HOST = "https://account.api.switchbot.net"
CLIENT_ID = "5nnwmhmsa9xxskm14hd85lm9bm"
APP_VERSION = "8.6.1"
RN_APP_VERSION = "10.1"  # the plugin catalogue is keyed by host-app version
RELOGIN_STATUS = 20150122
OK_CODES = {100, 200}

# S10-family device types share the map protocol; the S20 reports W1106000.
S10_FAMILY = {"WoSweeperOrigin": "S10", "W1106000": "S20", "W1107000": "S20 Pro"}

# errorInfo codes the app maps to messages after a failed roomMergeOrDivision
PARTITION_ERRORS = {
    "4": "the split would leave a piece that is too small",
    "5": "the split would leave a piece that is too small",
    "6": "the split line does not lie inside the room",
    "7": "the split line does not lie inside the room",
    "8": "the rooms are not adjacent",
    "10": "the resulting area is too small",
}

FUNC_SET_MAP_ROTATION = 1031

SECRET_KEYS = {
    "secretAccessKey",
    "sessionToken",
    "accessKeyId",
    "SecretAccessKey",
    "SessionToken",
    "AccessKeyId",
    "wifi_passwd",
    "password",
    "token",
    "access_token",
    "refresh_token",
}


def redact(value: Any) -> Any:
    """Return a copy with secret-bearing keys replaced, for logs and files."""
    if isinstance(value, dict):
        return {k: ("<redacted>" if k in SECRET_KEYS else redact(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


def js_stringify(obj: Any) -> str:
    """Match JavaScript's JSON.stringify: compact separators, non-ASCII kept as-is."""
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)


class SwitchBotError(Exception):
    """The cloud refused or failed a request."""


class AuthError(SwitchBotError):
    """Login failed or the session is no longer accepted."""


@dataclass
class Session:
    token: str
    refresh_token: str | None
    host: str
    publish_host: str | None
    user_id: str | None
    region: str | None
    device_uuid: str
    obtained_at: float
    expires_in: float

    @property
    def fresh(self) -> bool:
        return time.time() < self.obtained_at + self.expires_in - 300

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def from_json(cls, text: str) -> Session:
        return cls(**json.loads(text))


class SwitchBotClient:
    def __init__(
        self,
        username: str,
        password: str,
        *,
        session_path: Path | None = None,
        device_name: str = "s20map",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._username = username
        self._password = password
        self._session_path = session_path
        self._device_name = device_name
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(30.0, read=90.0),
            transport=transport or httpx.AsyncHTTPTransport(retries=2),
        )
        self.session: Session | None = self._load_session()
        # The app identifies each installation by a stable uuid; keep ours across logins so
        # the account does not accumulate a new "device" per process start.
        self._device_uuid = self.session.device_uuid if self.session else str(uuid.uuid4())

    async def __aenter__(self) -> SwitchBotClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    # ------------------------------------------------------------------ session
    def _load_session(self) -> Session | None:
        if self._session_path and self._session_path.is_file():
            try:
                return Session.from_json(self._session_path.read_text())
            except (ValueError, TypeError):
                log.warning("ignoring unreadable session file %s", self._session_path)
        return None

    def _save_session(self, session: Session) -> None:
        self.session = session
        if self._session_path:
            self._session_path.parent.mkdir(parents=True, exist_ok=True)
            self._session_path.write_text(session.to_json())
            self._session_path.chmod(0o600)

    async def ensure_session(self) -> Session:
        if self.session and self.session.fresh:
            return self.session
        return await self.login()

    async def login(self) -> Session:
        """Password login, then resolve the regional hosts. Returns and persists the session."""
        payload = {
            "clientId": CLIENT_ID,
            "deviceInfo": {
                "deviceId": self._device_uuid,
                "deviceName": self._device_name,
                "model": self._device_name,
            },
            "grantType": "password",
            "password": self._password,
            "username": self._username,
            "verifyCode": "",
        }
        data = await self._post(f"{AUTH_HOST}/account/api/v1/user/login", payload)
        body = data.get("body") or {}
        token = body.get("access_token")
        if not token:
            raise AuthError(f"login failed: {data.get('message') or data.get('statusCode') or 'unknown'}")

        info = (await self._post(f"{AUTH_HOST}/account/api/v1/user/userinfo", {}, token)).get("body") or {}
        endpoints = await self._post(
            f"{AUTH_HOST}/admin/admin/api/v1/botregion/endpoint", {"botRegion": info.get("botRegion")}, token
        )
        hosts = {e["name"]: e["host"] for e in endpoints.get("data", []) if "name" in e and "host" in e}
        if "wonderlabs" not in hosts:
            raise SwitchBotError(
                f"no 'wonderlabs' endpoint for region {info.get('botRegion')}: {sorted(hosts)}"
            )

        session = Session(
            token=token,
            refresh_token=body.get("refresh_token"),
            host=hosts["wonderlabs"],
            publish_host=hosts.get("publish"),
            user_id=info.get("userID"),
            region=info.get("botRegion"),
            device_uuid=self._device_uuid,
            obtained_at=time.time(),
            expires_in=float(body.get("expires_in") or 7200),
        )
        self._save_session(session)
        log.info("logged in to SwitchBot (region=%s)", session.region)
        return session

    # ------------------------------------------------------------------ transport
    def _headers(self, token: str) -> dict[str, str]:
        return {
            "authorization": token,
            "uuid": self._device_uuid,
            "requestid": str(uuid.uuid4()),
            "appversion": APP_VERSION,
            "content-type": "application/json; charset=UTF-8",
        }

    async def _post(self, url: str, payload: dict, token: str = "", timeout: float | None = None) -> dict:
        try:
            response = await self._http.post(url, json=payload, headers=self._headers(token), timeout=timeout)
        except httpx.HTTPError as exc:
            raise SwitchBotError(f"request to {url} failed: {exc}") from exc
        if response.status_code == 401:
            raise AuthError(f"HTTP 401 from {url}")
        if response.status_code >= 400:
            raise SwitchBotError(f"HTTP {response.status_code} from {url}: {response.text[:300]}")
        try:
            return response.json()
        except ValueError as exc:
            raise SwitchBotError(f"non-JSON response from {url}") from exc

    @staticmethod
    def _ok(data: dict) -> bool:
        return data.get("resultCode") in OK_CODES or data.get("statusCode") in OK_CODES

    async def call(
        self, path: str, payload: dict, *, expect_ok: bool = True, timeout: float | None = None
    ) -> dict:
        """POST to the wonderlabs host, re-logging in once if the session is rejected."""
        session = await self.ensure_session()
        try:
            data = await self._post(session.host + path, payload, session.token, timeout)
            rejected = data.get("statusCode") == RELOGIN_STATUS or data.get("resultCode") == RELOGIN_STATUS
        except AuthError:
            data, rejected = {}, True
        if rejected:
            session = await self.login()
            data = await self._post(session.host + path, payload, session.token, timeout)
        if expect_ok and not self._ok(data):
            raise SwitchBotError(
                f"{path} returned {data.get('resultCode', data.get('statusCode'))}: {data.get('message')}"
            )
        return data

    # ------------------------------------------------------------------ devices and shadow
    async def devices(self) -> list[dict]:
        data = await self.call("/wonder/device/v3/getdevice", {"required_type": "All"})
        return (data.get("body") or {}).get("Items", [])

    async def vacuum(self, mac: str | None = None) -> dict:
        """Return the S10-family vacuum on the account, by MAC if given."""
        vacuums = [
            d for d in await self.devices() if d.get("device_detail", {}).get("device_type") in S10_FAMILY
        ]
        if mac:
            wanted = mac.replace(":", "").lower()
            for device in vacuums:
                if device.get("device_mac", "").replace(":", "").lower() == wanted:
                    return device
            raise SwitchBotError(f"no S10-family vacuum with MAC {mac}")
        if not vacuums:
            raise SwitchBotError("no S10/S20 vacuum on this account")
        if len(vacuums) > 1:
            raise SwitchBotError("several vacuums on this account; set S20_DEVICE_MAC")
        return vacuums[0]

    async def shadow(self, mac: str, property_ids: list[int]) -> dict[int, Any]:
        data = await self.call(
            "/device/device/v1/shadow/getByIDs", {"deviceID": mac, "propertyIDs": list(property_ids)}
        )
        return {int(k): v.get("value") for k, v in (data.get("data") or {}).items()}

    # ------------------------------------------------------------------ maps
    async def get_policy(self, mac: str) -> dict:
        """Temporary S3 credentials for the account's map bucket (what the app's getS3Policy does)."""
        data = await self.call("/sweeper/v1/task/getPolicy", {"deviceID": mac}, expect_ok=False)
        for container in (data, data.get("data"), data.get("body")):
            if isinstance(container, dict) and container.get("AccessKeyId"):
                return container
        raise SwitchBotError(f"getPolicy returned no credentials: {redact(data)}")

    async def list_maps(self, mac: str) -> dict:
        return (await self.call("/sweeper/v1/map/listMapv2", {"deviceID": mac})).get("data") or {}

    async def task_records(self, mac: str, page: int = 1, size: int = 20) -> dict:
        data = await self.call(
            "/sweeper/v1/taskRecord/list", {"deviceID": mac, "pageNum": page, "pageSize": size}
        )
        return data.get("data") or {}

    async def update_map(self, mac: str, target: str, content: dict, map_id: str) -> dict:
        """Push a whole labels (target 'label') or markers (target 'marker') file back."""
        if target not in ("label", "marker"):
            raise ValueError("target must be 'label' or 'marker'")
        payload = {"deviceID": mac, "target": target, "data": js_stringify(content), "mapID": map_id}
        return (await self.call("/sweeper/v1/map/updateMap", payload, timeout=90.0)).get("data") or {}

    async def room_merge_or_division(self, mac: str, map_id: str, payload: dict) -> dict:
        """Merge rooms or split one; the cloud computes the new outlines.

        merge: {"operation": "merge", "roomMergeList": ["ROOM_001", "ROOM_002"]}
        split: {"operation": "division", "divisionCroodsDict": {"id": "ROOM_001", "A": [x, y], "B": [x, y]}}
        Response data carries `splitResult` (the new labels JSON) and `uploadUrl`.
        """
        body = {**payload, "deviceID": mac, "version": 2, "mapID": map_id}
        data = await self.call("/sweeper/v1/map/roomMergeOrDivision", body, expect_ok=False, timeout=120.0)
        if not self._ok(data):
            detail = data.get("data") if isinstance(data.get("data"), dict) else {}
            info = str(detail.get("errorInfo", ""))
            reason = PARTITION_ERRORS.get(info) or (
                f"resultCode {data.get('resultCode')} {data.get('message') or ''} errorInfo={info or '-'}"
            )
            raise SwitchBotError(f"room edit rejected: {reason}")
        return data.get("data") or {}

    async def invoke(self, mac: str, function_id: int, params: dict | None = None) -> dict:
        """Invoke a robot function (e.g. 1031 setMapRotation). Params keys are stringified ints."""
        payload = {"deviceID": mac, "functionID": function_id, "params": params or {}}
        return await self.call("/command/cmd/api/v1/func/invoke", payload, timeout=60.0)

    # ------------------------------------------------------------------ app bundle (dev tooling)
    async def rn_plugins(self) -> list[dict]:
        session = await self.ensure_session()
        if not session.publish_host:
            raise SwitchBotError("no 'publish' endpoint in session")
        data = await self._post(
            f"{session.publish_host}/publishplatform/api/v1/rn/plugin",
            {"appVersion": RN_APP_VERSION, "userID": session.user_id, "platform": "android"},
            session.token,
        )
        container = data.get("data") or data.get("body") or {}
        return container.get("rnList", []) if isinstance(container, dict) else []

    async def rn_plugin_download_url(self, name: str, version: str) -> str:
        session = await self.ensure_session()
        data = await self._post(
            f"{session.publish_host}/publishplatform/api/v1/rn/plugIn/downloadUrl",
            {"rnPluginName": name, "rnPluginVersion": version, "platform": "android"},
            session.token,
        )
        container = data.get("data") or data.get("body") or {}
        url = container.get("downloadUrl") if isinstance(container, dict) else None
        if not url:
            raise SwitchBotError(f"no downloadUrl for {name} {version}")
        return url

    async def download(self, url: str) -> bytes:
        response = await self._http.get(url, timeout=180.0)
        response.raise_for_status()
        return response.content
