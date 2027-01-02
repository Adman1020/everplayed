<div align="center">

<img src="everplayed/static/icon.svg" width="76" height="76" alt="">

# Everplayed

**Your full listening and watching history, on your own server.**

Sign in to Spotify, Plex, Jellyfin or Emby once. Everything you play is recorded from then on.

[![build](https://github.com/Adman1020/everplayed/actions/workflows/build.yml/badge.svg)](https://github.com/Adman1020/everplayed/actions/workflows/build.yml)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/artist-dark.png">
  <img src="docs/artist-light.png" width="820" alt="An artist page: 1,817 listens, first and last listen, a chart of plays per month over five years, and top tracks and albums">
</picture>

</div>

Services that track what you play keep moving history and API access behind a subscription. Everplayed keeps yours in
one file on your own machine, with an open API, so that can't happen to it.

- **Records by itself.** Music from Spotify, and music, films and TV from Plex, Jellyfin and Emby. Nothing to install
  in any of them, no Plex Pass, and you don't need to own the server.
- **Brings your past with you.** Imports from Spotify, Last.fm, ListenBrainz, Trakt, Simkl, Netflix and Prime Video.
- **Counts each play once**, even when several services report it.
- **Shows it clearly.** Look up any year or month. Every artist, album, track, film and show has its own page, with plays over time.
- **Finds the patterns.** An Insights page with your busiest days, streaks, favourites over the years, when you listen and
  what you played on this day.
- **Tells you if it breaks.** A message by ntfy, Pushover, Telegram, Discord, Slack, Gotify or webhook when a connection stops working.
- **Works with other apps.** Read your history or send plays through the API. It also accepts ListenBrainz scrobblers.
- **Yours to take away.** Nightly backups, to your own cloud storage too, in open formats that explain themselves.

<div align="center">
<img src="docs/history.png" width="290" alt="History on a phone: films, episodes and tracks listed by day">
&nbsp;&nbsp;
<img src="docs/top.png" width="290" alt="Most played artists on a phone, with a bar and a count for each">
<br><br>
<img src="docs/insights.png" width="620" alt="Insights: plays in every month since 2019, records such as the longest streak, and a grid of plays by weekday and hour">
<br><sub>Screenshots use sample data.</sub>
</div>

> [!NOTE]
> Everplayed is new. Keep your accounts elsewhere until you've seen it record reliably for you, and please
> [open an issue](https://github.com/Adman1020/everplayed/issues) if something isn't right.

## Install

You need Docker on a machine that stays on (amd64).

**Docker Compose**

```yaml
services:
  everplayed:
    image: ghcr.io/adman1020/everplayed:latest
    container_name: everplayed
    restart: unless-stopped
    ports:
      - "8484:8484"
    volumes:
      - ./everplayed:/data
    environment:
      TZ: Europe/London   # your time zone
      PUID: 1000          # the user and group that should own the data folder
      PGID: 1000
```

**Unraid:** install the **Compose Manager Plus** plugin, add a stack, and paste in
[`docker-compose.yml`](docker-compose.yml), which already has Unraid's paths and user.

Then open `http://<your server>:8484`, choose a password, and go to **Settings**.

> [!IMPORTANT]
> Keep Everplayed on your home network, or put it behind a reverse proxy with https if you open it to the internet.

## Install as an app

Everplayed can be installed on your phone or computer, with its own icon and window. On Android, open it in Chrome and go
to **Settings > Install as an app**.

Browsers only allow this from an **https** address, so `http://<your server>:8484` isn't enough. (Chrome will still add a
shortcut from there, which opens as a normal tab.) Two common ways to get https:

- **Tailscale:** keeps it private to your own devices. With Tailscale running on the server and
  [HTTPS certificates](https://tailscale.com/kb/1153/enabling-https) turned on, run `tailscale serve --bg 8484`, then
  open the address it prints on a phone that also has Tailscale.
- **A reverse proxy** you already run, such as Nginx Proxy Manager, SWAG or a Cloudflare Tunnel, pointed at port 8484.

Set `PUBLIC_URL` to the https address too. Spotify sign-in then no longer needs its copy and paste step, but add the new
redirect URI that Everplayed shows to your Spotify app first.

## Connect your accounts

### Plex

Choose **Sign in to Plex**. What happens next depends on whether you own the server.

**You own it.** Everplayed reads the server's own play log, and the first check brings in everything it remembers.

If your server isn't found, choose **Connect by address instead** and enter its home network address, such as
`http://192.168.1.10:32400`. This doesn't depend on plex.tv, and it tells you what's wrong if it can't connect.

**You don't own it,** or you also watch on other people's servers. There are two ways to record your own plays, and you
can use both. A play found by both counts once.

| | Your Plex account's watch history | A server shared with you |
|---|---|---|
| Records | Films and TV, on any server | Music, films and TV on that server |
| Plays from before today | Yes, as far back as Plex kept them | Only the latest play of each item |
| Needs | "Sync My Watch State and Ratings" turned on in your Plex account settings | The server to be reachable |
| Limits | Uses an undocumented part of Plex, which could change | If you play something twice between two checks, it counts once |

Account history starts by itself if you don't own a server. Turn on shared servers under **Settings > Plex**.

### Jellyfin and Emby

Enter the server's address, your username and your password. Any user can do this for their own plays. The password is
used once to sign in and isn't saved. You can connect one of each.

These servers remember only the latest play of each item, so that's what you get from before today. After that, every
play is recorded, unless you finish the same thing twice between two checks. Some versions count a song as played as
soon as it starts.

### Spotify

Spotify requires you to use your own developer app. It's free to make, but needs a Premium account.

1. In the [Spotify developer dashboard](https://developer.spotify.com/dashboard), create an app. Choose **Web API** and
   add the redirect URI shown in Everplayed's settings.
2. Paste the app's **Client ID** into Everplayed and sign in.
3. Spotify sends you to a page that won't load. That's expected: copy its address and paste it into Everplayed.

Step 3 is needed because Spotify doesn't allow plain home network addresses. If you use https and set `PUBLIC_URL`,
you can skip it.

### Alerts

Under **Settings > Alerts**, choose ntfy, Pushover, Telegram, Discord, Slack, Gotify, or a webhook such as
Home Assistant's. You're told when a connection
has failed for 30 minutes, when it recovers, and before your Spotify sign-in runs out.

Everplayed can't tell you that it's switched off itself. For that, point a monitor such as Uptime Kuma at
`http://<your server>:8484/health`.

## Bring in your history

Import in any order, as often as you like. Importing again adds only what's new.

| From | How |
|---|---|
| **Spotify** | Request your *Extended streaming history* from Spotify's account privacy page, then upload the ZIP. It can take up to 30 days to arrive. |
| **Last.fm** | Enter your username and API key, or upload a CSV from an export tool. Last.fm may refuse keys without a Pro subscription. |
| **ListenBrainz** | Enter your username, or upload an export. New listens are then checked for every 15 minutes. |
| **Trakt** | Upload the ZIP from Trakt's *Settings > Data > Export*. |
| **Simkl** | Create an app in Simkl's developer settings, then enter its client ID. It's then checked once a day, which is the most Simkl allows. |
| **Netflix** | Upload the CSV from *Download all* on your [viewing activity](https://www.netflix.com/viewingactivity) page. That only has dates. For exact times, request a copy of your information from Netflix and upload that. |
| **Prime Video** | Request your Prime Video data from Amazon and upload the ZIP, or use the file made by [this browser script](https://github.com/caret-collective/watch-history-exporter-for-amazon-prime-video). |
| **Your own list** | Upload a CSV, described below. |

Netflix and Prime Video have no way for apps to connect, so repeat those imports to stay up to date. Their files don't say
what you finished: films need 10 minutes in total and episodes a few, and sittings close together count as one play. If a
file covers several profiles, you're asked which is yours. Netflix blanks the names of some shows it no longer has, and those are left out.

**Your own list** suits anything else, such as cinema trips or an old Plex or Tautulli database. Make a CSV with one play per
row and these column names:

| Column | |
|---|---|
| `date` | Needed. `2020-07-13` if you only know the day, or `2020-07-13T20:15:00Z`. Times are UTC unless they say otherwise. If you don't know when, use `unknown`, or `before 2020-07-13`. |
| `type` | Needed. `movie`, `episode` or `track`. |
| `title` | Needed, except for an episode with a number. |
| `show`, `season`, `episode` | For episodes. `show` is needed. |
| `artist`, `album` | For tracks. `artist` is needed. |
| `year`, `imdb`, `tmdb`, `tvdb`, `show_imdb`, `show_tmdb`, `show_tvdb` | Optional. They help match the play with other services. |
| `source` | Optional. Where the row came from. If your list has one play from two places, naming both lets them be counted once. |

### Watched, date unknown

Marking a whole season as watched in Trakt or Plex gives every episode the same date, which crowds one day and skews that
year. **Settings > Dates that look wrong** finds these. Films and episodes with an unknown date count in your all-time totals
and rankings, but not in any day, month or year. If a service later gives the real date, it's filled in.

## Pictures

Everplayed uses the pictures Spotify and Plex send with your plays. For anything still missing, such as imported history,
it looks in this order and keeps a small copy on your server:

| | Sources |
|---|---|
| **Artists** | Your Plex library, then Wikimedia Commons |
| **Albums** | Your Plex library, then the Cover Art Archive |
| **TV** | Your Plex library, then TVmaze, then Plex |
| **Films** | Your Plex library, then Plex (needs a Plex sign-in) |

None of them needs an extra account. They see the names being looked up and your IP address, but never when you played
anything. The most played come first, and a large library can take a day or more. Turn it off under **Settings > Pictures**.

## Backups

**On your server:** a copy of the database is made every night in the `backups` folder, and the last 14 are kept.

**In the cloud:** go to **Settings > Backups** and set up Google Drive, OneDrive (personal accounts) or Dropbox. You use your own
connection, by following the steps shown there, so your backups don't depend on anyone else. For Google Drive it's a
[short script](everplayed/google/Code.gs) that runs in your own Google account; for the others, a free app you register. A full
backup is then sent every night. The last 7 days are kept, and one from each of the last 6 months. Everplayed can only see the files it puts
there, and you're alerted if backups stop. iCloud isn't offered because Apple has no way for apps like this to use it.

**What's in a cloud backup:** one ZIP that needs nothing from Everplayed to be useful. It has your plays as a CSV for any
spreadsheet, every original report as JSON, the whole history as a SQLite database, and a
[guide to all of it](everplayed/BACKUP-README.md). Passwords and sign-ins are left out. You can also download one at any time.

**To restore,** install a new Everplayed, go to **Settings > Backups > Restore** and choose the ZIP. Then connect your
services again.

## Good to know

- **Spotify only shares your last 50 tracks.** If Everplayed is off for longer than that, plays are missed. Importing
  your extended streaming history fills the gap. Plex has no such limit, so it catches up by itself.
- **Spotify ends every sign-in after 180 days.** You're reminded 14, 3 and 1 days before.
- **Spotify doesn't share podcasts**, so they aren't recorded.
- **Two services, one play.** The same song on two different services within about 10 minutes counts once. For a film or
  episode it's 12 hours. Songs on repeat always count each time. A film or episode reported twice
  by one service within about 90 minutes (less for short ones) counts once, because that's usually a pause.
- **Spotify's history and pauses.** Spotify's export only says when a song stopped, so a song you paused and finished
  later looks like a second play. Everplayed works out when it began from the song before it. It also joins one listen
  that was split in pieces, and uses the real time for songs played offline. A few unclear ones can still count twice.

<details>
<summary><strong>How plays are matched</strong></summary>

Every report from every service is kept exactly as it arrived. A report is matched to a play you already have when:

- it's the same thing, by IMDb, TMDB or TVDB ID, or by name (ignoring accents, "feat." and "Remastered"),
- it was at about the same time, and
- that service hasn't already reported that play.

If you remove a play, it stays removed, whichever service mentions it next.
</details>

## API

Create a token under **Settings > Other apps** and send it as `Authorization: Bearer <token>`. Give each app its own
token, so plays from different apps can be matched. The full reference is at `/docs` on your server.

| Request | What it does |
|---|---|
| `GET /api/history` | Plays, newest first. Filter with `type`, `from`, `to`, `artist` or `q`; add `ids=true` for IMDb, TMDB and TVDB IDs |
| `GET /api/top/{by}` | Most played `artist`, `album`, `track`, `movie` or `show` |
| `GET /api/timeline` | Plays per day, month or year |
| `GET /api/totals` | Counts, first play and last play |
| `GET /api/insights` | What the Insights page shows, for a `type` of `music`, `tv` or `movie`, with `from` and `to` |
| `GET /api/search?q=` | Search |
| `GET /api/status` | Whether each connection is working |
| `GET /api/export` | Everything, as JSON or CSV |
| `POST /api/scrobble` | Record a play, or a list of them |

```sh
curl http://localhost:8484/api/scrobble \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"kind": "movie", "title": "Heat", "year": 1995, "ids": {"tmdb": 949}}'
```

**ListenBrainz scrobblers:** in any app that lets you set a ListenBrainz server, use `http://<your server>:8484` and a token.

**Webhook alerts** receive JSON with `title`, `message` and `event` (`down`, `up`, `renew`, `warning` or `test`).

## Settings

Set these as environment variables.

| Name | Default | |
|---|---|---|
| `TZ` | UTC | Time zone for days and charts |
| `PUID`, `PGID` | 99, 100 | Who owns the data folder |
| `PUBLIC_URL` | | Your https address, if you have one |
| `SPOTIFY_MINUTES`, `PLEX_MINUTES`, `JELLYFIN_MINUTES` | 5 | Minutes between checks |

**Updating:** `docker compose pull`, then `docker compose up -d`. The version at the bottom of Settings should match the
latest commit here.

**Going back to a nightly copy on the server:** stop Everplayed, delete `everplayed.db-wal` and `everplayed.db-shm` if they're
there, and copy a file from `backups` over `everplayed.db`. Unlike the ZIP backups, these hold your sign-ins, so keep them
private.

## Development

Python (FastAPI and SQLite) and plain JavaScript, with no build step.

```sh
pip install -r requirements.txt -r requirements-dev.txt
uvicorn everplayed.main:app --port 8484 --reload   # data goes in ./data
python -m pytest
```

## Licence and privacy

[MIT](LICENSE). Nothing you record is sent to the people who make Everplayed: see [Privacy](PRIVACY.md).

---

<sub>Not affiliated with or endorsed by Spotify, Plex, Jellyfin, Emby, Netflix, Amazon, Last.fm, ListenBrainz, Trakt, Simkl, MusicBrainz, Wikimedia or TVmaze.</sub>
