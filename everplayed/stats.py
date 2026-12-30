"""Everything that reads the history."""
import time
from datetime import datetime, timedelta

from . import artwork
from .ingest import norm_artist

SELECT = """SELECT p.id, p.played_at, p.undated, p.album, p.source, i.id AS item_id, i.kind, i.title, i.artist, i.artist_key, i.season, i.episode,
  i.year, i.duration_ms, i.show_id, s.title AS show, COALESCE(i.image, s.image) AS image
  FROM live p JOIN items i ON i.id=p.item_id LEFT JOIN shows s ON s.id=i.show_id"""
KINDS = {"music": "track", "track": "track", "movie": "movie", "tv": "episode", "episode": "episode"}


def when(text, end=False):
    """Unix seconds from a Unix time or a date (local; an end date covers that whole day)."""
    if text in (None, ""):
        return None
    if str(text).isdigit():
        return int(text)
    d = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    if end and len(str(text)) == 10:
        d += timedelta(days=1)
    return int(d.timestamp())


def _where(kind=None, start=None, end=None, artist=None, album=None, show_id=None, item_id=None, q=None):
    cond, args = ["1=1"], []

    def add(sql, *values):
        cond.append(sql)
        args.extend(values)
    if kind:
        if kind not in KINDS:
            raise ValueError("type must be music, movie or tv")
        add("i.kind=?", KINDS[kind])
    if start or end:  # a play with no date can't be said to fall in a period
        add("NOT p.undated")
    if start:
        add("p.played_at>=?", start)
    if end:
        add("p.played_at<?", end)
    if artist:
        add("i.artist_key=?", norm_artist(artist))
    if album:
        add("p.album=?", album)
    if show_id:
        add("i.show_id=?", show_id)
    if item_id:
        add("i.id=?", item_id)
    for word in (q or "").split():
        like = "%" + word.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_") + "%"
        add(r"(i.title LIKE ? ESCAPE '\' OR i.artist LIKE ? ESCAPE '\' OR s.title LIKE ? ESCAPE '\' OR p.album LIKE ? ESCAPE '\')",
            like, like, like, like)
    return " WHERE " + " AND ".join(cond), args


def picture(row, con=None):
    """Point `image` at something the page can show: the service's own picture, or one that was found."""
    image, artist_key = row.pop("image", None), row.pop("artist_key", None)
    if not image and con:
        kind = row["kind"]
        got = artwork.saved(con, "album", artwork.album_key(artist_key, row["album"])) if kind == "track" and row["album"] \
            else artwork.saved(con, "show", row["show_id"]) if kind == "episode" else artwork.saved(con, "movie", row["item_id"])
        row["image"], row["image_credit"] = got or (None, None)
        return row
    row["image"] = (f"/api/image/{row['item_id']}" if row.get("item_id") else f"/api/image/show/{row['show_id']}") \
        if image and not image.startswith("https://") else image
    return row


def history(con, limit=50, before=None, ids=False, undated=False, **f):
    """Newest first. `before` is the cursor "played_at:id" from the previous page.

    With `undated`, only what was watched on an unknown date instead, by name, and the cursor counts rows.
    """
    where, args = _where(**f)
    if undated:
        where += " AND p.undated"
        order, args = "COALESCE(s.key, i.key), i.season, i.episode, p.id LIMIT ? OFFSET ?", args + [limit + 1, int(before or 0)]
    else:
        where += " AND NOT p.undated"
        if before:
            at, _, pid = str(before).partition(":")
            where += " AND (p.played_at, p.id) < (?, ?)"
            args += [int(at), int(pid or 0)]
        order, args = "p.played_at DESC, p.id DESC LIMIT ?", args + [limit + 1]
    rows = [picture(dict(r), con) for r in con.execute(f"{SELECT}{where} ORDER BY {order}", args)]
    for r in rows:
        r["undated"] = bool(r["undated"])
        if undated:
            r["watched_by"], r["played_at"] = r["played_at"], None
    more, rows = len(rows) > limit, rows[:limit]
    if ids:
        for r in rows:
            r["ids"] = _ids(con, r["kind"], r["item_id"])
            if r["show_id"]:
                r["show_ids"] = _ids(con, "show", r["show_id"])
    after = str(int(before or 0) + limit) if undated else rows and f"{rows[-1]['played_at']}:{rows[-1]['id']}"
    return {"plays": rows, "next": after if more else None}


def _ids(con, kind, ref):
    return {r[0]: r[1] for r in con.execute("SELECT provider, value FROM ids WHERE kind=? AND ref=?", (kind, ref))}


def totals(con, **f):
    where, args = _where(**f)
    return dict(con.execute(
        "SELECT COUNT(*) plays, COUNT(DISTINCT p.item_id) items, MIN(CASE WHEN NOT p.undated THEN p.played_at END) first,"
        " MAX(CASE WHEN NOT p.undated THEN p.played_at END) last, COALESCE(SUM(p.undated),0) undated,"
        " COALESCE(SUM(i.kind='track'),0) music, COALESCE(SUM(i.kind='movie'),0) movie,"
        " COALESCE(SUM(i.kind='episode'),0) tv"
        f" FROM live p JOIN items i ON i.id=p.item_id LEFT JOIN shows s ON s.id=i.show_id{where}", args).fetchone())


GROUPS = {
    "artist": ("track", "i.artist_key", "MIN(i.artist) AS name, i.artist_key"),
    "album": ("track", "i.artist_key, p.album", "p.album AS name, MIN(i.artist) AS artist, i.artist_key"),
    "track": ("track", "i.id", "i.id AS item_id, i.title AS name, i.artist, i.artist_key, MAX(p.album) AS album"),
    "movie": ("movie", "i.id", "i.id AS item_id, i.title AS name, i.year"),
    "show": ("episode", "i.show_id", "i.show_id, s.title AS name"),
}


def top(con, by, limit=20, **f):
    if by not in GROUPS:
        raise ValueError("by must be artist, album, track, movie or show")
    kind, group, cols = GROUPS[by]
    where, args = _where(kind=kind, **f)
    if by == "album":
        where += " AND p.album IS NOT NULL"
    image = "s.image" if by == "show" else "MAX(i.image)"
    rows = con.execute(
        f"SELECT {cols}, {image} AS image, MAX(i.id) AS _any, COUNT(*) AS plays, MAX(CASE WHEN NOT p.undated THEN p.played_at END) AS last"
        " FROM live p JOIN items i ON i.id=p.item_id LEFT JOIN shows s ON s.id=i.show_id"
        f"{where} GROUP BY {group} ORDER BY plays DESC, last DESC LIMIT ?", args + [limit])
    out = []
    for r in map(dict, rows):
        some_item = r.pop("_any")
        key, album = r.pop("artist_key", None), r.pop("album", None) if by == "track" else r["name"]
        # A photo of the artist beats one of their album covers. For the rest, the service's own picture comes first.
        got = artwork.saved(con, "artist", key) if by == "artist" else None
        if not got and not r["image"]:
            got = artwork.any_album(con, key) if by == "artist" else \
                artwork.saved(con, "album", artwork.album_key(key, album)) if by in ("album", "track") and album else \
                artwork.saved(con, by, r.get("item_id") or r.get("show_id")) if by in ("movie", "show") else None
        if got:
            r["image"], r["image_credit"] = got
        elif r["image"] and not r["image"].startswith("https://"):
            if by in ("artist", "album"):  # the picture may belong to another of the group's tracks
                owner = con.execute("SELECT id FROM items WHERE image=? LIMIT 1", (r["image"],)).fetchone()
                r["image"] = f"/api/image/{owner[0] if owner else some_item}"
            else:
                picture(r)
        out.append(r)
    return out


def timeline(con, bucket="auto", **f):
    """Plays per day, month or year, with empty periods filled in so gaps show as gaps."""
    where, args = _where(**f)
    where += " AND NOT p.undated"
    base = f" FROM live p JOIN items i ON i.id=p.item_id LEFT JOIN shows s ON s.id=i.show_id{where}"
    first, last = con.execute(f"SELECT MIN(p.played_at), MAX(p.played_at){base}", args).fetchone()
    if first is None:
        return {"bucket": "month", "points": []}
    first, last = f.get("start") or first, max(last, min(f.get("end") or time.time(), time.time()) - 1)
    days = (last - first) / 86400
    if bucket == "auto":
        bucket = "day" if days <= 62 else "month" if days <= 366 * 6 else "year"
    if bucket not in ("day", "month", "year"):
        raise ValueError("bucket must be auto, day, month or year")
    if bucket == "day" and days > 1500:
        raise ValueError("Choose a shorter period to see single days.")
    fmt = {"day": "%Y-%m-%d", "month": "%Y-%m", "year": "%Y"}[bucket]
    counts = dict(con.execute(
        f"SELECT strftime('{fmt}', p.played_at, 'unixepoch', 'localtime') AS b, COUNT(*){base} GROUP BY b", args).fetchall())
    points, d, stop = [], datetime.fromtimestamp(first).date(), datetime.fromtimestamp(last).date().strftime(fmt)
    d = d.replace(day=1) if bucket != "day" else d
    d = d.replace(month=1) if bucket == "year" else d
    while d.strftime(fmt) <= stop:
        label = d.strftime(fmt)
        points.append({"date": label, "plays": counts.get(label, 0)})
        d = d + timedelta(days=1) if bucket == "day" else (
            d.replace(year=d.year + d.month // 12, month=d.month % 12 + 1) if bucket == "month" else d.replace(year=d.year + 1))
    return {"bucket": bucket, "points": points}


MARKED = 4  # this many films or episodes from one service in one minute were ticked off, not watched


def marked_together(con):
    """Films and episodes that were ticked off as watched all at once, so their dates mean little. Newest first."""
    groups = {}
    for r in con.execute(
            "SELECT p.id, p.played_at, p.source, COALESCE(s.title, i.title) AS name FROM items i JOIN live p ON p.item_id=i.id"
            " LEFT JOIN shows s ON s.id=i.show_id WHERE i.kind IN ('movie','episode') AND NOT p.undated"
            # Noon exactly is how a service that only gives the day is stored.
            " AND strftime('%H:%M:%S', p.played_at, 'unixepoch', 'localtime')<>'12:00:00'"
            # Another service saw it at a time of its own, so it really was watched then.
            " AND NOT EXISTS(SELECT 1 FROM events e WHERE e.play_id=p.id AND e.source<>p.source AND ABS(e.played_at-p.played_at)>1200)"
            " ORDER BY p.played_at DESC"):
        groups.setdefault((r["played_at"] // 60, r["source"]), []).append(r)
    out = []
    for (minute, source), rows in groups.items():
        if len(rows) >= MARKED:
            names = {}
            for r in rows:
                names[r["name"]] = names.get(r["name"], 0) + 1
            out.append({"id": f"{minute}:{source}", "at": minute * 60, "source": source, "plays": len(rows),
                        "names": sorted(names, key=names.get, reverse=True), "play_ids": [r["id"] for r in rows]})
    return out


def search(con, q, limit=8):
    like = "%" + q.strip().replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_") + "%"
    joins = " FROM items i LEFT JOIN live p ON p.item_id=i.id LEFT JOIN shows s ON s.id=i.show_id"
    esc = r" LIKE ? ESCAPE '\'"

    def rows(cols, where, group):
        return [dict(r) for r in con.execute(
            f"SELECT {cols}, COUNT(p.id) AS plays, MAX(CASE WHEN NOT p.undated THEN p.played_at END) AS last{joins} WHERE {where}{esc}"
            f" GROUP BY {group} HAVING plays>0 ORDER BY plays DESC LIMIT ?", (like, limit))]
    return {
        "artists": rows("MIN(i.artist) AS name", "i.artist", "i.artist_key"),
        "albums": rows("p.album AS name, MIN(i.artist) AS artist", "p.album", "i.artist_key, p.album"),
        "tracks": rows("i.id AS item_id, i.title AS name, i.artist", "i.kind='track' AND i.title", "i.id"),
        "shows": rows("s.id AS show_id, s.title AS name", "s.title", "s.id"),
        "movies": rows("i.id AS item_id, i.title AS name, i.year", "i.kind='movie' AND i.title", "i.id"),
        "episodes": rows("i.id AS item_id, i.title AS name, s.title AS show, i.season, i.episode",
                         "i.kind='episode' AND i.title", "i.id")}
