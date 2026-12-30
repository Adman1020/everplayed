import json
from datetime import datetime, timezone

import pytest

from everplayed import streaming
from .test_app import finish_import, upload, web  # noqa: F401


def day(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")


@pytest.mark.parametrize("line,show,season,episode,title", [
    ("Stranger Things: Season 4: Chapter One: The Hellfire Club", "Stranger Things", 4, None, "Chapter One: The Hellfire Club"),
    ("Stranger Things: Stranger Things 3: Chapter Two", "Stranger Things", 3, None, "Chapter Two"),
    ("The Queen's Gambit: Limited Series: Openings", "The Queen's Gambit", 1, None, "Openings"),
    ("Money Heist: Part 5: Episode 3", "Money Heist", 5, 3, "Episode 3"),
    ("Dark: Season 1: Secrets (Episode 1)", "Dark", 1, 1, "Secrets"),
    ("Dark: Staffel 2: Folge 4", "Dark", 2, 4, "Folge 4"),
    ("Star Trek: Discovery: Season 2: Brother", "Star Trek: Discovery", 2, None, "Brother"),
])
def test_episode_titles(line, show, season, episode, title):
    assert streaming.split_title(line) == {"show": show, "season": season, "episode": episode, "title": title}


@pytest.mark.parametrize("line", ["Heat", "Glass Onion: A Knives Out Mystery", "Kill Bill: Vol. 2", "Spider-Man: Across the Spider-Verse",
                                  "The Twilight Saga: Breaking Dawn: Part 1", "Se7en", "Mission: Impossible - Fallout"])
def test_film_titles(line):
    assert streaming.split_title(line) is None


@pytest.mark.parametrize("dates,expected", [
    (["3/25/24", "3/4/24"], ["2024-03-25", "2024-03-04"]),              # only month first fits
    (["25/03/2024", "04/03/2024"], ["2024-03-25", "2024-03-04"]),       # only day first fits
    (["5/6/24", "4/7/24", "3/8/24"], ["2024-05-06", "2024-04-07", "2024-03-08"]),   # both fit; only one is in order
    (["6/5/24", "7/4/24", "8/3/24"], ["2024-05-06", "2024-04-07", "2024-03-08"]),
    (["2024-05-06"], ["2024-05-06"]), (["06.05.24", "25.04.24"], ["2024-05-06", "2024-04-25"]),
])
def test_date_order_is_worked_out(dates, expected):
    times, days_only = streaming.read_dates(dates)
    assert [day(t) for t in times] == expected and days_only


def test_exact_times():
    times, days_only = streaming.read_dates(["2024-05-06 21:10:05", "2024-05-06T20:00:00.123Z", ""])
    assert times == [1715029805, 1715025600, 0] and not days_only
    assert streaming.read_dates(["1759024824173"])[0] == [1759024824]
    assert streaming.read_dates(["12/31/2024 11:05 PM"])[0] == [1735686300]


def history(web):  # noqa: F811
    return web.get("/api/history?limit=100").json()["plays"]


NETFLIX = "Title,Date\n" + '"Dark: Season 1: Secrets","3/25/24"\n"Heat","3/24/24"\n"Dark: Season 1: Lies","3/4/24"\n'


def test_netflix_list(web):  # noqa: F811
    upload(web, "NetflixViewingHistory.csv", NETFLIX.encode())
    assert finish_import()["new"] == 3
    newest = history(web)[0]
    assert (newest["show"], newest["season"], newest["title"], day(newest["played_at"])) == ("Dark", 1, "Secrets", "2024-03-25")
    upload(web, "NetflixViewingHistory.csv", NETFLIX.encode())
    assert finish_import()["known"] == 3


FULL = ("Profile Name,Start Time,Duration,Attributes,Title,Supplemental Video Type,Device Type,Bookmark,Latest Bookmark,Country\n"
        "Sam,2024-03-25 23:30:00,00:50:00,,Dark: Season 1: Secrets (Episode 1),,TV,,,GB\n"
        "Sam,2024-03-24 21:00:00,01:10:00,,Heat,,TV,,,GB\n"
        "Sam,2024-03-23 21:00:00,01:05:00,,Heat,,TV,,,GB\n"
        "Sam,2024-03-22 21:00:00,00:00:40,,Dark: Season 1: Skipped (Episode 5),,TV,,,GB\n"
        "Sam,2024-03-22 20:00:00,00:04:00,,Barely Started,,TV,,,GB\n"
        "Sam,2024-03-22 19:00:00,00:20:00,,Dark: Season 1 (Trailer),TRAILER,TV,,,GB\n"
        "Kid,2024-03-20 09:00:00,01:20:00,,Paddington,,TV,,,GB\n")


def test_netflix_full_asks_whose_history_it_is(web):  # noqa: F811
    files = {"CONTENT_INTERACTION/ViewingActivity.csv": FULL, "CONTENT_INTERACTION/SearchHistory.csv": "Profile Name,Query\nSam,x\n"}
    upload(web, "netflix-report.zip", files)
    assert "Kid, Sam" in finish_import()["error"] and history(web) == []
    from .test_app import io, zipfile
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for n, text in files.items():
            z.writestr(n, text)
    web.post("/api/import/file", files={"file": ("n.zip", out.getvalue())}, data={"profile": " sam "})
    job = finish_import()
    assert job["error"] is None and job["notes"] == []
    assert sorted(p["title"] for p in history(web)) == ["Heat", "Secrets"]      # one film in two sittings, one episode


def test_netflix_both_files_and_trakt_count_once(web):  # noqa: F811
    upload(web, "NetflixViewingHistory.csv", b'Title,Date\n"Dark: Season 1: Secrets","26/03/2024"\n"Heat","24/03/2024"\n')
    finish_import()
    upload(web, "ViewingActivity.csv", "\n".join(x for x in FULL.splitlines() if not x.startswith("Kid")).encode())
    assert finish_import()["new"] == 0
    upload(web, "trakt.json", json.dumps([
        {"id": 1, "watched_at": "2024-03-26T00:20:00Z", "type": "episode", "show": {"title": "Dark", "ids": {"tvdb": 1}},
         "episode": {"season": 1, "number": 1, "title": "Secrets", "ids": {}}}]).encode())
    assert finish_import()["merged"] == 1
    episode, _ = history(web)
    assert episode["episode"] == 1


def test_episode_known_by_title_then_number(web):  # noqa: F811
    upload(web, "a.csv", NETFLIX.encode())
    finish_import()
    web.post("/api/scrobble", json={"kind": "episode", "show": "Dark", "season": 1, "episode": 2, "title": "Lies", "played_at": 1750000000})
    assert web.get("/api/totals?type=tv").json() | {"first": 0, "last": 0} == {
        "plays": 3, "items": 2, "first": 0, "last": 0, "music": 0, "movie": 0, "tv": 3, "undated": 0}


def test_prime_from_the_browser_script(web):  # noqa: F811
    text = ('"Date Watched","Type","Title","Episode Title","Path"\n'
            '"2025-09-28 02:00:24.173","Series","The Terminal List: Dark Wolf - Season 1","Episode 1: ""INHERENT RESOLVE""","/x"\n'
            '"2023-10-03 04:06:31.437","Movie","Everything Everywhere All at Once","","/y"\n')
    upload(web, "watch-history-export.csv", text.encode())
    assert finish_import()["new"] == 2
    ep, film = history(web)
    assert (ep["show"], ep["season"], ep["episode"], ep["title"]) == ("The Terminal List: Dark Wolf", 1, 1, "INHERENT RESOLVE")
    assert film["title"] == "Everything Everywhere All at Once"
    upload(web, "x.json", json.dumps([{"dateWatched": 1759024824173, "type": "Series", "title": "The Terminal List: Dark Wolf - Season 1",
                                       "episodeTitle": 'Episode 1: "INHERENT RESOLVE"'}]).encode())
    assert finish_import()["new"] == 0


def test_prime_from_amazon(web):  # noqa: F811
    text = ("Playback Start Datetime (UTC),Title,Seconds Viewed,Material Type,Device\n"
            "2024-03-25 20:00:00,Heat,9000,Feature,TV\n2024-03-24 20:00:00,The Boys - Season 2,3000,Full,TV\n"
            "2024-03-24 21:00:00,The Boys - Season 2,3000,Full,TV\n2024-03-23 20:00:00,Some Advert,900,Promo,TV\n"
            "2024-03-22 20:00:00,Alien,60,Feature,TV\n")
    upload(web, "amazon.zip", {"PrimeVideo.ViewingHistory/PrimeVideo.ViewingHistory.csv": text})
    assert finish_import()["new"] == 3
    film, a, b = history(web)
    assert film["title"] == "Heat" and {(x["show"], x["season"], x["title"]) for x in (a, b)} == {("The Boys", 2, "Unknown episode")}


def test_unreadable_prime_file_names_its_columns(web):  # noqa: F811
    upload(web, "p.csv", b"Title,Seconds Viewed,When\nHeat,9000,x\n")
    assert "title, seconds viewed, when" in finish_import()["error"]


def test_netflix_shows_without_a_name_are_left_out(web):  # noqa: F811
    upload(web, "NetflixViewingHistory.csv", b'Title,Date\n": Episode 1","25/03/2018"\n": Season 2: Pilot","24/03/2018"\n"Heat","23/03/2018"\n')
    job = finish_import()
    assert (job["new"], job["skipped"]) == (1, 2) and "2 entries" in job["notes"][0]
    assert [p["title"] for p in history(web)] == ["Heat"]


def test_nameless_shows_already_imported_are_tidied_away(add, plays):
    from everplayed import db
    from .conftest import T
    film = {"kind": "movie", "played_at": T}
    add("netflix-list", film | {"title": ": Episode 1"}, film | {"title": "Heat"})
    add("trakt", film | {"title": ": Real Film"})
    with db.read() as con:
        con.execute("PRAGMA user_version=1")
    db._ready.clear()
    assert plays() == 2 and plays("SELECT COUNT(*) FROM plays") == 3
    assert plays("PRAGMA user_version") == 3
