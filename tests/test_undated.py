"""Films and episodes that were watched, but nobody knows when."""
import csv
import io
import sqlite3
import zipfile

import pytest

from everplayed import db, ingest, stats
from .conftest import T
from .test_app import iso, web  # noqa: F401
from .test_ingest import ep, film, track
from .test_plays_csv import bring

DAY = 86400


def one(sql="SELECT played_at, undated FROM live"):
    with db.read() as con:
        return [tuple(r) for r in con.execute(sql)]


def test_counts_all_time_but_in_no_period(web, add):  # noqa: F811
    add("csv", ep(T, undated=True), ep(T, e=2, title="Two", undated=True))
    add("plex", film(T - DAY))
    t = web.get("/api/totals").json()
    assert (t["plays"], t["tv"], t["undated"], t["first"], t["last"]) == (3, 2, 2, T - DAY, T - DAY)
    assert web.get("/api/totals?from=2000-01-01").json()["plays"] == 1
    assert web.get("/api/totals?to=2100-01-01").json()["plays"] == 1
    assert sum(p["plays"] for p in web.get("/api/timeline").json()["points"]) == 1
    assert [p["title"] for p in web.get("/api/history").json()["plays"]] == ["Heat"]
    first = web.get("/api/history?undated=true&limit=1").json()
    assert (first["plays"][0]["title"], first["plays"][0]["played_at"], first["plays"][0]["watched_by"]) == ("Pilot", None, T)
    second = web.get(f"/api/history?undated=true&limit=1&before={first['next']}").json()
    assert (second["plays"][0]["title"], second["next"]) == ("Two", None)
    assert web.get("/api/top/show").json()[0] | {"image": None} == {"show_id": 1, "name": "The Office", "image": None, "plays": 2, "last": None}
    assert web.get("/api/search?q=office").json()["shows"][0]["last"] is None
    assert web.get("/api/timeline?type=tv").json()["points"] == []


@pytest.mark.parametrize("at,adds", [(T - 30 * DAY, "merged"), (T + 30 * DAY, "new")])
def test_adds_nothing_if_already_watched_by_then(add, plays, at, adds):
    add("netflix", ep(at))
    assert add("csv", ep(T, undated=True)) == [adds]
    assert add("trakt", ep(T + 5, undated=True)) == ["merged"]


def test_a_date_found_later_is_filled_in(add):
    add("csv", ep(T, undated=True))
    assert add("netflix", ep(T - 90 * DAY)) == ["merged"]
    assert one() == [(T - 90 * DAY, 0)]
    assert add("plex", ep(T - 90 * DAY + 60)) == ["merged"]


def test_the_same_mark_from_another_service_is_not_a_date(add):
    add("csv", ep(T, undated=True))
    assert add("simkl", ep(T + 20)) == ["merged"]
    assert one() == [(T, 1)]


def test_watching_again_later_is_a_new_play(add):
    add("csv", ep(T, undated=True))
    assert add("plex", ep(T + 30 * DAY)) == ["new"]
    assert sorted(one()) == [(T, 1), (T + 30 * DAY, 0)]


def test_removed_stays_removed(web, add, plays):  # noqa: F811
    add("csv", ep(T, undated=True))
    web.delete("/api/plays/1")
    assert add("netflix", ep(T - 90 * DAY)) == ["merged"]
    assert add("trakt", ep(T, undated=True, source_id="again")) == ["merged"]
    assert plays() == 0


def test_seasons_ticked_off_at_once_are_found(web, add, plays):  # noqa: F811
    add("trakt", *[ep(T + i % 3 - T % 60, e=i, title=f"E{i}") for i in range(1, 7)], film(T + 500))
    add("netflix-list", ep(T - 50 * DAY, e=1, title="E1"))
    found = web.get("/api/marked").json()
    assert [(g["plays"], g["names"]) for g in found] == [(6, ["The Office"])]
    assert web.post("/api/marked", json={"ids": [found[0]["id"]]}).json() == {"changed": 5, "repeats": 1}
    assert web.get("/api/marked").json() == []
    t = web.get("/api/totals").json()
    assert (t["plays"], t["undated"]) == (7, 5)


def test_one_really_watched_among_them_is_left_alone(web, add):  # noqa: F811
    add("prime", ep(T - 3000))
    add("trakt", *[ep(T - T % 60, e=i, title=f"E{i}") for i in range(1, 7)])
    assert web.get("/api/marked").json()[0]["plays"] == 5


def test_one_play_can_lose_its_date(web, add):  # noqa: F811
    add("trakt", film(T))
    add("spotify", track(T))
    add("plex", film(T - 90 * DAY))  # so the first is a rewatch, which is kept
    assert web.post("/api/plays/1/undate").status_code == 200
    assert web.post("/api/plays/1/undate").status_code == 404
    assert web.post("/api/plays/2/undate").status_code == 404
    assert (T, 1) in one() and len(one()) == 3


def test_csv_there_and_back(web, add, plays):  # noqa: F811
    done = bring(web, "date,type,title,show,season,episode\nunknown,movie,Heat,,,\n"
                      f"before {iso(T)},episode,Pilot,The Office,1,1\nunknown,track,Song,,,\n")
    assert (done["new"], done["skipped"]) == (2, 1)
    assert web.get("/api/totals").json()["undated"] == 2
    text = web.get("/api/export?format=csv").text
    assert f"before {iso(T)[:19]}" in text
    assert bring(web, text, "own.csv")["merged"] == 2 and plays() == 2
    rows = list(csv.DictReader(io.StringIO(zipfile.ZipFile(io.BytesIO(web.get("/api/backup").content)).read("plays.csv").decode("utf-8-sig"))))
    assert {r["played_at_unix"] for r in rows} == {""} and all(r["played_at"].startswith("before ") for r in rows)


def test_an_older_database_is_upgraded(tmp_path, plays):
    old = sqlite3.connect(tmp_path / "everplayed.db")
    old.executescript("""CREATE TABLE items(id INTEGER PRIMARY KEY, kind TEXT, key TEXT, title TEXT, artist TEXT, artist_key TEXT, show_id INTEGER,
        season INTEGER, episode INTEGER, year INTEGER, duration_ms INTEGER, image TEXT, UNIQUE(kind, key));
      CREATE TABLE plays(id INTEGER PRIMARY KEY, item_id INTEGER NOT NULL, played_at INTEGER NOT NULL, album TEXT, source TEXT NOT NULL,
        hidden INTEGER NOT NULL DEFAULT 0);
      CREATE VIEW live AS SELECT * FROM plays WHERE NOT hidden;
      INSERT INTO items(id,kind,key,title) VALUES(1,'movie','heat|','Heat');
      INSERT INTO plays VALUES(1,1,1750000000,NULL,'plex',0),(2,1,1650000000,NULL,'plex',1); PRAGMA user_version=2;""")
    old.close()
    db._ready.clear()
    assert one() == [(T, 0)] and plays("PRAGMA user_version") == 3
    with db.write() as con:
        ingest.forget_dates(con, [1])
    with db.read() as con:
        assert stats.totals(con)["undated"] == 1
