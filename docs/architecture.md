# HMbi architecture

## Context

- **HMC** installs and runs it, issues the sign-in token, holds its settings, household policy,
  people and model purpose, delivers `ingest`, backs it up, draws its menu and counts its badge.
- **People** use the web app (a Vue single-page app), HMobile, the Telegram bot and the watched folder.
- **Sources**: CalDAV servers, calendar feeds, Schulmanager Online, school holidays, and trusted drop-ins.
- **Models** through the `text.extract` purpose, asked through HMC's AI gateway: HMC picks the model
  (local Ollama by default; OpenAI, Gemini or Anthropic only when the household allows hosted
  models), holds the key, climbs its ladder and meters the call. The app holds no provider key and
  no provider code. Tesseract reads scans in the image.
- **Displays**: an e-paper tag or Home Assistant fetch the calendar picture with a display key.

## Building blocks

| Part | Does |
|---|---|
| `hmbi/main.py` | App, middleware (CSRF, headers), contract document, `/metrics`, start and shutdown |
| `hmbi/api/` | The JSON API: events, tasks, review, reminders, sources, export, routing, views, menu, backup |
| `web/` | The single-page app; service worker `web/public/sw.js` caches the shell, never `/api` |
| `ingest.py`, `upload.py`, `folder_watch.py` | Reading a file into text; caps; the watched folder |
| `llm.py`, `hmai.py`, `purposes.py`, `policy.py` | The gateway call, the vendored gateway client, the purpose, the household policy |
| `documents.py` | One record per file that reaches the app (`hm://hmbi/document/<id>`) |
| `ical.py`, `recurrence.py`, `timeutil.py` | iCalendar in and out, RRULE expansion, zones |
| `sources/` | The source runner, built-in sources, mixed messages, drop-ins |
| `source_ai.py`, `source_review.py` | Messages from sources: automatic actions and Review |
| `reminder.py`, `jobs.py` | The reminder ledger; the ingest job queue |
| `telegram.py`, `poller.py` | The bot, the household's chats and the poller process |
| `pluginvalues.py` | The app's own plugin values: the sealed bot token, its off switch |
| `export.py` | The wall picture: Pillow for `bwr` and the agenda, month and year; resvg for dark columns |
| `netguard.py` | Public-address checks and pinned connections for every outbound fetch; default ports, plus https 8443 for a saved source address |
| `auth.py`, `sso.py`, `hmstate.py`, `runtime.py` | Token verification; settings and people pulled from HMC |
| `seal.py`, `logscrub.py` | Sealed secrets; secrets and display keys scrubbed from logs |
| `snapshot.py`, `migrations.py`, `database.py`, `models.py` | Backup snapshots; numbered schema migrations; the ORM |

## Data and storage

- `data/`: `hmbi.db` (SQLite in WAL), `backups/`, `sources/` (drop-in code).
- `incoming/`: the watched folder, per person by the local part of their email.
- A `users` row per person keys every event, task, reminder and source; it is found by HMC's
  `sub`. Role, display name and email follow HMC.
- Settings and secrets HMC holds are in memory only. Secrets the app stores (the bot token, source
  passwords) are sealed with Fernet keyed by HKDF from `SECRET_KEY`; changing the key loses them,
  and the menu says the token must be entered again.
- Plugins belong to the household, not to a person (contract 2.12): `plugin_values` holds the
  app's own values and `telegram_chats` the chats, each with the HMC handles it concerns. Nothing is
  set up per person in Account.
- Every local time is stored with its IANA zone; recurrence is RRULE with exceptions; an end is a
  UTC `UNTIL`.
- Each field keeps its provenance (source, when read, which model). A row a person edited is never
  overwritten by a machine.

## Reading documents

1. Every file is recorded as a document (name, type, size, sha256) and its original is kept in
   `DOCUMENTS_DIR/<owner>/<sha256>` on the data volume; the same bytes from the same person are one
   document. The detail declares the original as a views `file` field, served only to its owner
   (a PDF or picture inline, anything else a sandboxed download); undo removes the row and the file, and the hourly housekeeping removes
   files no row holds. A row recorded before originals were kept declares none.
2. Text: a PDF's text layer, Tesseract for scans, a followed link's HTML or PDF. A hosted model is
   sent a photo as the picture, since a timetable's columns are its meaning.
3. A timetable is transcribed as a grid and turned into weekly events by code, merging adjacent
   periods of one subject. A timetable page in a PDF is read without a model and left out of the
   text the model sees. Those events carry `lesson`.
   A weekday is counted by code too: the model quotes the document's words for the day, and an
   item on another weekday moves to the nearest one named that is not past (`llm.on_their_weekdays`);
   a printed date is left alone.
4. The model proposes; a person accepts on Review. Accept is one conditional UPDATE, so a double
   tap makes one event. A calendar file imports directly.
5. A model that cannot be asked says so ("model unavailable"); one invalid item drops only itself.
6. `ingest` answers at once and reads after the answer, because a local model takes longer than
   HMC waits.
7. A news topic (`application/vnd.hm.news+json`, contract 2.6) takes a shorter path in the same
   route: `hmbi/news.py` checks the carrier with the shipped copy of the contract's rules, refuses
   an invalid one with 400 (413 over 64 KiB) and stores nothing, and otherwise files one event
   keyed on the `topic` (`source_ref` `hm-news`, the topic in `source_event_key`). A newer
   `published` rewrites that event; an equal or older one changes nothing and answers as a
   duplicate. Only the carrier's fields are kept (headline, summary, facts, place, people, source
   links, the machine-written note); the file itself and any article text are not, and no model
   is called. HMC's undo through `resolve` removes that event.

## Closings and lessons

`hmbi/lessons.py` fits events marked `lesson` around closings (events marked `closing`, or named so
by their title) at read time; nothing is written. Every reader expands through `lessons.expand`:
web, phone, displays, widgets, reminders. The feed carries the same as EXDATE and RECURRENCE-ID,
and the carried copy rewrites the lessons when the person's closings change.

## Sources

- A source is a directory with `source.json` (`hmbi-source/1`: name, interval, window, input
  fields, hosts) and a `fetch` that returns iCalendar blobs or a mixed envelope with messages.
- One runner unseals the secrets, fetches, upserts through `ical.py`, and deletes what a source no
  longer has inside its window only after a complete, fully parsed snapshot. A failed fetch changes
  nothing.
- iCal identity is UID plus RECURRENCE-ID, scoped by source type and reference, so one feed cannot
  overwrite another's row.
- Drop-ins run only while `source_dropins_allowed` is on; turning it off hides them and cancels
  running fetches. Imported code cannot be unloaded; a restart picks up replaced code.
- Mixed messages: canonical text and attachment hashes are kept, attachment bytes never.
  Matching is exact (native keys, scoped UIDs, one thread alias), never fuzzy. Automatic actions
  touch only the same config's unedited message-origin events; uncertain or protected changes go
  to Review. Missing messages, incomplete fetches or empty model answers never cancel an event.
  Revisions and operation ids are durable, so work is neither duplicated nor reordered.
- Schulmanager: a fixed declared host, no redirects; bounded responses and a fetch deadline; a
  per-call 403 marks one module unavailable instead of failing the sync; logs carry structure and
  counts, never values. `letters/confirm` is never sent.

- A source with `lands: review` proposes each item (`sources.propose`) until its `automatic` setting
  is on, then upserts like any other. A decided item is known by UID, title and dates, so it is
  asked again only when those change; a rejected one stays out of the automatic path too.
- School holidays: country and region of `home`, or a typed region; without either no request is
  made. The UID is region, school year, name and order, because the service's ids are not promised
  stable. An unknown region is answered with an empty list, which is an error, never a withdrawal.
  `adopt: lessons` connects it for a person who has lessons; removing it keeps a disabled row.

## Reminders and Telegram

- Reminders are a ledger (`reminder_sends`): each minute the due sends of the last six hours are
  recorded once and sent, failures retried; downtime shorter than that is caught up.
- The poller container records each Telegram update as an `ingest_jobs` row with the offset in
  one transaction; a worker runs the extraction, so a restart neither loses nor repeats a message.
- A chat that writes is a `telegram_chats` row, waiting until an admin approves it in the menu with
  the handles it concerns. What an approved chat sends is filed under the first of them who has
  opened hmbi (else the approving admin, else the first admin) and tagged with all of them; a
  reminder goes to every approved chat that names its owner. Messages from a chat that is not
  approved are not read.
- The bot token is read from the database on every use, so the poller container follows a new one
  without a restart signal.
- One `getUpdates` consumer per bot: never two pollers on one token.
- `HMBI_TELEGRAM_BOT=off` blocks every call through `telegram.bot_token()`, as the admin's off switch in Plugins does.

## Wall picture

- `GET /api/export/png` and `/info` take a display key from the environment
  (`HMBI_DISPLAY_KEY_<HANDLE>[__<LABEL>]`), read at each request and compared in constant time.
  A key opens only these two routes and `/closings.ics`, read-only, as its owner. A caller with a global address or a
  tunnel header is refused before the lookup.
- `GET /api/export/closings.ics` lists the owner's events with `closing` set, title and time only,
  back to 31 days ago. Closings matched by title (`lessons.py`) are left out: a kindergarten's day
  off must not silence a school morning.
- `bwr` is drawn by Pillow in 1-bit mode so every stem sits on the pixel grid: grey antialias
  dithers to speckle on e-paper, and thick lines side by side smear.
- `/info`'s digest hashes the data the picture draws plus the resolved query, not the clock text,
  so a display refreshes only when something shown changed.
- The calendar page has its own rules in `web/src/calendar.ts`, HMobile's calendar rather than the
  picture's: a change to the page is compared with the phone, a change to `export.py` is not.
  `occurrences.ts` reads `/api/occurrences` in pieces of two whole months and keeps them five
  minutes, so the days a swipe brings in are already filled. A move is a
  `PATCH /api/hm/items/event/<id>`, drawn at once and put back when refused.
- `CalendarFeed.vue` draws the days as one native scroller for both directions, so a swipe keeps the
  browser's own speed and glide. Every position is a day number times `--cw`, the width of a day: a
  pinch changes that one value and holds the day under the fingers. The width is a whole 64th of a
  pixel, the browsers' own unit; without it 400 days of rounding put the strip 2 px off in Safari.
  The strip spans 801 days, is moved back to its middle at rest, and draws only the days near the
  screen. All-day rows lie over the hours, and their height changes only at rest, so nothing jumps.
  `CalendarPager.vue` still turns the pages of Month and Year.
- `App.vue` owns the bar; a view says what its section offers through `useBars` (`bars.ts`). Inside
  HMobile, whose own bars hold the rest, only options and tools are drawn.

## Mounting

- `HMBI_BASE_PATH` is empty or `/<name>`; the proxy forwards the path unstripped, so the app serves
  every route under its base, and a malformed value refuses the start.
- One image serves both: the frontend is built with the placeholder `/__HMBI_BASE__`, and the
  server replaces it in `index.html`, every built `.js` and `.css`, the manifest and `sw.js`,
  once per file per process. A test fails if the placeholder reaches a browser.
- Every root-relative URL in the frontend goes through `BASE` (`web/src/base.ts`).
- The install names itself by its base (`mount.NAME`, "hmbi" standalone): the contract's `app`,
  every `hm://` uri, the HMC app key's name, the CSRF header, browser storage keys and cache names
  (`<name>:`, from the placeholder `__HMBI_NAME__`). One image runs as `/hmbi` and `/hmbi2` at
  once; CI's live gate checks a second install. Metric and container names stay the product's.
- `HMBI_DISPLAY_NAME` (set by HMC) is the page title and the manifest's name; unset, "HMbi".
- No inline script anywhere, the offline page included.

## Interfaces

- Contract level in `hmbi/main.py`. Declares `profile: ["birth_date"]`, so HMC adds each household person's birth date to the app state. Declares `settings` (with `place`), `menu`, `admin.backup`,
  `ingest` with `scan` (accepting the news carrier), `resolve`, `search`, `events`, `badge`, `views` (event, task, document,
  occurrence with `custom:hmbi.calendar`), `widgets`, `observability`.
- `views`: occurrences are expanded on the server in the event's zone, id `<event id>.<unix
  start>`, a year window at a time, or, with `from` and `to` (`list.range`, 2.26), whatever touches
  those days, each event read from its own length before the first; writes call the page's own functions, so the two cannot disagree.
- An event's edit form (`hmbi/viewforms.py`) acts on the whole series, in the event's own zone; a
  client opens it from an occurrence through its `event` ref and prefills from the event.
  `repeat` is one of never, daily, weekly, biweekly, monthly, yearly, custom; `rule` holds the RFC
  5545 rule and is read only with custom. A choice equal to the present one leaves the stored rule
  alone, `never` drops the skipped and extra dates, and a moved start moves them with it. `repeats`
  is derived. `skipped` holds the days left out, one `YYYY-MM-DD` a line, each at the series' own
  time (with a time only where the stored one differs). A task has the same three; done moves a
  repeating one to its next date (`items.set_completed`). `all_day` changes the flag and keeps the times. An all-day event's `end` is read and
  written as its last day (inclusive, its date in the event's zone, any time of day); a timed end
  is an exact instant.
- `sync` (`hmbi/carried.py`, contract 2.25 §16): occurrence, event, task and document carried;
  one revision log `sync_log`, a row per item with its owner. Events, tasks and documents are
  logged by SQLite triggers on the columns their item shows (made at every start, with a first
  row for older items); occurrences are written when a walk starts, per event whose row moved
  or when the horizon month moves, for the last 365 days to the horizon (`window` 365). A
  document's original is a Resource, never optional. `scope` never changes: everything is the
  owner's.
- Writes: `Idempotency-Key` on every `api/hm/items` action keeps the answer 30 days
  (`hmbi/idempotency.py`); PATCH and DELETE take `If-Match` (410 deleted, 412 changed) and
  answer `ETag`; a create answers `Location`.
- Staged files (`hmbi/stage.py`, `api/hm/stage/<uuid>`): kept 7 days from the last PUT under
  `<data>/stages`. New document (`POST api/hm/items/document {file}`) records the document,
  marks the stage attached and queues the reading as an `ingest_jobs` row (kind `stage`).
- `widgets` (`hmbi/api/widgets.py`): `today`, a `stat` of today's occurrences in the household zone,
  and `next-events`, a `list` of the next five within sixty days with role `agenda`; both `personal`.
- `badge`: every pending proposal and every source message waiting for review, cleared only by
  acting on it.
- Access: the `apps` claim on every request; no entry is 403, no token 401. HMC's own token alone
  reaches the backup, `events` and `api/menu`; `X-HM-Actor` is logged, never authority.
  Another person's item is 404.
- Every unsafe `/api` request needs `X-Requested-With: <install name>`; the routing and item routes called
  with no cookie skip it, since there is no ambient credential to forge.
- `/metrics` answers private callers or `METRICS_TOKEN`; a tunnel caller gets 404.

## Quality rules

- A machine proposes, a person accepts; a person's edit is never overwritten.
- Hosted models read nothing unless `hosted_llm_allowed` is on; a key in HMC is not consent.
- One gateway call per reading; HMC alone climbs to another model, and only when an answer is
  unusable. Every proposal names the model that answered.
- Every outbound fetch goes through `netguard`: https, public addresses, checked again per request.
- No house's details as code defaults: `TZ` defaults to a neutral value.
- CSP `default-src 'self'`, no inline script, `frame-ancestors 'none'`.
- Schema changes only by numbered migration; a test builds the database from migrations alone
  and compares it with the models.
- Words stored or compared stay English; display dates use the vendored hmkit formatter.
