# Everplayed

[Open in Claude Code](https://claude.ai/code?repositories=Adman1020%2Feverplayed&prompt=Read%20README.md%20and%20CLAUDE.md%2C%20then%20suggest%20the%20next%20steps%20for%20this%20project.)

Status: working

Your full listening and watching history, on your own server. Sign in to Spotify and Plex once and everything you play
is recorded from then on. Nothing to add to Plex or Spotify, and nobody who can put your history behind a paywall.

- Music from Spotify and Plex, films and TV from Plex. No Plex Pass needed.
- Imports from Spotify, Trakt, Last.fm, ListenBrainz and Simkl. A play found in several services counts once.
- Pages for every artist, album, show, film and track, with plays over time.
- An API for reading your history and sending plays from other apps.
- A message to your phone if recording stops.
- One SQLite file, backed up nightly. Download everything as CSV or JSON at any time.

## Install on Unraid

1. Install the **Compose Manager Plus** plugin from Community Applications.
2. Add a stack, paste in [`docker-compose.yml`](docker-compose.yml), set `TZ`, and choose **Compose Up**.
3. Open `http://<your server>:8484` and choose a password.

To update: **Compose Pull**, then **Compose Up**. If your appdata share is on a cache drive, using
`/mnt/cache/appdata/everplayed` in the compose file is faster.

Keep it on your home network, or behind a reverse proxy with https if you open it to the internet.

## Connect

**Plex.** Settings > Sign in to Plex. You must own the server. The first check reads everything the server remembers.
If the server isn't found, choose **Connect by address instead** and enter its home network address, such as
`http://192.168.1.10:32400`. That doesn't depend on plex.tv, and says what's wrong if it can't connect. To check by hand,
open `http://<server>:32400/identity`: `claimed="0"` means the server isn't linked to any Plex account.

**Spotify.** Spotify needs you to make your own free app, and its owner needs Premium.
1. In the [developer dashboard](https://developer.spotify.com/dashboard), create an app with Web API and the redirect
   URI shown in Everplayed's settings (`http://127.0.0.1:8484/spotify/callback`).
2. Paste its Client ID into Everplayed and sign in.
3. Spotify sends you to a page that won't load. Copy that page's address into Everplayed. (Spotify doesn't allow plain
   home network addresses. With https and `PUBLIC_URL` set, this step isn't needed.)

**Alerts.** Settings > Alerts sends to ntfy, Discord, or any webhook such as Home Assistant's, which receives
`title`, `message` and `event` (`down`, `up`, `renew`, `warning` or `test`). Everplayed can't tell you that it is itself
switched off, so point Uptime Kuma or similar at `http://<your server>:8484/health` for that.

## Limits to know about

- **Spotify gives only the last 50 tracks**, so more than that during an outage is a gap. Importing your extended
  streaming history fills it. Plex has no such limit: Everplayed catches up from the server's history.
- **Spotify ends every sign-in after 180 days.** You're reminded 14, 3 and 1 days before.
- **Podcasts** aren't shared by Spotify's API.
- If you play the same song on two services within about 10 minutes, it counts as one play. For the same film or
  episode it's 12 hours. Repeats within one service are always counted separately.
- Last.fm may refuse to give history to API keys without Pro. A CSV from an export tool works instead.

## API

Create a token in Settings and send it as `Authorization: Bearer <token>`. Give each app its own token: that's how plays
from different apps are matched. The full reference is at `/docs`.

| | |
|---|---|
| `GET /api/history?type=movie&from=2026-01-01&ids=true` | Plays, newest first, with IMDb, TMDB and TVDB IDs |
| `GET /api/top/artist?from=2026-01-01` | Most played `artist`, `album`, `track`, `movie` or `show` |
| `GET /api/timeline?artist=Radiohead` | Plays per day, month or year |
| `GET /api/totals`, `GET /api/search?q=` | Counts, and search |
| `GET /api/status` | Whether each connection is working |
| `GET /api/export?format=json` | Everything |
| `POST /api/scrobble` | Record a play, or a list of them |

```sh
curl http://tower:8484/api/scrobble -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"kind": "movie", "title": "Heat", "year": 1995, "ids": {"tmdb": 949}, "played_at": 1767225600}'
```

Scrobblers that let you set a ListenBrainz server can use `http://<your server>:8484` with a token.

## How a play is counted once

Every report from every service is kept as it arrived. A report is matched to an existing play when it's the same thing
(by IMDb, TMDB or TVDB ID, or by name ignoring accents, "feat." and "Remastered") at about the same time, and that
service hasn't already reported that play. If you remove a play, it stays removed whichever service mentions it next.

## Next step

- Run it on Unraid with real accounts. Everything so far was tested against stand-ins for the outside services.
- Check how far back the Plex server's history goes.
- Check Spotify's developer terms before feeding Spotify data to AI recommendations.

## Settings (environment)

| Name | Default | |
|---|---|---|
| `TZ` | UTC | Time zone for days and charts |
| `PUBLIC_URL` | | Your https address, if you have one |
| `PUID`, `PGID` | 99, 100 | Who owns the data folder |
| `SPOTIFY_MINUTES`, `PLEX_MINUTES` | 5 | Minutes between checks |
