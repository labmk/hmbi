"""Render check for HMbi: run before a deploy (hmbi#18).

Stage C was verified with a Playwright script run by hand and then thrown
away, so the next change had nothing to run. This is that script, committed.

It signs in to a RUNNING scratch instance (HMC's `hm_access` cookie, signed with
tools/shot_auth.py's throwaway key, which that instance must trust) and, in Chromium and WebKit, light and dark,
at 1280 px (desktop), 390 px (iPhone) and 320 px (iPhone SE), checks each page for:
  - horizontal overflow (the page scrolls sideways),
  - bar controls and Back under 44 px (a section 42 px inside its pill), or with no accessible name,
  - an input, select or textarea under 16 px (iOS zooms on focus),
  - the search box: its input narrower than 80 px (it rendered at zero on an
    iPhone because the mode select took the row, hmbi#18).

Exit status 1 and a JSON list of failures if anything fails.

It also counts what each page shows at rest, as the 2026-11-29 menu review did (hmbi#102, hmkit
blocks/ui.md "Every element is a step in a journey"): the words a person can read (text rendered
now, plus the options of every visible select, so a folded <details> and a closed list cost
nothing) and the controls they can press or type into. `--words` prints that table for the
desktop width of each page and for the narrowest, and a page over its WORD_BUDGET fails.

Usage: tools/ui_check.sh IMAGE, which starts a throwaway instance of IMAGE beside the kit's
mock-hmc (the app refuses to start without HMC) and runs this in the Playwright image. Directly:
  python3 tools/ui_check.py BASE_URL [SHOTS_DIR] [--words]
"""
import json
import sys
import time
from urllib.parse import urlsplit, parse_qs

from playwright.sync_api import sync_playwright

import shot_auth

# The calendar once per mode: a view that overflows at 320 px is a view that cannot be read.
PAGES = ("/", "/?mode=day", "/?mode=days3", "/?mode=workweek", "/?mode=week", "/?mode=month",
         "/?mode=year", *(f"/?mode={m}&d=2027-03-02" for m in ("day", "week", "month", "year")), "/account", "/tasks", "/review", "/about", "/events/new", "/tasks/new")
WIDTHS = (1280, 390, 320)
# A form is a few steps, not a reference: the new-event form read 456 words for 18 controls, 400 of
# them the options of a time-zone list nobody opens (hmbi#102). A page past its budget fails.
WORD_BUDGET = {"/events/new": 120}

# Words at rest and controls at rest. innerText skips what is not rendered (display:none, the body
# of a closed <details>); a select's options are counted because a closed select still costs the
# person its list when they open it, which is how the review counted.
WORDS = """() => {
  const seen = (el) => { const b = el.getBoundingClientRect(); return b.width > 0 && b.height > 0 && getComputedStyle(el).visibility !== 'hidden'; };
  // Chromium gives the controls inside a closed <details> a box; they are not at rest.
  const folded = (el) => !!(el.tagName === 'SUMMARY' ? el.parentElement.parentElement : el)?.closest('details:not([open])');
  const count = (txt) => txt.split(/\\s+/).filter(w => /[\\p{L}\\p{N}]/u.test(w)).length;
  // Chromium puts a select's options into innerText and WebKit does not: take them out of the
  // body's and add them back from the options, so both engines count the same words.
  const sels = [...document.querySelectorAll('select')].filter(seen);
  let words = count(document.body.innerText);
  for (const sel of sels) words += count([...sel.options].map(o => o.text).join(' ')) - count(sel.innerText);
  const controls = [...document.querySelectorAll(
    'a[href], button, summary, select, textarea, input:not([type=hidden])')].filter(el => seen(el) && !folded(el)).length;
  return {words, controls, options: sels.reduce((n, sel) => n + sel.options.length, 0)};
}"""

CHECK = """() => {
  const r = {overflow: document.documentElement.scrollWidth - innerWidth, small: [], noname: [], smallfont: []};
  for (const el of [...document.querySelectorAll('.bar .cell, .bar .account, .back, .sections a')].filter(e => e.offsetWidth && !e.closest('.steps'))) {
    const b = el.getBoundingClientRect();
    if (b.height < (el.closest('.sections') ? 41.5 : 43.5) || (b.width < 43.5)) r.small.push(el.className + ' ' + Math.round(b.width) + 'x' + Math.round(b.height));
    if (!el.getAttribute('aria-label') && !el.textContent.trim()) r.noname.push(el.className);
  }
  for (const el of document.querySelectorAll('input:not([type=checkbox]):not([type=radio]):not([hidden]), select, textarea')) {
    const fs = parseFloat(getComputedStyle(el).fontSize);
    if (fs < 16) r.smallfont.push((el.id || el.name || el.type) + ':' + fs);
  }
  return r;
}"""


# Invented items in a fixed week, 1 March 2027 a Monday.
SEED = [
    {"title": "Dentist", "location": "Example St 1", "dtstart": "2027-03-02T10:00", "dtend": "2027-03-02T11:00"},
    {"title": "Planning call", "dtstart": "2027-03-02T10:30", "dtend": "2027-03-02T12:00"},
    {"title": "Choir", "dtstart": "2027-03-03T19:00", "dtend": "2027-03-03T20:30", "rrule": "FREQ=WEEKLY"},
    {"title": "Lake trip", "dtstart": "2027-03-04T00:00", "dtend": "2027-03-06T00:00", "all_day": True},
    {"title": "Night train", "dtstart": "2027-03-06T22:00", "dtend": "2027-03-07T07:00"},
]
SEEDING = """async (rows) => { for (const r of rows) {
  const res = await fetch('/api/events', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(r)});
  if (!res.ok) throw new Error(await res.text()); } }"""


def calendar_checks(pg, base: str, touch: bool) -> dict:
    """Create, move, page and refuse, as a person does them. A mouse in both engines; a finger in
    Chromium only, the one engine a test can touch for real (CDP)."""
    seen = {}

    def week():
        pg.goto(base + "/?mode=week&d=2027-03-02")
        pg.wait_for_selector(".fd-card[title^='Dentist']")
        pg.wait_for_timeout(500)  # WebKit hands the first press after a load to <html>

    def middle(sel):
        b = pg.locator(sel).first.bounding_box()
        return b["x"] + b["width"] / 2, b["y"] + b["height"] / 2, b

    def start():
        return pg.evaluate("""async () => (await (await fetch('/api/occurrences?from=2027-03-01T00:00&to=2027-03-08T00:00')).json())
            .find(o => o.title === 'Dentist').start_local.slice(0, 16)""")

    week()
    # 8:00 stands right under the headings and the all-day rows.
    seen["opens at 8"] = pg.evaluate("""() => { const h = document.querySelectorAll('.fd-hour')[8].getBoundingClientRect();
        const el = document.querySelector('.fd');
        return Math.abs(h.top - document.querySelector('.fd-allday').getBoundingClientRect().bottom) < 3
            || el.scrollTop + el.clientHeight >= el.scrollHeight - 2; }  // a tall window shows the day's end""")
    x, y, _ = middle(".fd-card[title^='Dentist']")
    col = pg.locator(".fd-col[data-day='2027-03-01']").bounding_box()["width"]
    saves = lambda r: r.request.method == "PATCH" and "/api/hm/items/event/" in r.url  # noqa: E731
    if touch:
        cdp = pg.context.new_cdp_session(pg)

        def finger(kind, *points):
            cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": [
                {"x": px, "y": py, "id": i} for i, (px, py) in enumerate(points)]})

        def drag(x0, y0, x1, y1, hold=0):
            finger("touchStart", (x0, y0))
            pg.wait_for_timeout(hold)
            for i in range(1, 9):
                finger("touchMove", (x0 + (x1 - x0) * i / 8, y0 + (y1 - y0) * i / 8))
                pg.wait_for_timeout(16)
            finger("touchEnd")
    else:
        def drag(x0, y0, x1, y1, hold=0):
            pg.mouse.move(x0, y0)
            pg.mouse.down()
            if (x0, y0) == (x1, y1):
                pg.wait_for_timeout(hold)
            pg.mouse.move(x1, y1, steps=8)
            pg.mouse.up()

    before = start()
    top = pg.locator(".fd").evaluate("e => e.scrollTop")
    with pg.expect_response(saves) as got:
        drag(x, y, x + col, y + 48, hold=600)
    seen["move saved"] = got.value.ok
    seen["moved"] = (before, start()) == ("2027-03-02T10:00", "2027-03-03T11:00")
    seen["grid stood still"] = pg.locator(".fd").evaluate("e => e.scrollTop") == top
    seen["stays on the page"] = "/events/" not in pg.url
    # A refusal puts it back and says so.
    pg.wait_for_timeout(200)
    x, y, _ = middle(".fd-card[title^='Dentist']")
    place = "e => e.style.top"
    at = pg.locator(".fd-card[title^='Dentist']").evaluate(place)
    pg.route("**/api/hm/items/event/*", lambda r: r.fulfill(status=409, json={"detail": "Not now"}))
    drag(x, y, x, y + 96, hold=600)
    pg.wait_for_selector(".cal-error")
    seen["refusal said"] = pg.locator(".cal-error").inner_text() == "Not now"
    seen["put back"] = pg.locator(".fd-card[title^='Dentist']").evaluate(place) == at
    pg.unroute("**/api/hm/items/event/*")
    with pg.expect_response(saves):
        drag(x, y, x - col, y - 48, hold=600)
    seen["moved back"] = start() == before
    # A series keeps its place: holding it lifts nothing.
    pg.wait_for_timeout(200)
    pg.locator(".fd").evaluate("e => e.scrollTop = 800")
    x, y, _ = middle(".fd-card[title^='Choir']")
    pg.mouse.move(x, y)
    pg.mouse.down()
    pg.mouse.move(x, y + 40, steps=4)
    seen["series stays"] = pg.locator(".fd-held").count() == 0
    pg.mouse.up()
    # An empty slot: Monday, from the row of 14:00.
    week()
    b = pg.locator(".fd-col[data-day='2027-03-01']").bounding_box()
    drag(b["x"] + b["width"] / 2, b["y"] + 14.5 * 48, b["x"] + b["width"] / 2, b["y"] + 14.75 * 48, hold=600)
    pg.wait_for_selector(".fd", state="detached")
    seen["slot"] = parse_qs(urlsplit(pg.url).query).get("start") == ["2027-03-01T14:15"]
    if touch:
        week()
        b = pg.locator(".fd").bounding_box()
        mid = b["y"] + b["height"] / 2
        # Where the first day on screen stands, and how wide a day is.
        rests = """() => { const box = document.querySelector('.fd').getBoundingClientRect();
            const all = [...document.querySelectorAll('.fd-col')].map(e => [e.dataset.day, e.getBoundingClientRect()]);
            const [day, r] = all.find(([, r]) => r.left > box.left + 34);
            return {day, off: Math.abs(r.left - box.left - 36), days: Math.round((box.width - 36) / r.width)}; }"""
        hour = "() => document.querySelectorAll('.fd-hour')[12].getBoundingClientRect().top"
        drag(300, mid, 170, mid + 5)
        pg.wait_for_timeout(1200)
        at = pg.evaluate(rests)
        seen["swipe runs over days"] = at["day"] > "2027-03-03" and at["off"] < 2 and at["day"] in pg.url
        drag(200, mid, 215, mid)
        pg.wait_for_timeout(700)
        seen["short swipe returns"] = pg.evaluate(rests)["day"] == at["day"]
        before = pg.evaluate(hour)
        drag(200, mid, 204, mid - 120)
        pg.wait_for_timeout(700)
        seen["scrolls"] = pg.evaluate(hour) < before - 60 and pg.evaluate(rests)["day"] == at["day"]

        def pinch(a, z):
            finger("touchStart", (200 - a, mid), (200 + a, mid))
            for i in range(1, 9):
                x = a + (z - a) * i / 8
                finger("touchMove", (200 - x, mid), (200 + x, mid))
                pg.wait_for_timeout(16)
            finger("touchEnd")
            pg.wait_for_timeout(600)
        before = pg.evaluate(hour)
        for name, a, z, days in (("pinch opens three days", 50, 115, 3), ("and one", 50, 130, 1), ("and a week again", 140, 25, 7)):
            pinch(a, z)
            now = pg.evaluate(rests)
            seen[name] = now["days"] == days and now["off"] < 2
        seen["hours stand still in a pinch"] = abs(pg.evaluate(hour) - before) < 2
        pinch(140, 60)
        seen["pinch widens to the month"] = "mode=month" in pg.url
    pg.goto(base + "/?mode=month&d=2027-03-02")
    pg.wait_for_selector(".mo-band[title='Lake trip']")
    seen["band spans"] = pg.locator(".mo-band[title='Lake trip']").evaluate("e => getComputedStyle(e).gridColumnEnd") == "span 3"
    pg.wait_for_timeout(500)  # as in week()
    x, y, _ = middle(".mo-day >> nth=9")
    drag(x, y, x, y, hold=600)
    pg.wait_for_selector(".mo", state="detached")
    seen["held date adds"] = parse_qs(urlsplit(pg.url).query).get("start") == ["2027-03-10T09:00"]
    pg.goto(base + "/?mode=month&d=2027-03-02")
    pg.wait_for_selector(".mo-band[title='Lake trip']")
    pg.locator(".mo-day").nth(8).click()
    pg.wait_for_url("**mode=day**")
    seen["date opens its day"] = "mode=day" in pg.url and "d=2027-03-09" in pg.url
    pg.goto(base + "/?mode=year&d=2027-03-02")
    pg.wait_for_selector(".mo-num.busy")
    pg.locator(".yr-month").nth(2).locator(".mo-day").nth(4).click()
    seen["year day"] = "Lake trip" in pg.locator(".yr-items").inner_text()
    return seen


def failed(v: dict) -> bool:
    return v["overflow"] > 0 or bool(v["small"] or v["noname"] or v["smallfont"])


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    base = args[0].rstrip("/")
    show_words = "--words" in sys.argv
    shots = args[1] if len(args) > 1 else None
    bad, runs, weighed, seeded = {}, 0, {}, False
    with sync_playwright() as p:
        for eng in ("chromium", "webkit"):
            br = getattr(p, eng).launch()
            for width in WIDTHS:
                for scheme in ("light", "dark"):
                    ctx = br.new_context(viewport={"width": width, "height": 800}, color_scheme=scheme,
                                         locale="ru-RU" if scheme == "dark" else "en-US", service_workers="block")  # locale-check: ok, adversarial device region
                    pg = ctx.new_page()
                    # The cookie is the sign-in (HMC's, hmbi#109); minted per context, it lives
                    # 15 minutes. The page then asks /api/auth/me and sets its own hint, so a
                    # sign-in that did not take lands on HMC's login, which is asserted, not assumed.
                    ctx.add_cookies([shot_auth.cookie(base)])
                    pg.goto(base + "/")
                    pg.wait_for_load_state("networkidle")
                    assert "/_hmc/login" not in pg.url, "still on HMC's sign-in"
                    if not seeded:
                        pg.evaluate(SEEDING, SEED)
                        seeded = True
                    for path in PAGES:
                        pg.goto(base + path)
                        pg.wait_for_load_state("networkidle")
                        key = f"{eng}-{width}-{scheme}-{path.strip('/').replace('/', '_') or 'calendar'}"
                        v = pg.evaluate(CHECK)
                        runs += 1
                        if failed(v):
                            bad[key] = v
                        w = pg.evaluate(WORDS)
                        if width != 390:  # the desktop and the narrowest: the middle adds nothing
                            weighed[f"{eng} {width} {scheme} {path}"] = w
                        if w["words"] > WORD_BUDGET.get(path, 10**6):
                            bad[key + "-words"] = {**w, "budget": WORD_BUDGET[path]}
                        if shots:
                            pg.screenshot(path=f"{shots}/{key}.png", full_page=True)
                    # Whom a connection concerns (contract 2.1): the picker in a source's fold,
                    # every box reachable (elementFromPoint, the one oracle both engines agree on).
                    pg.goto(base + "/account")
                    pg.wait_for_load_state("networkidle")
                    pg.evaluate("document.querySelectorAll('details').forEach(d => d.open = true)")
                    pg.wait_for_selector("fieldset.concerns input")
                    boxes = pg.locator("fieldset.concerns input")
                    hits = []
                    for i in range(boxes.count()):
                        boxes.nth(i).scroll_into_view_if_needed()
                        hits.append(boxes.nth(i).evaluate("""el => { const r = el.getBoundingClientRect();
                            return document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) === el; }"""))
                    wide = pg.evaluate("document.documentElement.scrollWidth > innerWidth")
                    runs += 1
                    if not hits or not all(hits) or wide:
                        bad[f"{eng}-{width}-{scheme}-concerns"] = {"hits": hits, "sideways": wide}
                    if shots:
                        pg.screenshot(path=f"{shots}/{eng}-{width}-{scheme}-concerns.png", full_page=True)
                    pg.goto(base + "/")
                    pg.wait_for_load_state("networkidle")
                    # The places hold still: every section shows the same controls at the same spot
                    # (hmkit design/maui.md, P1 to P8).
                    spots = []
                    for section in ("/", "/tasks", "/review"):
                        pg.goto(base + section)
                        pg.wait_for_load_state("networkidle")
                        spots.append(pg.evaluate("""() => Object.fromEntries(['.home', '.name', '.sections', '.search-open', '.options', '.corner', '.user-menu']
                            .map(q => { const r = document.querySelector('.bar ' + q).getBoundingClientRect(); return [q, [Math.round(r.x), Math.round(r.y)].join()]; }))"""))
                    runs += 1
                    if any(x != spots[0] for x in spots):
                        bad[f"{eng}-{width}-{scheme}-places"] = spots
                    pg.locator(".search-open").click()
                    w = pg.locator(".find-field input").bounding_box()["width"]
                    runs += 1
                    if w < 80:
                        bad[f"{eng}-{width}-{scheme}-search"] = {"input_width": w}
                    # Repeats is a choice in words; the rule field exists only under Custom
                    # (web/src/components/RepeatPicker.vue).
                    pg.goto(base + "/events/new")
                    pg.wait_for_load_state("networkidle")
                    sel = pg.locator("#repeat-choice")
                    seen = [sel.locator("option").count(), pg.locator("#repeat-rule").count()]
                    sel.select_option("custom")
                    seen.append(pg.locator("#repeat-rule").count())
                    pg.locator("#repeat-rule").fill("FREQ=WEEKLY;BYDAY=MO")
                    seen.append(sel.input_value())
                    sel.select_option("FREQ=WEEKLY")
                    seen.append(pg.locator("#repeat-rule").count())
                    runs += 1
                    if seen != [7, 0, 1, "custom", 0]:
                        bad[f"{eng}-{width}-{scheme}-repeat"] = {"seen": seen}
                    # A sleeping phone can retain its UI hint after the access token expires.
                    # Drive the real API refusal and navigation, keeping HMC's destination local
                    # to this scratch browser so no real sign-in or person is involved.
                    expired = shot_auth.hmtoken.issue(
                        shot_auth.SEED, shot_auth.KID, "hmc", shot_auth.AUD, "hmadmin",
                        now=int(time.time()) - 2000, apps={"hmbi": "admin"})
                    ctx.add_cookies([{**shot_auth.cookie(base), "value": expired}])
                    pg.route("**/_hmc/login?**", lambda r: r.fulfill(
                        content_type="text/html", body="<title>HMC sign-in destination</title>"))
                    pg.goto(base + "/review?sw=off")
                    pg.wait_for_url("**/_hmc/login?**")
                    dest = urlsplit(pg.url)
                    assert parse_qs(dest.query)["next"] == [urlsplit(base).path + "/review?sw=off"]
                    assert pg.title() == "HMC sign-in destination"
                    runs += 1
                    ctx.close()
            for touch in ((False, True) if eng == "chromium" else (False,)):
                ctx = br.new_context(viewport={"width": 390, "height": 800} if touch else {"width": 1280, "height": 900},
                                     has_touch=touch, locale="en-GB", service_workers="block")
                ctx.add_cookies([shot_auth.cookie(base)])
                seen = calendar_checks(ctx.new_page(), base, touch)
                runs += len(seen)
                if not all(seen.values()):
                    bad[f"{eng}-calendar-{'touch' if touch else 'mouse'}"] = [k for k, ok in seen.items() if not ok]
                ctx.close()
            br.close()
    if show_words:
        print(f"{'screen':44} {'words':>6} {'controls':>9} {'options':>8}")
        for k, w in weighed.items():
            if " light " in k:
                print(f"{k:44} {w['words']:>6} {w['controls']:>9} {w['options']:>8}")
    print(json.dumps(bad, indent=1, ensure_ascii=False) if bad else f"all {runs} checks clean")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
