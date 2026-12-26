import json
from datetime import datetime, timezone

import httpx
import pytest

from everplayed import db, poller
from .conftest import T
from .test_app import finish_import, outside, upload, web  # noqa: F401


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.1234567Z")


def item(n, at, kind="Movie", minutes=100, count=1, **k):
    data = {"PlayCount": count, "Played": True, "PlaybackPositionTicks": 0} | ({"LastPlayedDate": iso(at)} if at else {})
    return {"Id": f"id{n}", "Type": kind, "Name": f"Item {n}", "RunTimeTicks": minutes * 600_000_000, "UserData": data} | k


class Server:
    def __init__(self, emby=False):
        self.emby, self.items, self.valid, self.logged_out = emby, [], True, False

    def __call__(self, r):
        path, q = r.url.path, r.url.params
        if path == "/System/Info/Public":
            if r.url.scheme == "http":
                return httpx.Response(301, headers={"location": f"https://{r.url.host}{path}"})
            return {"Id": "SERVER", "ServerName": "Attic"} | ({} if self.emby else {"ProductName": "Jellyfin Server"})
        assert r.url.scheme == "https"
        sent = r.headers["x-emby-authorization" if self.emby else "authorization"]
        assert 'Client="Everplayed"' in sent
        if path == "/Users/AuthenticateByName":
            ok = json.loads(r.content) == {"Username": "sam", "Pw": "pw"}
            return {"AccessToken": "TOK", "User": {"Id": "USER", "Name": "Sam"}} if ok else httpx.Response(401)
        assert r.headers.get("x-emby-token") == "TOK" if self.emby else 'Token="TOK"' in sent
        if path == "/Sessions/Logout":
            self.logged_out = True
            return {}
        if path.endswith("/Images/Primary"):
            return httpx.Response(200, content=b"PIC", headers={"content-type": "image/jpeg"})
        assert path == ("/Users/USER/Items" if self.emby else "/Items") and q["userId"] == "USER"
        if not self.valid:
            return httpx.Response(401)
        if "Ids" in q:
            return {"Items": [{"Id": i, "ProviderIds": {"Tvdb": "222"}, "ProductionYear": 2022} for i in q["Ids"].split(",")]}
        assert (q["Filters"], q["SortBy"], q["SortOrder"]) == ("IsPlayed", "DatePlayed", "Descending")
        rows = sorted((i for i in self.items if i["UserData"]["Played"]), key=lambda i: i["UserData"].get("LastPlayedDate", ""), reverse=True)
        return {"Items": rows[int(q["StartIndex"]):int(q["StartIndex"]) + int(q["Limit"])]}


@pytest.fixture(params=["jellyfin", "emby"])
def server(request, outside):  # noqa: F811
    outside.handler = Server(request.param == "emby")
    outside.handler.kind = request.param
    return outside.handler


def connect(web, **k):  # noqa: F811
    return web.post("/api/jellyfin/connect", json={"address": "http://media.example/web/index.html", "username": "sam", "password": "pw"} | k)


def total(web):  # noqa: F811
    return web.get("/api/totals").json()["plays"]


def test_connect_and_read(web, server):  # noqa: F811
    server.items = [
        item(1, T, Name="Heat", ProductionYear=1995, ProviderIds={"Tmdb": "949", "IMDB": "tt0113277"}, ImageTags={"Primary": "x"}),
        item(2, T + 9000, "Episode", Name="Pilot", SeriesName="Show", SeriesId="S1", ParentIndexNumber=1, IndexNumber=1, SeriesPrimaryImageTag="x"),
        item(3, T + 19000, "Audio", 4, Name="Song", Artists=["Band", "Guest"], AlbumArtist="Various", Album="LP"),
        item(4, None, Name="Ticked off")]
    r = connect(web)
    assert r.status_code == 200 and r.json()["error"] is None
    song, ep, film = web.get("/api/history?ids=true").json()["plays"]
    assert (song["artist"], song["album"], song["duration_ms"]) == ("Band", "LP", 240000)
    assert (ep["show"], ep["season"], ep["show_ids"]) == ("Show", 1, {"tvdb": "222"})
    assert (film["year"], film["ids"]) == (1995, {"tmdb": "949", "imdb": "tt0113277"})
    assert web.get(film["image"]).content == b"PIC" and web.get(ep["image"]).content == b"PIC"
    assert "pw" not in json.dumps(db.get(server.kind))
    s = web.get("/api/status").json()[server.kind]
    assert s["connected"] and (s["name"], s["username"]) == ("Attic", "Sam") and "token" not in s


def test_only_new_finished_plays_are_added(web, outside, server):  # noqa: F811
    server.items = [item(i, T + i * 10000) for i in range(450)]
    connect(web)
    assert total(web) == 450
    outside.seen.clear()
    film, later = server.items[0]["UserData"], T + 9_000_000
    film |= {"LastPlayedDate": iso(later), "PlaybackPositionTicks": 5}      # part way through again
    poller.run(server.kind)
    assert total(web) == 450
    film["PlaybackPositionTicks"] = 0                                       # finished; Emby may leave the count alone
    for moved in (0, 120, 400):                                             # the date moves on during the credits
        film["LastPlayedDate"] = iso(later + moved)
        poller.run(server.kind)
    assert total(web) == 451
    film["LastPlayedDate"] = iso(later + 86400)
    poller.run(server.kind)
    assert total(web) == 452
    assert len(outside.seen) == 5


def test_song_on_repeat(web, server):  # noqa: F811
    song = item(1, T, "Audio", 4, Artists=["Band"])
    server.items = [song]
    connect(web)
    for i in range(1, 4):
        song["UserData"]["LastPlayedDate"] = iso(T + i * 240)
        poller.run(server.kind)
    assert total(web) == 4


def test_matches_other_services(web, server):  # noqa: F811
    server.items = [item(1, T + 6000, Name="Se7en", ProductionYear=1995, ProviderIds={"Tmdb": "807"})]
    connect(web)
    upload(web, "trakt.json", json.dumps([{"id": 1, "watched_at": iso(T), "type": "movie",
                                           "movie": {"title": "Seven", "year": 1995, "ids": {"tmdb": 807}}}]).encode())
    assert finish_import()["merged"] == 1 and total(web) == 1


def test_problems_are_explained(web, outside, server):  # noqa: F811
    assert "didn't accept" in connect(web, password="no").json()["detail"]
    assert not poller.connected(server.kind)
    connect(web)
    server.valid = False
    assert "Sign in again" in poller.run(server.kind)["error"]
    outside.handler = lambda r: httpx.Response(200, text="<html>")
    assert "isn't a Jellyfin or Emby" in connect(web).json()["detail"]
    outside.handler = lambda r: (_ for _ in ()).throw(httpx.ConnectError("x"))
    assert "Nothing answered" in connect(web).json()["detail"]


def test_disconnect_signs_out(web, server):  # noqa: F811
    server.items = [item(1, T)]
    connect(web)
    web.delete(f"/api/connections/{server.kind}")
    assert server.logged_out and not poller.connected(server.kind) and total(web) == 1
