"""Runtime configuration from environment variables, with file-based secret injection.

Every secret can be given directly (`SWITCHBOT_PASSWORD`) or as a path to a file whose
contents are the secret (`SWITCHBOT_PASSWORD_FILE`), which is how Docker compose
`secrets:` are mounted. The `_FILE` form wins when both are set.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

FILE_BACKED_SECRETS = ("switchbot_password", "app_auth_password", "app_auth_password_hash")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", env_ignore_empty=True
    )

    # SwitchBot account (same login as the app)
    switchbot_username: str | None = None
    switchbot_password: SecretStr | None = None
    switchbot_password_file: Path | None = None
    s20_device_mac: str | None = None

    # Access to this tool
    app_auth_user: str | None = None
    app_auth_password: SecretStr | None = None
    app_auth_password_file: Path | None = None
    app_auth_password_hash: SecretStr | None = None
    app_auth_password_hash_file: Path | None = None
    app_auth_disabled: bool = False  # explicit opt-out for LAN-only setups

    # Serving
    app_host: str = "0.0.0.0"
    app_port: int = 8080
    app_root_path: str = ""
    app_forwarded_allow_ips: str = "127.0.0.1"
    app_log_level: str = "info"

    # Behaviour
    map_cache_ttl: float = 60.0
    write_settle_seconds: float = 2.0  # the cloud regenerates the package right after a write
    data_dir: Path = Path("data")

    @model_validator(mode="after")
    def _resolve_file_secrets(self) -> Settings:
        for name in FILE_BACKED_SECRETS:
            path = getattr(self, f"{name}_file")
            if path is None:
                continue
            if not Path(path).is_file():
                raise ValueError(f"{name.upper()}_FILE points to a missing file: {path}")
            value = Path(path).read_text(encoding="utf-8").rstrip("\r\n")
            setattr(self, name, SecretStr(value))
        return self

    @property
    def switchbot_credentials(self) -> tuple[str, str]:
        if not self.switchbot_username or self.switchbot_password is None:
            raise ValueError("SWITCHBOT_USERNAME and SWITCHBOT_PASSWORD (or _FILE) must be set")
        return self.switchbot_username, self.switchbot_password.get_secret_value()

    @property
    def auth_enabled(self) -> bool:
        return bool(self.app_auth_user and (self.app_auth_password or self.app_auth_password_hash))

    def ensure_dirs(self) -> None:
        (self.data_dir / "backups").mkdir(parents=True, exist_ok=True)


def load_settings(**overrides) -> Settings:
    return Settings(**overrides)
