"""HMC holds hmbi's settings and hmbi pulls them (hmkit contract/spec.md §4 App state, 2.0;
hmbi#109). The client itself (hmbi/hmstate.py) is hmkit's, tested there against mock-hmc; here
are hmbi's readers of the copy and its ongoing startup and change hooks."""
from __future__ import annotations

import time

import pytest

from hmbi import runtime


@pytest.fixture(autouse=True)
def _restore():
    yield
    runtime.use({})


def test_readers_take_hmcs_copy_and_name_the_household():
    """The bot token is no longer a setting the app reads (it is a plugin value), so `get` is for the
    object settings only; the household helpers say whom a chat may concern."""
    runtime.use({"ai_extract": {"backend": "none"}, "theme": ""},
                household=[{"handle": "tess", "display": "Tess"}, {"handle": "kim", "display": ""}])
    assert runtime.get("ai_extract") == {"backend": "none"} and runtime.get("theme") is None
    assert runtime.display("tess") == "Tess" and runtime.display("kim") == "kim"
    assert runtime.display("ghost") == "ghost"
    # chosen handles HMC holds are kept; unknown ones are dropped; nothing chosen is everyone
    assert runtime.household_concerns(["kim", "ghost"]) == ["kim"]
    assert runtime.household_concerns([]) == ["tess", "kim"]
    assert runtime.household_concerns(["ghost"]) == ["tess", "kim"]


def test_the_first_copy_is_a_start_not_a_change(monkeypatch):
    seen, firsts = [], []
    monkeypatch.setattr(runtime, "_hooks", [lambda b, a: seen.append((b, a))])
    monkeypatch.setattr(runtime, "_first", [lambda: firsts.append(1)])
    st = runtime._Pulled("http://hmc.invalid", "hma_" + "k" * 43, "hmbi")
    answers = iter([(200, {"version": "1", "settings": {"x": 1}, "people": []}),
                    (200, {"version": "2", "settings": {"x": 2}, "people": []})])
    monkeypatch.setattr(st, "_call", lambda *a, **k: next(answers))
    st.refresh()
    assert seen == [] and firsts == [1]
    st.refresh(wait=5)
    assert seen == [({"x": 1}, {"x": 2})] and firsts == [1]


def test_without_hmc_the_app_refuses_to_start(monkeypatch):
    monkeypatch.setattr(runtime, "STATE", None)
    monkeypatch.delenv("HMBI_HMC_URL", raising=False)
    monkeypatch.delenv("HMBI_HMC_APP_KEY", raising=False)
    with pytest.raises(RuntimeError):
        runtime.start()


def test_start_serves_without_waiting_for_hmc(monkeypatch):
    """HMC reads the document from the running app at every Update and answers app/state only
    once it declares settings: waiting for HMC first never came up (hmkit 6.16.2)."""
    monkeypatch.setattr(runtime, "STATE", None)
    monkeypatch.setenv("HMBI_HMC_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("HMBI_HMC_APP_KEY", "hma_" + "k" * 43)
    t0 = time.monotonic()
    runtime.start()
    try:
        assert time.monotonic() - t0 < 1
        assert not runtime.STATE.ready.is_set()
        assert runtime.value("theme") is None and runtime.theme() == "auto"
    finally:
        runtime.STATE.stop()
