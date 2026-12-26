import threading

import httpx
import pytest

from everplayed import artwork, db, plex
from .conftest import T
from .test_app import web  # noqa: F401

PIC = httpx.Response(200, content=b"JPEG", headers={"content-type": "image/jpeg"})


class Services:
    def __init__(self):
        self.asked, self.down, self.library = [], set(), False

    def __call__(self, r):
        host, path, q = r.url.host, r.url.path, r.url.params
        self.asked.append((host, path, str(r.url)))
        if host in self.down:
            return httpx.Response(503)
        if host not in ("srv", "metadata.provider.plex.tv", "plex.tv"):
            assert "x-plex-token" not in r.headers
            assert "github.com/Adman1020/everplayed" in r.headers["user-agent"]
        if host == "musicbrainz.org":
            if path.endswith("release-group"):
                return {"release-groups": [
                    {"id": "other", "title": "Mezzanine", "artist-credit": [{"name": "Tribute Band", "artist": {"id": "x", "name": "Tribute Band"}}]},
                    {"id": "rg1", "title": "Mezzanine", "artist-credit": [{"name": "Massive Attack", "artist": {"id": "ma", "name": "Massive Attack"}}]}]}
            if path.endswith("/artist"):
                return {"artists": [{"id": "b1", "name": "Burial"}, {"id": "b2", "name": "Burial"}]}
            return {"relations": [{"type": "wikidata", "url": {"resource": "https://www.wikidata.org/wiki/Q1"}}]}
        if host == "coverartarchive.org":
            assert "/rg1/" in path
            return PIC
        if host == "www.wikidata.org":
            return {"claims": {"P18": [{"mainsnak": {"datavalue": {"value": "Massive Attack live.jpg"}}}]}}
        if host == "api.tvmaze.com":
            return {"url": "https://tvmaze/show", "image": {"medium": "https://static.tvmaze.com/x.jpg"}} if q.get("thetvdb") == "222" \
                else httpx.Response(404) if "lookup" in path else [{"show": {"name": "Other"}}]
        if host == "metadata.provider.plex.tv":
            assert r.headers["x-plex-token"] == "ACCOUNT"
            return {"MediaContainer": {"Metadata": [{"ratingKey": "h", "title": "Heat", "year": 1995, "thumb": "https://plexstatic/h.jpg"},
                                                    {"ratingKey": "z", "title": "Wrong", "year": 1995, "thumb": "https://plexstatic/no.jpg"}]}}
        if host == "srv":
            assert r.headers["x-plex-token"] == "OWNER"
            if path == "/library/sections":
                return {"MediaContainer": {"Directory": [{"key": "3", "type": "artist"}]}}
            if path == "/photo/:/transcode":
                return httpx.Response(200, content=b"FROMPLEX", headers={"content-type": "image/png"})
            return {"MediaContainer": {"Metadata": [{"title": "Massive Attack", "thumb": "/library/metadata/1/thumb/1"}] if q["type"] == "8"
                    else [{"title": "Mezzanine (Deluxe)", "parentTitle": "Massive Attack", "thumb": "/library/metadata/2/thumb/1"}]}}
        return PIC


@pytest.fixture
def services(monkeypatch):
    s, real = Services(), httpx.Client

    def answer(r):
        got = s(r)
        return httpx.Response(got.status_code, content=got.content, headers=got.headers) if isinstance(got, httpx.Response) \
            else httpx.Response(200, json=got)
    for module in (artwork, plex):
        monkeypatch.setattr(module.httpx, "Client", lambda **k: real(transport=httpx.MockTransport(answer), **k))
    monkeypatch.setattr(artwork.time, "sleep", lambda s: None)
    monkeypatch.setattr(artwork, "library", artwork.Library())
    return s


SONG = {"kind": "track", "title": "Angel", "artist": "Massive Attack", "album": "Mezzanine (Deluxe Edition)", "played_at": T}


def go():
    return artwork.work(threading.Event())


def test_album_cover_and_artist_photo(web, services):  # noqa: F811
    web.post("/api/scrobble", json=SONG)
    go()
    play = web.get("/api/history").json()["plays"][0]
    got = web.get(play["image"])
    assert got.content == b"JPEG" and got.headers["content-type"] == "image/jpeg"
    assert "artist_key" not in play and play["image_credit"]["name"] == "Cover Art Archive"
    top = web.get("/api/top/artist").json()[0]
    assert top["image_credit"] == {"name": "Wikimedia Commons", "url": "https://commons.wikimedia.org/wiki/File:Massive_Attack_live.jpg"}
    for by in ("album", "track"):
        assert web.get(f"/api/top/{by}").json()[0]["image"] == play["image"]
    services.asked.clear()
    go()
    assert services.asked == []


def test_plex_library_comes_first(web, services):  # noqa: F811
    db.put("plex", {"url": "http://srv", "server_token": "OWNER"})
    web.post("/api/scrobble", json=SONG)
    go()
    assert {h for h, *_ in services.asked} == {"srv"}
    assert web.get(web.get("/api/top/artist").json()[0]["image"]).content == b"FROMPLEX"


def test_tv_and_film_posters(web, services):  # noqa: F811
    db.put("plex", {"token": "ACCOUNT"})
    web.post("/api/scrobble", json=[
        {"kind": "episode", "show": "Show", "title": "E", "season": 1, "episode": 1, "show_ids": {"tvdb": 222}, "played_at": T},
        {"kind": "movie", "title": "Heat", "year": 1995, "played_at": T}])
    go()
    film, episode = sorted(web.get("/api/history").json()["plays"], key=lambda p: p["kind"], reverse=True)
    assert film["image_credit"]["name"] == "Plex" and episode["image_credit"]["name"] == "TVmaze"
    assert not any("no.jpg" in url for *_, url in services.asked)
    assert web.get("/api/top/show").json()[0]["image"] and web.get("/api/top/movie").json()[0]["image"]


def test_ambiguous_artist_gets_no_photo(web, services):  # noqa: F811
    web.post("/api/scrobble", json={"kind": "track", "title": "Archangel", "artist": "Burial", "played_at": T})
    go()
    assert web.get("/api/top/artist").json()[0]["image"] is None
    assert web.get("/api/status").json()["artwork"]["found"] == 0


def test_a_busy_service_is_retried_and_does_not_block_others(web, services):  # noqa: F811
    web.post("/api/scrobble", json=[SONG, {"kind": "episode", "show": "Show", "title": "E", "season": 1, "episode": 1,
                                           "show_ids": {"tvdb": 222}, "played_at": T}])
    services.down = {"musicbrainz.org"}
    assert go() == 120
    s = web.get("/api/status").json()["artwork"]
    assert s["found"] == 1 and "musicbrainz.org" in s["error"]
    services.down = set()
    go()
    s = web.get("/api/status").json()["artwork"]
    assert s["found"] == 3 and s["error"] is None


def test_off_means_nothing_is_sent(web, services):  # noqa: F811
    web.post("/api/scrobble", json=SONG)
    web.post("/api/artwork", json={"on": False})
    go()
    assert services.asked == []


def test_services_own_picture_is_kept(web, services):  # noqa: F811
    with db.write() as con:
        from everplayed import ingest
        ingest.add(con, "spotify", SONG | {"source_id": "1", "image": "https://i.scdn.co/x"})
    go()
    assert web.get("/api/history").json()["plays"][0]["image"] == "https://i.scdn.co/x"
    assert not any("coverart" in h for h, *_ in services.asked)


def test_only_saved_pictures_are_served(web):  # noqa: F811
    for bad in ("..%2Feverplayed.db", "x.jpg", "a" * 32 + ".db"):
        assert web.get(f"/api/art/{bad}").status_code == 404


@pytest.mark.parametrize("a,b", [("Mezzanine", "Mezzanine (Deluxe) [Remastered]"), ("OK Computer", "OK Computer - 2017 Remaster"),
                                 ("Takk...", "TAKK"), ("( )", "( )")])
def test_album_names(a, b):
    assert artwork.album_name(a) == artwork.album_name(b) != ""
