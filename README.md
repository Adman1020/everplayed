# Everplayed

[Open in Claude Code](https://claude.ai/code?repositories=Adman1020%2Feverplayed&prompt=Read%20README.md%20and%20CLAUDE.md%2C%20then%20suggest%20the%20next%20steps%20for%20this%20project.)

Status: working
Started: 2026-12-26

## What
A self-hosted scrobbler: sign in to Spotify and Plex once, and all music (Spotify + Plex) and all film/TV (Plex)
is recorded automatically into a database I own, with nothing to install in Plex or Spotify. Other apps can read
the history through an API (for recommendations etc.) and send their own scrobbles in. The point is a full history
that can't be paywalled or switched off without notice, as happened with Trakt and Last.fm.

## Notes / findings
Checked 2026-12-26 from docs and articles; nothing has been tested against a real account or server yet.

**Spotify**
- `GET /me/player/recently-played` survived the February 2026 API cuts. It returns at most the last 50 tracks and
  no podcasts, so it has to be polled often; an outage longer than about 50 tracks leaves a gap.
- Needs my own (free) Spotify developer app, and its owner needs Premium: the app stops if Premium lapses.
- Old history: request "Extended streaming history" from Spotify's privacy page (up to 30 days) and import it.
  The same export can fill gaps later, or replace the API if Spotify ever closes it.
- To check: the developer terms on storing data and on using it with machine learning; login redirect URL rules.

**Plex**
- Webhooks are reported to need Plex Pass. Avoid them: sign in with Plex, then poll the server's sessions and
  `/status/sessions/history/all` (admin account only). multi-scrobbler already works this way for music.
- To check on the real server: how far back history goes, and which external IDs (TMDB/TVDB/IMDb) come back.

**Last.fm / Trakt**
- Last.fm: since 2026-12-01 scrobbling is free with existing keys, but new keys and other API methods (reported
  to include reading recent tracks) need Pro.
- Trakt: free tier is limited; it has a data export (see Imports).

**Imports** (from guides and docs, 2026-12-26; not tested)
- Trakt: Settings > Data > Export gives a ZIP of JSON with watch dates and IMDb/TMDB/TVDB IDs. Reported to be free.
- Last.fm: no official export button. An old API key may still read history (unconfirmed); a new key needs Pro
  (about 5/month, one month would do). Third-party CSV exporters read the public profile. Support API key and CSV.
- ListenBrainz: full export, plus an API that pages 1000 listens at a time.
- Simkl: API documented as free, `/sync/all-items` with `episode_watched_at`; rewatches are PRO/VIP only.
- The same play can be in several services and in Spotify's own export: match on item + time so it counts once.

**Existing self-hosted tools**
- multi-scrobbler (Spotify + Plex music in) + Koito (stores music, ListenBrainz-compatible).
- Yamtrack (film/TV from Plex, no music; its README mentions no API).
- Together they cover most of it, but as separate apps and databases with no single history API.

## Proposed design
- One Docker container, one SQLite file, nightly backup plus plain JSON/CSV export.
- Pollers for Spotify and Plex; every raw response kept so history can be reprocessed.
- `GET /history` across music, film and TV; `POST /scrobble` for other apps.
- ListenBrainz-compatible submit endpoint, so apps that allow a custom ListenBrainz URL work unchanged.
- Importers: Spotify extended history, Last.fm, Trakt. Duplicates removed on import.

- Web UI: recent plays; artist/album/show/film pages with first play, total and a plays-over-time chart;
  top lists by period; search. Must work on a phone.

## Decided
- Owner has Spotify Premium. First host: Unraid.
- Name: Everplayed. Lives in its own private repo; image published publicly to GHCR.

## Next step
- Request the Spotify extended history and export Trakt.
- Build the first version: Plex + Spotify sign-in, pollers, SQLite, `GET /history`, `POST /scrobble`.

## Promote when
It has run on the home server for two weeks without missing a play.
