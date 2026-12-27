"""Titles as Netflix and Amazon really write them, viewings reported twice, and mending what was stored before."""
import json
import zlib

import pytest

from everplayed import db, repair, streaming
from .conftest import T

MIN, HOUR = 60, 3600


def read(titles, parse=streaming.prime_titles):
    return [(w["kind"], w.get("show"), w.get("season"), w["title"]) for w in parse(titles)]


def test_prime_puts_the_episode_before_the_show():
    assert read(["Pilot-Bosch - Season 1", "Us-and-Them-Bosch Season 2", "The Re-Run-Bosch, Season 3 (4K UHD)", "Bosch - Season 4"]) == [
        ("episode", "Bosch", 1, "Pilot"), ("episode", "Bosch", 2, "Us-and-Them"), ("episode", "Bosch", 3, "The Re-Run"),
        ("episode", "Bosch", 4, "Unknown episode")]


def test_prime_show_with_a_hyphen():
    assert {s for _, s, *_ in read(["Pilot-Hawaii Five-O - Season 1", "Ohana-Hawaii Five-O - Season 1"])} == {"Hawaii Five-O"}


def test_prime_films_and_numbered_episodes():
    assert read(["Spider-Man", "Dune (2021)"]) == [("movie", None, None, "Spider-Man"), ("movie", None, None, "Dune")]
    assert streaming.prime_titles(["Dune (2021)"])[0]["year"] == 2021
    assert streaming.prime_titles(["Episode Five-Poldark, Season 1"])[0]["episode"] == 5
    assert read(["Finale, Part 1-Lost - Season 6"]) == [("episode", "Lost", 6, "Finale, Part 1")]


def test_netflix_episodes_without_a_season():
    def netflix(*titles, known=()):
        return [r[:3] for r in read(titles, lambda t: streaming.netflix_titles(t, known))]
    show = ("episode", "Lost", 1)
    assert netflix("Lost: Pilot", "Lost: Season 2: Orientation", "Lost: Walkabout") == [show, ("episode", "Lost", 2), show]
    assert netflix(*[f"Lost: Title {i}" for i in "abcd"]) == [show] * 4
    assert netflix("Lost: Walkabout", known={"lost"}) == [show]
    assert netflix("Lost: Walkabout")[0][0] == "movie"                    # nothing to go on
    assert netflix("Planet Earth: A Journey: Episode 2") == [("episode", "Planet Earth: A Journey", 1)]
    films = ["Star Wars: A", "Star Wars: B", "Star Wars: C", "Star Wars: D", "Star Wars: E"]
    assert {r[0] for r in netflix(*films, known={"star wars"})} == {"movie"}


@pytest.mark.parametrize("kind,ms,gap,count", [
    ("movie", None, 60 * MIN, 1), ("movie", None, 3 * HOUR, 2), ("episode", 50 * MIN * 1000, 80 * MIN, 1),
    ("episode", 10 * MIN * 1000, 25 * MIN, 2), ("episode", 10 * MIN * 1000, 15 * MIN, 1)])
def test_one_viewing_reported_twice_by_one_service(add, plays, kind, ms, gap, count):
    what = {"kind": kind, "title": "X", "duration_ms": ms} | ({"show": "S", "season": 1, "episode": 1} if kind == "episode" else {})
    add("trakt", what | {"played_at": T}, what | {"played_at": T + gap})
    assert plays() == count


def test_unknown_episodes_are_never_joined(add, plays):
    what = {"kind": "episode", "show": "S", "season": 1, "title": "Unknown episode"}
    add("prime", what | {"played_at": T}, what | {"played_at": T + 30 * MIN})
    assert plays() == 2


def test_repair(plays):
    """A history stored by the first version, where all of this went wrong."""
    def old(con, n, source, kind, title, at, raw, hidden=0, show=None):
        con.execute("INSERT INTO items(id,kind,key,title,show_id) VALUES(?,?,?,?,?)", (n, kind, f"k{n}", title, show))
        con.execute("INSERT INTO plays(id,item_id,played_at,source,hidden) VALUES(?,?,?,?,?)", (n, n, at, source, hidden))
        con.execute("INSERT INTO events(source,source_id,play_id,played_at,received_at,raw) VALUES(?,?,?,?,0,?)",
                    (source, str(n), n, at, zlib.compress(json.dumps(raw).encode())))
    with db.write() as con:
        con.execute("INSERT INTO shows(id,key,title) VALUES(1,'pilot bosch','Pilot-Bosch')")
        private = {"seconds viewed": "2400", "city": "Somewhere", "zipcode": "AB1"}
        old(con, 1, "prime", "episode", "Unknown episode", T, {"title": "Pilot-Bosch - Season 1"} | private, show=1)
        old(con, 2, "prime", "movie", "Us-Bosch - Season 1", T + HOUR, {"title": "Us-Bosch - Season 1"} | private)
        old(con, 3, "netflix-list", "movie", "Bosch: Them", T + 9 * HOUR, {"title": "Bosch: Them", "date": "x"})
        old(con, 4, "netflix-list", "movie", "Bosch: Gone", T, {"title": "Bosch: Gone", "date": "x"}, hidden=1)
        old(con, 5, "trakt", "movie", "Dune", T, {})
        con.execute("INSERT INTO plays(id,item_id,played_at,source) VALUES(6,5,?,'trakt')", (T + HOUR,))
        con.execute("INSERT INTO events(source,source_id,play_id,played_at,received_at) VALUES('trakt','6',6,?,0)", (T + HOUR,))
    repair.run()
    with db.read() as con:
        got = [tuple(r) for r in con.execute("SELECT i.kind, s.title, i.season, i.title FROM live p JOIN items i ON i.id=p.item_id"
                                             " LEFT JOIN shows s ON s.id=i.show_id ORDER BY i.title")]
        raw = b"".join(zlib.decompress(r[0]) for r in con.execute("SELECT raw FROM events WHERE source='prime'"))
    assert got == [("movie", None, None, "Dune"), ("episode", "Bosch", 1, "Pilot"), ("episode", "Bosch", 1, "Them"), ("episode", "Bosch", 1, "Us")]
    assert plays("SELECT COUNT(*) FROM events") == 6 and plays("SELECT COUNT(*) FROM shows") == 1
    assert plays("SELECT COUNT(*) FROM plays WHERE hidden") == 1
    assert b"Somewhere" not in raw and b"2400" in raw
    assert (db.DATA_DIR / "backups/before-titles-and-echoes.db").exists()
    before = plays()
    repair.run()
    assert plays() == before
