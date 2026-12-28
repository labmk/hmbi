# Using HMbi

HMBI runs under HMC, the control panel of the household's server. Settings that belong to the
whole household, and the approval of people and chats, are made there by an administrator.
Words used below:

- **Proposal**: an event or task that a model or a source suggests. Nothing enters the calendar
  until a person accepts it.
- **Review**: the section where proposals wait.
- **Document**: any file you give HMBI, such as a letter, a photo or a PDF.
- **Handle**: a person's name in HMC.

## The bar

HMBI has three sections: **Calendar**, **Tasks** and **Review**; the number beside Review counts what
waits there. The HMC mark leads back to HMC. **Options** holds what the open section can show
differently, **Tools** adds an event, a task or a document and opens the reminders, and the search
finds events and tasks as you type. On a phone the sections, the tools and the search float at the
bottom, and step aside while you scroll down.

## The calendar

The home screen, the same calendar as in HMobile. The days are one long strip: swipe or scroll
sideways as far as you like, and it always comes to rest at the start of a day. **Options** picks how
many are on screen: **Day**, **3 days**, **Work week** or **Week**, or a whole **Month** or **Year**.
Pinching makes the days narrower or wider in between, and past a week it opens the month. A phone
starts with three days, a wider window with the week; a view you chose stays. **Today** shows up
when today is out of view. On a computer the arrows go one period on, and a wide window lists the
days on screen beside them.

- **Days**: all 24 hours, opened at 8:00. An item is as tall as it is long, overlapping items stand
  side by side, all-day items stay above the hours; tap "+n" for the rest.
- **Add**: hold an empty time, or drag from it with a mouse. A block follows in quarter hours; let
  go and the event form opens at that time.
- **Move**: hold an event, or drag it with a mouse, to another time or day; at the edge the next
  days come in. It keeps its length. A repeating or an all-day event is moved in its form.
- **Month**: items lie across the days they last, "+n" counts the rest. Tap a date for its day, hold
  it to add an event at 9:00.
- **Year**: twelve months to scroll through, days with items in bold and underlined. Tap a date for
  its items below the months.

The forms hold title, start, end, place and repeat; rarely changed fields (time zone, notes, skipped
dates) sit behind **More**. Dates are typed as digits (`15112026` reads `15.11.2026`); weeks start
on Monday. Deleting asks once, right where the button was.

## Tasks

Open tasks by when they are due: overdue, today, later, no date. Tick one to finish it; **Options**
shows the finished ones, where a tick opens it again. Ticking one that repeats moves it to its next
date ahead; after its last date it is finished.

## Turn paper into events

- **Add from a document**, under Tools or on Review: a PDF, a picture, a calendar file (.ics) or text, up to 20 MB.
- **HMC**: its upload point, or the phone's Home Screen scan ("Scan to HMBI").
- **Telegram**: the household has one bot. Send it text, a link, a photo or a document. It
  answers once with how many proposals it made and which model read them.
- **Approving a chat**: until an admin approves your chat, the bot reads nothing. The admin does
  it in HMC: Apps, hmbi, Plugins, Telegram, Chats, and says whom the chat concerns.
- **Watched folder**: a file dropped in `incoming/<your folder name>/` is yours; one in the folder's
  root goes to the owner set in HMC.

What the model finds waits on **Review**. Accept, edit or reject each proposal; a calendar file
imports directly. **Options** there leads to what was decided, to the documents you gave and to what
connected services changed. A timetable shows as one **schedule card**: untick a row to leave it out, set
**Starts** and **Until**, and accepting makes one repeating event per lesson. HMC's tile counts
what waits on Review.

**Lessons follow school closings.** An event called Unterrichtsschluss, Hitzefrei or "early
dismissal" cancels the lessons that start after it that day and ends the one running. A closing
(Weihnachtsschließung, Ferien, schulfrei, "school closed") cancels every lesson inside it. The
calendar, the reminders, the displays and the calendar feed all leave them out. Move or delete the
closing and the lessons return. Lessons are what a timetable gave; on any other event the
**Category** makes it a lesson or a school closing, whatever its title says. Training and private
lessons are left alone.

**School holidays** come by themselves once HMC holds a home and you have lessons. Each one waits
on Review with its first and last day; accepting it puts a school closing in the calendar. See
Connected services to skip the question.

When reading is off in HMC, uploads say so; calendar files still import.

Each file you give HMbi is kept as a **document**. On the phone, a document's details open the
original (text, PDF or picture) for you alone; removing it, or HMC's undo, removes the file too.

**News topics** that HMC routes to HMbi appear in the calendar as one event each, dated by when
the digest was published, with the headline, a short summary, the key facts, the place and the
source links; a summary written by a model says so. A newer digest of the same topic replaces the
event instead of adding a second one. Only that summary is kept, never the articles.

## Connected services (Account)

Connect your own sources and say whom each concerns: you, another person, or a child who does not
sign in.

- **CalDAV**: one account, read-only, every quarter of an hour. The address is the CalDAV
  server's, https on port 443 or 8443, not the provider's web site; Posteo's is
  `https://posteo.de:8443/`.
- **Calendar feed**: an https or `webcal://` address, hourly.
- **Schulmanager Online**: parent email and password. See below.
- **School holidays**: the official dates for the region of your home. See below.
- **Sync now** fetches at once. A source never overwrites or deletes an event you edited.

### Schulmanager Online

- A school, account or student ID picks one when the login has several; empty takes all linked
  children.
- Lessons, substitutions, cancellations, exams and school events become events; homework becomes tasks.
- A module the school does not give parents is skipped and named under the last sync.
- Reading a letter may be shown to the school as read. HMbi never confirms or answers a letter.

### School holidays

The official dates for the region of your home, fetched once a day from
[OpenHolidays](https://www.openholidaysapi.org/). Without a home nothing is fetched.

- Type a region such as `DE-BY` when the school is elsewhere.
- **Add to the calendar without asking in Review** makes it automatic. Dates follow the source,
  and a holiday you rejected stays out.
- While it asks, a holiday whose dates change is asked again. One already accepted is never removed.
- Public holidays are not included. Countries whose school regions are not ISO regions (France)
  are not covered.

### Letters and other messages

**Process source messages with AI** is off for each source until you switch it on. On, a letter
may create, change or cancel that source's events that nobody edited. Anything uncertain, an
edited event or a repeat goes to Review instead.

On **Review → Source messages**: **Retry detail**, **Paste text** (your own copy of the letter),
**Upload original**, **Generate proposals**, **Dismiss**. **Source change history** shows every
applied change with its evidence; **Undo** reverts the latest one on an event nobody changed since.

## Reminders

The reminders button in the bar: **Direct** reminders on one event or task, and **Rules** such as
"sport: the evening before" or "homework: two days before". Reminders go to every approved Telegram chat that
concerns the person and show red in the calendar.

## Wall display

A display that cannot sign in fetches the calendar as a picture from the home network:

```
https://<HMC host><base>/api/export/png?view=workweek&width=640&height=384&palette=bwr&lang=de&key=<display key>
```

| Option | Values |
|---|---|
| `view` | `workweek` (Monday to Friday on a time axis), `days` with `days=1`, `3`, `5` or `7`, `month`, `year` |
| `width`, `height` | the picture's size; taller than wide draws days as an agenda |
| `palette` | `bwr` (black, white, red, for e-paper) or `dark` |
| `lang` | `en`, `de`, `ru`; else the owner's language |
| `inset` | a blank border in px: `T`, `V,H` or `T,R,B,L` |
| `tz` | a time zone; else the household's |

`/api/export/png/info` with the same query answers whether the picture changed (`digest`), the last
calendar write and `valid_until`, the next midnight. A display asks there first and fetches the
picture only when the digest moved. The display key is set by an admin in HMC; Account shows the
secret's name for your handle.

## School closings for the house

```
https://<HMC host><base>/api/export/closings.ics?key=<display key>
```

A calendar address with your school closings only: the school holidays, and every event you gave the
kind School closing. Home Assistant and HMRadio follow it, so an alarm stays quiet on those days. To
add a day off, set an event's kind to School closing. A closing the app only guessed from a title
cancels lessons but is not in this calendar.

## Calendar file

Account gives a calendar address to subscribe to from another calendar app.

## Widgets

On a phone's home screen: how many events today, with the next one, and the next five events.
Only on your own screens, never on a TV.

## Offline

Installed, HMbi opens without a connection with what it last loaded. `?sw=off` turns the offline
cache off.

In the HMobile app, your calendar, events, tasks and documents stay on the phone and work without
a connection: the calendar holds the past year and the year ahead. Edits, new events, new tasks
and new documents made offline are sent once the connection is back, each once. If the same item
changed elsewhere in the meantime, the phone shows both versions and lets you choose.
An event's form there also has All day; events and tasks have Repeats and Dates to skip. For
something that repeats, an edit changes every occurrence.

## The account menu

At the top right: Account (profile, language, calendar file, connected sources, and a
link to HMC's account), About (version and how to use the app), Reload and Sign out. Household
settings are HMC's, under Apps, hmbi; what feeds the household or is served out (the Telegram bot,
sources, exposures, drop-ins) is in hmbi's own Plugins card there. In Plugins, Sources,
Connections, each connection is one row with its state, last read and the reason a read failed:
**Read now**, **Change** (your own connection; a field left empty keeps its value), **Pause** or
**Resume**, and **Remove** (what it brought in goes, items a person changed stay).
