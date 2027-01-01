# Everplayed backup

This is a complete copy of a listening and watching history, made by Everplayed (https://github.com/Adman1020/everplayed).
You don't need Everplayed to use it. Everything is in open formats: CSV, JSON and SQLite, all in UTF-8.

It holds no passwords, sign-ins or API tokens. It does show what was played and when, so treat it as private.

## What's inside

| File | What it is |
|---|---|
| `plays.csv` | **Start here.** One row per play, newest first. Opens in any spreadsheet. |
| `removed-plays.csv` | Plays the owner chose to hide, in the same layout. |
| `reports.jsonl` | Everything each service said about each play, as it was received. One JSON object per line. |
| `everplayed.db` | The same history as a SQLite database, for restoring into Everplayed or running queries. |
| `schema.sql` | The layout of that database. |
| `manifest.json` | When this was made, how many plays it has, and a SHA-256 checksum of every other file. |

Pictures aren't included. Everplayed finds them again.

## plays.csv

| Column | Meaning |
|---|---|
| `play_id` | Number of this play. Matches `play_id` in `reports.jsonl` and `plays.id` in the database. |
| `played_at` | When it was played, in UTC, such as `2026-01-31T20:15:00Z`. Services differ on whether that's the start or the end. `before` and a time means it was watched by then, but nobody knows when. |
| `played_at_unix` | The same time as seconds since 1970. Blank if the date isn't known. |
| `type` | `track`, `movie` or `episode`. |
| `title` | Name of the track, film or episode. |
| `artist`, `album` | For tracks. |
| `show`, `season`, `episode` | For episodes. The numbers are blank if no service gave them. |
| `year` | Release year of a film, if known. |
| `duration_seconds` | Full length of the item, if known. Not how long it was played for. |
| `imdb`, `tmdb`, `tvdb` | The film's or episode's ID in those databases. Use these to match it in other apps. |
| `show_imdb`, `show_tmdb`, `show_tvdb` | The show's IDs. |
| `other_ids` | Any other IDs, as `name:value`, separated by spaces. |
| `reported_by` | Every service that reported this play, separated by spaces. |

A play reported by several services is one row here, and several lines in `reports.jsonl`.

## reports.jsonl

| Field | Meaning |
|---|---|
| `play_id` | The play this report belongs to. |
| `source` | The service, such as `spotify`, `trakt` or `listenbrainz:...`. |
| `source_id` | The service's own ID for the play, or one made from its details. |
| `played_at_unix`, `received_at_unix` | When the service said it was played, and when Everplayed received it. |
| `report` | The service's data, in its own layout. |

## everplayed.db

Open it with any SQLite tool, such as DB Browser for SQLite.

- `plays`: one row per play. `hidden` is 1 for removed plays. The `live` view leaves those out. `played_at` is seconds since 1970, UTC. Where `undated` is 1, it's only the latest it can have been.
- `items`: each track, film and episode. `plays.item_id` points here.
- `shows`: TV shows. `items.show_id` points here.
- `ids`: IDs in other databases. `ref` is an `items.id`, or a `shows.id` where `kind` is `show`.
- `events`: the reports. `raw` is JSON compressed with zlib. `reports.jsonl` has the same thing uncompressed. `since` and `until` are filled in when the song may have begun much earlier than `played_at`.

For example, the ten most played artists:

```sql
SELECT i.artist, COUNT(*) AS plays FROM live p JOIN items i ON i.id = p.item_id
WHERE i.kind = 'track' GROUP BY i.artist_key ORDER BY plays DESC LIMIT 10;
```

## Restoring into Everplayed

Install Everplayed, then go to Settings > Backups > Restore and choose this ZIP file. It has to be a new, empty Everplayed.
Then connect your services again, because sign-ins aren't in the backup.
