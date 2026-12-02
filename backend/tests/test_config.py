import pytest
from pydantic import ValidationError

from app.core.config import Settings
from tests.conftest import make_settings


def test_refuses_to_start_without_required_values(monkeypatch):
    for name in ("DATABASE_URL", "AUTH_SECRET"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)  # type: ignore[call-arg]


def test_migration_url_uses_the_sync_driver():
    s = make_settings(database_url="postgresql+asyncpg://u:p@h:5432/db")
    assert s.migration_url == "postgresql+psycopg://u:p@h:5432/db"
    assert make_settings(migration_database_url="postgresql+psycopg://x/y").migration_url == "postgresql+psycopg://x/y"


def test_langfuse_is_off_unless_both_keys_are_set():
    assert make_settings().langfuse_enabled is False
    assert make_settings(langfuse_public_key="pk").langfuse_enabled is False
    assert make_settings(langfuse_public_key="pk", langfuse_secret_key="sk").langfuse_enabled is True


def test_dev_routes_only_locally_and_in_tests():
    assert make_settings(env="local").dev_routes_enabled
    assert make_settings(env="test").dev_routes_enabled
    assert not make_settings(env="staging").dev_routes_enabled
    assert not make_settings(env="production").dev_routes_enabled
