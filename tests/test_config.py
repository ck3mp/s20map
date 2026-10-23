import pytest

from s20map.config import Settings


def test_file_backed_secret_wins(tmp_path, monkeypatch):
    secret = tmp_path / "pw.txt"
    secret.write_text("from-file\n")
    monkeypatch.setenv("SWITCHBOT_USERNAME", "me@example.com")
    monkeypatch.setenv("SWITCHBOT_PASSWORD", "from-env")
    monkeypatch.setenv("SWITCHBOT_PASSWORD_FILE", str(secret))
    settings = Settings(_env_file=None)
    assert settings.switchbot_credentials == ("me@example.com", "from-file")


def test_missing_secret_file_is_an_error(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_AUTH_PASSWORD_FILE", str(tmp_path / "nope"))
    with pytest.raises(ValueError, match="missing file"):
        Settings(_env_file=None)


def test_auth_enabled_requires_user_and_secret(monkeypatch):
    monkeypatch.delenv("APP_AUTH_USER", raising=False)
    assert not Settings(_env_file=None).auth_enabled
    monkeypatch.setenv("APP_AUTH_USER", "chris")
    monkeypatch.setenv("APP_AUTH_PASSWORD_HASH", "$2b$12$abc")
    assert Settings(_env_file=None).auth_enabled


def test_secrets_never_repr(monkeypatch):
    monkeypatch.setenv("SWITCHBOT_PASSWORD", "topsecret")
    assert "topsecret" not in repr(Settings(_env_file=None))
