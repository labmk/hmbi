"""The app's plugin values (contract 2.12, hmkit blocks/plugins.md): what the household's admin sets
up in HMC's page of this app under Plugins, kept in the app's own `plugin_values` table.

A plugin belongs to the instance, not to a person, so its value is one row here and not a setting
HMC holds: the code that uses a value is the code that can tell whether it is right (the menu checks
a token with Telegram before it is stored). A secret is sealed with `SECRET_KEY` (hmbi/seal.py, the
deploy secret HMC generates) and is write-only: nothing here hands it to the menu or a page, only to
the module that calls the service with it. A copy of the volume alone does not open it.

The web container writes, the poller container reads the same rows, so nothing is cached: the poller
sees a new token at its next look (hmbi/poller.py)."""
from __future__ import annotations

from sqlalchemy import delete

from hmbi import seal
from hmbi.models import PluginValue
from hmbi.timeutil import utcnow

TOKEN = "telegram.token"      # sealed
OFF = "telegram.off"          # "1" while the admin switched the bot off; the token is kept
BOT = "telegram.bot"          # "<token fingerprint>:<@name>", what Telegram answered for that token


async def get(session, key: str) -> str | None:
    """The stored value as it is: a secret is still sealed. None when none is stored."""
    row = await session.get(PluginValue, key)
    return row.value if row else None


async def put(session, key: str, value: str) -> None:
    row = await session.get(PluginValue, key)
    if row is None:
        session.add(PluginValue(key=key, value=value))
    else:
        row.value, row.updated_at = value, utcnow()
    await session.commit()


async def drop(session, key: str) -> None:
    await session.execute(delete(PluginValue).where(PluginValue.key == key))
    await session.commit()


async def secret(session, key: str) -> str | None:
    """The unsealed secret, or None when none is stored or the key no longer opens it
    (`unreadable` tells those apart)."""
    return seal.unseal(await get(session, key))


async def unreadable(session, key: str) -> bool:
    """A secret is stored and `SECRET_KEY` no longer opens it: not the same as none."""
    stored = await get(session, key)
    return bool(stored) and seal.unseal(stored) is None


async def put_secret(session, key: str, plain: str) -> None:
    """Store a secret sealed, never in the clear: the sealing is what keeps a copy of the volume from
    reading it."""
    sealed = seal.seal(plain)
    if not seal.is_sealed(sealed):
        raise ValueError("a secret cannot be stored without sealing it")
    await put(session, key, sealed)
