"""Exercise the built European controls with synthetic API data in US-region browsers.

Run after npm --prefix web run build. No live service or person's data is used.

Every /api route is answered here, so there is no server to sign in to (HMC's `hm_access` cookie,
hmbi#109, is what a real instance wants; tools/shot_auth.py mints it for the scratch ones). The
page's sign-in is the storage hint plus this file's `/api/auth/me`.
"""
import asyncio
import json
import mimetypes
from pathlib import Path
from urllib.parse import urlparse

from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = Path('/tmp/hmbi-eu-datetime-shots')


async def main():
    OUT.mkdir(exist_ok=True)
    cases = 0
    async with async_playwright() as p:
        for engine in ('chromium', 'webkit'):
            browser = await getattr(p, engine).launch()
            try:
                for lang in ('en', 'ru', 'de'):
                    labels = json.loads((ROOT / 'web/src/locales' / (lang + '.json')).read_text())
                    for base in ('', '/hmbi'):
                        ctx = await browser.new_context(locale='en-US', timezone_id='UTC',  # locale-check: ok, adversarial region
                            viewport={'width': 320 if lang == 'de' else 390, 'height': 900}, service_workers='block')
                        page = await ctx.new_page()
                        errors, writes = [], []
                        page.on('pageerror', lambda error: errors.append(str(error)))
                        proposal = {'id': 7, 'kind': 'event', 'status': 'pending', 'source_operation_id': None,
                            'source_change': None, 'evidence': [], 'item': {'title': 'Synthetic proposal',
                                'description': None, 'dtstart': '2026-10-26T00:00:00', 'dtend': None,
                                'due_date': None, 'timezone': 'Europe/Berlin', 'location': None, 'all_day': False},
                            'provider': 'none', 'hosted': False, 'model': '', 'source_type': None,
                            'source_ref': None, 'created_at': '2026-10-25T00:00:00Z', 'event_id': None, 'task_id': None}

                        async def route_handler(route):
                            url = urlparse(route.request.url)
                            path = url.path.removeprefix(base) if base else url.path
                            if path.startswith('/api/'):
                                if route.request.method == 'POST':
                                    writes.append((path, route.request.post_data_json))
                                    body = {'id': 9}
                                elif path == '/api/auth/me':
                                    body = {'role': 'admin', 'display_name': 'Synthetic tester', 'theme': 'auto'}
                                elif path == '/api/version':
                                    body = {'app': 'HMbi', 'version': (ROOT / 'VERSION').read_text().strip()}
                                elif path == '/api/ingest/providers':
                                    body = {'options': [], 'off': True, 'hosted_allowed': False}
                                elif path == '/api/proposals/count':
                                    body = {'total': 1, 'pending': 1}
                                elif path == '/api/proposals':
                                    body = [proposal] if url.query == 'status=pending' else []
                                else:
                                    body = []
                                await route.fulfill(json=body)
                                return
                            file = ROOT / 'web/dist' / path.removeprefix('/static/') if path.startswith('/static/') else ROOT / 'web/dist/index.html'
                            content = file.read_bytes()
                            if file.suffix in ('.html', '.js', '.css'):
                                content = content.replace(b'/__HMBI_BASE__', base.encode())
                            await route.fulfill(body=content, content_type=mimetypes.guess_type(str(file))[0] or 'application/octet-stream')

                        await ctx.route('**/*', route_handler)
                        await page.add_init_script('localStorage.setItem("hmbi:signed_in", "1"); localStorage.setItem("hmbi:role", "admin"); localStorage.setItem("hmbi:locale", ' + json.dumps(lang) + ');')
                        origin = 'http://hmbi-synthetic.invalid' + base
                        await page.goto(origin + '/events/new')
                        fields = page.locator('.eu-datetime')
                        await fields.first.wait_for()
                        assert await page.locator('input[type=date], input[type=time], input[type=datetime-local]').count() == 0  # locale-check: ok, negative assertion
                        start = fields.first
                        date, clock = start.locator('[data-date-display]'), start.locator('.clock')
                        await date.fill('26.10.2026')
                        await clock.fill('00:00')
                        await start.locator('[data-date-toggle]').click()
                        first = (await start.locator('.date-weekdays span').first.inner_text()).lower().rstrip('.')
                        assert first == {'en': 'mon', 'ru': 'пн', 'de': 'mo'}[lang], first
                        await page.keyboard.press('Home')
                        await page.keyboard.press('ArrowRight')
                        await page.keyboard.press('Enter')
                        assert await date.input_value() == '27.10.2026'
                        await page.locator('form input[type=text]').first.fill('Synthetic midnight')
                        await date.fill('31.02.2026')
                        await clock.fill('24:00')
                        await page.locator('form button[type=submit]').click()
                        assert not writes, writes
                        assert not await date.evaluate('(el) => el.checkValidity()')
                        assert not await clock.evaluate('(el) => el.checkValidity()')
                        await date.fill('29.02.2024')
                        await clock.fill('00:00')
                        await start.locator('[data-date-toggle]').click()
                        key = f'{engine}-{lang}-' + ('mounted' if base else 'standalone')
                        await page.screenshot(path=str(OUT / (key + '-calendar.png')), full_page=True)
                        await page.keyboard.press('Escape')
                        await page.locator('form button[type=submit]').click()
                        await page.wait_for_url(origin + '/**', wait_until='networkidle')
                        assert writes[-1][0] == '/api/events' and writes[-1][1]['dtstart'] == '2024-02-29T00:00', writes
                        await page.wait_for_timeout(1100)  # allow the success navigation before testing another form

                        await page.goto(origin + '/tasks/new')
                        await page.locator('form input[type=text]').first.fill('Synthetic optional date')
                        due = page.locator('.eu-datetime')
                        await due.locator('[data-date-display]').fill('31.12.2026')
                        await due.locator('.clock').fill('23:59')
                        await due.locator('[data-date-display]').fill('')
                        await due.locator('.clock').fill('')
                        await page.locator('form button[type=submit]').click()
                        assert writes[-1][0] == '/api/tasks' and writes[-1][1]['due_date'] is None, writes
                        await page.wait_for_timeout(1100)

                        await page.goto(origin + '/review')
                        card = page.locator('.proposal-card').first
                        await card.wait_for()
                        field = card.locator('.eu-datetime').first
                        assert await field.locator('[data-date-display]').input_value() == '26.10.2026'
                        assert await field.locator('.clock').input_value() == '00:00'
                        await field.locator('.clock').fill('12:99')
                        accept = card.get_by_role('button', name=labels['review.accept'], exact=True)
                        count = len(writes)
                        await accept.click()
                        assert len(writes) == count, writes
                        await field.locator('.clock').fill('23:59')
                        assert await page.evaluate('document.documentElement.scrollWidth <= innerWidth'), key
                        await page.screenshot(path=str(OUT / (key + '-review.png')), full_page=True)
                        await accept.click()
                        assert writes[-1][0] == '/api/proposals/7/accept', writes
                        assert writes[-1][1]['dtstart'] == '2026-10-26T23:59'
                        assert writes[-1][1]['timezone'] == 'Europe/Berlin'
                        assert not errors, errors
                        await ctx.close()
                        cases += 1
            finally:
                await browser.close()
    print(f'{cases} European datetime browser cases passed; synthetic API only')


if __name__ == '__main__':
    asyncio.run(main())
