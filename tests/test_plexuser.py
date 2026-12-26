"""Plex without owning a server: account history and shared servers."""
from datetime import datetime, timezone

import httpx
import pytest

from everplayed import db, plex, plexuser, poller
from .conftest import T
from .test_app import outside, web  # noqa: F401

HEAT, EP, SHOW = "5d776825880197001ec90a8f", "5d9c1275e98e47001eb0da5e", "5d9c086c46115600200aa2fe"


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


class FakePlexTv:
    """An account that owns nothing, with one server shared by a friend."""
    def __init__(self):
        self.uuid, self.nodes, self.sections, self.error = "abc123def4567890", [], {}, None
        self.shared, self.friend_up, self.batch = True, True, True

    def watch(self, n, at, kind="MOVIE", mid=HEAT, title="Heat"):
        self.nodes.insert(0, {"id": f"act{n}", "date": iso(at), "metadataItem": {"id": mid, "type": kind, "title": title}})

    def __call__(self, r):
        host, path, p = r.url.host, r.url.path, r.url.params
        if host == "plex.tv":
            if path == "/api/v2/pins":
                return {"id": 5, "code": "abc"}
            if path == "/api/v2/pins/5":
                return {"authToken": "ACCOUNT"}
            if path == "/api/v2/user":
                return {"uuid": self.uuid, "username": "guest"}
            return [{"clientIdentifier": "FRIEND", "name": "Friend's Plex", "provides": "server", "owned": False,
                     "accessToken": "SHARED", "connections": [
                         {"uri": "https://lan.plex.direct:32400", "address": "192.168.0.2", "port": 32400, "local": True},
                         {"uri": "https://wan.plex.direct:32400", "address": "8.8.8.8", "port": 32400}]}] if self.shared else []
        if host == "community.plex.tv":
            assert r.headers["x-plex-token"] == "ACCOUNT"
            if self.error:
                return {"errors": [{"message": self.error}]}
            import json
            v = json.loads(r.content)["variables"]
            assert v["uuid"] == self.uuid
            start = int(v.get("after", 0))
            return {"data": {"user": {"watchHistory": {"nodes": self.nodes[start:start + v["first"]], "pageInfo": {
                "hasNextPage": start + v["first"] < len(self.nodes), "endCursor": str(start + v["first"])}}}}}
        if host == "metadata.provider.plex.tv":
            known = {HEAT: {"ratingKey": HEAT, "guid": f"plex://movie/{HEAT}", "title": "Heat", "year": 1995,
                            "thumb": "https://img/heat.jpg", "Guid": [{"id": "imdb://tt0113277"}, {"id": "tmdb://949"}]},
                     EP: {"ratingKey": EP, "guid": f"plex://episode/{EP}", "title": "Pilot", "grandparentTitle": "Show",
                          "grandparentRatingKey": SHOW, "parentIndex": 1, "index": 1, "Guid": [{"id": "tvdb://111"}]},
                     SHOW: {"ratingKey": SHOW, "guid": f"plex://show/{SHOW}", "title": "Show", "Guid": [{"id": "tvdb://222"}]}}
            asked = path.split("/")[-1].split(",")
            if len(asked) > 1 and not self.batch:
                return httpx.Response(400)
            got = [known[k] for k in asked if k in known]
            return {"MediaContainer": {"Metadata": got}} if got else httpx.Response(404)
        if not self.friend_up or host != "wan.plex.direct":
            raise httpx.ConnectError("down")
        if path == "/identity":
            assert "x-plex-token" not in r.headers
            return {"MediaContainer": {"machineIdentifier": "FRIEND"}}
        assert r.headers["x-plex-token"] == "SHARED"
        if path == "/library/sections":
            return {"MediaContainer": {"Directory": [{"key": "1", "type": "movie"}, {"key": "2", "type": "show"},
                                                     {"key": "3", "type": "artist"}, {"key": "4", "type": "photo"}]}}
        assert p["sort"] == "lastViewedAt:desc"
        rows = sorted(self.sections.get(path.split("/")[3], []), key=lambda m: -m.get("lastViewedAt", 0))
        start = int(p["X-Plex-Container-Start"])
        return {"MediaContainer": {"Metadata": rows[start:start + int(p["X-Plex-Container-Size"])]}}


@pytest.fixture
def tv(web, outside):  # noqa: F811
    outside.handler = FakePlexTv()
    return outside.handler


def sign_in(web):  # noqa: F811
    web.post("/api/plex/start")
    assert web.get("/api/plex/pin").json() == {"signed_in": True}


def totals(web):  # noqa: F811
    t = web.get("/api/totals").json()
    return t["music"], t["movie"], t["tv"]


def film(at, count=1, **k):
    return {"ratingKey": "10", "title": "Heat", "year": 1995, "guid": f"plex://movie/{HEAT}", "viewCount": count, "lastViewedAt": at} | k


def test_no_server_starts_account_history_by_itself(web, tv):  # noqa: F811
    tv.watch(1, T)
    tv.watch(2, T + 90000, "EPISODE", EP, "Pilot")
    tv.watch(3, T + 90001, "SEASON", "zzz", "Season 1")
    sign_in(web)
    assert poller.connected("plex_account") and not poller.connected("plex")
    assert poller.run("plex_account")["error"] is None
    assert totals(web) == (0, 1, 1)
    e, f = web.get("/api/history?ids=true").json()["plays"]
    assert (e["show"], e["season"], e["episode"], e["show_ids"]["tvdb"]) == ("Show", 1, 1, "222")
    assert (f["year"], f["ids"]["imdb"], f["image"]) == (1995, "tt0113277", "https://img/heat.jpg")


@pytest.mark.parametrize("batch", [True, False])
def test_account_history_reads_everything_then_only_new(web, outside, tv, batch):  # noqa: F811
    tv.batch = batch
    for i in range(120):
        tv.watch(i, T + i * 86400, *(("EPISODE", EP, "Pilot") if i % 2 else ()))
    sign_in(web)
    poller.run("plex_account")
    assert sum(totals(web)) == 120
    outside.seen.clear()
    tv.watch(500, T + 500 * 86400)
    poller.run("plex_account")
    assert sum(totals(web)) == 121
    assert sum(r.url.host == "community.plex.tv" for r in outside.seen) == 1


def test_account_history_problems_are_explained(web, tv):  # noqa: F811
    sign_in(web)
    tv.error = "Not allowed"
    assert "Not allowed" in poller.run("plex_account")["error"]
    assert "Sync My Watch State" in poller.run("plex_account")["error"]
    tv.error = None
    assert poller.run("plex_account")["error"] is None
    assert web.get("/api/status").json()["plex_account"]["has_plays"] is False


def share(web):  # noqa: F811
    assert web.get("/api/plex/shared").json()[0]["name"] == "Friend's Plex"
    r = web.post("/api/plex/shared", json={"id": "FRIEND", "on": True})
    assert r.status_code == 200, r.text
    return r.json()


def test_shared_server_records_when_the_count_rises(web, tv):  # noqa: F811
    song = {"ratingKey": "30", "title": "Song", "grandparentTitle": "Band", "parentTitle": "LP", "viewCount": 3, "lastViewedAt": T}
    tv.sections = {"1": [film(T), film(0, 0, ratingKey="11", title="Never seen") | {"lastViewedAt": 0}], "3": [song]}
    sign_in(web)
    assert share(web)["error"] is None
    assert totals(web) == (1, 1, 0)

    song |= {"viewCount": 4, "lastViewedAt": T + 5000}                       # played again
    tv.sections["1"][0] |= {"lastViewedAt": T + 90000, "viewOffset": 60000}   # started again
    poller.run("plex_shared")
    assert totals(web) == (2, 1, 0)
    del tv.sections["1"][0]["viewOffset"]                                     # given up on: count unchanged
    poller.run("plex_shared")
    assert totals(web) == (2, 1, 0)
    tv.sections["1"][0] |= {"viewCount": 2, "lastViewedAt": T + 200000}       # finished
    poller.run("plex_shared")
    poller.run("plex_shared")
    assert totals(web) == (2, 2, 0)


def test_large_shared_library(web, tv):  # noqa: F811
    tv.sections = {"3": [{"ratingKey": str(i), "title": f"S{i}", "grandparentTitle": "B", "viewCount": 1, "lastViewedAt": T + i * 900}
                         for i in range(450)] + [{"ratingKey": f"9{i:04}", "title": "x", "grandparentTitle": "B"} for i in range(300)]}
    sign_in(web)
    share(web)
    assert totals(web)[0] == 450


def test_both_routes_count_a_film_once(web, tv):  # noqa: F811
    tv.watch(1, T + 300, title="Heat (Director's Cut)")
    tv.sections = {"1": [film(T, title="Heat [4K]", year=None)]}
    sign_in(web)
    poller.run("plex_account")
    share(web)
    assert totals(web) == (0, 1, 0)


def test_friends_server_down_then_unshared(web, tv):  # noqa: F811
    tv.sections = {"1": [film(T)]}
    sign_in(web)
    share(web)
    tv.friend_up = False
    assert "Friend's Plex: Can't reach this server" in poller.run("plex_shared")["error"]
    tv.friend_up = True
    assert poller.run("plex_shared")["error"] is None
    tv.shared, tv.friend_up = False, False
    assert "no longer shared" in poller.run("plex_shared")["error"]
    assert web.get("/api/plex/shared").json() == [{"id": "FRIEND", "name": "Friend's Plex", "on": True}]
    web.post("/api/plex/shared", json={"id": "FRIEND", "on": False})
    assert not poller.connected("plex_shared") and totals(web) == (0, 1, 0)


def test_signing_in_as_someone_else_drops_the_old_access(web, tv):  # noqa: F811
    sign_in(web)
    share(web)
    tv.uuid = "someone-else-9999"
    sign_in(web)
    assert db.get("plex_shared") is None
    assert db.get("plex_account")["uuid"] == "someone-else-9999"


def test_disconnecting_plex_stops_every_route(web, tv):  # noqa: F811
    sign_in(web)
    share(web)
    web.delete("/api/connections/plex")
    assert not any(poller.connected(n) for n in ("plex", "plex_account", "plex_shared"))


def test_pictures_come_from_the_right_server(web, tv, monkeypatch):  # noqa: F811
    tv.sections = {"1": [film(T, thumb="/library/metadata/10/thumb/1")]}
    sign_in(web)
    share(web)
    asked = []
    monkeypatch.setattr(plex, "image", lambda path, server=None: asked.append((path, server)) or (b"x", "image/png"))
    p = web.get("/api/history").json()["plays"][0]
    assert web.get(p["image"]).status_code == 200
    assert asked == [("/library/metadata/10/thumb/1", "FRIEND")]


def test_owner_is_not_switched_over(web, outside):  # noqa: F811
    from .test_app import FakePlex
    outside.handler = FakePlex()
    sign_in(web)
    assert poller.connected("plex") and not poller.connected("plex_account")
    assert plexuser.Account.source() is None
