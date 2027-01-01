"""Imports from other services: uploaded export files, or straight from their APIs.

Files are recognised by what's inside them, not by name, because the services rename things.
"""
import csv
import io
import json
import re
import threading
import time
import zipfile
from datetime import datetime, timezone

import httpx

from . import __version__, db, ingest, streaming
from .poller import describe

AGENT = {"User-Agent": f"Everplayed/{__version__}"}
MAX_MEMBER = 1 << 30
job = {"running": False}
_job_lock = threading.Lock()


def start(place, name, work, total=None, then=None):
    """Run one import at a time in the background. `work` yields (source, reports, skipped).

    `place` is the card on the Settings page it was started from, where its progress and result are shown.
    """
    with _job_lock:
        if job.get("running"):
            raise ValueError("An import is already running.")
        job.clear()
        job.update(running=True, place=place, name=name, total=total, read=0, new=0, merged=0, known=0, skipped=0, notes=[], error=None)

    def go():
        try:
            for source, reports, skipped in work():
                job["skipped"] += skipped
                # In slices, so progress shows. Oldest first across the slices too.
                reports.sort(key=lambda r: r.get("played_at") or 0)
                for i in range(0, len(reports), 2000):
                    for k, n in ingest.add_many(source, reports[i:i + 2000]).items():
                        job[k] += n
                    job["read"] += len(reports[i:i + 2000])
                job["read"] += skipped
            if then:
                then()
            if not job["read"]:
                job["error"] = "Nothing to import was found."
            else:
                db.note("import", "info", f"{name}: {job['new']} new plays, {job['merged']} matched to plays you "
                        f"already had, {job['known']} imported before, {job['skipped']} skipped.")
        except Exception as e:
            job["error"] = describe(e)
            db.note("import", "error", f"{name}: {job['error']}")
        finally:
            db.put("last_imports", (db.get("last_imports") or {}) | {place: dict(job, running=False, at=int(time.time()))})
            job["running"] = False

    threading.Thread(target=go, daemon=True, name="import").start()


def _epoch(text):
    d = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    return int((d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp())


# ---------- files ----------

def spotify_row(r):
    """Spotify export row to report; None if it wasn't a real listen (under 30 seconds, or a podcast)."""
    if "ts" in r:  # extended history: ts is when playback stopped
        ms, title, artist = r.get("ms_played") or 0, r.get("master_metadata_track_name"), \
            r.get("master_metadata_album_artist_name")
        end, uri = _epoch(r["ts"]), r.get("spotify_track_uri") or ""
        source, album = "spotify-export", r.get("master_metadata_album_album_name")
        # Private details that have no use here.
        r = {k: v for k, v in r.items() if k not in ("ip_addr", "ip_addr_decrypted", "user_agent_decrypted", "username")}
    else:  # one-year account data
        ms, title, artist, end = r.get("msPlayed") or 0, r.get("trackName"), r.get("artistName"), _epoch(r["endTime"])
        source, album, uri = "spotify-export-year", None, ""
    if ms < 30000 or not title or not artist:
        return None
    start = end - ms // 1000
    # Songs played without a connection can be logged much later. Spotify then also says when it really started.
    offline = r.get("offline") and r.get("offline_timestamp") or 0
    offline = int(offline / 1000 if offline > 10**11 else offline)
    if start - 60 * 86400 < offline < start:
        start = offline
    return source, {"kind": "track", "title": title, "artist": artist, "album": album, "played_at": start,
                    "source_id": f"{end}|{uri or artist + '|' + title}|{ms}",
                    "ids": {"spotify": uri.rsplit(":", 1)[-1]} if uri else {}, "raw": r}


FINISHED = ("trackdone", "fwdbtn", "backbtn")  # Spotify's reasons for stopping that end a listen for good


def spotify_history(rows):
    """(reports, skipped) from a file of extended history, with each listen seen alongside those around it.

    Spotify adds a row each time playback stops, giving when it stopped and how long was heard. So a pause hides when a
    song began, closing the app splits one listen into several rows, and songs heard offline can all carry one late time.
    """
    rows = sorted((r for r in rows if isinstance(r, dict) and r.get("ts")), key=lambda r: r["ts"])
    longest, together, heard, before = {}, {}, [], None
    song = began = unfinished = None
    for r in rows:
        end, got = _epoch(r["ts"]), spotify_row(r)
        start = end - (r.get("ms_played") or 0) // 1000
        if not (unfinished and song and song == r.get("spotify_track_uri")):
            # After a gap it was probably next in the queue, then paused. So it began when the song before it ended.
            began = before if before and 60 < start - before < 86400 else start
        song, unfinished = r.get("spotify_track_uri"), r.get("reason_end") not in FINISHED
        if got:
            heard.append((end, began, r, got[1]))
            longest[song] = max(longest.get(song, 0), r["ms_played"])
            together[end] = together.get(end, 0) + 1
        before = end
    last = None
    for end, began, r, report in heard:
        start, ms, song = end - r["ms_played"] // 1000, r["ms_played"], r.get("spotify_track_uri")
        if report["played_at"] < start:
            pass  # played offline, and Spotify knew when
        elif together[end] >= 3:
            report["span"] = (start - 86400, end)
        elif 60 < start - began < 86400:
            report["span"] = (began - 30, began + 30)
        if last and song and last["song"] == song and together[end] < 3 and -5 <= start - last["end"] < 600 \
                and last["why"] not in FINISHED and last["ms"] + ms <= longest[song] * 1.03 + 3000:
            report["part_of"] = last["id"]
            last |= {"end": end, "ms": last["ms"] + ms, "why": r.get("reason_end")}
        else:
            last = {"song": song, "end": end, "ms": ms, "why": r.get("reason_end"), "id": report["source_id"]}
    return [report for *_, report in heard], len(rows) - len(heard)


def trakt_row(r):
    kind = r.get("type")
    if kind not in ("movie", "episode") or not r.get("watched_at"):
        return None
    thing = r[kind]
    out = {"kind": kind, "title": thing.get("title") or (f"Episode {thing.get('number')}" if kind == "episode" else None),
           "played_at": _epoch(r["watched_at"]), "source_id": str(r["id"]), "ids": _ids(thing), "raw": r}
    if kind == "movie":
        out["year"] = thing.get("year")
    else:
        show = r["show"]
        out |= {"show": show.get("title"), "show_year": show.get("year"), "show_ids": _ids(show),
                "season": thing.get("season"), "episode": thing.get("number")}
    return "trakt", out


def _ids(thing):
    return {k: v for k, v in (thing.get("ids") or {}).items() if k in ("imdb", "tmdb", "tvdb", "trakt", "simkl")}


def listenbrainz_row(r):
    m = r.get("track_metadata") or {}
    if not r.get("listened_at") or not m.get("track_name") or not m.get("artist_name"):
        return None
    info = m.get("additional_info") or {}
    ms = info.get("duration_ms") or (int(info["duration"]) * 1000 if str(info.get("duration") or "").isdigit() else None)
    # ListenBrainz gathers plays from several places, so it can hold the same one twice. Naming the original sender
    # lets those be matched with each other like any two services.
    sender = info.get("submission_client") or info.get("music_service_name") or info.get("music_service") or ""
    sender = re.sub(r"[^a-z]+", " ", str(sender).lower()).strip()
    return "listenbrainz" + (f":{sender}" if sender else ""), {
        "kind": "track", "title": m["track_name"], "artist": m["artist_name"], "album": m.get("release_name"),
        "played_at": int(r["listened_at"]), "source_id": f"{r['listened_at']}|{m['artist_name']}|{m['track_name']}",
        "duration_ms": ms, "raw": r}


def recognise(row):
    if not isinstance(row, dict):
        return None
    if "ts" in row and "ms_played" in row or "endTime" in row and "msPlayed" in row:
        return spotify_row
    if "watched_at" in row and "id" in row and row.get("type") in ("movie", "episode") and row["type"] in row:
        return trakt_row
    if "listened_at" in row and "track_metadata" in row:
        return listenbrainz_row


_COLUMNS = {"artist": ("artist", "artist name", "artist_name"), "title": ("track", "title", "track name", "track_name", "song"),
            "album": ("album", "album name", "album_name"),
            "date": ("uts", "timestamp", "date", "utc_time", "date/time", "datetime", "played_at", "time")}


def _csv_date(text):
    text = text.strip()
    if text.isdigit():
        n = int(text)
        return n // 1000 if n > 10**11 else n
    for f in ("%d %b %Y %H:%M", "%d %b %Y, %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return int(datetime.strptime(text, f).replace(tzinfo=timezone.utc).timestamp())
        except ValueError:
            pass
    try:
        return _epoch(text)
    except ValueError:
        return 0


def lastfm_csv(text):
    """The CSV layouts made by the common Last.fm exporters, with or without a header row."""
    first = text.split("\n", 1)[0]
    rows = csv.reader(io.StringIO(text), delimiter=max(",;\t", key=first.count))
    head = [re.sub(r"#.*", "", c).strip().lower().lstrip("\ufeff") for c in next(rows, [])]
    where = {f: next((head.index(n) for n in names if n in head), None) for f, names in _COLUMNS.items()}
    if where["artist"] is None or where["title"] is None or where["date"] is None:
        if len(head) != 4 or not _csv_date(head[3].title()):
            raise ValueError("This CSV needs artist, track and date columns.")
        where = {"artist": 0, "album": 1, "title": 2, "date": 3}
        rows = csv.reader(io.StringIO(text.lstrip("\ufeff")), delimiter=max(",;\t", key=first.count))
    out, skipped = [], 0
    for row in rows:
        if not row:
            continue
        try:
            v = {f: row[i].strip() if i is not None else None for f, i in where.items()}
        except IndexError:
            skipped += 1
            continue
        at = _csv_date(v["date"])
        if not at:
            skipped += 1  # "now playing" rows have no date
            continue
        out.append({"kind": "track", "title": v["title"], "artist": v["artist"], "album": v["album"], "played_at": at,
                    "source_id": f"{at}|{ingest.norm(v['artist'])}|{ingest.norm(v['title'])}", "raw": {"row": row}})
    # Some exporters round to the minute. Keep those apart, so they are matched by time and not stored twice.
    exact = any(r["played_at"] % 60 for r in out)
    return "lastfm-csv" if exact else "lastfm-csv-minutes", out, skipped


def _day_or_time(text):
    """(Unix seconds, whether only the day is known). A day on its own becomes noon, local time."""
    text = text.strip()
    try:
        return int(datetime.strptime(text, "%Y-%m-%d").replace(hour=12).timestamp()), True
    except ValueError:
        return _csv_date(text), False


def _whole(text):
    """A whole number, or None. Spreadsheets like to turn 3 into 3.0."""
    try:
        return int(float(text))
    except (ValueError, OverflowError):
        return None


def plays_csv(text):
    """A list of plays with a type on each row: made by hand, or by Everplayed. None if it isn't one."""
    lines = text.lstrip("\ufeff")
    first = lines.split("\n", 1)[0]
    rows = csv.reader(io.StringIO(lines), delimiter=max(",;\t", key=first.count))
    head = [c.strip().lower() for c in next(rows, [])]
    kind = next((c for c in ("type", "kind") if c in head), None)
    date = next((c for c in ("played_at", "watched_at", "date") if c in head), None)
    if not kind or not date or "title" not in head:
        return None
    groups, skipped = {}, 0
    for row in rows:
        if not any(c.strip() for c in row):
            continue
        v = {k: c.strip() for k, c in zip(head, row, strict=False) if c.strip()}
        # "unknown", or "before" and a date, for something seen at a time nobody knows.
        said = v.get(date, "").lower()
        undated = said == "unknown" or said.startswith("before ")
        at, day = (int(time.time()), False) if said == "unknown" else _day_or_time(v.get(date, "")[7 if undated else 0:])
        season, episode = _whole(v.get("season", "")), _whole(v.get("episode", ""))
        what = {"film": "movie"}.get(v.get(kind, "").lower(), v.get(kind, "").lower())
        report = {"kind": what, "title": v.get("title") or (f"Episode {episode}" if what == "episode" and episode is not None else None),
                  "played_at": at, "artist": v.get("artist"), "album": v.get("album"), "show": v.get("show"), "season": season,
                  "episode": episode, "year": _whole(v.get("year", "")), "ids": {k: v.get(k) for k in ("imdb", "tmdb", "tvdb")},
                  "show_ids": {k: v.get("show_" + k) for k in ("imdb", "tmdb", "tvdb")}, "raw": v,
                  "source_id": "|".join(str(x) for x in (v.get(date), what, ingest.norm(v.get("show") or v.get("artist")), season, episode,
                                                         ingest.norm(v.get("title"))))}
        if undated:
            report["undated"] = True
        elif day:
            report["window"] = 26 * 3600  # the day given and the real time can fall either side of midnight
        if ingest.problem(report):
            skipped += 1
            continue
        # Lists gathered from several places can hold one play twice. Naming where each row came from lets those be matched.
        origin = re.sub(r"[^a-z0-9]+", "-", (v.get("source") or "").lower()).strip("-")
        groups.setdefault("csv" + (f":{origin}" if origin else ""), []).append(report)
    return [(source, reports, 0) for source, reports in groups.items()] + [("none", [], skipped)]


def _json_rows(data):
    text = data.decode("utf-8-sig")
    try:
        whole = json.loads(text)
        return whole if isinstance(whole, list) else [whole]
    except ValueError:  # one object per line
        return [json.loads(line) for line in text.splitlines() if line.strip()]


def known_shows():
    with db.read() as con:
        return {r[0] for r in con.execute("SELECT DISTINCT s.key FROM shows s JOIN items i ON i.show_id=s.id JOIN live p ON p.item_id=i.id")}


def _streaming_csv(text, profile):
    lines = text.splitlines()
    # Some exports put a note or blank lines above the column names.
    for skip in range(min(5, len(lines))):
        head = [c.strip().lower() for c in next(csv.reader([lines[skip]]), [])]
        read = streaming.recognise(head)
        if read:
            blank = sum(streaming.nameless(row[head.index("title")]) for row in csv.reader(lines[skip + 1:]) if len(row) == len(head))
            if blank:
                job["notes"].append(f"{blank} entries were left out because Netflix no longer gives the show's name, "
                                    "only something like “: Episode 1”.")
            rows = [dict(zip(head, row, strict=False)) for row in csv.reader(io.StringIO("\n".join(lines[skip + 1:]))) if len(row) == len(head)]
            return read(rows, profile, known_shows()) if rows else ("none", [], 0)


def parse(name, data, profile=None):
    """Yield (source, reports, skipped) from one file."""
    if name.lower().endswith(".csv"):
        text = data.decode("utf-8-sig", "replace")
        if (listed := plays_csv(text)) is not None:
            yield from listed
            return
        yield _streaming_csv(text, profile) or lastfm_csv(text)
        return
    rows = _json_rows(data)
    if rows and isinstance(rows[0], dict) and {"dateWatched", "episodeTitle"} <= set(rows[0]):
        yield streaming.prime_json(rows)
        return
    convert = next(filter(None, map(recognise, rows)), None)
    if convert is spotify_row and "ts" in next(filter(recognise, rows)):
        reports, skipped = spotify_history(rows)
        yield "spotify-export", reports, 0
        yield "none", [], skipped + sum(1 for r in rows if not isinstance(r, dict) or not r.get("ts"))
    elif convert:
        yield from _grouped(rows, convert)


def _grouped(rows, convert):
    groups, skipped = {}, 0
    for row in rows:
        got = convert(row)
        if got:
            groups.setdefault(got[0], []).append(got[1])
        else:
            skipped += 1
    for source, reports in groups.items():
        yield source, reports, 0
    yield "none", [], skipped


def from_file(path, name, profile=None):
    def work():
        if zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as z:
                if (z.NameToInfo.get("manifest.json") and b'"everplayed-backup"' in z.read("manifest.json")):
                    raise ValueError("This is an Everplayed backup. Use Restore, under Backups.")
                for info in sorted(z.infolist(), key=lambda i: i.filename):
                    low = info.filename.lower()
                    if info.is_dir() or not low.endswith((".json", ".jsonl", ".csv")) or info.file_size > MAX_MEMBER:
                        continue
                    try:
                        yield from parse(info.filename, z.read(info), profile)
                    except (ValueError, KeyError, TypeError) as e:
                        # Exports carry plenty of other files (profile, ratings); only mention ones that look like history.
                        if any(w in low for w in ("histor", "listen", "scrobble", "endsong", "viewing")) and "search" not in low:
                            job["notes"].append(f"Couldn't read {info.filename}: {e}")
        else:
            with open(path, "rb") as f:
                yield from parse(name, f.read(), profile)

    def cleanup():
        try:
            yield from work()
        finally:
            path.unlink(missing_ok=True)
    start("file", name, cleanup)


# ---------- straight from the service ----------

def _get(http, url, **kw):
    """GET with patience for rate limits and brief outages."""
    for attempt in range(6):
        try:
            r = http.get(url, **kw)
            if r.status_code != 429 and r.status_code < 500:
                return r
        except httpx.TransportError:
            if attempt == 5:
                raise
            r = None
        after = r.headers.get("retry-after", "") if r is not None else ""
        time.sleep(min(int(after) if after.isdigit() else 2 ** attempt, 60))
    r.raise_for_status()
    return r


def from_listenbrainz(user):
    """Check the username, remember it, then import. Returns how many listens there are."""
    if not re.fullmatch(r"[^/?#]+", user):
        raise ValueError("Enter your ListenBrainz username.")
    with httpx.Client(timeout=30, headers=AGENT) as http:
        r = http.get(f"https://api.listenbrainz.org/1/user/{user}/listen-count")
    if r.status_code == 404:
        raise ValueError(f"ListenBrainz has no user called {user}. Check the spelling.")
    r.raise_for_status()
    total = r.json()["payload"]["count"]

    def work():
        before = None
        with httpx.Client(timeout=60, headers=AGENT) as http:
            while True:
                r = _get(http, f"https://api.listenbrainz.org/1/user/{user}/listens",
                         params={"count": 1000} | ({"max_ts": before} if before else {}))
                r.raise_for_status()
                listens = r.json()["payload"]["listens"]
                if not listens:
                    return
                yield from _grouped(listens, listenbrainz_row)
                before = listens[-1]["listened_at"]

    def then():
        db.put("listenbrainz", {"user": user})  # everything is in, so from here only new ones are needed
    start("lb", f"ListenBrainz ({user})", work, total, then)
    db.put("listenbrainz_user", user)
    return total


def from_lastfm(user, key):
    def work():
        page, pages = 1, 1
        # A fixed end point keeps the pages still while new scrobbles arrive.
        until = int(time.time())
        with httpx.Client(timeout=60, headers=AGENT) as http:
            while page <= pages:
                r = _get(http, "https://ws.audioscrobbler.com/2.0/", params={
                    "method": "user.getrecenttracks", "user": user, "api_key": key, "format": "json",
                    "limit": 200, "page": page, "to": until})
                body = r.json()
                if "error" in body:
                    raise ValueError(f"Last.fm said: {body.get('message')} If your key can't read history without Pro, "
                                     "upload a CSV instead.")
                found = body["recenttracks"]
                pages = int(found["@attr"]["totalPages"])
                job["total"] = int(found["@attr"].get("total") or 0) or None
                tracks = found.get("track") or []
                tracks = tracks if isinstance(tracks, list) else [tracks]
                out = []
                for t in tracks:
                    if not t.get("date"):
                        continue
                    artist = t["artist"].get("#text") or t["artist"].get("name")
                    at = int(t["date"]["uts"])
                    out.append({"kind": "track", "title": t["name"], "artist": artist,
                                "album": (t.get("album") or {}).get("#text"), "played_at": at,
                                "source_id": f"{at}|{ingest.norm(artist)}|{ingest.norm(t['name'])}", "raw": t})
                yield "lastfm", out, 0
                page += 1
                time.sleep(0.25)
    start("fm", f"Last.fm ({user})", work)


SIMKL = "https://api.simkl.com"


def _simkl(cid):
    return {"client_id": cid, "app-name": "everplayed", "app-version": __version__}


def simkl_begin(cid):
    with httpx.Client(timeout=30, headers=AGENT) as http:
        r = http.post(f"{SIMKL}/oauth2/device", params=_simkl(cid), data={"client_id": cid, "scope": "media:read"})
    if r.status_code != 200:
        raise ValueError("Simkl didn't accept that client ID.")
    d = r.json()
    db.put("simkl_pending", {"client_id": cid, "device_code": d["device_code"]})
    return {"url": d.get("verification_uri_complete") or d["verification_uri"], "code": d["user_code"]}


def simkl_check():
    """True once approved; the import then starts."""
    p = db.get("simkl_pending")
    if not p:
        return False
    with httpx.Client(timeout=30, headers=AGENT) as http:
        r = http.post(f"{SIMKL}/oauth2/token", params=_simkl(p["client_id"]), data={
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code", "client_id": p["client_id"],
            "device_code": p["device_code"]})
    body = r.json()
    if r.status_code == 400 and body.get("error") in ("authorization_pending", "slow_down"):
        return False
    db.put("simkl_pending", None)
    if r.status_code != 200:
        raise ValueError("That Simkl sign-in has expired. Start it again.")
    start("simkl", "Simkl", lambda: _simkl_work(p["client_id"], body))
    return True


def simkl_keep(cid, token, old=None):
    """Store a sign-in. Simkl's last a week and are renewed for as long as they're used."""
    cfg = (old or {}) | {"client_id": cid, "access_token": token["access_token"],
                         "expires": int(time.time()) + int(token.get("expires_in") or 604800)}
    if token.get("refresh_token"):
        cfg["refresh_token"] = token["refresh_token"]
    if cfg.get("activities"):
        db.put("simkl", cfg)
    return cfg


def simkl_activities(http, cid):
    r = _get(http, f"{SIMKL}/sync/activities", params=_simkl(cid))
    r.raise_for_status()
    return r.json()


def simkl_pull(http, cid, since=None):
    for kind in ("movies", "shows", "anime"):
        # "original" gives only real dates; "yes" would invent some for shows marked watched in one go.
        r = _get(http, f"{SIMKL}/sync/all-items/{kind}", params=_simkl(cid) | {
            "extended": "full", "episode_watched_at": "yes", "include_all_episodes": "original",
            "episode_tvdb_id": "yes"} | ({"date_from": since} if since else {}))
        r.raise_for_status()
        yield "simkl", list(simkl_reports(r.json() or {})), 0


def simkl_reports(data):
    for entry in (data.get("movies") or []):
        m = entry.get("movie") or {}
        at = entry.get("last_watched_at") or entry.get("last_watched")
        if at and entry.get("status") == "completed":
            yield {"kind": "movie", "title": m.get("title"), "year": m.get("year"), "played_at": _epoch(at),
                   "source_id": f"movie|{m['ids'].get('simkl')}|{at}", "ids": _ids(m), "raw": entry}
    for entry in (data.get("shows") or []) + (data.get("anime") or []):
        s = entry.get("show") or entry.get("movie") or {}
        for season in entry.get("seasons") or []:
            for ep in season.get("episodes") or []:
                at = ep.get("watched_at")
                if at:
                    yield {"kind": "episode", "title": ep.get("title") or f"Episode {ep['number']}",
                           "show": s.get("title"), "show_year": s.get("year"), "show_ids": _ids(s),
                           "season": season["number"], "episode": ep["number"], "played_at": _epoch(at),
                           "ids": {"tvdb": (ep.get("ids") or {}).get("tvdb_id") or (ep.get("ids") or {}).get("tvdb")},
                           "source_id": f"ep|{s['ids'].get('simkl')}|{season['number']}|{ep['number']}|{at}",
                           "raw": {"show": s, "season": season["number"], "episode": ep}}


def _simkl_work(cid, token):
    with httpx.Client(timeout=120, headers=AGENT | {"Authorization": f"Bearer {token['access_token']}"}) as http:
        # Asked first, so anything that changes during the import is picked up by the next check.
        seen = simkl_activities(http, cid)
        yield from simkl_pull(http, cid)
    if token.get("refresh_token"):
        simkl_keep(cid, token, {"activities": seen})
        db.put("status_simkl", {"ok_at": int(time.time()), "error": None})
