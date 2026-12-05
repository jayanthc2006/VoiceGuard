"""Focused tests for VoiceGuard CORS configuration and middleware behavior."""

from fastapi.testclient import TestClient

from voiceguard.config import Settings
from voiceguard.main import create_app


def _make_client(settings: Settings) -> TestClient:
    app = create_app(settings=settings, init_schema=False, seed_default_policy=False)
    return TestClient(app)


def test_cors_allows_default_localhost_origins_without_credentials() -> None:
    client = _make_client(Settings(database_url="sqlite:///:memory:"))

    for origin in ("http://localhost:5173", "http://127.0.0.1:5173"):
        resp = client.get("/health", headers={"Origin": origin})
        assert resp.status_code == 200
        assert resp.headers.get("access-control-allow-origin") == origin
        assert "access-control-allow-credentials" not in resp.headers


def test_cors_rejects_unlisted_origin() -> None:
    client = _make_client(Settings(database_url="sqlite:///:memory:"))

    resp = client.get("/health", headers={"Origin": "https://untrusted.example"})
    assert resp.status_code == 200
    assert "access-control-allow-origin" not in resp.headers
    assert "access-control-allow-credentials" not in resp.headers


def test_cors_handles_options_preflight_for_allowed_and_unlisted_origins() -> None:
    client = _make_client(Settings(database_url="sqlite:///:memory:"))

    allowed = client.options(
        "/api/v1/events",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Content-Type",
        },
    )
    assert allowed.status_code == 200
    assert allowed.headers.get("access-control-allow-origin") == "http://localhost:5173"
    allow_methods = allowed.headers.get("access-control-allow-methods", "")
    assert "POST" in allow_methods
    assert "GET" in allow_methods
    assert "DELETE" not in allow_methods
    assert "access-control-allow-credentials" not in allowed.headers

    blocked = client.options(
        "/api/v1/events",
        headers={
            "Origin": "https://untrusted.example",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Content-Type",
        },
    )
    assert "access-control-allow-origin" not in blocked.headers


def test_cors_origins_load_from_environment(monkeypatch) -> None:
    monkeypatch.setenv("VOICEGUARD_CORS_ALLOWED_ORIGINS", '["http://localhost:4173"]')
    settings = Settings(database_url="sqlite:///:memory:")
    assert settings.cors_allowed_origins == ["http://localhost:4173"]

    client = _make_client(settings)
    ok_resp = client.get("/health", headers={"Origin": "http://localhost:4173"})
    assert ok_resp.headers.get("access-control-allow-origin") == "http://localhost:4173"
    assert "access-control-allow-credentials" not in ok_resp.headers

    old_default = client.get("/health", headers={"Origin": "http://localhost:5173"})
    assert "access-control-allow-origin" not in old_default.headers
