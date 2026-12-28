"""Synthetic Review browser acceptance; never targets a running household app.

Requires the project Python dependencies and Playwright with Chromium/WebKit.
Build web first, then: python tools/review_check.py [--base-path /hmbi] [--shots DIR]
Without host browser libraries, add:
  --browser-image mcr.microsoft.com/playwright/python:v1.49.0-jammy
An isolated temporary DB/server replaces only the model answer and vendor detail
read. Real UI/API/SQLite, HMC provider resolution and acceptance run end to end.
Signed in with HMC's `hm_access` cookie from tools/shot_auth.py; the server trusts only that
throwaway key (hmbi#109). Its lifespan is replaced, so it never pulls from HMC and needs no mock.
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
FIXTURE = json.loads((ROOT / "tests/fixtures/source_review.json").read_text())
HELD = {"backend": "ollama", "model": "synthetic-review-reader", "endpoint": "http://reader.invalid"}


def serve(port):
    # The child is always given a fresh DB by main; refuse direct --serve use.
    if os.environ.get("HMBI_REVIEW_FIXTURE") != "synthetic-only":
        raise SystemExit("Use the parent harness, not --serve directly")
    from contextlib import asynccontextmanager
    from zoneinfo import ZoneInfo
    import uvicorn
    from hmbi import purposes, runtime, source_ai, source_review, sources
    from hmbi.database import init_db, get_session, close_db
    from hmbi.main import app, fastapi_app
    from hmbi.models import User, SourceConfig, SourceMessage
    from hmbi.sources.schulmanager import ModuleUnavailable, letter_message

    async def fake_extract(config, payload):
        assert config[:2] == (HELD["backend"], HELD["model"])
        text = next(p["text"] for p in payload["parts"] if p["id"] == source_review.PERSON_PART)
        return source_ai.Answer(proposals=[source_ai.Change(
            action="create", target=None, patch=source_ai.Patch(**item), uncertainties=[],
            evidence=[source_ai.Evidence(message_id=payload["id"], revision=payload["revision_token"],
                part_id=source_review.PERSON_PART, start=0, end=len(text), quote=text,
                supports=["action", *item])]) for item in FIXTURE["items"]])

    async def refused(*args):
        raise ModuleUnavailable()

    runtime.use({})  # HMC's copy stands in as empty: this server never reaches HMC
    purposes.held = lambda: HELD
    source_ai.extract = fake_extract
    source_review.read_detail = refused

    @asynccontextmanager
    async def isolated(_app):
        await init_db()
        async with get_session() as session:
            for i in range(12):
                # The first request of the matching HMC handle links the row (auth.for_person).
                user = User(username=f"review{i}", email=f"review{i}@example.org",
                            display_name="Synthetic reviewer", role="admin")
                session.add(user)
                await session.flush()
                sc = SourceConfig(owner_id=user.id, source_type=sources.get("schulmanager").source_type,
                    config_key="schulmanager", display_name="Schulmanager Online", ai_enabled=True,
                    sync_enabled=False, last_sync_status="ok",
                    settings={"_unavailable_modules": ["timetable", "homework"], "_module_errors": []})
                session.add(sc)
                await session.flush()
                msg = letter_message(FIXTURE["letter"], ZoneInfo("Europe/Berlin"), list_only=True)
                session.add(SourceMessage(config_id=sc.id, message_id=msg.id,
                    revision_order=msg.revision_order, revision_token=msg.revision_token,
                    input_hash=source_ai.revision_digest(msg.canonical()), payload=msg.canonical(),
                    status="review", error="detail_refused"))
        yield
        await close_db()

    fastapi_app.router.lifespan_context = isolated  # no schedulers/poller/folder watcher
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


def browsers(base, shots):
    from playwright.sync_api import sync_playwright, expect
    languages = ("en", "ru", "de")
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
                    context.add_cookies([shot_auth.cookie(base, f"review{runs}")])
                    response = context.request.put(base + "/api/settings/language", data={"language": lang},
                        headers={"X-Requested-With": "hmbi"})
                    assert response.ok, "synthetic language save failed"
                    page = context.new_page()
                    problems = []
                    page.on("pageerror", lambda error: problems.append(str(error)))
                    # HTTP refusals and navigation-aborted requests are asserted
                    # separately; Vue-caught JavaScript errors must still fail.
                    page.on("console", lambda msg: problems.append(msg.text)
                            if msg.type == "error" and "Error:" in msg.text else None)
                    page.goto(base + "/about")
                    page.evaluate("lang => { localStorage.setItem('hmbi:signed_in', '1'); localStorage.setItem('hmbi:locale', lang); }", lang)
                    page.goto(base + "/settings")
                    # Wait for the dynamically loaded source, then reveal its folds.
                    link = page.get_by_role("link", name=t["review.open_with_count"].replace("{{count}}", "1"), exact=True, include_hidden=True)
                    link.wait_for(state="attached")
                    link.evaluate("el => { for (let p = el.parentElement; p; p = p.parentElement) if (p.tagName === 'DETAILS') p.open = true; }")
                    expect(link).to_be_visible()
                    source = page.locator("details.folditem").filter(has=link).last
                    for module in ("timetable", "homework"):
                        expect(source.get_by_role("status").filter(
                            has_text=t["sources.module_" + module] + ": " + t["sources.module_not_enabled"])).to_be_visible()
                    expect(source.locator(".error-inline")).to_have_count(0)
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), "settings overflow"
                    link.click()
                    card = page.locator(".message-card")
                    expect(card).to_have_count(1)
                    expect(card).to_contain_text(FIXTURE["letter"]["title"])
                    expect(card).to_contain_text(t["review.body_unavailable"])
                    expect(card).to_contain_text("26.10.2026, 18:00")
                    expect(page.locator('.sections a[href$="/review"] i')).to_have_text("1")
                    expect(card.get_by_role("button", name=t["review.generate_proposals"], exact=True)).to_be_disabled()
                    card.get_by_role("button", name=t["review.retry_detail"], exact=True).click()
                    expect(card.get_by_role("alert")).to_have_text(t["review.detail_refused"])
                    card.get_by_role("button", name=t["review.paste_text"], exact=True).click()
                    card.get_by_role("textbox", name=t["review.person_evidence"], exact=True).fill(FIXTURE["text"])
                    card.get_by_role("button", name=t["review.save_text"], exact=True).click()
                    expect(card.get_by_role("heading", name=t["review.person_evidence"], exact=True)).to_be_visible()
                    card.get_by_role("button", name=t["review.generate_proposals"], exact=True).click()
                    proposals = page.locator(".proposal-card")
                    expect(proposals).to_have_count(2)
                    expect(page.locator('.sections a[href$="/review"] i')).to_have_text("3")
                    rehearsal = proposals.filter(has=page.locator("summary").filter(has_text=FIXTURE["items"][0]["title"]))
                    rehearsal.evaluate("el => { if (el.tagName === 'DETAILS') el.open = true; }")
                    expect(rehearsal).to_contain_text("02")
                    expect(rehearsal).to_contain_text("14:00")
                    rehearsal.get_by_role("button", name=t["review.accept"], exact=True).click()
                    expect(proposals).to_have_count(1)
                    events = context.request.get(base + "/api/events").json()
                    assert len(events) == 1 and events[0]["title"] == FIXTURE["items"][0]["title"]
                    expect(page.locator('.sections a[href$="/review"] i')).to_have_text("2")
                    if shots:
                        page.screenshot(path=str(shots / f"review-{engine}-{width}-{lang}.png"), full_page=True)
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), "horizontal overflow"
                    fonts = page.locator("input, select, textarea").evaluate_all("els => els.filter(el => getComputedStyle(el).display !== 'none').every(el => parseFloat(getComputedStyle(el).fontSize) >= 16)")
                    assert fonts, "input font under 16px"
                    card.get_by_role("button", name=t["review.dismiss"], exact=True).click()
                    expect(card).to_have_count(0)
                    expect(proposals).to_have_count(0)
                    expect(page.locator('.sections a[href$="/review"] i')).to_have_count(0)
                    assert len(context.request.get(base + "/api/events").json()) == 1
                    # Keep navigation inside the SPA; a document reload cancels
                    # pending fetches and WebKit reports those as page errors.
                    page.evaluate("() => document.querySelector('#app').__vue_app__.config.globalProperties.$router.push('/?d=2026-11-02&mode=week')")
                    expect(page.locator(".fd")).to_be_visible()
                    try:
                        expect(page.get_by_text(FIXTURE["items"][0]["title"], exact=True).first).to_be_visible()
                    except AssertionError:
                        print("Synthetic calendar failure:", page.url, problems, page.locator("body").inner_text()[:1500])
                        if shots:
                            page.screenshot(path=str(shots / "calendar-failure.png"), full_page=True)
                        raise
                    expect(page.locator(".fd-dayhead[aria-label$='02.11.2026']")).to_contain_text({"en": "Mon", "ru": "Пн", "de": "Mo"}[lang])
                    assert not problems, problems
                    runs += 1
                    context.close()
            browser.close()
    print(f"Review and disabled school modules: {runs} Chromium/WebKit, EN/RU/DE, mobile flows passed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-path", choices=("", "/hmbi"), default="")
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
    with tempfile.TemporaryDirectory(prefix="hmbi-review-check-") as temp:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = {**os.environ, **shot_auth.env(), "DATABASE_URL": "sqlite+aiosqlite:///" + temp + "/review.db",
               "INCOMING_FOLDER": temp + "/incoming", "HMBI_REVIEW_FIXTURE": "synthetic-only",
               "HMBI_ALLOW_WEAK_KEY": "1", "HMBI_BASE_PATH": args.base_path or "/"}
        # This harness owns the process and its temporary directory only.
        with open(temp + "/server.log", "w+") as log:
            process = subprocess.Popen([sys.executable, __file__, "--serve", str(port)], cwd=ROOT,
                                       env=env, stdout=log, stderr=log)
            try:
                base = f"http://127.0.0.1:{port}" + args.base_path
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
                                'pip install -q --disable-pip-version-check --root-user-action=ignore playwright==1.49.0 && exec python3 /work/tools/review_check.py "$@"',
                                "review-check", "--browser-only", base]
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
