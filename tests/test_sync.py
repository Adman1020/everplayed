import time
from datetime import datetime, timezone

import httpx
import pytest

from everplayed import alerts, db, poller
from .conftest import T
from .test_app import finish_import, outside, web  # noqa: F401


def total(web):  # noqa: F811
    return web.get("/api/totals").json()["plays"]


class Brainz:
    def __init__(self, n):
        self.at, self.asked = [T + i * 300 for i in range(n)], []

    def __call__(self, r):
        if r.url.path.endswith("listen-count"):
            return {"payload": {"count": len(self.at)}}
        self.asked.append(int(r.url.params["count"]))
        older = [t for t in sorted(self.at, reverse=True) if t < int(r.url.params.get("max_ts", 1 << 40))][:self.asked[-1]]
        return {"payload": {"listens": [{"listened_at": t, "track_metadata": {"artist_name": "A", "track_name": f"S{t}"}} for t in older]}}


def test_listenbrainz_stays_in_sync(web, outside):  # noqa: F811
    lb = outside.handler = Brainz(1500)
    assert web.post("/api/sync/listenbrainz", json={"on": True}).status_code == 400
    web.post("/api/import/listenbrainz", json={"user": "me"})
    finish_import()
    assert poller.connected("listenbrainz") and total(web) == 1500
    lb.asked.clear()
    lb.at += [T + 900_000, T + 449_500]                       # one new, one that arrived late
    assert poller.run("listenbrainz")["error"] is None
    assert total(web) == 1502 and lb.asked == [100]
    lb.at += [T + 1_000_000 + i * 300 for i in range(1200)]   # after being off for a while
    poller.run("listenbrainz")
    assert total(web) == 2702
    web.post("/api/sync/listenbrainz", json={"on": False})
    assert not poller.connected("listenbrainz") and db.get("listenbrainz_user") == "me"


def test_a_failed_import_does_not_start_syncing(web, outside):  # noqa: F811
    outside.handler = lambda r: {"payload": {"count": 5}} if r.url.path.endswith("count") else httpx.Response(400)
    web.post("/api/import/listenbrainz", json={"user": "me"})
    assert finish_import()["error"] and not poller.connected("listenbrainz")


class Simkl:
    def __init__(self):
        self.all, self.films, self.asked, self.token, self.fail = "2026-01-01T00:00:00Z", [], [], "one", False

    def film(self, n, at):
        iso = datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.films.append({"status": "completed", "last_watched_at": iso, "movie": {"title": f"Film {n}", "year": 2000, "ids": {"simkl": n}}})

    def __call__(self, r):
        path = r.url.path
        if path == "/oauth2/device":
            return {"device_code": "D", "user_code": "AB", "verification_uri": "https://simkl.com/pin"}
        if path == "/oauth2/token":
            if b"refresh_token" in r.content:
                self.token = "two"
            return {"access_token": self.token, "refresh_token": "R", "expires_in": 604800}
        self.asked.append((path, r.url.params.get("date_from")))
        if r.headers["authorization"] != f"Bearer {self.token}":
            return httpx.Response(401)
        if path == "/sync/activities":
            return {"all": self.all}
        if self.fail:
            return httpx.Response(400)
        return {"movies": self.films} if path.endswith("movies") else {}


@pytest.fixture
def simkl(web, outside):  # noqa: F811
    s = outside.handler = Simkl()
    s.film(1, T)
    web.post("/api/import/simkl/start", json={"client_id": "c"})
    web.post("/api/import/simkl/check")
    assert finish_import()["new"] == 1
    s.asked.clear()
    return s


def test_simkl_fetches_only_changes(web, simkl):  # noqa: F811
    assert poller.connected("simkl")
    poller.run("simkl")
    assert simkl.asked == [("/sync/activities", None)]
    simkl.all, simkl.fail = "2026-01-02T00:00:00Z", True
    simkl.film(2, T + 90000)
    assert poller.run("simkl")["error"]
    simkl.fail = False                                       # a failed check is fetched again
    poller.run("simkl")
    assert total(web) == 2 and simkl.asked[-1] == ("/sync/all-items/anime", "2026-01-01T00:00:00Z")
    assert db.get("simkl")["activities"]["all"] == "2026-01-02T00:00:00Z"


def test_simkl_sign_in_is_renewed(web, simkl):  # noqa: F811
    db.put("simkl", db.get("simkl") | {"expires": 0})
    assert poller.run("simkl")["error"] is None
    assert db.get("simkl")["access_token"] == "two" and db.get("simkl")["activities"]


def test_simkl_is_asked_once_a_day_even_after_a_restart(web, simkl):  # noqa: F811
    poller._next["simkl"] = 0.0
    assert not poller._due("simkl")
    db.put("status_simkl", {"ok_at": int(time.time()) - 90000, "error": None})
    assert poller._due("simkl")


def test_daily_checks_are_not_mistaken_for_stuck_ones(web, simkl, monkeypatch):  # noqa: F811
    monkeypatch.setattr(alerts, "started", 0)
    now = time.time()
    db.put("status_simkl", {"ok_at": now, "error": None})
    assert not list(alerts.due({}, now + 30 * 3600))
    assert list(alerts.due({}, now + 4 * 86400))
