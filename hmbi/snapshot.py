"""The app's own SQLite snapshot (hmkit blocks/backup.md, contract/spec.md §8).

The DB runs in WAL mode, so the file restic sees is half the story: recent
commits sit in the -wal sidecar, and a copy taken mid-write opens fine and is
missing or corrupting the last transactions. So the app copies itself through
SQLite's online backup API, which is consistent while writers continue, and
the server backup picks up these files together with the live one (they live
under the same /data/hmbi/data mount).

**On request, never on a timer** (contract 1.3, 1.08.0). Managed, HMC calls
`admin.backup` and then backs up the app's directory, in that order, so the
copy that leaves the box is never older than the snapshot inside it.
By hand, `python -m hmbi.snapshot snapshot` runs
before an operator's own backup (docs/operations.md, "Backup and restore"). The daily
scheduler and its catch-up at start went in the same release.

One file per run, `hmbi-YYYYmmdd-HHMMSS[-N]-<trigger>.db`, plain SQLite and
uncompressed so restic can deduplicate consecutive snapshots. Each is
quick_check'ed, fsynced and renamed into place before it is reported, mode
0600 because the DB holds runtime secrets. Two in one second get `-N`, one
past the highest present: a freed suffix reused would sort as the oldest of
its second and be pruned as it was written (hmtree 2.12.0). Names from before
1.08.0 carry no trigger (`hmbi-<stamp>.db`, the retired timer) or
`-premigrate` and are still listed, downloadable and pruned.

Restore: stop the pod, copy a snapshot over hmbi.db, delete hmbi.db-wal and
hmbi.db-shm, start. docs/operations.md, "Backup and restore", has the commands.
"""

import fcntl
import logging
import os
import re
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from hmbi.config import settings
from hmbi.database import _sqlite_path

logger = logging.getLogger(__name__)

TRIGGERS = ("hmc", "admin", "cli", "migration")
NAME_RE = re.compile(
    r"^hmbi-(?P<stamp>\d{8}-\d{6})(?:-(?P<n>\d{1,4}))?"
    r"(?:-(?P<trigger>hmc|admin|cli|migration|premigrate))?\.db$")
STAMP = "%Y%m%d-%H%M%S"  # UTC since 1.1.0; local time before, see _stamp_age
PREMIGRATE_KEEP_DAYS = 30
LOCK = ".snapshot.lock"


class Busy(RuntimeError):
    """Another snapshot is running (the API answers 409)."""


# Failures since start, for /metrics. The age of the newest file is read from
# disk instead, so it survives a restart.
state = {"failures": 0, "last_error": None}


def backup_dir() -> Path:
    if settings.backup_dir:
        return Path(settings.backup_dir)
    db = _sqlite_path(settings.database_url)
    return Path(db).parent / "backups" if db else Path("/data/hmbi/data/backups")


def _trigger(m: re.Match) -> str:
    t = m.group("trigger")
    if t == "premigrate":
        return "migration"
    # No trigger: the daily timer before 1.08.0, an unattended run like a
    # cli one; the contract's four words have no "schedule".
    return t or "cli"


def list_snapshots() -> list[dict]:
    """Newest first by mtime_ns, not by name: a `-N` suffix does not sort
    the way the order it was written in does (hmkit blocks/backup.md)."""
    d = backup_dir()
    if not d.is_dir():
        return []
    out = []
    for p in d.iterdir():
        m = NAME_RE.match(p.name)
        if m and p.is_file():
            st = p.stat()
            out.append({"name": p.name, "size": st.st_size, "mtime": st.st_mtime,
                        "mtime_ns": st.st_mtime_ns, "trigger": _trigger(m)})
    return sorted(out, key=lambda s: (s["mtime_ns"], s["name"]), reverse=True)


def snapshot_path(name: str) -> Path | None:
    """Path of a snapshot by name, or None. The name is matched, never joined
    raw, so `../hmbi.db` cannot reach the live file."""
    if not NAME_RE.match(name):
        return None
    p = backup_dir() / name
    return p if p.is_file() else None


def _fsync_dir(d: Path) -> None:
    fd = os.open(d, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _next_name(dest_dir: Path, stamp: str, trigger: str) -> str:
    """One past the highest suffix already used in this second, whatever its
    trigger, so a name is never reused (hmkit blocks/backup.md)."""
    used = [int(m.group("n") or 1) for p in dest_dir.iterdir()
            if (m := NAME_RE.match(p.name)) and m.group("stamp") == stamp]
    n = max(used) + 1 if used else None
    return f"hmbi-{stamp}{f'-{n}' if n else ''}-{trigger}.db"


def _take(src_path: str, dest_dir: Path, trigger: str) -> Path:
    stamp = datetime.now(timezone.utc).strftime(STAMP)
    tmp = dest_dir / f".writing-{stamp}-{os.getpid()}.db.part"
    try:
        src = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True, timeout=30)
        try:
            dst = sqlite3.connect(tmp)
            os.chmod(tmp, 0o600)
            try:
                src.backup(dst)
                ok = dst.execute("PRAGMA quick_check").fetchone()[0]
                # A snapshot must be a single self-contained file: DELETE journal.
                dst.execute("PRAGMA journal_mode=DELETE")
            finally:
                dst.close()
        finally:
            src.close()
        if ok != "ok":
            raise RuntimeError(f"snapshot failed quick_check: {ok}")
        fd = os.open(tmp, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        # link, not replace: it refuses an existing name instead of
        # overwriting it. Under the lock nothing else writes here, but a
        # snapshot of an older build might still be named like this one.
        while True:
            final = dest_dir / _next_name(dest_dir, stamp, trigger)
            try:
                os.link(tmp, final)
                break
            except FileExistsError:
                continue
        _fsync_dir(dest_dir)
    finally:
        # A failed or interrupted copy left its .part behind for good: the
        # name never matches NAME_RE, so nothing listed it or pruned it.
        tmp.unlink(missing_ok=True)
    return final


def clean_parts() -> list[str]:
    """Remove .part files a crash left behind (called at start)."""
    d = backup_dir()
    gone = []
    if d.is_dir():
        for pattern in ("hmbi-*.db.part", ".writing-*.db.part"):
            for p in d.glob(pattern):
                p.unlink(missing_ok=True)
                gone.append(p.name)
    return gone


def _stamp_age(name: str, now: datetime) -> timedelta | None:
    m = NAME_RE.match(name)
    if not m:
        return None
    return now - datetime.strptime(m.group("stamp"), STAMP).replace(tzinfo=timezone.utc)


def prune(keep: int | None = None) -> list[str]:
    """Delete snapshots beyond the newest `keep`, and migration copies older
    than PREMIGRATE_KEEP_DAYS. A migration copy is not counted against
    `keep`: it is the rollback for an upgrade, and the next routine snapshot
    must not be what deletes it (contract/spec.md §8)."""
    keep = max(1, settings.backup_keep if keep is None else keep)
    snaps = list_snapshots()
    routine = [s for s in snaps if s["trigger"] != "migration"]
    gone = []
    for s in routine[keep:]:
        (backup_dir() / s["name"]).unlink(missing_ok=True)
        gone.append(s["name"])
    # A migration copy is the rollback for one upgrade; after 30 days that
    # upgrade has been lived with. They were kept forever, one per release.
    now = datetime.now(timezone.utc)
    for s in snaps:
        age = _stamp_age(s["name"], now) if s["trigger"] == "migration" else None
        if age is not None and age > timedelta(days=PREMIGRATE_KEEP_DAYS):
            (backup_dir() / s["name"]).unlink(missing_ok=True)
            gone.append(s["name"])
    return gone


def take_snapshot(trigger: str = "admin") -> dict:
    """Synchronous; call through asyncio.to_thread from async code.

    One at a time across processes (the CLI and the server share the
    directory): a second caller gets Busy at once instead of queueing, so
    `POST admin.backup` can answer 409 well inside the contract's 300 s.
    Retention runs after a successful routine snapshot, never before."""
    if trigger not in TRIGGERS:
        raise ValueError(f"unknown trigger {trigger!r}")
    src = _sqlite_path(settings.database_url)
    if not src or not os.path.exists(src):
        raise RuntimeError("no SQLite database file to snapshot")
    d = backup_dir()
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    lock = os.open(d / LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Busy("another snapshot is running") from None
        try:
            p = _take(src, d, trigger)
        except Exception as e:
            state["failures"] += 1
            state["last_error"] = str(e)
            raise
        state["last_error"] = None
        if trigger != "migration":
            prune()
    finally:
        os.close(lock)
    st = p.stat()
    logger.info("snapshot written: %s (%d bytes)", p.name, st.st_size)
    return {"name": p.name, "size": st.st_size, "mtime": st.st_mtime, "trigger": trigger}


def newest_age_seconds() -> float | None:
    snaps = list_snapshots()
    return time.time() - max(s["mtime"] for s in snaps) if snaps else None


def main(argv: list[str]) -> int:
    """`python -m hmbi.snapshot snapshot`: exactly what `POST admin.backup`
    does, trigger `cli`, for a timer ahead of the operator's own
    backup. Refuses when the database does not exist: a snapshot of nothing
    is not a backup."""
    if argv != ["snapshot"]:
        print("usage: python -m hmbi.snapshot snapshot", file=sys.stderr)
        return 2
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        s = take_snapshot("cli")
    except Busy as e:
        print(f"busy: {e}", file=sys.stderr)
        return 75
    except Exception as e:
        print(f"snapshot failed: {e}", file=sys.stderr)
        return 1
    print(s["name"])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
