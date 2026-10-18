from httpx import ASGITransport, AsyncClient

from threadhaven_api.main import create_app


async def test_health_returns_ok_and_a_version() -> None:
    transport = ASGITransport(app=create_app())
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/v1/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["version"]
