# HMbi

**A shared family calendar that turns school letters and timetables into suggested events.**

Keep appointments, tasks and reminders together. Upload a letter or send a photo to the Telegram
bot, then review the suggestions before adding them to the calendar. A weekly timetable can
become a series of recurring lessons.

![The HMbi week view: seven days with events and tasks, and the list of the next days beside it.](docs/images/main.png)

## Coordinate family schedules

- Switch between day, week, month and year views. Use a wall display for a shared schedule.
- Connect CalDAV calendars, calendar feeds, school holidays and Schulmanager Online.
- Set reminders for each person and deliver them through approved Telegram chats.
- Subscribe to the family calendar from another calendar app or keep a copy for offline use.

## Install

In the [HMC](https://github.com/labmk/HMC) **App Store**, select **HMbi** and press **Install**.
Choose a model under **Models** to extract events from documents. Calendar files import
directly without a model. Hosted processing requires administrator approval.

## Limits

- It runs only under HMC, not on its own.
- Reading a document needs a model chosen in HMC. Hosted models read nothing until the household
  switches them on.
- A CalDAV account is read-only. Public holidays are not included.
- School holidays are not available for countries whose school regions are not ISO regions (France).
- A letter from Schulmanager Online is never confirmed or answered by HMbi.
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
