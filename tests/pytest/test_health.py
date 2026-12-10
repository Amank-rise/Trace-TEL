"""
Tests for the /api/v1/health endpoint.

Verifies that:
- The endpoint returns HTTP 200
- The response body contains status == "ok"
- The response body contains mode == "AIR-GAPPED LOCAL"
- The response body contains a non-empty version string
"""
import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_health_endpoint_returns_200(test_client: AsyncClient) -> None:
    """Health endpoint must return HTTP 200 OK."""
    response = await test_client.get("/api/v1/health")
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_health_endpoint_status_ok(test_client: AsyncClient) -> None:
    """Health response must contain {"status": "ok"}."""
    response = await test_client.get("/api/v1/health")
    body = response.json()
    assert body["status"] == "ok"


@pytest.mark.asyncio
async def test_health_endpoint_mode_air_gapped(test_client: AsyncClient) -> None:
    """Health response must confirm AIR-GAPPED LOCAL deployment mode."""
    response = await test_client.get("/api/v1/health")
    body = response.json()
    assert body["mode"] == "AIR-GAPPED LOCAL"


@pytest.mark.asyncio
async def test_health_endpoint_version_present(test_client: AsyncClient) -> None:
    """Health response must include a non-empty version string."""
    response = await test_client.get("/api/v1/health")
    body = response.json()
    assert "version" in body
    assert isinstance(body["version"], str)
    assert len(body["version"]) > 0


@pytest.mark.asyncio
async def test_health_endpoint_response_shape(test_client: AsyncClient) -> None:
    """Health response must have exactly the expected keys."""
    response = await test_client.get("/api/v1/health")
    body = response.json()
    assert set(body.keys()) == {"status", "version", "mode"}


@pytest.mark.asyncio
async def test_health_endpoint_content_type(test_client: AsyncClient) -> None:
    """Health endpoint must return JSON content type."""
    response = await test_client.get("/api/v1/health")
    assert "application/json" in response.headers.get("content-type", "")
