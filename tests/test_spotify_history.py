"""Spotify's extended history says when playback stopped, so pauses and lost connections must not create extra plays."""
import json
import time

import pytest

from everplayed import db, importers, ingest
from .conftest import T

MIN, HOUR = 60, 3600


def row(start, title="Song", secs=200, artist="Artist", why="trackdone", stopped=None, **k):
    """One row of the export. `stopped` is when it ended, if that isn't simply `secs` after it started."""
    return {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stopped or start + secs)), "ms_played": secs * 1000,
            "master_metadata_track_name": title, "master_metadata_album_artist_name": artist, "master_metadata_album_album_name": "Album",
            "spotify_track_uri": f"spotify:track:{artist}{title}".replace(" ", ""), "reason_end": why, "offline": False,
            "offline_timestamp": None, **k}


def scrobble(at, title="Song", artist="Artist"):
    return {"kind": "track", "title": title, "artist": artist, "played_at": at}


@pytest.fixture
def both(add):
    """Import an export and scrobbles, in either order."""
    def go(rows, scrobbles, spotify_first):
        def export():
            for source, reports, _ in importers.parse("Streaming_History_Audio.json", json.dumps(rows).encode()):
                ingest.add_many(source, reports)
        if spotify_first:
            export()
        add("lastfm", *scrobbles)
        export()
    return go


first = pytest.mark.parametrize("spotify_first", [True, False])


@first
def test_paused_then_finished_hours_later(both, plays, spotify_first):
    rows = [row(T, "Before"), row(T + 3 * HOUR)]
    both(rows, [scrobble(T, "Before"), scrobble(T + 201)], spotify_first)
    assert plays() == 2
    assert plays("SELECT played_at FROM live ORDER BY played_at DESC") == T + 201  # when it really began


@first
def test_paused_in_the_first_seconds(both, plays, spotify_first):
    rows = [row(T, "Before"), row(T + 200, secs=16, why="logout"), row(T + 2 * HOUR, secs=184)]
    both(rows, [scrobble(T, "Before"), scrobble(T + 200)], spotify_first)
    assert plays() == 2


@first
def test_same_song_again_after_a_gap_is_another_play(both, plays, spotify_first):
    rows = [row(T, "Before"), row(T + 3 * HOUR)]
    both(rows, [scrobble(T, "Before"), scrobble(T + HOUR), scrobble(T + 3 * HOUR)], spotify_first)
    assert plays() == 3


@first
def test_one_listen_in_pieces(both, plays, spotify_first):
    rows = [row(T - HOUR), row(T, secs=80, why="logout"), row(T + 2 * MIN, secs=120)]
    both(rows, [scrobble(T - HOUR), scrobble(T)], spotify_first)
    assert plays() == 2
    assert plays("SELECT COUNT(*) FROM events WHERE source='spotify-export'") == 3


def test_restarting_a_song_is_not_a_piece_of_it(both, plays):
    both([row(T, secs=150, why="endplay"), row(T + 150, secs=200)], [], False)
    assert plays() == 2


def test_repeats_stay_separate(both, plays):
    both([row(T + i * 200) for i in range(5)], [scrobble(T + i * 200) for i in range(5)], False)
    assert plays() == 5


@first
def test_offline_songs_logged_together(both, plays, spotify_first):
    titles = ["One", "Two", "Three", "Four"]
    rows = [row(0, t, stopped=T + 2 * HOUR) for t in titles]
    both(rows, [scrobble(T + i * 200, t) for i, t in enumerate(titles)], spotify_first)
    assert plays() == 4
    assert plays("SELECT MIN(played_at) FROM live") == T


@pytest.mark.parametrize("scale", [1, 1000])
def test_offline_song_with_its_own_time(both, plays, scale):
    both([row(T + 5 * HOUR, offline=True, offline_timestamp=T * scale)], [], False)
    assert plays("SELECT played_at FROM live") == T


@first
@pytest.mark.parametrize("a,b", [
    (("Rich Girl", "Hall & Oates"), ("Rich Girl", "Daryl Hall & John Oates")),
    (("Humming The Bassline", "長沼英樹"), ("Humming The Bassline", "Hideki Naganuma")),
    (("The Look Of Love (Part 4)", "ABC"), ("The Look Of Love - Pt. 4", "ABC")),
])
def test_named_differently_at_the_same_moment(both, plays, spotify_first, a, b):
    both([row(T, *b[:1], artist=b[1])], [scrobble(T + 1, *a)], spotify_first)
    assert plays() == 1


@pytest.mark.parametrize("title,after", [("Something Else", 1), ("Song", 60)])
def test_other_songs_stay_apart(both, plays, title, after):
    both([row(T)], [scrobble(T + after, title, "Somebody")], False)
    assert plays() == 2


def test_importing_again_adds_nothing(both, plays):
    rows = [row(T, "Before"), row(T + HOUR, secs=80, why="logout"), row(T + HOUR + 100, secs=120), row(T + 2 * HOUR)]
    both(rows, [], True)  # imports it twice
    assert plays() == 3


def test_an_older_database_gains_the_columns(add, plays):
    add("lastfm", scrobble(T))
    with db.write() as con:
        con.execute("ALTER TABLE events DROP COLUMN since")
        con.execute("ALTER TABLE events DROP COLUMN until")
        con.execute("PRAGMA user_version=3")
    db._ready.clear()
    assert add("spotify", scrobble(T + 5)) == ["merged"] and plays() == 1
