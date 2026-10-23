"""Read the robot's map package out of SwitchBot's S3 bucket.

The credentials from getPolicy allow GetObject on known keys only (no listing), so every
key is constructed. Layout per docs/protocol.md:

    {prefix}/{mapID}/<file>                        live map (prefix = Thing_{user}_{mac}/current_map)
    Thing_{user}_{mac}/save_map/{mapID}_*.zip      zipped copies and backups
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from datetime import UTC, datetime

import boto3
from botocore.exceptions import ClientError

MAP_FILES = (
    "refined_map.png",
    "refined_map.json",
    "mapinfo.json",
    "labels.json",
    "markers.json",
    "ai_objects.json",
    "track.json",
)


@dataclass
class S3Credentials:
    access_key_id: str
    secret_access_key: str
    session_token: str
    region: str
    expires_at: float

    @classmethod
    def from_policy(cls, policy: dict, default_region: str) -> S3Credentials:
        expires_at = time.time() + 50 * 60
        raw = policy.get("Expiration") or policy.get("expiration")
        if isinstance(raw, str):
            try:
                expires_at = datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(UTC).timestamp()
            except ValueError:
                pass
        elif isinstance(raw, int | float):
            expires_at = float(raw)
        return cls(
            access_key_id=policy["AccessKeyId"],
            secret_access_key=policy["SecretAccessKey"],
            session_token=policy["SessionToken"],
            region=policy.get("awsRegion") or default_region,
            expires_at=expires_at,
        )

    @property
    def fresh(self) -> bool:
        return time.time() < self.expires_at - 120


class MapStorage:
    """Thin async wrapper over a boto3 S3 client bound to one credential set."""

    def __init__(self, creds: S3Credentials, bucket: str) -> None:
        self.creds = creds
        self.bucket = bucket
        self._s3 = boto3.client(
            "s3",
            region_name=creds.region,
            aws_access_key_id=creds.access_key_id,
            aws_secret_access_key=creds.secret_access_key,
            aws_session_token=creds.session_token,
        )

    def _get_sync(self, key: str) -> bytes | None:
        try:
            return self._s3.get_object(Bucket=self.bucket, Key=key)["Body"].read()
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code")
            if code in ("NoSuchKey", "404", "AccessDenied", "403"):
                return None
            raise

    async def get(self, key: str) -> bytes | None:
        return await asyncio.to_thread(self._get_sync, key)

    async def fetch_package(self, prefix: str, map_id: str) -> dict[str, bytes]:
        """Download the loose files of one map; missing files are simply absent."""
        results = await asyncio.gather(*(self.get(f"{prefix}/{map_id}/{name}") for name in MAP_FILES))
        return {name: body for name, body in zip(MAP_FILES, results, strict=True) if body is not None}
