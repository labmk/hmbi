# Changelog

One section per release, newest first; majors 2 and earlier are in the `the archive` repo.

## Native forms (3.25.1)

- Show calendar, task and document form fields in the household language.

## Documentation (3.25.0)

- Explain calendar data flow and move rendering, sync and mounting details to the developer guide.

## Documentation (3.24.9)

- Add events and review school timetable suggestions from the calendar guide.

## Licence notices (3.24.8)

- The published copy names the authors of third-party parts in their licence notices again.
- Parallel test workers keep their documents apart, so a test no longer loses its file to another.

## What others can do (3.24.7)

- `CONTRIBUTING.md` says what anyone can do with the project and how a change gets in.

## Neutral documentation (3.24.6)

- The documentation says in neutral words what the app is and does.

## The AI declaration (3.24.5)

- `AI-DECLARATION.md` says what a human does and what AI does: requirements, development, testing.

## Sources and licences are named (3.24.4)

- About names OpenHolidays, the source of the school holidays.
- `THIRD-PARTY.md` lists every package, program, font, model and data set of others, with its licence; the image carries it.

## The right licence on the no-access page (3.24.3) (3.24.3)

- The page a person without access sees names MIT; it still said AGPL.

## The docs work for a stranger (3.24.2)

- The README says what HMBI is, shows the week view, and tells how to install it from HMC.
- The user guide explains its words and splits the long steps.
- New: a security policy, contributing notes and a picture of the main screen.
- House details are out of the docs, comments and tests.

## One date knows the skipped days (3.24.1)

- One date of a repeating event names the days that are skipped, for the phone app.

## A repeating task comes back (3.24.0)

- Ticking a task that repeats moves it to its next date; after the last one it is finished.
- A plain date under Dates to skip now skips that day; before, only an exact time did.
- Dates to skip and extra dates are shown and typed day first, one per line.
- The phone app can repeat a task and skip days of a repeating event or task.

## A label without German fails the tests (3.23.3)

- A test names every label sent to the phone app that has Russian but no German.

## A moved event keeps its length (3.23.2)

- Changing only the start of an event moves its end along.
- An event that ends when it starts is kept as one without an end.
- The phone app shows the labels in German for a German household.

## One size for the name (3.23.1)

- The app's name at the top has one size on every page and in every app.

## One long strip of days (3.23.0)

- Day, 3 days, Work week and Week are one strip of days: swipe freely, it always rests on a day.
- Pinch to make the days narrower or wider without a jump; past a week it opens the month.
- Phones start with three days; a view already chosen stays.
- New bar with Calendar, Tasks and Review, and options, tools and search always in the same place.
- Tasks have a section of their own, with the finished ones under options.
- Review shows short cards; decided items, documents and source changes sit under options.
- Deleting asks in the page instead of a browser window.
- The picture download is gone from the web; displays fetch the picture as before.

## School closings as a calendar (3.22.0)

- `/api/export/closings.ics` with a display key: school holidays and the closings you marked.
- Home Assistant or an alarm clock can follow it and stay quiet on those days.

## A sketched icon (3.21.2)

- The app icon is a sketched calendar with a check mark, in the brush style of HMFin's.

## Waiting its turn for a local model (3.21.1)

- When the local AI works for another app, this app waits its turn instead of trying a stronger model.

## The web calendar is the phone's (3.21.0)

- The calendar on the web looks and moves as in HMobile: swipe to page, pinch to change the view.
- Day, 3 days and the weeks show all 24 hours, open at 8:00 and scroll; the agenda is gone.
- Hold an empty time, or drag with a mouse, and an event starts there in quarter hours.
- Hold or drag an event to move it; a series and an all-day event are moved in their form.
- Month draws items as bands across their days; tap one to open it, hold a date to add.
- Year is twelve whole months to scroll through; a tapped date shows its day below them.
- An event of several days is drawn on every day it covers.

## All day and repeats are edited on the phone (3.20.0)

- The phone's event form takes All day and Repeats, with the web's choices and a custom rule.
- An edit there is the whole series; a rule nobody touched stays exactly as it was.
- Moving a series takes its skipped and extra dates along; stopping it leaves one event.
- An all-day event ends on its last day on the phone, typed or imported alike.
- A calendar file or feed no longer loses the last day of a typed all-day event.

## The next events say they are your agenda (3.19.1)

- The next events card names its role, so the phone's Today widget can find it.
- Declares contract 2.29.

## School holidays cancel lessons (3.19.0)

- The official school holidays of your home's region wait on Review, once a day, from OpenHolidays.
- Accepting one adds a school closing, and every lesson on those days goes.
- A switch in Account adds them without asking; a holiday you rejected stays out.
- Nothing is fetched while HMC holds no home; a region can be typed instead.
- An event has a category: school lesson, or school closing whatever its title says.
- **Operator:** the region comes from HMC 4.75.0; on an older HMC, type it in Account.

## The old Telegram token setting is gone (3.18.1)

- HMC's settings no longer show "Telegram bot token (moved to Plugins)"; it is set under Plugins.
- The message to somebody without access names the install, so a second HMBI says its own name.
- **Operator:** an install older than 3.10.0 updates to 3.18.0 first, or types the token again.

## The phone's calendar reads any day whole (3.18.0)

- A client asks for the days it draws and gets every event touching them.
- An event that began months ago is there on each day it still runs.
- An all-day event ends on its last day, whether typed or imported.
- The number of a deleted event or task is never given to a new one.

## School closings cancel lessons (3.17.0)

- An early end of school cancels the lessons after it and shortens the one running.
- A closing, holidays or a day off cancels every lesson inside it; removing it brings them back.
- Lessons from a timetable are marked by themselves; any event can be marked in its form.
- Training and other weekly items stay as they are.
- A date read from "Wednesday" now lands on a Wednesday.

## A restored database and the phone (3.16.1)

- After a restore the phone reads its copy again, so it never shows what the restore undid.

## Calendar, tasks and documents offline on the phone (3.16.0)

- The phone keeps your events, tasks, documents and a two-year calendar.
- Edits and new items made offline arrive once, when the connection is back.
- An edit of something changed elsewhere asks which version to keep.
- A document added on the phone reaches HMbi even after a dropped connection.
- A second install's calendar names itself, so the phone can tell them apart.

## A second install beside the first (3.15.0)

- One image runs under two names at once, each its own app with its own data.
- Each install names itself, its links and its browser storage by its own name.
- The name HMC gives an install is its page title and home screen name.
- Saved settings from before 1.4.0 are no longer carried forward.

## Widgets (3.14.0)

- Today's events show on a home screen as a count, with the next one still to come.
- The next five events show as a list, each opening its event.
- Both cards are the person's own; neither shows on a TV or another device.

## Connections changed and removed from HMC; Posteo connects (3.13.0)

- Plugins, Sources, Connections: one row per connection, with Read now, Change, Pause, Resume, Remove.
- Change is the owner's only; an empty field keeps the stored value.
- A saved source address may use https port 8443; Posteo's CalDAV listens there.
- CalDAV default address is `https://posteo.de:8443/`; `dav.posteo.de` does not exist.
- A web page given as the CalDAV address says so instead of "HTTP 405".

## Week grid upright, month lists items (3.12.0)

- Work week and Week keep the time grid on an upright phone; day headers wrap.
- Month cells list up to three item titles and "+n", as hmobile does.
- Kit primitives 7.34.0: field labels, fold titles and menu rows at body size.

## A document's original opens as the kit says (3.11.2)

- PDF, JPEG and PNG originals open inline without a sandbox, so a browser shows the PDF.
- Any other original downloads under a sandbox, as for every uploaded file.

## The calendar's controls are one row (3.11.1)

- A View button left of the date stepper picks the mode; the phone opens its own picker.
- Today is a calendar icon; every control is a 44px target.
- From 361px wide, view, arrows, period and Today share one row; at 320px the period sits above.

## A document keeps its original (3.11.0)

- Every document keeps its original file on the data volume, whatever channel it came by.
- The document detail declares an Original file field; its owner previews or saves the exact bytes.
- Another person gets 404; undo removes the file with the document.
- Housekeeping removes originals no document holds, such as a removed person's.
- A document recorded before this release has no original and shows none.

## Plugins are in the app's menu (3.10.0)

- Telegram, Sources, Exposures and Source drop-ins are one Plugins group in hmbi's own card in HMC (contract 2.12).
- The bot token is the app's own sealed value with an off switch and a Check; an old HMC token is taken in once at the first start, the old setting stays declared as "moved to Plugins" for one release.
- A Telegram chat belongs to the household: a chat that writes waits in Plugins, Telegram, Chats until an admin approves it and says whom it concerns; HMC's Attention lists waiting chats.
- Each person's old Telegram link became an approved chat concerning that person; reminders go to every approved chat that names the person.
- Account no longer links Telegram; the link routes and codes are gone.
- No settings item says `place: plugins` any more.

## The calendar looks like the wall display (3.09.0)

- Modes are Day, 3 days, Work week, Week, Month and Year; Day and 3 days start today, paging moves by the span.
- A wide landscape screen draws the fitted time grid, a phone or a portrait screen the agenda; the layout rules are the wall display's, in the app's own colours.
- Month shows the item count per day, Year twelve small months; a day in Year opens in Day mode.
- Placement is a port of `hmbi/export.py` in `web/src/wall.ts`, so the page and the picture place an item alike.
- A year is fetched in pieces, as the occurrences endpoint answers 62 days at most.

## AI through HMC's gateway (3.08.0)

- Reading a document or a letter asks HMC's gateway for `text.extract`; HMC picks the model, holds the key and meters the call.
- An answer the app cannot use is asked again one rung up before a person reads the item.
- The provider code, the provider keys, `OLLAMA_URL` and the Model providers menu node are gone.
- The contract document declares contract 2.20 with `ai.gateway`; the vendored kit moves to the matching pin.

## The bot wears the app's icon (3.07.0)

- The Telegram bot's profile photo is hmbi's icon.
- Set when the poller starts on a token: at enroll, and for a bot connected before.
- Once per token and photo; a refusal is tried at the next start.

## News topics in the calendar (3.06.0)

- `ingest` accepts the news carrier `application/vnd.hm.news+json` (contract 2.6).
- Each topic is one calendar event with its source links, replaced by a newer digest of the topic.
- An invalid carrier is refused and nothing is stored; no model is called.

## Household birth dates (3.05.0)

- The contract document declares contract 2.11 and the `birth_date` profile field.
- HMC sends each household person's birth date in the app state.
- The vendored hmkit contract, schemas and gate tools move to the matching pin.

## Citations of moved docs (3.04.7)

Comments and docs cite the new architecture and operations files.

## Documentation in the shared structure (3.04.6)

- README, user, architecture, operations and development files written from the code.
- Requirements, rework, mount, security pass and test scope notes moved to `the archive`.
- The changelog of majors 2 and earlier moved there too.

## Finished plans retired (3.04.5)

- Finished plans moved to the `the archive` repo; routing lines no longer cite them.

## German says du (3.04.4)

- German pages and the CalDAV source text say du, as every HM app does.
- A test refuses Sie or Ihr in the German catalogue and source texts.

## An interrupted letter read is tried again (3.04.3)

Found deploying 3.04.2: a sync killed mid-read left one letter `processing` for good.

- Nothing retried `processing`; only `error` was retried after `RETRY_AFTER`.
- `processing` older than `RETRY_AFTER` is now retried the same way.
- Test: a fresh `processing` waits, an old one is read again.

## A time zone change is not a letter edit (3.04.2)

hmbi#126: after 3.01.1 every known Schulmanager letter was flagged `revision_conflict`.

- Cause: the revision hash covered the display zone; hmbi ran a while with zone UTC.
- Live diag: 21 of 24 letters hash equal again, 3 differ only in zone and offset.
- `revision_digest` hashes content: instants in UTC, `timezone` left out.
- Migration 14 rehashes every stored message from its own payload.
- A conflict that hashes equal again clears; dismissed stays, Review is read again.
- Test: a zone re-render is no conflict, and a stale conflict clears.

## Editing keeps an untouched time (3.04.1)

hmbi#124, found in the iOS web parity check: saving any edit moved the time by the zone's offset.

- Event and task forms prefilled the UTC instant; the write reads a naive value as local.
- They now prefill `start_local`, `end_local`, `due_local`, which the API sends for this.
- Round trip checked: winter, summer, all-day (UTC date the day before), weekly with an exception.
- Guard test: no edit form prefills from `dtstart`, `dtend` or `due_date`.

## Calendars connect from HMC, wall views are links, App settings (3.04.0)

"I cannot enter calendar or telegram plugin details" and "exposure pages give an overview of dashboards, but not links. I need links to test."

- Sources in HMC is a group: Connections, then one Connect form per source.
- A Connect form saves the source for the admin HMC names (X-HM-Actor).
- Exposures add one item per wall view: a screen link and an e-paper link.
- The links open with the admin's HMC sign-in; no display key in them.
- Account menu gains App settings (admins), to HMC's page for hmbi.
- Telegram token entry was HMC's bug, fixed in HMC 4.05.0.
- primitives.css from hmkit 7.04.0: menu pages full screen.

## One account menu of four, Settings is Account (3.03.0)

Operator, 2026-12-07 (hmkit 7.03.0, blocks/ui.md): every app's account menu holds the same four rows, so the menu does not differ per app.

- Menu: Account, About, Reload, Sign out; the separate HMC row is gone.
- The Settings page is the Account page at `/account`; `/settings` redirects to it.
- Its first line links to HMC's account (name, passkeys, passphrase).
- Contract 2.2: hmkit 7.03.0 vendored, Status node is `place: "status"`.
- Strings renamed in en, de and ru; the Telegram bot's "not linked" reply says Account.

## Sources and exposures in Secrets and plugins (3.02.0)

HMC app-menu plan step 4: an external calendar and the dashboards' formats had no obvious place.

- Contract 2.1: hmkit 7.02.0 vendored, `place` on menu nodes and source settings.
- New Sources and Exposures nodes in HMC's Secrets and plugins.
- Each connection asks whom it concerns; children are offered, owner ticked.
- What a connection brings in is tagged with those people.
- Existing connections and their rows are tagged with the owner (migration 13).

## Schulmanager reads again (3.01.1)

letters showed "AI error", and sync stopped.

- Login posts the password to `/api/login`; Schulmanager removed `get-salt` and the client hash.
- Bundle version follows the site (`42a2900d25`).
- Letter reading waits up to 600 s; the local 7B model needed 145 s.
- A model quote is placed in its part by search; it must still be verbatim.

## Light and dark only (3.01.0)

Operator, 2026-12-06 (hmkit 7.01.0): Tron is dropped to concentrate on a proper light and dark.

- `web/src/styles/tron.css`, its danger-ink line and the tron accent in the views theme are gone.
- The `theme` setting offers auto, light and dark; a held `tron` is auto.
- `primitives.css` re-vendored; calendar weekday names are sentence case.

## Contract 2.0 (3.00.0)

HMC#527, hmkit docs/contract-2.0-plan.md step 2: HMC speaks one contract major, and 2.0 removes the one-time `app/import` hand-over.

- Declares contract 2.0; vendors hmkit 7.00.0 at 145e7ec.
- Removed `runtime.hand_over` and the old `runtime_secrets` and `instance_policy` row hand-over.
- Removed the retry of the hand-over on HMC's next change.
- Needs an HMC on 2.0; the image waits for it before deploy.
