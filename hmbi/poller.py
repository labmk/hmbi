"""`python -m hmbi.poller`: the Telegram poller in its own container.

hmkit blocks/telegram.md: the poller is a long poll against a third party, and
a wedged poller must not take the web UI down. It ran inside the web process
until 0.5.0. The pod now runs the same image twice: `app` with
HMBI_TELEGRAM_POLLER=external (so it never polls) and `poller` running this.

What the separation costs, and how it is paid for:

- The web container cannot restart this one when a token changes. The token is the
  admin's, stored sealed in the database under Plugins (hmbi/pluginvalues.py), which both
  containers open, so this process looks at it every CHECK_EVERY seconds and restarts the
  poller when it changed. It also pulls its own copy of HMC's settings (hmbi/runtime.py, the
  same HMBI_HMC_URL and HMBI_HMC_APP_KEY as the web container): the household policy
  (hmbi/policy.py) is part of that copy, and extraction runs HERE, so "hosted models off" set
  in HMC has to reach this process too, and it does by the same pull.
- It never migrates. The web container owns the schema (and the migration
  snapshot); this one waits until PRAGMA user_version reaches LATEST, so two
  containers starting together cannot both run a migration.
- Liveness is a heartbeat file, touched only while the poll loop is cycling.
  A getUpdates cycle ends within the 30s long poll plus the 30s read timeout,
  so a stamp older than STALE_AFTER is a wedged loop, and the probe
  (`python -m hmbi.poller --alive`) fails it for the kubelet to restart.
"""

import asyncio
import logging
import os
import signal
import sqlite3
import sys
import time
from pathlib import Path

logger = logging.getLogger("hmbi.poller")

HEARTBEAT = Path(os.environ.get("HMBI_POLLER_HEARTBEAT", "/tmp/hmbi-poller.alive"))
CHECK_EVERY = 30
STALE_AFTER = 180


def alive() -> bool:
    try:
        return time.time() - HEARTBEAT.stat().st_mtime < STALE_AFTER
    except OSError:
        return False


async def _wait_for_schema() -> None:
    from hmbi import database, migrations

    path = database._sqlite_path(str(database.engine.url))
    if not path:
        return
    while True:
        try:
            with sqlite3.connect(path) as conn:
                if migrations.current_version(conn) >= migrations.LATEST:
                    return
        except sqlite3.Error:
            pass
        logger.info("waiting for the web container to migrate the schema")
        HEARTBEAT.touch()
        await asyncio.sleep(5)


async def run(stop: asyncio.Event) -> None:
    import hmbi.runtime as runtime
    from hmbi.telegram import TelegramPoller, bot_token, note_bot, process_telegram_message

    await _wait_for_schema()
    # The pull returns at once (the policy is unset until HMC's first copy), and a missing URL or
    # app key raises here, so the container fails visibly rather than idling without a bot.
    runtime.start()
    token = None
    poller = None
    try:
        while not stop.is_set():
            # No policy reload: the household policy is HMC's copy, which `runtime.start()` keeps
            # current (hmbi/policy.py), not a database row this container re-read every 30 s.
            try:
                new = await bot_token() or None
            except Exception as e:      # a busy database must not stop a bot that is polling
                logger.warning("could not read the bot token: %s", type(e).__name__)
                new = token
            if new != token:
                if poller is not None:
                    await poller.stop()
                    poller = None
                token = new
                if token:
                    poller = TelegramPoller(token, process_telegram_message)
                    await poller.start()
                    try:
                        await note_bot(token)
                    except Exception:
                        logger.warning("could not note the bot's name")
                else:
                    logger.info("no Telegram bot token set; idle")
            if poller is None or time.monotonic() - poller.last_cycle < STALE_AFTER:
                HEARTBEAT.touch()
            try:
                await asyncio.wait_for(stop.wait(), CHECK_EVERY)
            except asyncio.TimeoutError:
                pass
    finally:
        if poller is not None:
            await poller.stop()


async def _main() -> None:
    from hmbi.database import close_db

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    try:
        await run(stop)
    finally:
        await close_db()


def main() -> None:
    if "--alive" in sys.argv:
        sys.exit(0 if alive() else 1)
    # Same scrubber as the web container: httpx logs the bot token in every
    # request URL (hmbi#8, phase 3).
    from hmbi.logscrub import install
    install(logging.INFO)
    asyncio.run(_main())


if __name__ == "__main__":
    main()
