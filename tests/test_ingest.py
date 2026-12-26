"""One real play must be one play, however many services report it."""
import itertools

import pytest

from everplayed import db, ingest
from .conftest import T

MIN, HOUR = 60, 3600


def track(at, title="Song", artist="Artist", **k):
    return {"kind": "track", "title": title, "artist": artist, "played_at": at, **k}


def film(at, title="Heat", **k):
    return {"kind": "movie", "title": title, "played_at": at, **k}


def ep(at, show="The Office", s=1, e=1, title="Pilot", **k):
    return {"kind": "episode", "show": show, "season": s, "episode": e, "title": title, "played_at": at, **k}


def test_same_report_twice_is_known(add, plays):
    assert add("spotify", track(T)) == ["new"]
    assert add("spotify", track(T)) == ["known"]
    assert plays() == 1


@pytest.mark.parametrize("order", list(itertools.permutations(range(4))))
def test_four_services_any_order_is_one_play(add, plays, order):
    reports = [("spotify", track(T + 210)), ("lastfm", track(T)), ("listenbrainz", track(T + 3)),
               ("spotify-export", track(T + 1))]
    for i in order:
        add(reports[i][0], reports[i][1])
    assert plays() == 1


@pytest.mark.parametrize("a,b", [
    (("Song", "Artist"), ("Song (feat. Someone)", "Artist")),
    (("Song", "Artist"), ("Song - 2011 Remaster", "Artist")),
    (("Song", "Artist"), ("Song - Remastered 2011", "ARTIST")),
    (("Song", "Artist"), ("Song - Radio Edit", "Artist")),
    (("Under Pressure", "Queen"), ("Under Pressure", "Queen & David Bowie")),
    (("Song", "Artist"), ("Song", "Artist feat. Someone")),
    (("Hoppípolla", "Sigur Rós"), ("Hoppipolla", "Sigur Ros")),
    (("Don't", "Guns N' Roses"), ("Don’t", "Guns N’ Roses")),
])
def test_spelling_differences_are_one_play(add, plays, a, b):
    for first, second in ((a, b), (b, a)):
        t = T if first is a else T + 10 * HOUR
        add("spotify", track(t, *first))
        assert add("lastfm", track(t + 100, *second)) == ["merged"]
    assert plays() == 2


@pytest.mark.parametrize("a,b", [(("Song", "Artist"), ("Song", "Other")), (("Song", "Artist"), ("Sing", "Artist")),
                                 (("Intro", "Artist"), ("Outro", "Artist"))])
def test_different_tracks_stay_apart(add, plays, a, b):
    add("spotify", track(T, *a))
    add("lastfm", track(T + 60, *b))
    assert plays() == 2


@pytest.mark.parametrize("length", [2 * MIN, 4 * MIN, 9 * MIN])
@pytest.mark.parametrize("starts_first", [True, False])
def test_song_on_repeat_counts_every_time_once(add, plays, length, starts_first):
    starts = [track(T + i * length) for i in range(8)]
    ends = [track(T + (i + 1) * length) for i in range(8)]
    pair = [("lastfm", starts), ("spotify", ends)]
    for source, reports in pair if starts_first else pair[::-1]:
        add(source, *reports)
    assert plays() == 8


def test_long_track_start_against_end(add, plays):
    add("lastfm", track(T))
    add("spotify", track(T + 23 * MIN, duration_ms=23 * MIN * 1000))
    assert plays() == 1


def test_listening_again_later_is_two_plays(add, plays):
    add("spotify", track(T))
    add("lastfm", track(T + HOUR))
    assert plays() == 2


def test_duplicate_inside_one_service(add, plays):
    add("listenbrainz", track(T))
    assert add("listenbrainz", track(T + 5)) == ["merged"]
    assert plays() == 1


def test_film_by_shared_id_despite_title_and_year(add, plays):
    add("plex", film(T, "Se7en", year=1995, ids={"imdb": "tt0114369", "tmdb": 807}))
    add("trakt", film(T + HOUR, "Seven", year=1996, ids={"tmdb": "807"}))
    assert plays() == 1


@pytest.mark.parametrize("first,second", [(None, 1995), (1995, None), (1995, 1996)])
def test_film_without_ids(add, plays, first, second):
    add("a", film(T, year=first))
    add("b", film(T + HOUR, year=second))
    assert plays() == 1


def test_remakes_stay_apart(add, plays):
    add("a", film(T, "The Thing", year=1982))
    add("b", film(T + HOUR, "The Thing", year=2011))
    assert plays() == 2


def test_episode_when_show_names_differ(add, plays):
    add("plex", ep(T, "The Office (US)", show_ids={"tvdb": 73244}))
    add("trakt", ep(T + 30 * MIN, "The Office", show_ids={"tvdb": 73244, "imdb": "tt0386676"}))
    add("simkl", ep(T + 31 * MIN, "Office US", show_ids={"imdb": "tt0386676"}, title="Episode 1"))
    assert plays() == 1


def test_episode_numbered_differently(add, plays):
    add("plex", ep(T, "Anime", 2, 1, "The Return", show_ids={"tvdb": 1}))
    add("simkl", ep(T, "Anime", 1, 25, "The Return", show_ids={"tvdb": 1}))
    assert plays() == 1


def test_marathon_of_generic_titles_stays_apart(add, plays):
    add("a", *[ep(T + i * 20 * MIN, e=i, title=f"Episode {i}") for i in range(1, 6)])
    add("b", *[ep(T + i * 20 * MIN + MIN, e=i, title=f"Episode {i}") for i in range(1, 6)])
    assert plays() == 5


def test_rewatching_is_counted(add, plays):
    for source in ("plex", "trakt"):
        add(source, ep(T), ep(T + 5 * HOUR), ep(T + 30 * HOUR))
    assert plays() == 3


def test_every_report_is_kept(add, plays):
    add("a", track(T))
    add("b", track(T + 1))
    assert plays("SELECT COUNT(*) FROM events") == 2


def test_removed_play_stays_removed(add, plays):
    add("spotify", track(T))
    with db.write() as con:
        con.execute("UPDATE plays SET hidden=1")
    add("spotify", track(T))
    add("lastfm", track(T + 30))
    assert plays() == 0


def test_unusable_reports_are_refused():
    ok = track(T)
    assert ingest.problem(ok) is None
    for bad in ({"played_at": 1}, {"title": " "}, {"artist": None}, {"kind": "podcast"}, {"played_at": 9_999_999_999}):
        assert ingest.problem(ok | bad)
