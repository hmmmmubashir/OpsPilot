"""Tests for the backend health endpoints."""

from fastapi.testclient import TestClient


def test_root_health_returns_ok(client: TestClient) -> None:
    """GET /health returns 200 OK with expected service metadata."""
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "service": "OpsPilot Test API",
        "version": "0.1.0",
        "environment": "test",
    }


def test_v1_health_returns_ok(client: TestClient) -> None:
    """GET /api/v1/health returns 200 OK with expected service metadata."""
    response = client.get("/api/v1/health")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["environment"] == "test"
