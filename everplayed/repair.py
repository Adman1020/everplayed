"""One-time fixes to history stored by earlier versions. Each runs once, after saving a copy of the database."""
import json
import logging
import sqlite3
import zlib

from . import db, ingest, streaming

log = logging.getLogger("everplayed")


def _raw(blob):
    return json.loads(zlib.decompress(blob))


def _retitle(con, source, parse, window=0):
    """Read the titles from one service again, and move each play that was understood differently."""
    rows = con.execute(
        "SELECT e.id, e.source_id, e.play_id, e.played_at, e.raw, p.hidden, i.kind, i.title, i.season, i.episode, s.title AS show"
        " FROM events e JOIN plays p ON p.id=e.play_id JOIN items i ON i.id=p.item_id LEFT JOIN shows s ON s.id=i.show_id"
        " WHERE e.source=? ORDER BY e.played_at", (source,)).fetchall()
    raws = [_raw(r["raw"]) for r in rows]
    moved = []
    for row, raw, what in zip(rows, raws, parse([r.get("title") for r in raws]) if rows else [], strict=True):
        if source == "prime":  # drop the address and device details that were kept at first
            raw = {k: v for k, v in raw.items() if k == "title" or k.startswith(("playback start", "seconds viewed", "material"))}
            con.execute("UPDATE events SET raw=? WHERE id=?", (zlib.compress(json.dumps(raw, ensure_ascii=False).encode()), row["id"]))
        if not what or row["hidden"]:
            continue
        now = (row["kind"], row["show"] or "", row["title"])
        if now == (what["kind"], what.get("show") or "", what["title"]) and (what["kind"] == "movie" or row["season"] is not None):
            continue
        moved.append((row, what | {"played_at": row["played_at"], "source_id": row["source_id"], "raw": raw, "window": window}))
    for row, _ in moved:
        con.execute("DELETE FROM events WHERE id=?", (row["id"],))
        con.execute("DELETE FROM plays WHERE id=? AND NOT EXISTS(SELECT 1 FROM events WHERE play_id=plays.id)", (row["play_id"],))
    for _, report in moved:
        ingest.add(con, source, report)
    return len(moved)


def _join_echoes(con):
    """Films and episodes one service reported twice for a single viewing."""
    joined = 0
    rows = con.execute("SELECT p.id, p.item_id, i.kind, i.title, i.duration_ms FROM plays p JOIN items i ON i.id=p.item_id"
                       " WHERE i.kind<>'track' AND NOT p.hidden ORDER BY p.item_id, p.played_at").fetchall()
    keep = None
    for row in rows:
        if keep and keep["item_id"] == row["item_id"] and con.execute(
                "SELECT 1 FROM events a JOIN events b ON b.source=a.source WHERE a.play_id=? AND b.play_id=?"
                " AND ABS(a.played_at-b.played_at)<=?",
                (keep["id"], row["id"], ingest.echo(row["kind"], row["title"], row["duration_ms"]) or -1)).fetchone():
            con.execute("UPDATE events SET play_id=? WHERE play_id=?", (keep["id"], row["id"]))
            con.execute("DELETE FROM plays WHERE id=?", (row["id"],))
            joined += 1
        else:
            keep = row
    return joined


def _tidy(con):
    """Remove films, episodes and shows that nothing refers to any more."""
    con.execute("DELETE FROM items WHERE kind<>'track' AND NOT EXISTS(SELECT 1 FROM plays WHERE item_id=items.id)")
    con.execute("DELETE FROM shows WHERE NOT EXISTS(SELECT 1 FROM items WHERE show_id=shows.id)")
    con.execute("DELETE FROM ids WHERE kind IN ('movie','episode') AND NOT EXISTS(SELECT 1 FROM items WHERE id=ids.ref)")
    con.execute("DELETE FROM ids WHERE kind='show' AND NOT EXISTS(SELECT 1 FROM shows WHERE id=ids.ref)")
    con.execute("DELETE FROM art WHERE kind='movie' AND NOT EXISTS(SELECT 1 FROM items WHERE id=CAST(art.key AS INTEGER))")
    con.execute("DELETE FROM art WHERE kind='show' AND NOT EXISTS(SELECT 1 FROM shows WHERE id=CAST(art.key AS INTEGER))")


def titles_and_echoes(con):
    moved = _retitle(con, "prime", streaming.prime_titles)
    _tidy(con)  # so the wrong names aren't mistaken for shows below
    known = {r[0] for r in con.execute("SELECT key FROM shows")}
    for source in ("netflix", "netflix-list"):
        moved += _retitle(con, source, lambda titles: streaming.netflix_titles(titles, known), 26 * 3600)
    joined = _join_echoes(con)
    _tidy(con)
    return f"{moved} Netflix and Prime Video plays were put under the right show, and {joined} double-counted viewings were joined."


REPAIRS = {"titles-and-echoes": titles_and_echoes}


def run():
    done = db.get("repairs", [])
    for name, fix in REPAIRS.items():
        if name in done:
            continue
        with db.read() as con:
            used = con.execute("SELECT 1 FROM plays LIMIT 1").fetchone()
            if used:
                folder = db.DATA_DIR / "backups"
                folder.mkdir(parents=True, exist_ok=True)
                copy = folder / f"before-{name}.db"
                out = sqlite3.connect(copy)
                con.backup(out)
                out.close()
                copy.chmod(0o600)
        if used:
            with db.write() as con:
                said = fix(con)
            db.note("repair", "info", said)
            log.info("repair: %s", said)
        done = [*done, name]
        db.put("repairs", done)
