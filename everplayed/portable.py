"""A complete backup in open formats that explains itself (see BACKUP-README.md), and restoring from one."""
import csv
import hashlib
import io
import json
import os
import re
import sqlite3
import tempfile
import time
import zipfile
import zlib
from pathlib import Path

from . import __version__, db, repair

FORMAT = "everplayed-backup"
NAME = re.compile(r"everplayed-backup-(\d{4}-\d{2})-\d{2}\.zip")
TABLES = ("shows", "items", "ids", "plays", "events")
COLUMNS = ("play_id played_at played_at_unix type title artist album show season episode year duration_seconds imdb tmdb tvdb "
           "show_imdb show_tmdb show_tvdb other_ids reported_by").split()


def name():
    return f"everplayed-backup-{time.strftime('%Y-%m-%d')}.zip"


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def _plays(con, hidden):
    ids = {}
    for r in con.execute("SELECT kind, ref, provider, value FROM ids ORDER BY provider, value"):
        ids.setdefault((r["kind"] == "show", r["ref"]), {}).setdefault(r["provider"], r["value"])
    sources = {}
    for r in con.execute("SELECT DISTINCT play_id, source FROM events ORDER BY play_id, source"):
        sources.setdefault(r["play_id"], []).append(r["source"].replace(" ", "-"))
    yield COLUMNS
    for r in con.execute("SELECT p.id, p.played_at, p.undated, p.album, p.source, i.id AS item, i.kind, i.title, i.artist, i.show_id, i.season,"
                         " i.episode, i.year, i.duration_ms, s.title AS show FROM plays p JOIN items i ON i.id=p.item_id"
                         " LEFT JOIN shows s ON s.id=i.show_id WHERE p.hidden=? ORDER BY p.undated, p.played_at DESC, p.id DESC", (hidden,)):
        own, show = dict(ids.get((False, r["item"]), {})), ids.get((True, r["show_id"]), {}) if r["show_id"] else {}
        main = [own.pop(k, None) for k in ("imdb", "tmdb", "tvdb")]
        by = iso(r["played_at"])
        yield [r["id"], f"before {by}" if r["undated"] else by, None if r["undated"] else r["played_at"], r["kind"], r["title"], r["artist"], r["album"], r["show"], r["season"],
               r["episode"], r["year"], r["duration_ms"] and round(r["duration_ms"] / 1000), *main,
               *(show.get(k) for k in ("imdb", "tmdb", "tvdb")), " ".join(f"{k}:{v}" for k, v in own.items()),
               " ".join(sources.get(r["id"]) or [r["source"]])]


def _reports(con):
    for r in con.execute("SELECT * FROM events ORDER BY played_at DESC, id DESC"):
        yield json.dumps({"play_id": r["play_id"], "source": r["source"], "source_id": r["source_id"], "played_at_unix": r["played_at"],
                          "received_at_unix": r["received_at"], "report": json.loads(zlib.decompress(r["raw"])) if r["raw"] else {}},
                         ensure_ascii=False) + "\n"


class _Member:
    """Writes one file into the ZIP while working out its checksum."""
    def __init__(self, z, name, sums):
        self.file, self.name, self.sums, self.sha = z.open(name, "w", force_zip64=True), name, sums, hashlib.sha256()

    def __enter__(self):
        return self

    def write(self, data):
        self.sha.update(data)
        self.file.write(data)

    def __exit__(self, *_):
        self.file.close()
        self.sums[self.name] = self.sha.hexdigest()


def create(path: Path) -> dict:
    """Write a backup to `path`. Returns its manifest."""
    fd, tmp = tempfile.mkstemp(prefix="backup-", suffix=".db", dir=db.DATA_DIR)
    os.close(fd)
    try:
        con = sqlite3.connect(tmp, isolation_level=None)
        con.row_factory = sqlite3.Row
        with db.read() as live:
            live.backup(con)
        con.execute("PRAGMA journal_mode=DELETE")
        # Sign-ins, passwords and tokens go. VACUUM rewrites the file, so nothing of them is left in unused space.
        for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall():
            if r["name"] not in TABLES:
                con.execute(f'DROP TABLE "{r["name"]}"')
        con.execute("VACUUM")
        sums, one = {}, lambda sql: con.execute(sql).fetchone()[0]
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            with _Member(z, "README.md", sums) as f:
                f.write((Path(__file__).parent / "BACKUP-README.md").read_bytes())
            for file, hidden in (("plays.csv", 0), ("removed-plays.csv", 1)):
                with _Member(z, file, sums) as f:
                    f.write(b"\xef\xbb\xbf")  # so Excel reads accents properly
                    for row in _plays(con, hidden):
                        line = io.StringIO()
                        csv.writer(line, lineterminator="\r\n").writerow(row)
                        f.write(line.getvalue().encode())
            with _Member(z, "reports.jsonl", sums) as f:
                for line in _reports(con):
                    f.write(line.encode())
            with _Member(z, "schema.sql", sums) as f:
                f.write("".join(r[0] + ";\n\n" for r in con.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL")).encode())
            manifest = {"format": FORMAT, "format_version": 1, "made_at": iso(time.time()), "made_by": f"Everplayed {__version__}",
                        "plays": one("SELECT COUNT(*) FROM plays WHERE NOT hidden"), "removed_plays": one("SELECT COUNT(*) FROM plays WHERE hidden"),
                        "reports": one("SELECT COUNT(*) FROM events"),
                        "first_play": iso(one("SELECT COALESCE(MIN(played_at),0) FROM live WHERE NOT undated")),
                        "last_play": iso(one("SELECT COALESCE(MAX(played_at),0) FROM live WHERE NOT undated")), "repairs": db.get("repairs", [])}
            con.close()
            with _Member(z, "everplayed.db", sums) as f, open(tmp, "rb") as source:
                while chunk := source.read(1 << 20):
                    f.write(chunk)
            z.writestr("manifest.json", json.dumps(manifest | {"sha256": sums}, indent=2))
        os.chmod(path, 0o600)
        return manifest
    finally:
        Path(tmp).unlink(missing_ok=True)


def manifest_of(z):
    """The manifest if this ZIP is an Everplayed backup, else None."""
    try:
        got = json.loads(z.read("manifest.json"))
        return got if isinstance(got, dict) and got.get("format") == FORMAT else None
    except (KeyError, ValueError):
        return None


def restore(path: Path) -> dict:
    """Fill an empty Everplayed from a backup. Its settings and sign-ins stay as they are."""
    with db.read() as con:
        if con.execute("SELECT 1 FROM plays LIMIT 1").fetchone():
            raise ValueError("This Everplayed already has history. A backup can only be restored into a new, empty one, so nothing is overwritten.")
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        raise ValueError("That isn't an Everplayed backup. Choose the whole ZIP file.") from None
    fd, tmp = tempfile.mkstemp(prefix="restore-", suffix=".db", dir=db.DATA_DIR)
    try:
        with z, os.fdopen(fd, "wb") as out:
            manifest = manifest_of(z)
            if not manifest or manifest.get("format_version") != 1:
                raise ValueError("That isn't an Everplayed backup, or it's from a newer version.")
            sha = hashlib.sha256()
            with z.open("everplayed.db") as f:
                while chunk := f.read(1 << 20):
                    sha.update(chunk)
                    out.write(chunk)
            if sha.hexdigest() != manifest["sha256"]["everplayed.db"]:
                raise ValueError("This backup is damaged: its checksum doesn't match.")
        with db.WRITE_LOCK:
            con = db.connect()
            try:
                con.execute("ATTACH ? AS old", (tmp,))
                con.execute("BEGIN IMMEDIATE")
                if con.execute("SELECT 1 FROM main.plays LIMIT 1").fetchone():
                    raise ValueError("Something was recorded in the meantime. Nothing was changed.")
                for t in reversed(TABLES):
                    con.execute(f"DELETE FROM main.{t}")
                for t in TABLES:
                    have = {r["name"] for r in con.execute(f"PRAGMA old.table_info({t})")}
                    cols = ",".join(r["name"] for r in con.execute(f"PRAGMA main.table_info({t})") if r["name"] in have)
                    con.execute(f"INSERT INTO main.{t}({cols}) SELECT {cols} FROM old.{t}")
                con.execute("INSERT OR REPLACE INTO main.settings VALUES('repairs',?)", (json.dumps(manifest.get("repairs", [])),))
                con.execute("COMMIT")
            except BaseException:
                if con.in_transaction:
                    con.execute("ROLLBACK")
                raise
            finally:
                con.close()
    except (KeyError, sqlite3.DatabaseError, zipfile.BadZipFile):
        raise ValueError("This backup couldn't be read. Nothing was changed.") from None
    finally:
        Path(tmp).unlink(missing_ok=True)
    repair.run()
    db.note("backup", "info", f"Restored {manifest['plays']} plays from the backup made on {manifest['made_at'][:10]}.")
    return {"plays": manifest["plays"], "made_at": manifest["made_at"]}
