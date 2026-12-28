"""Synthetic schedule-card browser acceptance; never targets a running household app.

Build web first, then: python tools/schedule_check.py [--shots DIR]
Without host browser libraries, add:
  --browser-image mcr.microsoft.com/playwright/python:v1.49.0-jammy
An isolated temporary DB/server is seeded with the weekly proposals a model
reads from a timetable photo; the card, its dates and acceptance run for real. Signed in with HMC's `hm_access` cookie from
tools/shot_auth.py; the server trusts only that throwaway key (hmbi#109). Its lifespan is replaced,
so it never pulls from HMC and needs no mock.
"""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import shot_auth  # noqa: E402
ROWS = [  # Monday 16.11.2026 onwards, as the model proposes them
    ("GU", "2026-11-16T08:00", "2026-11-16T09:30", "MO"),
    ("Sport", "2026-11-17T08:00", "2026-11-17T09:30", "TU"),
    ("Chor", "2026-11-19T11:30", "2026-11-19T12:15", "TH"),
]
RUNS = 12


def serve(port):
    if os.environ.get("HMBI_REVIEW_FIXTURE") != "synthetic-only":
        raise SystemExit("Use the parent harness, not --serve directly")
    from contextlib import asynccontextmanager
    import uvicorn
    from hmbi import runtime
    from hmbi.database import init_db, get_session, close_db
    from hmbi.ingest import save_extracted_item
    from hmbi.main import app, fastapi_app
    from hmbi.models import SourceType, User

    runtime.use({})  # HMC's copy stands in as empty: this server never reaches HMC

    @asynccontextmanager
    async def isolated(_app):
        await init_db()
        async with get_session() as session:
            for i in range(RUNS):
                # The first request of the matching HMC handle links the row (auth.for_person).
                user = User(username=f"plan{i}", email=f"plan{i}@example.org",
                            display_name="Synthetic parent", role="admin")
                session.add(user)
                await session.flush()
                for title, start, end, day in ROWS:
                    await save_extracted_item(session, user, {
                        "type": "event", "title": title, "dtstart": start, "dtend": end,
                        "timezone": "Europe/Berlin", "rrule": f"FREQ=WEEKLY;BYDAY={day}",
                        "provider": "openai", "extracted_by": "gpt-4.1-mini"}, SourceType.UI, "plan.jpg")
            await session.commit()
        yield
        await close_db()

    fastapi_app.router.lifespan_context = isolated
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


def browsers(base, shots):
    from playwright.sync_api import sync_playwright, expect
    languages = ("en", "de", "ru")
    words = {lang: json.loads((ROOT / f"web/src/locales/{lang}.json").read_text()) for lang in languages}
    runs = 0
    with sync_playwright() as pw:
        for engine in ("chromium", "webkit"):
            browser = getattr(pw, engine).launch()
            for width in (390, 320):
                for lang in languages:
                    t = words[lang]
                    context = browser.new_context(viewport={"width": width, "height": 900},
                        color_scheme="dark" if lang == "ru" else "light", locale=lang,
                        timezone_id="Europe/Berlin", service_workers="block")
                    headers = {"X-Requested-With": "hmbi"}
                    context.add_cookies([shot_auth.cookie(base, f"plan{runs}")])
                    assert context.request.put(base + "/api/settings/language", headers=headers,
                        data={"language": lang}).ok
                    page = context.new_page()
                    problems = []
                    page.on("pageerror", lambda error: problems.append(str(error)))
                    page.goto(base + "/about")
                    page.evaluate("lang => { localStorage.setItem('hmbi:signed_in', '1'); localStorage.setItem('hmbi:locale', lang); }", lang)
                    page.goto(base + "/review")
                    card = page.locator(".schedule-card")
                    expect(card).to_have_count(1)
                    expect(page.locator(".proposal-card:not(.schedule-card)")).to_have_count(0)
                    expect(card.locator(".schedule-rows li")).to_have_count(3)
                    expect(card).to_contain_text("08:00–09:30")
                    starts = card.get_by_label(t["review.schedule_from"] + ", " + t["datetime.date"], exact=True)
                    expect(starts).to_have_value("16.11.2026")
                    # Starts after the winter break, ends with the school year; Chor left out.
                    # Typed as digits only: a phone's number pad has no dot (1.27.0).
                    assert starts.get_attribute("inputmode") == "numeric"
                    starts.fill("")
                    starts.press_sequentially("11012027")
                    expect(starts).to_have_value("11.01.2027")
                    until = card.get_by_label(t["review.schedule_until"] + ", " + t["datetime.date"], exact=True)
                    until.press_sequentially("31,07,2027")
                    expect(until).to_have_value("31.07.2027")
                    card.get_by_role("checkbox", name=t["review.schedule_keep"].replace("{{title}}", "Chor")).uncheck()
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), "horizontal overflow"
                    card.get_by_role("button", name=t["common.edit"], exact=True).click()
                    widths = card.locator(".schedule-rows input[type=text]").evaluate_all("els => els.map(el => el.getBoundingClientRect().width)")
                    assert min(widths) >= 150, f"title fields squeezed to {widths}"
                    for el in (card.get_by_role("checkbox").first, card.get_by_role("button", name=t["review.schedule_accept"])):
                        el.scroll_into_view_if_needed()
                        box = el.bounding_box()
                        hit = page.evaluate("([x, y]) => document.elementFromPoint(x, y)?.tagName", [box["x"] + box["width"] / 2, box["y"] + box["height"] / 2])
                        assert hit in ("INPUT", "BUTTON", "LABEL"), f"{hit} covers a control"
                    if shots:
                        page.screenshot(path=str(shots / f"schedule-{engine}-{width}-{lang}.png"), full_page=True)
                    card.get_by_role("button", name=t["review.schedule_accept"], exact=True).click()
                    expect(card).to_have_count(0)
                    events = sorted(context.request.get(base + "/api/events").json(), key=lambda e: e["dtstart"])
                    assert [e["title"] for e in events] == ["GU", "Sport"], events
                    assert events[0]["rrule"] == "FREQ=WEEKLY;BYDAY=MO;UNTIL=20270731T215959Z", events[0]
                    assert events[0]["dtstart"].startswith("2027-01-11T07:00"), events[0]
                    assert events[1]["dtstart"].startswith("2027-01-12T07:00"), events[1]
                    # A later week draws the weekly lessons too (1.26 drew the first week only).
                    page.goto(base + "/?mode=week&d=2027-03-03")
                    expect(page.locator("[data-day='2027-03-01'] .fd-card", has_text="GU")).to_have_count(1)
                    expect(page.locator("[data-day='2027-03-02'] .fd-card", has_text="Sport")).to_have_count(1)
                    page.goto(base + "/?mode=week&d=2027-08-04")
                    expect(page.locator(".fd-card")).to_have_count(0)
                    rejected = context.request.get(base + "/api/proposals?status=rejected").json()
                    assert [p["item"]["title"] for p in rejected] == ["Chor"], rejected
                    # A tap opens the item, and the item can be deleted
                    # (1.28.0): ask, cancel, it survives; ask, confirm, the series is gone.
                    page.goto(base + "/?mode=week&d=2027-03-03")
                    page.locator("[data-day='2027-03-01'] .fd-card", has_text="GU").click()
                    expect(page).to_have_url(f"{base}/events/{events[0]['id']}/edit")
                    expect(page.get_by_role("textbox").first).to_have_value("GU")
                    page.locator(".delete-btn").click()
                    ask = page.locator(".ask")
                    expect(ask).to_contain_text(t["events.delete_series_confirm"])
                    ask.get_by_role("button", name=t["common.cancel"], exact=True).click()
                    expect(ask).to_have_count(0)
                    expect(page).to_have_url(f"{base}/events/{events[0]['id']}/edit")
                    page.locator(".delete-btn").click()
                    ask.get_by_role("button", name=t["common.delete"], exact=True).click()
                    expect(page).not_to_have_url(f"{base}/events/{events[0]['id']}/edit")
                    left = [e["title"] for e in context.request.get(base + "/api/events").json()]
                    assert left == ["Sport"], left
                    task = context.request.post(base + "/api/tasks", headers=headers,
                        data={"title": "Turnbeutel", "due_date": "2027-03-04T08:00"}).json()
                    page.goto(base + f"/tasks/{task['id']}/edit")
                    expect(page.get_by_role("textbox").first).to_have_value("Turnbeutel")
                    page.locator(".delete-btn").click()
                    expect(ask).to_contain_text(t["tasks.delete_confirm"])
                    ask.get_by_role("button", name=t["common.delete"], exact=True).click()
                    expect(page).not_to_have_url(f"{base}/tasks/{task['id']}/edit")
                    assert context.request.get(base + "/api/tasks").json() == []
                    page.goto(base + "/events/new")
                    expect(page.get_by_role("button", name=t["common.delete"], exact=True)).to_have_count(0)
                    assert not problems, problems
                    runs += 1
                    context.close()
            browser.close()
    print(f"Schedule card and calendar: {runs} Chromium/WebKit, EN/DE/RU, 390/320 flows passed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shots", type=Path)
    parser.add_argument("--browser-image", help="Run browsers in the existing Playwright Python image")
    parser.add_argument("--serve", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--browser-only", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.serve:
        serve(args.serve)
        return
    if args.browser_only:
        if (os.environ.get("HMBI_REVIEW_FIXTURE") != "synthetic-only"
                or not args.browser_only.startswith("http://127.0.0.1:")):
            raise SystemExit("Browser worker needs the parent synthetic harness")
        browsers(args.browser_only, args.shots)
        return
    if args.shots:
        args.shots.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="hmbi-schedule-check-") as temp:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = {**os.environ, **shot_auth.env(), "DATABASE_URL": "sqlite+aiosqlite:///" + temp + "/schedule.db",
               "INCOMING_FOLDER": temp + "/incoming", "HMBI_REVIEW_FIXTURE": "synthetic-only",
               "HMBI_ALLOW_WEAK_KEY": "1", "HMBI_BASE_PATH": "/", "TZ_NAME": "Europe/Berlin"}
        with open(temp + "/server.log", "w+") as log:
            process = subprocess.Popen([sys.executable, __file__, "--serve", str(port)], cwd=ROOT,
                                       env=env, stdout=log, stderr=log)
            try:
                base = f"http://127.0.0.1:{port}"
                for _ in range(100):
                    if process.poll() is not None:
                        log.seek(0)
                        raise RuntimeError("synthetic server exited: " + log.read()[-2000:])
                    try:
                        with urllib.request.urlopen(base + "/api/health", timeout=1) as response:
                            if response.status == 200:
                                break
                    except (urllib.error.URLError, TimeoutError):
                        time.sleep(0.1)
                else:
                    raise RuntimeError("synthetic server did not start")
                if args.browser_image:
                    command = ["podman", "run", "--rm", "--network", "host", "--ipc", "host",
                               "-e", "HMBI_REVIEW_FIXTURE=synthetic-only", "-v", f"{ROOT}:/work:ro"]
                    if args.shots:
                        command += ["-v", f"{args.shots.resolve()}:/shots"]
                    command += [args.browser_image, "sh", "-c",
                                'pip install -q --disable-pip-version-check --root-user-action=ignore playwright==1.49.0 && exec python3 /work/tools/schedule_check.py "$@"',
                                "schedule-check", "--browser-only", base]
                    if args.shots:
                        command += ["--shots", "/shots"]
                    subprocess.run(command, check=True)
                else:
                    browsers(base, args.shots)
            finally:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


if __name__ == "__main__":
    main()
