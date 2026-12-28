# Contributing

## What you can do

- **Use it**: run, change, share and sell it under the [MIT licence](LICENSE). Keep the licence text with it.
- **Report a problem or ask for a feature**: open an issue. Remove names, addresses and keys from logs first.
- **Send a change**: fork the repository and open a pull request. For a larger change open an issue first.
- **Report a security problem**: privately, as [SECURITY.md](SECURITY.md) describes, never in an issue.

Only the maintainers merge. The checks of a first pull request start after a maintainer allows them; a pull
request is merged when they are green and the change fits the project, or closed with the reason. What you
send is published under the same licence.

## Run the tests

```bash
pip install -e .[dev]
python -m pytest tests -q -n auto -p no:cacheprovider
```

The web screens are built with `cd web && npm ci && npm run build`. The setup, the checks CI runs
and how to render the screens are in [docs/development.md](docs/development.md).

## Rules for a change

- Every change moves `VERSION` by one position (`x.yy.z`): technology, feature, fix. The middle
  number always has two digits.
- Add one plain line to `CHANGELOG.md`.
- Update the docs in the same change.
- Use invented data only in tests, fixtures and screenshots: no real person, address, school or
  account.
- A change to the database needs a numbered migration. A test builds the database from the
  migrations and compares it with the models.
- Texts of the screen are in `web/src/locales/` (English, German, Russian). `en.json` is the key
  list. A new text needs all three.
