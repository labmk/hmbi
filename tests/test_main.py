import pytest

@pytest.mark.asyncio
async def test_version_endpoint(client):
    res = await client.get("/api/version")
    assert res.status_code == 200
    data = res.json()
    assert data["app"] == "HMbi"
    from pathlib import Path
    assert data["version"] == (Path(__file__).parent.parent / "VERSION").read_text().strip()

@pytest.mark.asyncio
async def test_health_endpoint(client):
    res = await client.get("/api/health")
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "ok"

@pytest.mark.asyncio
async def test_healthz_endpoint(client):
    res = await client.get("/api/healthz")
    assert res.status_code == 200
    assert res.text == "ok"

@pytest.mark.asyncio
async def test_metrics_endpoint(client):
    res = await client.get("/metrics")
    assert res.status_code == 200
    assert "hmbi_build_info" in res.text