"""CalDAV as a source: the protocol stays in hmbi/caldav.py, the run is the
runner's. Looked up through the module so a test's monkeypatch reaches it."""

from hmbi import caldav


async def fetch(sc, start, end) -> list[bytes]:
    acc = caldav.account(sc)
    if acc is None:
        raise caldav.SyncError("username or password missing")
    return await caldav.fetch(acc, start, end)
