"""SQLite storage. One file, one writer at a time, readable with any SQLite tool."""
import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

DATA_DIR = Path(os.environ.get("EVERPLAYED_DATA", "./data"))
WRITE_LOCK = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS shows(
  id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, title TEXT NOT NULL, year INTEGER, image TEXT);
CREATE TABLE IF NOT EXISTS items(
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL CHECK(kind IN ('track','movie','episode')),
  key TEXT NOT NULL,
  title TEXT NOT NULL,
  artist TEXT, artist_key TEXT,
  show_id INTEGER REFERENCES shows(id), season INTEGER, episode INTEGER,
  year INTEGER, duration_ms INTEGER, image TEXT,
  UNIQUE(kind, key));
CREATE INDEX IF NOT EXISTS items_artist ON items(artist_key);
CREATE INDEX IF NOT EXISTS items_show ON items(show_id);
-- External IDs. kind is track/movie/episode/show, ref is items.id or shows.id.
CREATE TABLE IF NOT EXISTS ids(
  kind TEXT NOT NULL, provider TEXT NOT NULL, value TEXT NOT NULL, ref INTEGER NOT NULL,
  PRIMARY KEY(kind, provider, value)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ids_ref ON ids(kind, ref);
-- One row per real-world play.
CREATE TABLE IF NOT EXISTS plays(
  id INTEGER PRIMARY KEY, item_id INTEGER NOT NULL REFERENCES items(id),
  played_at INTEGER NOT NULL, album TEXT, source TEXT NOT NULL,
  hidden INTEGER NOT NULL DEFAULT 0,   -- removed by the owner; kept so no other source brings it back
  undated INTEGER NOT NULL DEFAULT 0); -- seen, but nobody knows when: played_at is only the latest it can have been
CREATE VIEW IF NOT EXISTS live AS SELECT * FROM plays WHERE NOT hidden;
CREATE INDEX IF NOT EXISTS plays_time ON plays(played_at);
CREATE INDEX IF NOT EXISTS plays_item ON plays(item_id, played_at);
-- Every report of a play, exactly as received (zlib JSON). Several events can back one play.
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY, source TEXT NOT NULL, source_id TEXT NOT NULL,
  play_id INTEGER REFERENCES plays(id), played_at INTEGER NOT NULL,
  received_at INTEGER NOT NULL, raw BLOB,
  since INTEGER, until INTEGER,       -- when it may really have started, if played_at could be far too late
  UNIQUE(source, source_id));
CREATE INDEX IF NOT EXISTS events_play ON events(play_id);
-- Pictures found by artwork.py. file is NULL when none was found; key is an artist, "artist|album", or a show's or film's id.
CREATE TABLE IF NOT EXISTS art(
  kind TEXT NOT NULL, key TEXT NOT NULL, file TEXT, credit TEXT, page TEXT, checked INTEGER NOT NULL,
  PRIMARY KEY(kind, key)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS sessions(token_hash TEXT PRIMARY KEY, expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS tokens(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE,
  created INTEGER NOT NULL, last_used INTEGER);
CREATE TABLE IF NOT EXISTS log(
  id INTEGER PRIMARY KEY, at INTEGER NOT NULL, source TEXT NOT NULL, level TEXT NOT NULL, message TEXT NOT NULL);
"""

_ready = set()


def path() -> Path:
    return DATA_DIR / "everplayed.db"


def _upgrade(con):
    """Bring an older database up to date. Each step runs once."""
    if con.execute("PRAGMA user_version").fetchone()[0] < 2:
        # The first Netflix imports recorded episodes of shows with no name as films called ": Episode 1".
        con.execute("BEGIN IMMEDIATE")
        con.execute("UPDATE plays SET hidden=1 WHERE item_id IN (SELECT id FROM items WHERE kind='movie' AND ltrim(title) LIKE ':%')"
                    " AND NOT EXISTS(SELECT 1 FROM events e WHERE e.play_id=plays.id AND e.source NOT LIKE 'netflix%')")
        con.execute("PRAGMA user_version=2")
        con.execute("COMMIT")
    if con.execute("PRAGMA user_version").fetchone()[0] < 3:
        con.execute("BEGIN IMMEDIATE")
        if "undated" not in {r["name"] for r in con.execute("PRAGMA table_info(plays)")}:
            con.execute("ALTER TABLE plays ADD COLUMN undated INTEGER NOT NULL DEFAULT 0")
        con.execute("PRAGMA user_version=3")
        con.execute("COMMIT")
    if con.execute("PRAGMA user_version").fetchone()[0] < 4:
        con.execute("BEGIN IMMEDIATE")
        have = {r["name"] for r in con.execute("PRAGMA table_info(events)")}
        for column in {"since", "until"} - have:
            con.execute(f"ALTER TABLE events ADD COLUMN {column} INTEGER")
        con.execute("PRAGMA user_version=4")
        con.execute("COMMIT")


def connect() -> sqlite3.Connection:
    p = path()
    first = str(p) not in _ready
    if first:
        p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(p, timeout=30, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA synchronous=NORMAL")
    if first:
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(SCHEMA)
        _upgrade(con)
        os.chmod(p, 0o600)  # holds Spotify and Plex sign-ins
        _ready.add(str(p))
    return con


@contextmanager
def read():
    con = connect()
    try:
        yield con
    finally:
        con.close()


@contextmanager
def write():
    with WRITE_LOCK:
        con = connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            yield con
            con.execute("COMMIT")
        except BaseException:
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise
        finally:
            con.close()


def get(key, default=None):
    with read() as con:
        row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def put(key, value):
    with write() as con:
        if value is None:
            con.execute("DELETE FROM settings WHERE key=?", (key,))
        else:
            con.execute("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (key, json.dumps(value)))


def note(source, level, message):
    with write() as con:
        con.execute("INSERT INTO log(at,source,level,message) VALUES(?,?,?,?)",
                    (int(time.time()), source, level, message))
        con.execute("DELETE FROM log WHERE id <= (SELECT MAX(id) FROM log) - 500")


def backup(keep=14) -> Path:
    """Consistent copy of the live database into <data>/backups."""
    folder = DATA_DIR / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"everplayed-{time.strftime('%Y-%m-%d')}.db"
    tmp = target.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    with read() as con:
        out = sqlite3.connect(tmp)
        try:
            con.backup(out)
        finally:
            out.close()
    os.chmod(tmp, 0o600)
    tmp.replace(target)
    for old in sorted(folder.glob("everplayed-*.db"))[:-keep]:
        old.unlink()
    return target
