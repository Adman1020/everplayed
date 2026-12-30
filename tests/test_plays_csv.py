"""A list of plays as CSV: made by hand, or Everplayed's own export."""
from everplayed import db, importers, stats
from .conftest import T
from .test_app import finish_import, iso, upload, web  # noqa: F401

LIST = """date,type,title,year,show,season,episode,source
2020-07-13T20:00:00Z,film,Pulp Fiction,1994,,,,Old server
2020-07-15,movie,Léon,,,,,Old server
2017-06-03T21:19:00Z,episode,,,The OA,1,2.0,Old Trakt
,movie,No date,,,,,
2020-07-16,podcast,Something,,,,,
2020-07-16,episode,No show,,,1,1,
"""


def bring(web, text, name="mine.csv"):  # noqa: F811
    upload(web, name, text.encode())
    return finish_import()


def history():
    with db.read() as con:
        return stats.history(con, 50)["plays"]


def test_a_list_made_by_hand(web):  # noqa: F811
    done = bring(web, LIST)
    assert (done["new"], done["skipped"], done["error"]) == (3, 3, None)
    got = {p["title"]: p for p in history()}
    assert got["Pulp Fiction"]["year"] == 1994
    assert (got["Episode 2"]["show"], got["Episode 2"]["season"], got["Episode 2"]["episode"]) == ("The OA", 1, 2)
    with db.read() as con:
        assert {r[0] for r in con.execute("SELECT source FROM events")} == {"csv:old-server", "csv:old-trakt"}
    again = bring(web, LIST)
    assert (again["new"], again["known"]) == (0, 3)


def test_a_day_matches_a_play_with_a_time_on_it(web, add, plays):  # noqa: F811
    add("plex", {"kind": "movie", "title": "Heat", "year": 1995, "played_at": T})
    assert bring(web, f"date,type,title\n{iso(T)[:10]},movie,Heat\n")["merged"] == 1
    assert plays() == 1


def test_one_play_from_two_places_in_a_list(web, plays):  # noqa: F811
    text = "date;type;title;source\n2020-07-13T20:00:00Z;movie;Heat;Tautulli\n2020-07-13T21:50:00Z;movie;Heat;Trakt\n"
    assert bring(web, text)["merged"] == 1
    assert plays() == 1


def test_everplayeds_own_csv_adds_nothing(web, add, plays):  # noqa: F811
    add("plex", {"kind": "movie", "title": "Heat", "year": 1995, "played_at": T},
        {"kind": "episode", "title": "Pilot", "show": "The Office", "season": 1, "episode": 1, "played_at": T + 9000})
    add("spotify", {"kind": "track", "title": "Song", "artist": "Band", "played_at": T + 20000})
    done = bring(web, web.get("/api/export?format=csv").text)
    assert (done["new"], done["merged"], done["skipped"]) == (0, 3, 0)
    assert plays() == 3


def test_other_csvs_are_left_to_their_own_readers():
    assert importers.plays_csv("uts,artist,track\n1,a,b\n") is None
    assert importers.plays_csv("Title,Date\nHeat,1/2/20\n") is None
    assert importers.plays_csv("") is None
