"""Turns reports of plays from any source into one clean history.

A "report" is a dict:
  kind       track | movie | episode
  title      track, movie or episode title
  played_at  Unix seconds (when it started, if the source knows)
  source_id  stable ID within the source, so re-importing never duplicates
  artist, album                         (tracks)
  show, season, episode, show_ids       (episodes)
  year, duration_ms, image, show_image, ids, raw   (optional)
  undated    True if it was watched at some unknown time, no later than played_at
  span       (since, until): when a track may really have started, if the source only knows when it was last resumed
  part_of    source_id of an earlier report from the same source, when this is the rest of that same listen
"""
import difflib
import json
import re
import time
import unicodedata
import zlib

from . import db

# How far apart two services may put the same play and still be counted once. Services disagree about whether a
# play's time is its start or its end, and films are often ticked off hours later.
WINDOW = {"track": 10 * 60, "movie": 12 * 3600, "episode": 12 * 3600}
# Two reports this close from one service can't be two plays, so the service has a duplicate of its own.
# Films and episodes get longer, because Trakt and Plex can report one viewing at the start or a pause, and again at the end.
ECHO = {"track": 25, "movie": 90 * 60, "episode": 90 * 60}
# Songs reported this close together by two services are one play, even if the services name the song differently.
MOMENT = 10
UNKNOWN = "Unknown episode"  # stands for a different one each time

_NOISE = re.compile(
    r"\s*[\(\[](?:feat|ft|featuring|with)\b\.?[^\)\]]*[\)\]]"
    r"|\s+(?:feat|ft|featuring)\.?\s.*$"
    r"|\s*[\(\[](?:\d{4}\s+)?(?:digital\s+)?remaster(?:ed)?(?:\s+\d{4})?(?:\s+version)?[\)\]]"
    r"|\s+-\s+(?:\d{4}\s+)?(?:digital\s+)?remaster(?:ed)?(?:\s+\d{4})?(?:\s+version)?$", re.I)


def norm(text) -> str:
    raw = (text or "").strip().casefold()
    flat = "".join(c for c in unicodedata.normalize("NFKD", raw) if not unicodedata.combining(c))
    flat = re.sub(r"[^\w]+", " ", flat.replace("&", " and ").replace("'", "").replace("\u2019", "")).strip()
    return flat or raw  # "!!!" is a real band


def norm_title(text) -> str:
    return norm(_NOISE.sub("", text or "") or text)


def norm_artist(text) -> str:
    return norm(re.sub(r"\s+[\(\[]?(?:feat|ft|featuring)\b\.?\s.*$", "", text or "", flags=re.I) or text)


def norm_show(text) -> str:
    return norm(re.sub(r"\s*\(\d{4}\)\s*$", "", text or ""))


def clean_ids(ids) -> dict:
    return {p: str(v) for p, v in (ids or {}).items() if v not in (None, "", 0, "0")}


def _by_ids(con, kind, ids):
    for provider, value in ids.items():
        row = con.execute("SELECT ref FROM ids WHERE kind=? AND provider=? AND value=?",
                          (kind, provider, value)).fetchone()
        if row:
            return row[0]


def _save_ids(con, kind, ref, ids):
    con.executemany("INSERT OR IGNORE INTO ids VALUES(?,?,?,?)", [(kind, p, v, ref) for p, v in ids.items()])


def _show(con, r):
    ids = clean_ids(r.get("show_ids"))
    key = norm_show(r["show"])
    found = _by_ids(con, "show", ids)
    if not found:
        row = con.execute("SELECT id FROM shows WHERE key=?", (key,)).fetchone()
        found = row and row[0]
    if not found:
        found = con.execute("INSERT INTO shows(key,title,year,image) VALUES(?,?,?,?)",
                            (key, r["show"], r.get("show_year"), r.get("show_image"))).lastrowid
    elif r.get("show_image"):
        con.execute("UPDATE shows SET image=? WHERE id=? AND image IS NULL", (r["show_image"], found))
    _save_ids(con, "show", found, ids)
    return found


def _same_title(con, r, show_id, key):
    """Match an episode known only by its title, as Netflix gives them, with the same one known by its number."""
    name, numbered = norm(r["title"]), r.get("season") is not None and r.get("episode") is not None
    if name == norm(UNKNOWN) or re.fullmatch(r"episode \d+", name):
        return None
    same = [i for i in con.execute("SELECT id, title, season, episode FROM items WHERE kind='episode' AND show_id=?"
                                   f" AND episode IS {'' if numbered else 'NOT '}NULL", (show_id,))
            if norm(i["title"]) == name and (None in (i["season"], r.get("season")) or i["season"] == r["season"])]
    if len(same) != 1:
        return None
    if numbered:
        con.execute("UPDATE items SET key=?, season=?, episode=? WHERE id=?", (key, r["season"], r["episode"], same[0]["id"]))
    return same[0]["id"]


def _find_item(con, r):
    """(item id or None, everything needed to create it)."""
    kind, ids = r["kind"], clean_ids(r.get("ids"))
    artist_key = show_id = None
    if kind == "track":
        artist_key = norm_artist(r["artist"])
        key = f"{artist_key}|{norm_title(r['title'])}"
    elif kind == "episode":
        show_id = _show(con, r)
        if r.get("season") is not None and r.get("episode") is not None:
            key = f"{show_id}|{int(r['season'])}|{int(r['episode'])}"
        else:
            key = f"{show_id}|{norm(r['title'])}"
    else:
        key = f"{norm(r['title'])}|{r.get('year') or ''}"

    # Track IDs differ per release of the same song, so names decide there.
    found = _by_ids(con, kind, ids) if kind != "track" else None
    if not found:
        row = con.execute("SELECT id FROM items WHERE kind=? AND key=?", (kind, key)).fetchone()
        found = row and row[0]
    if not found and kind == "episode":
        found = _same_title(con, r, show_id, key)
    if not found and kind == "movie" and not r.get("year"):
        rows = con.execute("SELECT id FROM items WHERE kind='movie' AND key GLOB ? LIMIT 2",
                           (re.sub(r"([*?\[])", r"[\1]", norm(r["title"])) + "|*",)).fetchall()
        found = rows[0][0] if len(rows) == 1 else None
    return found, (key, artist_key, show_id)


def _new_item(con, r, key, artist_key, show_id):
    return con.execute(
        "INSERT INTO items(kind,key,title,artist,artist_key,show_id,season,episode,year,duration_ms,image)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (r["kind"], key, r["title"], r.get("artist"), artist_key, show_id, r.get("season"), r.get("episode"),
         r.get("year"), r.get("duration_ms"), r.get("image"))).lastrowid


def _starts(a, b):
    """One name is the other plus more words: "queen" and "queen david bowie"."""
    return a == b or a.startswith(b + " ") or b.startswith(a + " ")


def _alike(r, key, show_id, other):
    """Different spellings of what is probably the same thing, given that it was played at the same time."""
    if r["kind"] == "track":
        artist, title = key.rsplit("|", 1)
        artist2, title2 = other["key"].rsplit("|", 1)
        return title == title2 and _starts(artist, artist2) or artist == artist2 and _starts(title, title2)
    if r["kind"] == "movie":
        years = r.get("year"), other["year"]
        return norm(r["title"]) == norm(other["title"]) and (None in years or abs(years[0] - years[1]) <= 1)
    # The same show numbered differently, as happens with anime and specials.
    return show_id == other["show_id"] and norm(r["title"]) == norm(other["title"]) \
        and not re.fullmatch(r"episode \d+", norm(r["title"]))


def _core(title):
    """A song's name without "(feat. ...)", "- Radio Edit" and the like."""
    return norm(re.sub(r"\s*[\(\[].*?[\)\]]|\s+-\s.*$", "", _NOISE.sub("", title))) or norm(title)


def _same_song(a, b):
    """Close enough to be one song under two names, given that both started at the same moment."""
    return difflib.SequenceMatcher(None, _core(a), _core(b)).ratio() > 0.8


def echo(kind, title, ms):
    """How close two reports from one service have to be to describe one play."""
    if kind == "track" or not ms:
        return 0 if title == UNKNOWN else ECHO[kind]
    return 0 if title == UNKNOWN else min(ECHO[kind], max(20 * 60, ms // 500))  # twice its length, for short ones


def problem(r):
    """Why a report can't be stored, or None."""
    if r.get("kind") not in WINDOW:
        return "kind must be track, movie or episode"
    if not str(r.get("title") or "").strip():
        return "title is required"
    if r["kind"] == "track" and not str(r.get("artist") or "").strip():
        return "artist is required for a track"
    if r["kind"] == "episode" and not str(r.get("show") or "").strip():
        return "show is required for an episode"
    at = r.get("played_at")
    # Services use dates around 1970 to mean "don't know when".
    if not isinstance(at, int) or at < 315532800:
        return "no usable play date"
    if at > time.time() + 86400:
        return "played_at is in the future"
    if r.get("undated") and r["kind"] == "track":
        return "a track needs a date"


def _match(con, source, r, item, key, show_id):
    """The stored play this report describes, or None. Returns (play id, item id)."""
    at, kind = r["played_at"], r["kind"]
    ms = r.get("duration_ms") or 0
    if item:
        ms = max(ms, con.execute("SELECT duration_ms FROM items WHERE id=?", (item,)).fetchone()[0] or 0)
    # Start of one report against end of the other is a whole track apart.
    window = max(WINDOW[kind], r.get("window") or 0, min(ms // 1000, 6 * 3600) + 120)

    # CROSS JOIN and the + signs make SQLite start from the few plays around this time; it guesses badly here.
    # Each source accounts for a play once, so plays this source already reported are taken. That keeps a song on
    # repeat as separate plays. Taking the earliest free one pairs repeats in order, which leaves the fewest over.
    # Distances count from any report of the play, so three services needn't all agree with the first.
    near = """ NOT p.undated AND EXISTS(SELECT 1 FROM events e WHERE e.play_id=p.id AND e.played_at BETWEEN :low AND :high)
      AND NOT EXISTS(SELECT 1 FROM events e WHERE e.play_id=p.id AND e.source=:source)"""
    args = {"item": item, "kind": kind, "source": source, "low": at - window, "high": at + window,
            "low2": at - 2 * window, "high2": at + 2 * window, "echo": echo(kind, r["title"], ms), "at": at}
    if item:
        row = con.execute("SELECT p.id FROM plays p CROSS JOIN events e ON e.play_id=p.id WHERE p.item_id=:item"
                          " AND NOT p.undated AND p.played_at BETWEEN :low2 AND :high2 AND +e.source=:source AND ABS(e.played_at-:at)<=:echo LIMIT 1", args).fetchone()
        row = row or con.execute(f"SELECT p.id FROM plays p WHERE p.item_id=:item AND p.played_at BETWEEN :low2 AND :high2"
                                 f" AND {near} ORDER BY p.played_at LIMIT 1", args).fetchone()
        if row:
            return row[0], item
        # A song paused and finished later: one service gives the start, the other only when it was resumed.
        since, until = r.get("span") or (None, None)
        row = kind == "track" and con.execute(
            "SELECT p.id, p.source, p.played_at FROM plays p WHERE p.item_id=:item AND EXISTS(SELECT 1 FROM events e WHERE e.play_id=p.id"
            " AND (e.played_at BETWEEN :since AND :until OR :at BETWEEN e.since AND e.until))"
            " AND NOT EXISTS(SELECT 1 FROM events e WHERE e.play_id=p.id AND e.source=:source) ORDER BY p.played_at DESC LIMIT 1",
            args | {"since": since, "until": until}).fetchone()
        if row:
            if at < row["played_at"] and not since:
                con.execute("UPDATE plays SET played_at=? WHERE id=?", (at, row["id"]))
            return row["id"], item
    for other in con.execute(f"SELECT p.id AS play, i.* FROM plays p CROSS JOIN items i ON i.id=p.item_id WHERE +i.kind=:kind"
                             f" AND p.played_at BETWEEN :low2 AND :high2 AND {near} ORDER BY p.played_at", args):
        if other["id"] != item and _alike(r, key, show_id, other):
            return other["play"], other["id"]
    if kind == "track":
        for other in con.execute("SELECT p.id AS play, i.id, i.title FROM plays p CROSS JOIN items i ON i.id=p.item_id WHERE +i.kind='track'"
                                 " AND p.played_at BETWEEN :low2 AND :high2 AND EXISTS(SELECT 1 FROM events e WHERE e.play_id=p.id"
                                 " AND ABS(e.played_at-:at)<=:moment) AND NOT EXISTS(SELECT 1 FROM events e WHERE e.play_id=p.id"
                                 " AND e.source=:source) ORDER BY ABS(p.played_at-:at)", args | {"moment": MOMENT}):
            if _same_song(r["title"], other["title"]):
                return other["play"], other["id"]
    return None, item


def _seen(con, item, by):
    """A play that already shows this was watched by then, so a mark without a date adds nothing."""
    row = item and con.execute("SELECT id FROM plays WHERE item_id=? AND (undated OR played_at<=?) ORDER BY hidden, undated, played_at LIMIT 1",
                               (item, by + WINDOW["movie"])).fetchone()
    return row[0] if row else None


def _give_date(con, source, r, item):
    """Use this report to date a play of the same thing whose date wasn't known. Returns the play, or None."""
    at, slack = r["played_at"], max(WINDOW[r["kind"]], r.get("window") or 0)
    row = item and con.execute("SELECT id FROM plays WHERE item_id=? AND undated AND played_at>=? ORDER BY hidden, played_at LIMIT 1",
                               (item, at - slack)).fetchone()
    if not row:
        return None
    # The same mark passed on by another service knows no more than the first did.
    if not con.execute("SELECT 1 FROM events WHERE play_id=? AND ABS(played_at-?)<=?", (row[0], at, slack)).fetchone():
        con.execute("UPDATE plays SET undated=0, played_at=?, source=? WHERE id=?", (at, source, row[0]))
    return row[0]


def forget_dates(con, plays, bulk=True):
    """Turn plays into "watched, date unknown". Returns (how many were, how many only repeated a play with a real date).

    In bulk, those that repeat one are removed, since a mark made later doesn't mean it was watched again.
    """
    changed = repeats = 0
    for play in plays:
        row = con.execute("SELECT p.item_id, p.played_at FROM live p JOIN items i ON i.id=p.item_id"
                          " WHERE p.id=? AND NOT p.undated AND i.kind<>'track'", (play,)).fetchone()
        if not row:
            continue
        if bulk and con.execute("SELECT 1 FROM live WHERE item_id=? AND id<>? AND (undated OR played_at<=?)", (row[0], play, row[1])).fetchone():
            con.execute("UPDATE plays SET hidden=1 WHERE id=?", (play,))
            repeats += 1
        else:
            con.execute("UPDATE plays SET undated=1 WHERE id=?", (play,))
            changed += 1
    return changed, repeats


def add(con, source, r) -> str:
    """Store one report. Returns 'new', 'merged' (that play was already there) or 'known' (this very report was)."""
    if con.execute("SELECT 1 FROM events WHERE source=? AND source_id=?", (source, r["source_id"])).fetchone():
        return "known"
    found, (key, artist_key, show_id) = _find_item(con, r)
    if r.get("undated"):
        play, item = _seen(con, found, r["played_at"]), found
    elif r.get("part_of") and (row := con.execute("SELECT p.id, p.item_id FROM events e JOIN plays p ON p.id=e.play_id WHERE e.source=?"
                                                  " AND e.source_id=?", (source, r["part_of"])).fetchone()):
        play, item = row
    else:
        play, item = _match(con, source, r, found, key, show_id)
        if play is None and r["kind"] != "track":
            play = _give_date(con, source, r, item)
    matched = play is not None
    if not item:
        item = _new_item(con, r, key, artist_key, show_id)
    elif r.get("image") or r.get("duration_ms"):
        con.execute("UPDATE items SET image=COALESCE(image,?), duration_ms=COALESCE(duration_ms,?) WHERE id=?",
                    (r.get("image"), r.get("duration_ms"), item))
    _save_ids(con, r["kind"], item, clean_ids(r.get("ids")))
    at, album = r["played_at"], r.get("album") or None
    if matched:
        con.execute("UPDATE plays SET album=COALESCE(album,?) WHERE id=?", (album, play))
    else:
        play = con.execute("INSERT INTO plays(item_id,played_at,album,source,undated) VALUES(?,?,?,?,?)",
                           (item, at, album, source, int(bool(r.get("undated"))))).lastrowid
    raw = zlib.compress(json.dumps(r.get("raw") or {}, ensure_ascii=False).encode())
    con.execute("INSERT INTO events(source,source_id,play_id,played_at,received_at,raw,since,until) VALUES(?,?,?,?,?,?,?,?)",
                (source, r["source_id"], play, at, int(time.time()), raw, *(r.get("span") or (None, None))))
    return "merged" if matched else "new"


def add_many(source, reports, progress=None, batch=500) -> dict:
    counts = {"new": 0, "merged": 0, "known": 0, "skipped": 0}
    # Oldest first, so repeats of a song pair up in order across services.
    reports = sorted(reports, key=lambda r: r.get("played_at") or 0)
    for start in range(0, len(reports), batch):
        with db.write() as con:
            for r in reports[start:start + batch]:
                counts["skipped" if problem(r) else add(con, source, r)] += 1
        if progress:
            progress(min(start + batch, len(reports)), len(reports))
    return counts
