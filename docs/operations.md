# Running HMbi

## Install

From HMC's App Store page. `hm-deploy.json` is the app's half: port 8000, `/api/healthz`, the
`data` and `incoming` volumes, the uid, the probe and the `poller` sidecar (incoming read-only).
HMC generates `SECRET_KEY`, which seals the bot token and every other stored secret; every other
deploy secret is optional. The app refuses to start without
`HMBI_HMC_URL`, `HMBI_HMC_APP_KEY`, `HMBI_HMC_JWKS` and `HMBI_HMC_AUD`, which HMC sets.

## Processes

| Container | Runs |
|---|---|
| `app` | `python -m hmbi` with `HMBI_TELEGRAM_POLLER=external`: web UI, API, schema migrations |
| `poller` | `python -m hmbi.poller`: Telegram long poll and its worker; liveness `python -m hmbi.poller --alive` |

Unset `HMBI_TELEGRAM_POLLER` and the app polls in-process.

## Configuration

- In HMC under Apps, hmbi: `hosted_llm_allowed`, `source_dropins_allowed`, `folder_owner`, the
  time zone, home and theme, the `text.extract` model, and the Status and People nodes.
- **Plugins** (the app's own card there): Telegram (the bot's facts, the token with an off switch,
  the chats), Sources, Exposures and Source drop-ins. The bot token is stored by the app, sealed in
  its database, never read back; it is set once, by an admin, for the household. Both containers
  open the same database, so the poller picks a new token up within half a minute.
- A token an older release held as an HMC setting is taken into Plugins once, at the first copy
  from HMC; clearing it in Plugins is final.
- A chat that writes to the bot waits until an admin approves it under Plugins, Telegram, Chats;
  HMC's Attention lists each waiting chat.
- `HMBI_TELEGRAM_BOT=off` on both containers turns the bot off and keeps the token.
- `HMBI_HMC_URL` and `HMBI_HMC_APP_KEY`: HMC's address and the app's key, which sign every call
  to HMC's AI gateway as well as the settings pull; no provider key or model address is set here.
- `TZ` (default UTC) unless HMC holds a zone.
- `SECRET_KEY`: at least 32 characters; it seals stored secrets.
- **Display keys**: an admin adds `HMBI_DISPLAY_KEY_<HANDLE>` in HMC, Apps, hmbi, Secrets, the
  handle upper-cased with every character outside A-Z and 0-9 an underscore (`anna-lena` is
  `HMBI_DISPLAY_KEY_ANNA_LENA`); `__<LABEL>` gives one person several displays. Removing it
  stops the key when HMC re-renders the pod. Use the HMC host as the LAN resolves it.
- **Drop-ins** go in `data/sources/<id>/`. Turning them on lets foreign code run with the app's
  data and network; install only trusted ones. A restart picks up replaced code.

## Backup and restore

- HMC calls `POST api/admin/hmc/backup`, then backs up the app's data root. Snapshots use SQLite's
  online backup API, are `quick_check`ed, fsynced and renamed into `backups/`, mode 0600. The
  newest `BACKUP_KEEP` routine ones stay; a pre-migration one is kept apart for a while.
- By hand: `python -m hmbi.snapshot snapshot` (exit 0 prints the file, 75 means one is running).
- Drop-in code is in `data/sources`, not in the snapshot; back up the directory.
- Document originals are in `data/documents/<owner id>/<sha256>`, not in the snapshot; the data
  root backup carries them. A restored snapshot without them shows those documents without an
  original.
- Restore, with the app stopped: copy the snapshot over `hmbi.db`, remove `hmbi.db-wal` and
  `hmbi.db-shm` (or SQLite replays the old WAL onto it), keep owner and mode 0600, start. A
  snapshot from a newer version is refused: roll the image back with it. Phones read their copy
  again by themselves.

## Monitoring

- `/api/health` is 503 when the database cannot be read.
- `/metrics` for private callers; `observability` in the contract names the families HMC's
  dashboard draws (`OBS_SERIES` in `hmbi/main.py`).
- HMC's tile counts what waits on Review.

## Schulmanager diagnostic

Inside the app container:

    python -m hmbi.sources.schulmanager.diagnose --user <HMbi user id>

It reads the stored credentials read-only and prints redacted JSON lines for the same read path as
a sync: requests, module availability, `available_modules`, `unavailable_modules`,
`module_errors`. It writes nothing and never confirms a letter; letter reads may still show as
read to the school. Exit 0 on a complete parse, 1 on a service failure, 2 on configuration. Share
only those lines.

## Upgrade

HMC updates the image by tag after a snapshot; the app container migrates on start, the poller
waits for the schema.

## Publication

HMbi reaches the internet only through HMC's mount. The checklist of hmkit `blocks/security.md`
("Before it goes on the internet") is re-run on every release that adds a route:
`tests/test_wan_routes.py` lists the routes a tunnel caller may reach. No third-party test has
been performed.
