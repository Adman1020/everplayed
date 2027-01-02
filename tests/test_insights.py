"""The Insights page only reads, and mustn't draw conclusions from dates that aren't real."""
from datetime import datetime

import pytest

from everplayed import db, insights


def at(text):
    return int(datetime.fromisoformat(text).timestamp())


def song(when, title="Song", artist="Artist"):
    return {"kind": "track", "title": title, "artist": artist, "played_at": at(when)}


def ep(when, e=1, show="Show", **k):
    return {"kind": "episode", "show": show, "season": 1, "episode": e, "title": f"Part {e}", "played_at": at(when), **k}


@pytest.fixture
def look():
    def go(*args):
        with db.read() as con:
            return insights.insights(con, *args)
    return go


def test_nothing_played(look):
    assert look("music") == {"type": "music", "by": "artist", "plays": 0}
    with pytest.raises(ValueError):
        look("books")


def test_records(add, look):
    add("a", song("2024-03-01 09:00"), song("2024-03-02 09:00"), song("2024-03-03 09:00"), song("2024-03-03 10:00"),
        song("2024-03-03 11:00", "Other", "Someone"), song("2024-03-09 09:00", "Other", "Someone"))
    got = look("music")
    assert got["plays"] == 6 and got["different"] == 2 and got["active_days"] == 4
    assert got["records"]["busiest_day"] == {"date": "2024-03-03", "plays": 3}
    assert got["records"]["streak"] == {"days": 3, "from": "2024-03-01", "to": "2024-03-03"}
    assert got["records"]["repeat"]["plays"] == 2 and got["records"]["repeat"]["what"]["name"] == "Song"
    assert got["records"]["binge"]["what"]["name"] == "Artist"
    assert got["hours"][4][9] == 1  # a Friday


def test_a_period_knows_what_came_before_it(add, look):
    add("a", song("2022-05-01 09:00"), song("2023-05-01 09:00"), song("2023-06-01 09:00", "New", "Newcomer"))
    got = look("music", at("2023-01-01"), at("2024-01-01"))
    assert got["plays"] == 2 and got["new"] == 1
    assert [d["name"] for d in got["discoveries"]] == ["Newcomer"]
    assert [(c["date"], c["new"]) for c in got["chapters"]] == [("2023-05", 0), ("2023-06", 1)]


def test_long_periods_go_by_year(add, look):
    add("a", *[song(f"{y}-05-01 09:00", artist=a) for y, a in ((2020, "One"), (2022, "Two"), (2023, "Two"))])
    got = look("music")
    assert got["long"] and [c["date"] for c in got["chapters"]] == ["2020", "2021", "2022", "2023"]
    assert got["favourites"][0]["name"] == "Two" and got["favourites"][0]["over_time"] == [0, 0, 1, 1]


def test_days_without_a_time_stay_out_of_the_hours(add, look):
    add("a", ep("2024-03-01 12:00:00"), ep("2024-03-02 20:15", 2))
    got = look("tv")
    assert got["plays"] == 2 and got["timed"] == 1 and got["hours"][5][20] == 1


def test_unknown_dates_and_bulk_marks_are_not_a_binge(add, look):
    add("a", *[ep("2024-03-01 20:00", e) for e in range(1, 9)], ep("2024-04-01 20:00", 9), ep("2024-04-01 21:00", 10),
        ep("2024-05-01 20:00", 11, undated=True))
    got = look("tv")
    assert got["plays"] == 10 and got["timed"] == 2
    assert got["records"]["busiest_day"] == {"date": "2024-04-01", "plays": 2}


def test_a_gap_in_the_history_is_not_a_break(add, look):
    add("a", *[song(f"2012-01-{d:02} 09:00") for d in range(1, 11)], song("2020-01-01 09:00"))
    assert "comeback" not in look("music")["records"]
    days = [f"2021-{m:02}-{d:02} 09:00" for m in range(1, 5) for d in range(1, 29)]
    add("a", *[song(d, "Other", "Someone") for d in days], song("2021-05-01 09:00"))
    assert look("music")["records"]["comeback"]["from"] == "2020-01-01"


def test_films(add, look):
    def film(when, title, year):
        return {"kind": "movie", "title": title, "year": year, "played_at": at(when)}
    add("a", film("2024-03-01 20:00", "Heat", 1995), film("2024-04-01 20:00", "Heat", 1995), film("2024-04-02 20:00", "Alien", 1979))
    got = look("movie")
    assert got["decades"] == [{"decade": 1970, "plays": 1}, {"decade": 1990, "plays": 2}]
    assert got["records"]["rewatched"]["plays"] == 2 and got["records"]["rewatched"]["what"]["name"] == "Heat"


def test_on_this_day(add, look):
    now = datetime.now()
    if (now.month, now.day) == (2, 29):
        pytest.skip("no such day last year")
    add("a", song(now.replace(year=now.year - 1, hour=9, microsecond=0).isoformat()))
    got = look("music")["on_this_day"]
    assert [(y["year"], y["plays"], y["top"]["name"]) for y in got] == [(now.year - 1, 1, "Artist")]
