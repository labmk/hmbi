"""The suite's mount adapter must preserve contract and filesystem identities."""
import httpx
import pytest

def _set_adapter_base(monkeypatch, base):
    # Importing tests.conftest here can load it again under a different name
    # and install a second HTTPX wrapper. Configure the existing chain instead;
    # another test's conftest import may already have installed both wrappers.
    wrapped = httpx.AsyncClient.request
    while wrapped.__name__ == "_based_request":
        namespace = wrapped.__globals__
        monkeypatch.setitem(namespace, "_PROCESS_BASE", base)
        wrapped = namespace["_orig_request"]


@pytest.mark.parametrize("base", ["", "/hmbi", "/family-app"])
async def test_adapter_keeps_data_while_normalizing_mounted_urls(monkeypatch, base):
    _set_adapter_base(monkeypatch, base)
    payload = {
        "url": base + "/api/example",
        "from": {"uri": "hm://hmbi/document/1"},
        "event": "hm://hmbi/event/2",
        "storage": {"data": "/data/hmbi/data", "snapshots": "/data/hmbi/data/backups"},
        "other": "/data/family-app/data",
    }
    paths = []

    def respond(request):
        paths.append(request.url.path)
        return httpx.Response(200, json=payload, headers={
            "Location": base + "/review",
            "Set-Cookie": f"probe=value; Path={base}/; HttpOnly",
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond), base_url="http://test") as client:
        response = await client.get("/api/example")
    assert paths == [base + "/api/example"]
    assert response.json() == {**payload, "url": "/api/example"}
    assert response.headers["Location"] == "/review"
    assert response.headers["Set-Cookie"] == "probe=value; Path=/; HttpOnly"


async def test_adapter_preserves_the_wire_response_when_bypassed(monkeypatch):
    _set_adapter_base(monkeypatch, "/hmbi")
    paths = []

    def respond(request):
        paths.append(request.url.path)
        return httpx.Response(200, json={"url": "/hmbi/review"}, headers={"Location": "/hmbi/review"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond), base_url="http://test") as client:
        response = await client.get("/hmbi/api/example", extensions={"no_base_prefix": True})
    assert paths == ["/hmbi/api/example"]
    assert response.json() == {"url": "/hmbi/review"}
    assert response.headers["Location"] == "/hmbi/review"
