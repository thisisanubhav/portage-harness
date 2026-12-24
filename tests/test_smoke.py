"""Smoke tests: package imports, api health, config loads."""
from __future__ import annotations

from fastapi.testclient import TestClient

from apps.api.main import app as api_app
from apps.mocks.main import app as mocks_app
from portage import __version__
from portage.config import settings


def test_package_version() -> None:
    assert __version__ == "0.1.0"


def test_settings_defaults() -> None:
    assert settings.portage_provider in {"groq", "ollama", "openai", "scripted"}
    base_url, _, model = settings.provider_config()
    assert base_url.startswith(("http://", "https://", "scripted://"))
    assert model


def test_api_health() -> None:
    client = TestClient(api_app)
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["version"] == __version__


def test_mocks_health() -> None:
    client = TestClient(mocks_app)
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}
