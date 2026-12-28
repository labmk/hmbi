"""hmbi#8 phase 0: export injection, export size caps, unauthenticated routes, DB mode."""

import os
import stat
from datetime import datetime

import pytest

import xml.etree.ElementTree as ET

from tests.test_export import Item, svg_for


PAYLOAD = '<img src=x onerror="fetch(\'http://192.0.2.10/\')"><script>alert(1)</script>'


@pytest.mark.asyncio
async def test_export_svg_escapes_user_text():
    items = [Item(PAYLOAD, dtstart=datetime(2026, 10, 1, 10, 0),
                  due_date=datetime(2026, 10, 2, 18, 0), message_template=PAYLOAD)]
    svg = await svg_for(items, 3840, 2160)
    root = ET.fromstring(svg)
    tags = {el.tag.split("}")[-1] for el in root.iter()}
    assert tags <= {"svg", "rect", "text", "line"}
    assert "<script" not in svg and "<img" not in svg
    assert "&lt;script&gt;" in svg or "&lt;img" in svg


@pytest.mark.asyncio
async def test_export_formats_datetimes():
    """A datetime column used to raise TypeError on [:16]."""
    svg = await svg_for([Item("Math", dtstart=datetime(2026, 10, 1, 10, 0))])
    assert "01.10 10:00" in svg


def test_clamp_size():
    from hmbi.export import clamp_size
    assert clamp_size(100000, 100000) == (3840, 2160)
    assert clamp_size(1, 1) == (320, 240)
    assert clamp_size(1920, 1080) == (1920, 1080)


@pytest.mark.asyncio
async def test_export_png_rejects_huge_size(client):
    res = await client.get("/api/export/png/base64", params={"width": 100000, "height": 1080})
    assert res.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
async def test_api_docs_are_off(raw_client, path):
    res = await raw_client.get(path)
    assert res.status_code != 200 or "swagger" not in res.text.lower() and '"openapi"' not in res.text


def test_db_file_is_0600():
    from hmbi.config import settings
    from hmbi.database import _sqlite_path
    path = _sqlite_path(settings.database_url)
    assert path and os.path.exists(path)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
