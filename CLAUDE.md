# Everplayed

Self-hosted history of music, films and TV, recorded from Spotify, Plex, Jellyfin and Emby. See README.md.

- Work directly on `main`. Every push to `main` runs the tests and publishes `ghcr.io/adman1020/everplayed:latest`,
  which the owner runs on Unraid, so only push what works.
- The repo and image are public. Never put secrets or personal details in code, commits, tests or screenshots.
- Python (FastAPI, SQLite from the standard library) and plain JavaScript. No build step, no front-end packages.
- Run: `uvicorn everplayed.main:app --port 8484 --reload` (data goes in `./data`). Test: `python -m pytest -q`.

## Rules that matter
- **Self-contained.** People bring their own credentials for every service, entered in Settings and kept in their own database.
  Never build in shared keys or sign-ins, or anything else that makes their copy depend on the maintainer.
- **One real play is one row in `plays`**, however many services report it. All reports go through `ingest.add`. Every
  report is kept as received in `events`. Any new source needs a stable `source_id` per play and its own source name.
  Add a case to `tests/test_ingest.py` for any matching change.
- Read history through the `live` view, not `plays`: removed plays stay in `plays` as `hidden`.
- People keep their real history in this database. Schema changes must upgrade an existing file (`PRAGMA user_version`).
- To mend history stored by an earlier version, add a function to `REPAIRS` in `everplayed/repair.py`. It runs once, after a
  copy of the database is saved. Try it on realistic data first.
- A source that fails must show it: raise from `poll()`, and the page and alerts do the rest.
