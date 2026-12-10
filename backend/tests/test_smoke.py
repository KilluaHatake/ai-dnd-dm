"""V0.1 smoke gate: the FastAPI app boots and /health responds."""

from fastapi.testclient import TestClient

from app.main import app


def test_health_returns_200_ok() -> None:
    client = TestClient(app)
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
