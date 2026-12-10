"""Tests for Phase 0 foundation endpoints."""

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_health() -> None:
    """Verify GET /health returns ok status and paper_trading_only=true."""
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "paper_trading_only": True}
