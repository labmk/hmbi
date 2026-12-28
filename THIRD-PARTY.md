# Third-party notices

This project's own code is under the [MIT licence](LICENSE). What it carries or uses from others keeps
the licence named here.

## Schulmanager Online protocol references

`hmbi/sources/schulmanager` is an independent HMbi implementation informed by
the following public clients. Neither client is installed or imported. HMbi's
adapter, calendar/task conversion, bounded transport and synthetic fixtures are
new; upstream authentication/private-payload logging was not carried over.

- **rwunsch/schulmanager-online-hass**, revision
  `b5828adf80b82ec88717a2fa00678ed25cfd4fd1`:
  <https://github.com/rwunsch/schulmanager-online-hass>.
  Consulted `custom_components/schulmanager_online/api.py` and `coordinator.py`
  for salted login, token renewal, bundle discovery, endpoint envelopes,
  timetable/exam/homework parsing and letter details/attachment metadata.
  Copyright 2024 Schulmanager Online Home Assistant Integration.
  The fetched upstream `LICENSE` says **Apache License 2.0**, despite the issue's
  earlier MIT description. Its complete license and copyright notice are
  preserved in [LICENSE.apache-2.0](hmbi/sources/schulmanager/LICENSE.apache-2.0).
- **webyouth/schulmanager-client**, revision
  `6bca4c3d6ac00c536f95a63414573c8ae9d1b24a`:
  <https://git.webyouth.de/dchg/schulmanager-client>.
  Consulted `src/modules/schedules.ts`, `src/types/timetable.ts` and
  `src/modules/letters.ts` for timetable school events, cancellation flags,
  weekday period overrides, letter timestamps/body and offset pagination.
  Also compared `docs/authentication.md`, `src/auth/AuthService.ts`,
  `src/auth/hashPassword.ts`, `src/client/HttpTransport.ts` and
  `src/client/SchulmanagerClient.ts` for binary password encoding, login
  challenge shapes, vendor account selection, JWT expiry, token rotation and
  the documented `bundleVersion` telemetry convention. This corrects the HA
  reference's UTF-8 hash and hardcoded token lifetime, and removes the adapter's
  stricter frontend-discovery gate. No live vendor request was used as evidence.
  Copyright (c) 2026 webyouth. MIT License, reproduced in
  [LICENSE.webyouth-MIT](hmbi/sources/schulmanager/LICENSE.webyouth-MIT).

These sources document an unofficial protocol. They are not evidence of live
compatibility with an operator's parent account. No private reference payloads
or household records are included in HMbi's fixtures.

## Data and assets

| What | Licence | Source |
|---|---|---|
| OpenHolidays, school holidays, fetched when used | ODbL 1.0 | <https://www.openholidaysapi.org> |
| Shapes of some icons, after Material Symbols | Apache-2.0 | <https://github.com/google/material-design-icons> |

## Programs in the image

Unmodified, each running as its own program.

| What | Licence | Source |
|---|---|---|
| Python | PSF-2.0 | <https://www.python.org>, base image |
| resvg | MIT OR Apache-2.0 | <https://github.com/linebender/resvg> |
| Tesseract and its language files | Apache-2.0 | <https://github.com/tesseract-ocr> |
| DejaVu fonts | Bitstream Vera licence, public domain additions | <https://dejavu-fonts.github.io> |
| Debian packages of the base image | each its own, in `/usr/share/doc` in the image | <https://www.debian.org> |

## JavaScript packages in the pages

| Package | Licence | Source |
|---|---|---|
| vue, vue-router, pinia | MIT | <https://vuejs.org> |

Used only to build the pages:

| Package | Licence |
|---|---|
| vite, @vitejs/plugin-vue, vue-tsc | MIT |
| typescript | Apache-2.0 |
| Node.js | MIT and others |

## Python packages in the image

Unmodified, from <https://pypi.org>, where each package links its source. The ones this project chose,
with their versions, are in `requirements.lock`; the others come with them. Each package's licence text is
in the image beside it.

| Package | Licence |
|---|---|
| aiosqlite | MIT |
| annotated-doc | MIT |
| annotated-types | MIT |
| anyio | MIT |
| bcrypt | Apache-2.0 |
| beautifulsoup4 | MIT |
| certifi | MPL-2.0 |
| cffi | MIT-0 |
| click | BSD-3-Clause |
| cryptography | Apache-2.0 OR BSD-3-Clause |
| fastapi | MIT |
| greenlet | MIT AND PSF-2.0 |
| h11 | MIT |
| httpcore | BSD-3-Clause |
| httptools | MIT |
| httpx | BSD-3-Clause |
| icalendar | BSD-2-Clause |
| idna | BSD-3-Clause |
| packaging | Apache-2.0 OR BSD-2-Clause |
| pillow | MIT-CMU |
| pycparser | BSD-3-Clause |
| pydantic | MIT |
| pydantic-settings | MIT |
| pydantic_core | MIT |
| pypdf | BSD-3-Clause |
| pytesseract | Apache-2.0 |
| python-dateutil | Apache-2.0 OR BSD-3-Clause |
| python-dotenv | BSD-3-Clause |
| python-multipart | Apache-2.0 |
| PyYAML | MIT |
| six | MIT |
| soupsieve | MIT |
| SQLAlchemy | MIT |
| starlette | BSD-3-Clause |
| typing-inspection | MIT |
| typing_extensions | PSF-2.0 |
| tzdata | Apache-2.0 |
| uvicorn | BSD-3-Clause |
| uvloop | MIT OR Apache-2.0 |
| watchfiles | MIT |
| websockets | BSD-3-Clause |
