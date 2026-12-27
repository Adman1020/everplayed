"""The web app, connections and importers, against stand-ins for the outside services."""
import io
import json
import threading
import time
import zipfile
from datetime import datetime, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from everplayed import db, importers, jellyfin, main, plex, poller, spotify
from .conftest import T

REAL = httpx.Client


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
def outside(monkeypatch):
    """Route outgoing requests to `outside.handler`, recording them."""
    class Outside:
        handler, seen = None, []
    o = Outside()
    o.seen = []

    def answer(request):
        o.seen.append(request)
        got = o.handler(request)
        return got if isinstance(got, httpx.Response) else httpx.Response(200, json=got)

    def fake(**kw):
        kw.pop("transport", None)
        return REAL(transport=httpx.MockTransport(answer), **kw)
    for module in (spotify, plex, importers, jellyfin):
        monkeypatch.setattr(module.httpx, "Client", fake)
    monkeypatch.setattr(importers.time, "sleep", lambda s: None)
    return o


@pytest.fixture
def web():
    c = TestClient(main.app)
    assert c.post("/api/setup", json={"password": "correct horse"}).status_code == 200
    return c


def finish_import():
    for _ in range(500):
        if not importers.job.get("running"):
            return dict(importers.job)
        threading.Event().wait(0.01)
    raise AssertionError("import didn't finish")


def token(web, name="app"):
    return {"Authorization": "Token " + web.post("/api/tokens", json={"name": name}).json()["token"]}


# ---------- access ----------

def test_everything_private_needs_signing_in():
    c = TestClient(main.app)
    open_paths = {"/api/session", "/api/setup", "/api/login", "/api/logout", "/1/validate-token", "/health", "/",
                  "/spotify/callback"}
    checked = 0
    for path, methods in main.app.openapi()["paths"].items():
        if path not in open_paths:
            for m in methods:
                url = path.replace("{by}", "artist").replace("{play_id}", "1").replace("{name}", "x")
                assert c.request(m, url, json={} if m == "post" else None).status_code in (401, 422), (m, path)
                checked += 1
    assert checked > 8
    for path in ("/api/tokens", "/api/plex/servers", "/api/image/1"):
        assert c.get(path).status_code == 401
    for path in ("/api/plex/start", "/api/spotify/check"):
        assert c.post(path).status_code == 401


def test_password_rules(web):
    assert web.post("/api/setup", json={"password": "another one"}).status_code == 409
    other = TestClient(main.app)
    assert other.post("/api/login", json={"password": "wrong"}).status_code == 401
    assert other.post("/api/login", json={"password": "correct horse"}).status_code == 200
    assert web.post("/api/logout").status_code == 200
    assert web.get("/api/history").status_code == 401


def test_app_token_cannot_change_settings(web):
    c = TestClient(main.app)
    h = token(web)
    assert c.get("/api/history", headers=h).status_code == 200
    assert c.get("/api/tokens", headers=h).status_code == 401
    assert c.post("/api/plex/start", headers=h).status_code == 401


# ---------- API ----------

def test_scrobble_and_read_back(web):
    c, h = TestClient(main.app), token(web)
    film = {"kind": "movie", "title": "The Matrix", "year": 1999, "played_at": T, "ids": {"imdb": "tt0133093", "tmdb": 603}}
    song = {"kind": "track", "title": "Teardrop", "artist": "Massive Attack", "album": "Mezzanine", "played_at": T + 9000}
    assert c.post("/api/scrobble", json=[film, song], headers=h).json() == {"new": 2, "merged": 0, "known": 0}
    assert c.post("/api/scrobble", json=film, headers=h).json()["known"] == 1
    got = c.get("/api/history?ids=true", headers=h).json()["plays"]
    assert [p["title"] for p in got] == ["Teardrop", "The Matrix"]
    assert got[1]["ids"] == {"imdb": "tt0133093", "tmdb": "603"}
    assert c.get("/api/top/artist", headers=h).json()[0]["name"] == "Massive Attack"
    assert c.post("/api/scrobble", json={"kind": "track", "title": "x"}, headers=h).status_code == 422
    assert "Teardrop" in c.get("/api/export?format=csv", headers=h).text
    assert len(c.get("/api/export", headers=h).text.splitlines()) == 2


def test_two_apps_sending_the_same_play_count_once(web):
    c, a, b = TestClient(main.app), token(web, "phone"), token(web, "tv")
    lb = {"listen_type": "single", "payload": [{"listened_at": T, "track_metadata": {"artist_name": "Air", "track_name": "La Femme"}}]}
    assert c.post("/1/submit-listens", json=lb, headers=a).json() == {"status": "ok"}
    c.post("/api/scrobble", headers=b, json={"kind": "track", "title": "La Femme", "artist": "Air", "played_at": T + 40})
    assert web.get("/api/totals").json()["plays"] == 1
    listens = c.get("/1/user/me/listens", headers=a).json()["payload"]["listens"]
    assert listens[0]["track_metadata"]["track_name"] == "La Femme"


def test_paging_and_timeline(web):
    songs = [{"kind": "track", "title": f"S{i}", "artist": "A", "played_at": T + i * 86400 * 20} for i in range(12)]
    web.post("/api/scrobble", json=songs)
    seen, before = [], None
    while True:
        page = web.get("/api/history", params={"limit": 5} | ({"before": before} if before else {})).json()
        seen += [p["title"] for p in page["plays"]]
        before = page["next"]
        if not before:
            break
    assert seen == [f"S{i}" for i in range(11, -1, -1)]
    line = web.get("/api/timeline?bucket=month").json()["points"]
    assert sum(p["plays"] for p in line) == 12 and line[0]["date"] == "2025-06"
    assert web.get("/api/timeline?bucket=nope").status_code == 400


def test_removing_a_play(web):
    web.post("/api/scrobble", json={"kind": "track", "title": "Oops", "artist": "A", "played_at": T})
    play = web.get("/api/history").json()["plays"][0]["id"]
    assert web.delete(f"/api/plays/{play}").status_code == 200
    assert web.get("/api/totals").json()["plays"] == 0
    assert web.delete(f"/api/plays/{play}").status_code == 404


# ---------- Spotify ----------

def spotify_entry(i):
    return {"played_at": iso(T + i * 200), "track": {"id": f"id{i}", "uri": f"spotify:track:id{i}", "name": f"Track {i}",
            "duration_ms": 200000, "artists": [{"name": "Band"}], "album": {"name": "LP", "images": [{"url": "https://i/x"}]}}}


def sign_in_spotify(web, outside):
    entries = [spotify_entry(i) for i in range(3)]

    def handler(r):
        if r.url.path == "/api/token":
            return {"access_token": "AT", "refresh_token": "RT", "expires_in": 3600}
        assert r.headers["authorization"] == "Bearer AT"
        return {"items": entries}
    outside.handler = handler
    url = httpx.URL(web.post("/api/spotify/start", json={"client_id": "a" * 32}).json()["url"])
    assert url.params["redirect_uri"] == "http://127.0.0.1:8484/spotify/callback"
    back = f"http://127.0.0.1:8484/spotify/callback?code=C&state={url.params['state']}"
    assert web.post("/api/spotify/finish", json={"url": back}).json()["error"] is None
    return entries


def test_spotify_sign_in_and_poll(web, outside):
    entries = sign_in_spotify(web, outside)
    assert web.get("/api/totals").json()["music"] == 3
    entries.append(spotify_entry(3))
    web.post("/api/spotify/check")
    assert web.get("/api/totals").json()["music"] == 4
    assert abs(web.get("/api/status").json()["spotify"]["sign_in_ends"] - time.time() - 180 * 86400) < 60


def test_spotify_rejects_other_sign_ins(web, outside):
    outside.handler = lambda r: {}
    web.post("/api/spotify/start", json={"client_id": "a" * 32})
    assert web.post("/api/spotify/finish", json={"url": "http://127.0.0.1/?code=C&state=wrong"}).status_code == 400


def test_spotify_expired_sign_in_is_reported(web, outside):
    sign_in_spotify(web, outside)
    db.put("spotify", dict(db.get("spotify"), access_expires=0))
    outside.handler = lambda r: httpx.Response(400, json={"error": "invalid_grant"})
    s = poller.run("spotify")
    assert s["sign_in"] and "Sign in again" in s["error"]


def test_spotify_gap_is_noted(web, outside):
    entries = sign_in_spotify(web, outside)
    entries[:] = [spotify_entry(i) for i in range(100, 150)]
    web.post("/api/spotify/check")
    assert "may be missing" in web.get("/api/status").json()["log"][0]["message"]


# ---------- Plex ----------

class FakePlex:
    def __init__(self):
        self.history = []

    def play(self, n, kind="track", **k):
        base = {"historyKey": f"/status/sessions/history/{n}", "viewedAt": T + n * 1000, "accountID": 1, "type": kind,
                "title": f"Item {n}", "ratingKey": str(n), "key": f"/library/metadata/{n}"}
        if kind == "track":
            base |= {"grandparentTitle": "Band", "parentTitle": "LP"}
        self.history.insert(0, base | k)

    def __call__(self, r):
        path, p = r.url.path, r.url.params
        if path == "/api/v2/pins":
            return {"id": 5, "code": "abc"}
        if path == "/api/v2/pins/5":
            return {"authToken": "ACCOUNT"}
        if path == "/api/v2/user":
            return {"uuid": "owner-uuid", "username": "me"}
        if path == "/api/v2/resources":
            return [{"clientIdentifier": "M1", "name": "Tower", "provides": "server", "owned": True, "accessToken": "SERVER",
                     "connections": [{"uri": "https://x.plex.direct:32400", "address": "192.168.1.5", "port": 32400, "local": True}]},
                    {"clientIdentifier": "M2", "name": "Friend", "provides": "server", "owned": False, "connections": []}]
        if r.url.host == "x.plex.direct":
            raise httpx.ConnectError("blocked by the router")
        assert r.url.host == "192.168.1.5"
        if path == "/identity":
            assert "x-plex-token" not in r.headers
            return {"MediaContainer": {"machineIdentifier": "M1"}}
        assert r.headers["x-plex-token"] == "SERVER"
        if path == "/accounts":
            return {"MediaContainer": {"Account": [{"id": 0, "name": ""}, {"id": 1, "name": "Me"}, {"id": 7, "name": "Kid"}]}}
        if path == "/status/sessions/history/all":
            start, size = int(p["X-Plex-Container-Start"]), int(p["X-Plex-Container-Size"])
            mine = [h for h in self.history if str(h["accountID"]) == p["accountID"]]
            return {"MediaContainer": {"Metadata": mine[start:start + size]}}
        if path.startswith("/library/metadata/"):
            known = {"9001": {"ratingKey": "9001", "year": 1995, "Guid": [{"id": "imdb://tt0113277"}, {"id": "tmdb://949"}]},
                     "9002": {"ratingKey": "9002", "Guid": [{"id": "tvdb://111"}]},
                     "9100": {"ratingKey": "9100", "Guid": [{"id": "tvdb://222"}]}}
            return {"MediaContainer": {"Metadata": [known[k] for k in path.split("/")[-1].split(",") if k in known]}}
        raise AssertionError(path)


@pytest.fixture
def plexed(web, outside):
    fake = outside.handler = FakePlex()
    for i in range(450):
        fake.play(i)
    fake.play(500, "movie", ratingKey="9001", title="Heat", thumb="/library/metadata/9001/thumb/1")
    fake.play(501, "episode", ratingKey="9002", grandparentKey="/library/metadata/9100", grandparentTitle="Show",
              parentIndex=2, index=3, title="Ep")
    fake.play(502, "clip")
    fake.play(503, accountID=7)
    assert web.post("/api/plex/start").json()["url"].startswith("https://app.plex.tv/auth#?")
    assert web.get("/api/plex/pin").json() == {"signed_in": True}
    return fake


def test_plex_reads_whole_history_then_only_new(web, outside, plexed):
    assert web.post("/api/plex/check").json()["error"] is None
    t = web.get("/api/totals").json()
    assert (t["music"], t["movie"], t["tv"]) == (450, 1, 1)
    film = web.get("/api/history?type=movie&ids=true").json()["plays"][0]
    assert film["year"] == 1995 and film["ids"]["imdb"] == "tt0113277"
    assert web.get("/api/history?type=tv&ids=true").json()["plays"][0]["show_ids"] == {"tvdb": "222"}
    outside.seen.clear()
    plexed.play(600)
    web.post("/api/plex/check")
    assert web.get("/api/totals").json()["music"] == 451
    assert sum("history" in r.url.path for r in outside.seen) == 1


def test_plex_and_trakt_agree(web, outside, plexed):
    web.post("/api/plex/check")
    rows = [{"id": 1, "watched_at": iso(T + 500_000 - 2400), "type": "movie", "movie": {"title": "Heat", "year": 1995, "ids": {"tmdb": 949}}},
            {"id": 2, "watched_at": iso(T + 501_000 + 60), "type": "episode", "show": {"title": "The Show", "ids": {"tvdb": 222}},
             "episode": {"season": 2, "number": 3, "title": "Ep", "ids": {"tvdb": 111}}}]
    upload(web, "trakt.zip", {"user/profile.json": {"name": "x"}, "watched/history-1.json": rows})
    assert finish_import()["merged"] == 2
    t = web.get("/api/totals").json()
    assert (t["movie"], t["tv"]) == (1, 1)


def direct(web, outside, claimed=True, accepts=("OWNER",), **body):
    def handler(r):
        if r.url.host == "plex.tv":
            return [] if r.url.path.endswith("resources") else {"username": "me", "uuid": "u1"}
        if r.url.path == "/identity":
            assert "x-plex-token" not in r.headers
            return {"MediaContainer": {"machineIdentifier": "M9", "claimed": claimed}}
        if r.headers.get("x-plex-token") not in accepts:
            return httpx.Response(401)
        if r.url.path == "/":
            return {"MediaContainer": {"friendlyName": "Tower"}}
        return {"MediaContainer": {"Metadata": [{"historyKey": "/h/1", "viewedAt": T, "accountID": 1, "type": "movie",
                                                 "title": "Heat"}] if "history" in r.url.path else []}}
    outside.handler = handler
    return web.post("/api/plex/address", json={"address": "http://192.168.1.5:32400/"} | body)


def test_plex_by_address_without_plex_tv(web, outside):
    db.put("plex", {"token": "OWNER"})
    assert direct(web, outside).json()["error"] is None
    assert web.get("/api/plex/servers").json() == []
    assert web.get("/api/plex/who").json() == {"uuid": "u1", "name": "me", "shared": []}
    assert web.get("/api/totals").json()["movie"] == 1
    s = web.get("/api/status").json()["plex"]
    assert s["connected"] and s["server"] == "Tower"


def test_plex_by_address_with_typed_token_or_none(web, outside):
    assert direct(web, outside, token="OWNER").status_code == 200
    assert direct(web, outside, claimed=False, accepts=(None,)).status_code == 200


def test_plex_by_address_says_what_is_wrong(web, outside):
    db.put("plex", {"token": "SOMEONE"})
    assert "different Plex account" in direct(web, outside).json()["detail"]
    assert "isn't linked to any" in direct(web, outside, claimed=False).json()["detail"]
    assert "didn't accept that token" in direct(web, outside, token="bad").json()["detail"]
    outside.handler = lambda r: httpx.Response(200, text="<html>Sign in</html>")
    assert "isn't a Plex server" in web.post("/api/plex/address", json={"address": "https://plex.me"}).json()["detail"]
    outside.handler = lambda r: (_ for _ in ()).throw(httpx.ConnectError("x"))
    assert "Nothing answered" in web.post("/api/plex/address", json={"address": "http://10.0.0.9:32400"}).json()["detail"]
    assert db.get("plex") == {"token": "SOMEONE"}


def test_signing_in_again_keeps_the_chosen_plex_user(web, outside, plexed):
    web.post("/api/plex/account", json={"id": 7})
    web.post("/api/plex/start")
    web.get("/api/plex/pin")
    assert db.get("plex")["account"] == 7 and db.get("plex")["url"]


def test_plex_failure_shows_and_clears(web, outside, plexed):
    working = outside.handler
    outside.handler = lambda r: httpx.Response(500)
    assert "500" in poller.run("plex")["error"]
    outside.handler = working
    assert poller.run("plex")["error"] is None


# ---------- imports ----------

def upload(web, name, files):
    if isinstance(files, dict):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as z:
            for n, rows in files.items():
                z.writestr(n, rows if isinstance(rows, str) else json.dumps(rows))
        files = out.getvalue()
    r = web.post("/api/import/file", files={"file": (name, files)})
    assert r.status_code == 200, r.text


def extended(end, ms=200_000, title="Track 0", artist="Band", **k):
    return {"ts": iso(end), "ms_played": ms, "master_metadata_track_name": title, "master_metadata_album_artist_name": artist,
            "master_metadata_album_album_name": "LP", "spotify_track_uri": "spotify:track:id0", "ip_addr": "1.2.3.4"} | k


def test_all_music_services_together_count_once(web, outside):
    """The same three listens from Spotify itself, its export, Last.fm twice over and ListenBrainz twice over."""
    sign_in_spotify(web, outside)
    starts = [T + i * 200 - 200 for i in range(3)]
    upload(web, "my_spotify_data.zip", {"Spotify/Streaming_History_Audio_1.json":
           [extended(s + 200, title=f"Track {i}") for i, s in enumerate(starts)] + [extended(T, ms=5000), extended(T, title=None)]})
    job = finish_import()
    assert (job["new"], job["merged"], job["skipped"]) == (0, 3, 2)

    upload(web, "lastfm.csv", "".join(f"Band,LP,Track {i},{datetime.fromtimestamp(s, timezone.utc):%d %b %Y %H:%M}\n"
                                      for i, s in enumerate(starts)).encode())
    assert finish_import()["merged"] == 3

    def lastfm(r):
        return {"recenttracks": {"@attr": {"totalPages": "1"}, "track": [{"name": "Now", "artist": {"#text": "B"}}] + [
            {"name": f"Track {i}", "artist": {"#text": "Band"}, "album": {"#text": "LP"}, "date": {"uts": str(s)}}
            for i, s in enumerate(starts)]}}
    outside.handler = lastfm
    web.post("/api/import/lastfm", json={"user": "me", "key": "k"})
    assert finish_import()["merged"] == 3

    listens = [{"listened_at": s + off, "track_metadata": {"artist_name": "Band", "track_name": f"Track {i}",
                "additional_info": {"submission_client": client}}}
               for i, s in enumerate(starts) for off, client in ((0, "lastfm importer v2"), (200, "spotify"))][::-1]
    outside.handler = lambda r: {"payload": {"count": 6} if r.url.path.endswith("listen-count") else
                                 {"listens": [] if "max_ts" in r.url.params else listens}}
    web.post("/api/import/listenbrainz", json={"user": "me"})
    assert finish_import()["merged"] == 6
    assert web.get("/api/totals").json()["plays"] == 3


def test_listenbrainz_username_is_checked_then_saved(web, outside):
    outside.handler = lambda r: httpx.Response(404, json={"code": 404})
    r = web.post("/api/import/listenbrainz", json={"user": "typo"})
    assert r.status_code == 400 and "no user called typo" in r.json()["detail"]
    s = web.get("/api/status").json()
    assert s["listenbrainz_user"] is None and not s["import"].get("name")

    one = [{"listened_at": T, "track_metadata": {"artist_name": "A", "track_name": "S"}}]
    outside.handler = lambda r: {"payload": {"count": 1} if r.url.path.endswith("listen-count") else
                                 {"listens": [] if "max_ts" in r.url.params else one}}
    assert web.post("/api/import/listenbrainz", json={"user": " me "}).json() == {"listens": 1}
    assert finish_import()["total"] == 1
    s = web.get("/api/status").json()
    assert s["listenbrainz_user"] == "me" and s["last_imports"]["lb"]["new"] == 1 and not s["last_imports"]["lb"]["running"]


def test_importing_again_adds_nothing(web):
    for expected in ({"new": 1, "known": 0}, {"new": 0, "known": 1}):
        upload(web, "x.json", json.dumps([extended(T)]).encode())
        job = finish_import()
        assert {k: job[k] for k in expected} == expected
    assert not list(db.DATA_DIR.glob("import-*"))
    with db.read() as con:
        import zlib
        assert b"1.2.3.4" not in zlib.decompress(con.execute("SELECT raw FROM events").fetchone()[0])


@pytest.mark.parametrize("text", [
    "uts,utc_time,artist,artist_mbid,album,album_mbid,track,track_mbid\n1750000001,x,Band,,LP,,Song,\n",
    "Artist;Album;AlbumId;Track;Date#me\nBand;LP;;Song;1750000001000\n",
    'Band,LP,Song,"15 Jun 2025 15:06"\n',
    "\ufeffArtist,Album,Track,Date\nBand,LP,Song,15 Jun 2025 15:06\n",
])
def test_lastfm_csv_layouts(web, text):
    upload(web, "scrobbles.csv", text.encode())
    assert finish_import()["new"] == 1
    p = web.get("/api/history").json()["plays"][0]
    assert (p["artist"], p["title"], p["album"], p["played_at"] // 60) == ("Band", "Song", "LP", T // 60)


def test_file_with_nothing_useful(web):
    upload(web, "x.json", b'[{"hello": 1}]')
    assert finish_import()["error"] == "Nothing to import was found."
    upload(web, "x.csv", b"a,b\n1,2\n")
    assert "columns" in finish_import()["error"]


def test_simkl(web, outside):
    def handler(r):
        if r.url.path == "/sync/activities":
            return {"all": "2026-01-01T00:00:00Z"}
        if r.url.path == "/oauth2/device":
            return {"device_code": "D", "user_code": "AB-CD", "verification_uri": "https://simkl.com/pin", "interval": 5}
        if r.url.path == "/oauth2/token":
            return {"access_token": "S"} if handler.approved else httpx.Response(400, json={"error": "authorization_pending"})
        if r.url.path.endswith("movies"):
            return {"movies": [{"status": "completed", "last_watched_at": iso(T), "movie": {"title": "Heat", "year": 1995, "ids": {"simkl": 1, "tmdb": "949"}}},
                               {"status": "completed", "last_watched_at": "1970-01-01T00:00:01Z", "movie": {"title": "Old", "ids": {"simkl": 2}}}]}
        if r.url.path.endswith("shows"):
            return {"shows": [{"status": "watching", "show": {"title": "Show", "ids": {"simkl": 3, "tvdb": 222}},
                               "seasons": [{"number": 1, "episodes": [{"number": 1, "watched_at": iso(T)}, {"number": 2}]}]}]}
        return httpx.Response(200, content=b"null", headers={"content-type": "application/json"})
    handler.approved = False
    outside.handler = handler
    assert web.post("/api/import/simkl/start", json={"client_id": "c"}).json()["code"] == "AB-CD"
    assert web.post("/api/import/simkl/check").json() == {"signed_in": False}
    handler.approved = True
    assert web.post("/api/import/simkl/check").json() == {"signed_in": True}
    job = finish_import()
    assert (job["new"], job["skipped"], job["error"]) == (2, 1, None)


# ---------- safety ----------

def test_backup_is_a_working_copy(web):
    web.post("/api/scrobble", json={"kind": "track", "title": "S", "artist": "A", "played_at": T})
    import sqlite3
    copy = sqlite3.connect(db.backup())
    assert copy.execute("SELECT COUNT(*) FROM plays").fetchone()[0] == 1


def test_only_plex_library_pictures_are_fetched(outside):
    db.put("plex", {"url": "http://p", "server_token": "t"})
    outside.handler = lambda r: pytest.fail("should not be fetched")
    for bad in ("/accounts", "/library/../accounts", "http://evil/library/x", "/library/x?url=http://evil"):
        assert plex.image(bad) is None


# ---------- installing as an app ----------

def test_app_can_be_installed():
    c = TestClient(main.app)
    page = c.get("/").text
    assert 'rel="manifest" href="/static/manifest.webmanifest"' in page
    r = c.get("/static/manifest.webmanifest")
    assert r.headers["content-type"].startswith("application/manifest+json")
    m = r.json()
    assert m["display"] == "standalone" and {"192x192", "512x512"} <= {i["sizes"] for i in m["icons"]}
    for icon in m["icons"]:
        got = c.get(icon["src"])
        size = int.from_bytes(got.content[16:20], "big")
        assert got.headers["content-type"] == "image/png" and icon["sizes"] == f"{size}x{size}"
    worker = c.get("/sw.js")
    assert worker.headers["content-type"].startswith("text/javascript") and worker.headers["cache-control"] == "no-cache"


def test_browsers_pick_up_a_new_version(web, monkeypatch):
    monkeypatch.setattr(main, "BUILD", "abc1234")
    page = web.get("/")
    assert "/static/app.js?v=abc1234" in page.text and "/static/style.css?v=abc1234" in page.text
    assert page.headers["cache-control"] == "no-cache"
    assert web.get("/static/app.js?v=abc1234").headers["cache-control"] == "no-cache"
    assert web.get("/api/status").json()["build"] == "abc1234"
