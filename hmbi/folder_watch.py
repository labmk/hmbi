"""The watched folder, on the job table (rework stage B, 1.1.0).

A file dropped into settings.incoming_folder is read, what it holds goes to
its owner's review queue, and the file is moved to `archive/`.

Who owns a file (hmbi#8, phase 3): a file in `<folder>/<name>/` belongs to
the user whose folder name that is (the local part of their email, shown in
Administration); a file in the root belongs to the owner set in
HMC (Settings › Apps › hmbi). With neither, the file is left where it is.

How it runs, and what each part replaced:
- A scan every SCAN_EVERY seconds, not inotify. watchdog saw only files that
  arrived while the pod was up, so anything dropped during a deploy waited
  forever; the scan also runs at start, which is the catch-up.
- A file is taken when its size and mtime have held for STABLE_FOR seconds.
  The old check slept one second once, which a slow SMB copy outlives.
- Taking a file queues an `ingest_jobs` row (kind "file"). The key carries
  the size and mtime, so the same file is queued once and a replaced file is
  queued again.
- The file is archived only after its job succeeded. The old watcher moved
  it whatever happened, so a model outage archived documents nobody had
  read. A job that fails is retried (hmbi.jobs) and after the last attempt
  the file stays where it is, visible to whoever dropped it.
"""

import asyncio
import logging
import re
import shutil
import time
from pathlib import Path
from typing import Optional

from sqlalchemy import select

from hmbi.config import settings
from hmbi.models import SourceType, User

logger = logging.getLogger(__name__)

ARCHIVE = "archive"
SCAN_EVERY = 10.0
STABLE_FOR = 5.0
EXTENSIONS = {".pdf", ".html", ".htm", ".txt", ".md", ".ics", ".ical",
              ".jpg", ".jpeg", ".png", ".tiff", ".tif", ".heic", ".webp"}
MAX_FILE = 20 * 1024 * 1024


def folder_slug(user: User) -> str:
    """The subfolder name that routes a dropped file to this user."""
    local = (user.email or "").split("@", 1)[0].lower()
    slug = re.sub(r"[^a-z0-9._-]", "", local).strip(".")
    return slug or f"user{user.id}"


async def resolve_owner(session, root: Path, path: Path) -> Optional[User]:
    """The user a dropped file belongs to, or None to leave it alone."""
    from hmbi import policy

    try:
        parts = path.relative_to(root).parts
    except ValueError:
        return None
    if len(parts) == 1:
        owner_id = await policy.folder_owner_id(session)
        return await session.get(User, owner_id) if owner_id else None
    if len(parts) == 2 and parts[0] != ARCHIVE:
        users = (await session.execute(select(User))).scalars().all()
        matches = [u for u in users if folder_slug(u) == parts[0]]
        return matches[0] if len(matches) == 1 else None
    return None


def candidates(root: Path) -> list[Path]:
    """Files in the root and one level down, never in archive/."""
    out = []
    for p in list(root.iterdir()) + [q for d in root.iterdir()
                                      if d.is_dir() and d.name != ARCHIVE for q in d.iterdir()]:
        if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in EXTENSIONS:
            out.append(p)
    return out


class Scanner:
    """Remembers what each file looked like, and queues it once it holds still."""

    def __init__(self, root: Path):
        self.root = root
        self.seen: dict[Path, tuple[int, int, float]] = {}  # size, mtime_ns, first seen
        self.warned: set[Path] = set()

    async def scan(self, now: float | None = None) -> int:
        from hmbi.database import get_session
        from hmbi.jobs import enqueue

        now = time.monotonic() if now is None else now
        queued = 0
        present = set()
        for p in candidates(self.root):
            present.add(p)
            try:
                st = p.stat()
            except FileNotFoundError:
                continue
            sig = (st.st_size, st.st_mtime_ns)
            prev = self.seen.get(p)
            if prev is None or prev[:2] != sig:
                self.seen[p] = (*sig, now)
                continue
            if now - prev[2] < STABLE_FOR:
                continue
            async with get_session() as session:
                owner = await resolve_owner(session, self.root, p)
                if owner is None:
                    if p not in self.warned:
                        logger.warning("folder watch: no owner for %s; left in place",
                                       p.relative_to(self.root))
                        self.warned.add(p)
                    continue
                rel = str(p.relative_to(self.root))
                if await enqueue(session, "file", f"file:{rel}:{sig[0]}:{sig[1]}",
                                 {"path": rel, "owner_id": owner.id, "size": sig[0], "mtime_ns": sig[1]}):
                    queued += 1
                    logger.info("folder watch: queued %s for user %s", rel, owner.id)
                await session.commit()
        for gone in set(self.seen) - present:
            self.seen.pop(gone, None)
            self.warned.discard(gone)
        return queued


async def run_file_job(payload: dict, root: Path | None = None) -> None:
    """Read one file into its owner's review queue, then archive it.
    Raises to fail the attempt (hmbi.jobs retries it)."""
    from hmbi.database import get_session
    from hmbi.ingest import Unreadable, ingest_document

    root = root or Path(settings.incoming_folder)
    p = root / payload["path"]
    try:
        st = p.stat()
    except FileNotFoundError:
        logger.info("folder watch: %s is gone; nothing to do", payload["path"])
        return
    if (st.st_size, st.st_mtime_ns) != (payload["size"], payload["mtime_ns"]):
        return  # replaced since it was queued; the scan queues the new one
    if st.st_size > MAX_FILE:
        logger.warning("folder watch: %s is over %d MB; left in place", p.name, MAX_FILE >> 20)
        return
    async with get_session() as session:
        user = await session.get(User, payload["owner_id"])
        if user is None:
            return
        try:
            items = await ingest_document(session, user, p.name, p.read_bytes(), "",
                                          SourceType.LOCAL_FOLDER, p.name)
        except Unreadable as e:
            logger.warning("folder watch: %s not read: %s", p.name, e)
            return
    archive = root / ARCHIVE
    archive.mkdir(exist_ok=True)
    dest = archive / f"{time.strftime('%Y%m%d_%H%M%S', time.gmtime())}_{p.name}"
    shutil.move(str(p), str(dest))
    logger.info("folder watch: %s gave %d proposals; archived", p.name, len(items))


async def _make_user_folders(root: Path) -> None:
    """One subfolder per user, so the place to drop a file already exists."""
    from hmbi.database import get_session
    async with get_session() as session:
        for u in (await session.execute(select(User))).scalars():
            (root / folder_slug(u)).mkdir(exist_ok=True)


_stop: asyncio.Event | None = None
_tasks: list[asyncio.Task] = []


async def _scan_loop(scanner: Scanner, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await scanner.scan()
        except Exception:
            logger.exception("folder watch scan failed")
        try:
            await asyncio.wait_for(stop.wait(), SCAN_EVERY)
        except asyncio.TimeoutError:
            pass


async def start_folder_watcher(path: Optional[str] = None) -> None:
    global _stop, _tasks
    from hmbi.jobs import run_worker

    root = Path(path or settings.incoming_folder)
    root.mkdir(parents=True, exist_ok=True)
    try:
        await _make_user_folders(root)
    except Exception:
        logger.exception("folder watch: could not create the per-user folders")
    _stop = asyncio.Event()
    _tasks = [asyncio.create_task(_scan_loop(Scanner(root), _stop)),
              asyncio.create_task(run_worker("file", lambda pl: run_file_job(pl, root), _stop))]
    logger.info("folder watch started on %s", root)


async def stop_folder_watcher() -> None:
    global _stop, _tasks
    if _stop is not None:
        _stop.set()
        await asyncio.gather(*_tasks, return_exceptions=True)
    _stop, _tasks = None, []
