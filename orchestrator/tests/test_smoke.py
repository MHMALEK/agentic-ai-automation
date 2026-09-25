import os

os.environ.setdefault("JIRA_BASE_URL", "https://example.atlassian.net")
os.environ.setdefault("JIRA_USER_EMAIL", "ci@example.com")
os.environ.setdefault("JIRA_API_TOKEN", "test-token")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://agent:agentpass@localhost:5432/agentdb")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379")

from fastapi.testclient import TestClient  # noqa: E402

from app.db.session import get_db  # noqa: E402
from app.main import app  # noqa: E402


class _FakeSession:
    async def execute(self, *args, **kwargs):
        return None


async def _fake_db():
    yield _FakeSession()


def test_routes_registered():
    paths = {getattr(route, "path", None) for route in app.routes}
    assert "/health" in paths
    assert any(path and path.startswith("/runs") for path in paths)


def test_health_without_database():
    app.dependency_overrides[get_db] = _fake_db
    try:
        # No context manager: the lifespan (which creates tables) does not run.
        response = TestClient(app).get("/health")
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
