"""ListenBrainz and Simkl, kept up to date after the first import."""
import time

import httpx

from . import db, importers, ingest, poller

LISTENS = "https://api.listenbrainz.org/1/user/{}/listens"


def _add(groups):
    counts = {"new": 0, "merged": 0, "known": 0, "skipped": 0}
    for source, reports, skipped in groups:
        counts["skipped"] += skipped
        for k, n in ingest.add_many(source, reports).items():
            counts[k] += n
    return counts


class ListenBrainz:
    """Reads the newest listens until it meets ones it has. The last 100 are always looked at, for late arrivals."""
    @staticmethod
    def poll():
        user, pages, before, size = db.get("listenbrainz")["user"], [], None, 100
        with httpx.Client(timeout=60, headers=importers.AGENT) as http, db.read() as con:
            while True:
                r = importers._get(http, LISTENS.format(user), params={"count": size} | ({"max_ts": before} if before else {}))
                if r.status_code == 404:
                    raise ValueError(f"ListenBrainz has no user called {user} any more.")
                r.raise_for_status()
                listens = r.json()["payload"]["listens"]
                pages += listens
                rows = [x for x in map(importers.listenbrainz_row, listens) if x]
                if len(listens) < size or any(con.execute("SELECT 1 FROM events WHERE source=? AND source_id=?",
                                                          (source, report["source_id"])).fetchone() for source, report in rows):
                    break
                before, size = listens[-1]["listened_at"], 1000
        return _add(importers._grouped(pages, importers.listenbrainz_row))


class Simkl:
    """Asks what changed, then fetches only that. Simkl wants no more than one check a day from an app like this."""
    @staticmethod
    def poll():
        cfg = db.get("simkl")
        with httpx.Client(timeout=120, headers=importers.AGENT) as http:
            if cfg["expires"] < time.time() + 86400:
                r = http.post(f"{importers.SIMKL}/oauth2/token", params=importers._simkl(cfg["client_id"]), data={
                    "grant_type": "refresh_token", "refresh_token": cfg["refresh_token"], "client_id": cfg["client_id"]})
                if r.status_code in (400, 401):
                    raise ValueError("Your Simkl sign-in has ended. Sign in again under Bring in older history.")
                r.raise_for_status()
                cfg = importers.simkl_keep(cfg["client_id"], r.json(), cfg)
            http.headers["Authorization"] = f"Bearer {cfg['access_token']}"
            seen = importers.simkl_activities(http, cfg["client_id"])
            if seen["all"] == cfg["activities"]["all"]:
                return {"new": 0, "merged": 0, "known": 0, "skipped": 0}
            counts = _add(importers.simkl_pull(http, cfg["client_id"], cfg["activities"]["all"]))
        db.put("simkl", cfg | {"activities": seen})  # only now, so a failure is fetched again
        return counts


def sign_out_simkl():
    cfg = db.get("simkl")
    try:
        if cfg:
            httpx.post(f"{importers.SIMKL}/oauth2/revoke", params=importers._simkl(cfg["client_id"]), headers=importers.AGENT, timeout=5,
                       data={"client_id": cfg["client_id"], "token": cfg["refresh_token"]})
    except httpx.HTTPError:
        pass


poller.register("listenbrainz", ListenBrainz, "ListenBrainz", 15 * 60)
poller.register("simkl", Simkl, "Simkl", 86400)
