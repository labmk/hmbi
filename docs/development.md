# Developing HMbi

## Setup

```bash
pip install -e .[dev]
cd web && npm ci && npm run build
python -m hmbi        # needs the HMBI_HMC_* values; tests/hmc.py and mock-hmc provide them
```

## Tests

```bash
python -m pytest tests -q -n auto -p no:cacheprovider
```

- A test earns its place by checking what a person sees or does, a contract or security
  boundary, or a migration of real data. A grep of a source file, a pin on a bug class the
  architecture made impossible, or a repeat of a stronger test is removed.
- `tests/test_phase2_data.py` builds a database from migrations alone and fails when it differs
  from the models: a model change needs a migration.
- `tests/test_wan_routes.py` is the route inventory a tunnel caller may reach.
- Sources are synthetic fixtures; never a real login, school response or document.

## Before a release

```bash
podman build -t localhost/hmbi:vXYZ .
tools/ui_check.sh localhost/hmbi:vXYZ
```

`tools/ui_check.sh` runs the image beside the kit's mock-hmc with a published scratch key (never
against a real instance) and checks in Chromium and WebKit, at phone widths: no horizontal overflow,
top-bar targets of 44 px with a name, no control under 16 px, a usable search. `--words` prints the
words shown at rest per screen and fails the event form past its word budget.

## Languages

`web/src/locales/{en,de,ru}.json`; `en.json` is the key list. Display dates use the vendored hmkit
formatter; locale-check runs in CI.

The native calendar, task and document forms declare localized labels, help and repeat
choice names. The English text matches the plain field text and submitted repeat values
stay the same in every language.

## CI

`.github/workflows/ci.yml`: version-check, typecheck, the suite with deploy-check and
locale-check, then the HMC gate live against the vendored `mock-hmc`, standalone and mounted at
`/hmbi`. On main it publishes the image to the project's registry as `hmbi:v<VERSION without dots>` with the
`hm.deploy` label; that needs the `PACKAGE_TOKEN` Actions secret. Re-run a red publish with a
`workflow_dispatch` of `ci.yml` on main.

## Release

Move `VERSION` on every change (`vendor/hmkit/tools/version-check`), add one line to
`CHANGELOG.md`. The image tag is the version without dots.

## Calendar rendering

The web calendar uses browser-native scrolling in its day strip and pages in Month and
Year. A pinch keeps the day under the fingers while changing day width.
`CalendarFeed.vue` keeps the day width aligned to browser subpixels and only renders
days near the viewport. It recentres the strip and adjusts the all-day lane while at rest.
`occurrences.ts` prefetches whole-month ranges, so adjacent days can appear immediately.
Moving an event updates the display and reverts it if the server refuses the PATCH.

Compare changes in `web/src/calendar.ts` with the HMobile calendar. The wall display draws
through `export.py` and uses its own layout. `App.vue` and `useBars` provide the web bars,
deferring to the native host for the bars it already supplies.

## Calendar data and sync

The server expands occurrences in their event's time zone. `from` and `to` include events
that overlap the requested days, even if they started earlier. Occurrence IDs combine the
event ID and occurrence start. Editing an occurrence opens the event's series form.
An unchanged repeat choice keeps the original recurrence rule. Turning repetition off
drops exceptions, and moving the start moves exceptions with it. An all-day end date
is inclusive in the event's zone. A timed end is an exact instant.

SQLite triggers log changes to events, tasks and documents. Occurrences update on the
first page of a sync walk after an event change or a new horizon month. A document original
is a sync resource, and the owner defines the scope. `Idempotency-Key` keeps an action's
result for 30 days. PATCH and DELETE use `If-Match` to detect deletion or a stale edit.
A staged upload lives under `api/hm/stage/<uuid>` until attachment or expiry. The create
action adds the document and queues extraction.

## Mounting and asset checks

Use an empty `HMBI_BASE_PATH` or `/<name>`; the proxy forwards it without stripping it.
The frontend builds with `/__HMBI_BASE__`, replaced by the server in the HTML, bundled
scripts and styles, manifest and service worker. Frontend URLs go through
`web/src/base.ts`. Preserve the instance-specific `__HMBI_NAME__` replacement used in
browser storage and cache keys. CI mounts a second copy to catch hard-coded product
paths and verifies that the placeholder never reaches the browser.
