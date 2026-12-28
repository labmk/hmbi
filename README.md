# HMbi

The family's daily planner. One calendar for the household; school letters, timetables and
documents are read into proposed events, and reminders reach people in the app or over Telegram.

It is for a household that runs HMC and plans school, sport and appointments for several people.
HMbi proposes, a person accepts, and an entry edited by a person is never overwritten.

![The HMBI week view: seven days with events and tasks, and the list of the next days beside it.](docs/images/main.png)

## What you get

- **One calendar** for everyone: day, three days, work week, week, month, year; events, tasks and repeats.
- **Paper to events**: upload or send a letter, a photo of a timetable or a PDF; HMbi proposes the
  events and you accept them on Review. A weekly timetable becomes one repeating event per lesson.
- **Many ways in**: the app, HMC's upload and the phone's scan, a Telegram bot, a watched folder.
- **Connected calendars**: CalDAV, any calendar feed, school holidays, and Schulmanager Online for
  lessons, exams, homework and letters.
- **Reminders** by rule ("sport: the evening before"), sent to each person's Telegram chats.
- **A wall display**: the calendar as a picture for an e-paper tag or a screen at home.
- **Calendar file** to subscribe from another calendar app.
- **Works offline** once installed; English, German and Russian.
- **Your documents stay home**: hosted models read nothing unless the household switches them on.

## Install

HMBI runs under HMC, a control panel for a small home server that installs, updates and backs up
apps like this one. Get HMC first: <https://github.com/labmk/HMC>.

1. In HMC open the **App Store**.
2. Choose **HMbi**.
3. Press **Install**.

To read documents, choose a model in HMC's **Models** section. Without one, uploads say so, and
calendar files still import.

## Limits

- It runs only under HMC, not on its own.
- Reading a document needs a model chosen in HMC. Hosted models read nothing until the household
  switches them on.
- A CalDAV account is read-only. Public holidays are not included.
- School holidays are not available for countries whose school regions are not ISO regions (France).
- A letter from Schulmanager Online is never confirmed or answered by HMBI.
- A document is at most 20 MB.

## Documentation

- [How to use it](docs/user.md)
- [How it is built](docs/architecture.md)
- [Running it](docs/operations.md)
- [Development](docs/development.md)
- [Contributing](CONTRIBUTING.md) and [security](SECURITY.md)
- [Changes](CHANGELOG.md)
- [Third-party notices](THIRD-PARTY.md)

## Licence

MIT, full text in [LICENSE](LICENSE).

Made with AI, directed by a human: [AI declaration](AI-DECLARATION.md).
