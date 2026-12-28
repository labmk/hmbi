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

## CI

`.github/workflows/ci.yml`: version-check, typecheck, the suite with deploy-check and
locale-check, then the HMC gate live against the vendored `mock-hmc`, standalone and mounted at
`/hmbi`. On main it publishes the image to the project's registry as `hmbi:v<VERSION without dots>` with the
`hm.deploy` label; that needs the `PACKAGE_TOKEN` Actions secret. Re-run a red publish with a
`workflow_dispatch` of `ci.yml` on main.

## Release

Move `VERSION` on every change (`vendor/hmkit/tools/version-check`), add one line to
`CHANGELOG.md`. The image tag is the version without dots.
