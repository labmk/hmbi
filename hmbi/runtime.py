"""Instance settings, pulled from HMC (hmkit contract/spec.md §4 App state, 2.0; hmbi#109).

HMC is the one store: the document
declares `settings` (hmbi/main.py INSTANCE_SETTINGS), HMC's Settings page edits them, and this
module holds the copy `hmbi/hmstate.py` keeps current by a long poll. Nothing here writes a
value and nothing reaches the database: a secret lives in memory only (spec §4, "never in its
database, a log or a backup"). Until 2.0.0 the values lived sealed in a `runtime_secrets`
UserSetting row, with an owner flag per key so a value could be edited here OR in HMC and the
two agree. With one store there is nothing to agree, so the pages show the value and send the
administrator to HMC. The old rows were handed to HMC once (`app/import`, 2.0.0 and 2.04.0);
contract 2.0 removed that route, so the hand-over went with it (3.00.0) and nothing reads the rows.

The callers kept their names: `get(name)` for an object setting, `theme()`, `timezone()`,
`home()`. The bot token is no longer HMC's setting: it is the app's own plugin value
(hmbi/pluginvalues.py, Plugins in the menu).

`on_change(fn)` registers `fn(before, after)`, called on the poll thread after a new copy
arrives: what a save on the old admin page did at once (the people rows, the drop-in fetches) now
follows HMC's save. `on_first(fn)` registers `fn()`, called once when the first copy arrives.
The app serves before it (hmkit 6.16.2: HMC reads the document from the running app, so waiting
for HMC first was a deadlock, hmtrip 2.42.0), so what needs HMC's values at start, the people
rows (hmbi/auth.py `sync_people`), runs then rather than at import.
"""
from __future__ import annotations

import os
from typing import Any

from hmbi import hmstate, mount
from hmbi.config import settings

# AI purposes (hmbi/purposes.py, contract 1.6): an object, not a secret.
PURPOSE_FIELDS = ("ai_extract",)
# The look (hm/theme): an enum, not a secret.
THEME_FIELDS = ("theme",)
THEMES = ("auto", "light", "dark")
# The household's home (hm/location, contract 1.35): a Location object, read-only here
# (hmbi/home.py).
HOME_FIELDS = ("home",)
# The household's time zone (hm/timezone): an IANA name. It replaces the TZ the environment
# gave while HMC holds one.
TZ_FIELDS = ("timezone",)

STATE = None
_hooks: list = []
_first: list = []


class _Pulled(hmstate.AppState):
    def refresh(self, wait=0):
        # Not on the first copy: that is a start, not a change, and a bot token "changing"
        # from nothing would restart the poller at every start.
        before, first = dict(self.settings), self.version is None
        changed = super().refresh(wait)
        if changed:
            _apply_tz()
            calls = [(fn, ()) for fn in _first] if first else \
                [(fn, (before, dict(self.settings))) for fn in _hooks]
            if first:
                print(f"[settings] first copy from HMC, {len(self.settings)} key(s)", flush=True)
            for fn, args in calls:
                try:
                    fn(*args)
                except Exception as e:      # a reaction failing must not stop the poll
                    print(f"[settings] hook failed: {e}", flush=True)
        return changed


class Fixed:
    """A copy that never changes: the tests' stand-in for HMC (`use`)."""
    def __init__(self, values: dict, people: list | None = None, household: list | None = None):
        self.settings, self.people, self.version = dict(values), list(people or []), "fixed"
        self.household = list(household or [])

    def stop(self):
        pass


def use(values: dict, people: list | None = None, household: list | None = None) -> None:
    """Tests only: hold `values`, `people` and `household` as HMC's copy."""
    global STATE
    STATE = Fixed(values, people, household)
    _apply_tz()


def start() -> None:
    """The first copy and then the long poll, on a thread (hmstate.AppState.start): returns at
    once, every value unset until the copy. Call it after the hooks are registered. Without
    HMBI_HMC_URL and HMBI_HMC_APP_KEY hmbi refuses to start: it runs only under HMC."""
    global STATE
    if STATE is not None:
        return
    STATE = _Pulled(os.environ.get("HMBI_HMC_URL"), os.environ.get("HMBI_HMC_APP_KEY"), mount.NAME)
    STATE.start()


def on_change(fn) -> None:
    _hooks.append(fn)


def on_first(fn) -> None:
    _first.append(fn)


def value(key: str) -> Any:
    """The typed value HMC holds (its default when nothing is set), None when unset."""
    return STATE.settings.get(key) if STATE is not None else None


def people() -> list[dict]:
    """HMC's people for this app: `{handle, display, email, level}`."""
    return list(STATE.people) if STATE is not None else []


def household() -> list[dict]:
    """Every enabled person HMC holds (contract 2.1), children who never sign in included: whom a
    connection may concern (hmkit blocks/accounts.md). Never a user: only `people` and the token are.
    An HMC older than 2.1 sends none, so the people stand in."""
    h = list(getattr(STATE, "household", None) or []) if STATE is not None else []
    return h or people()


def concerns(owner: str, chosen: list[str] | None) -> list[str]:
    """The handles a connection concerns: those chosen that HMC's household holds, else the owner
    (hmkit blocks/accounts.md: ask at connect time, default to the owner). A handle HMC does not
    hold is dropped rather than refused: the form offered only the household."""
    known = {h.get("handle") for h in household()}
    picked = [c for c in dict.fromkeys(chosen or []) if c in known]
    return picked or [owner]


def display(handle: str) -> str:
    """A household member's name, else the handle."""
    for h in household():
        if h.get("handle") == handle:
            return h.get("display") or handle
    return handle


def household_concerns(chosen: list[str] | None) -> list[str]:
    """The handles a household chat concerns: those chosen that HMC's household holds, else every
    household handle (hmkit blocks/plugins.md: a connector belongs to the instance, so with nothing
    chosen it concerns everyone). A handle HMC does not hold is dropped rather than refused: the
    form offered only the household."""
    known = [h["handle"] for h in household() if h.get("handle")]
    return [c for c in dict.fromkeys(chosen or []) if c in known] or known


def copied() -> bool:
    """True once the first copy from HMC is held. Before it `people()` is empty because nothing
    has arrived, not because nobody is allowed, so a rule that refuses by absence waits for it."""
    return STATE is not None and STATE.version is not None


_env_tz: str | None = None


def _apply_tz() -> None:
    """HMC's zone becomes `settings.tz`, which every date in the app already reads; without
    one the environment's value is put back, so clearing it in HMC undoes it."""
    from hmbi.timeutil import valid_zone

    global _env_tz
    if _env_tz is None:
        _env_tz = settings.tz
    v = value("timezone")
    settings.tz = v if isinstance(v, str) and valid_zone(v) else _env_tz


def timezone() -> str:
    return settings.tz


def theme() -> str:
    """HMC's theme if it is a known one, else "auto" (follow the device)."""
    v = value("theme")
    return v if v in THEMES else "auto"


def home() -> dict | None:
    """HMC's Location, or None while it holds none."""
    v = value("home")
    return v if isinstance(v, dict) else None


def get(name: str) -> Any:
    """An object setting: HMC's value, else None."""
    v = value(name)
    return v if v not in (None, "") else None
