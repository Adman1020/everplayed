"""Plex for people who don't own a server. Two independent routes, both reading only the signed-in person's own plays.

Account: the watch history Plex keeps for the account (films and TV, on any server). This is the undocumented API behind
Plex's own web app, so it asks for as few fields as possible and gets the rest from Plex's metadata service.

Shared: a server someone shares with you won't show its play log, but does say how often and when *you* last played each
item (music too). A play is recorded when that count goes up.
"""
import re
from datetime import datetime

import httpx

from . import db, ingest, plex

COMMUNITY = "https://community.plex.tv/api"
METADATA = "https://metadata.provider.plex.tv/library/metadata"
QUERY = """query GetWatchHistoryHub($uuid: ID!, $first: PaginationInt!, $after: String) {
  user(id: $uuid) { watchHistory(first: $first, after: $after) {
    nodes { id date metadataItem { id title type } } pageInfo { hasNextPage endCursor } } } }"""
SYNC_HINT = "Turn on “Sync My Watch State and Ratings” in your Plex account settings."
SECTIONS = {"movie": (1, "movie"), "show": (4, "episode"), "artist": (10, "track")}


def _token():
    token = (db.get("plex") or {}).get("token")
    if not token:
        raise ValueError("Sign in to Plex first.")
    return token


def signed_in():
    """After each Plex sign-in: keep to that person's plays, and start account history if they have no server."""
    uuid = plex.who()["uuid"]
    shared = db.get("plex_shared") or {}
    if any(s["user"] != uuid for s in shared.values()):
        db.put("plex_shared", None)  # that access belonged to someone else
    db.put("status_plex_shared", None)
    if db.get("plex_account") or not (db.get("plex").get("url") or plex.servers()):
        db.put("plex_account", {"uuid": uuid})
        db.put("status_plex_account", None)


def _known(source):
    def check(con, source_id):
        return con.execute("SELECT 1 FROM events WHERE source=? AND source_id=?", (source, source_id)).fetchone()
    return check


# ---------- account history ----------

class Account:
    @staticmethod
    def turn_on():
        db.put("plex_account", {"uuid": plex.who()["uuid"]})
        db.put("status_plex_account", None)

    @staticmethod
    def source():
        cfg = db.get("plex_account")
        return cfg and f"plex-account:{cfg['uuid'][:12]}"

    @staticmethod
    def poll():
        source, uuid, token = Account.source(), db.get("plex_account")["uuid"], _token()
        known, fresh, after = _known(source), [], None
        with plex.client(60) as http, db.read() as con:
            while True:
                r = http.post(COMMUNITY, headers=plex.headers(token), json={
                    "operationName": "GetWatchHistoryHub", "query": QUERY,
                    "variables": {"uuid": uuid, "first": 50} | ({"after": after} if after else {})})
                if r.status_code == 401:
                    raise ValueError("Plex no longer accepts this sign-in. Sign in to Plex again.")
                history = _history(r)
                nodes = history.get("nodes") or []
                fresh += [n for n in nodes if not known(con, n["id"])]
                page = history.get("pageInfo") or {}
                # Newest first, so a page with something already stored is where the last check got to.
                if any(known(con, n["id"]) for n in nodes) or not page.get("hasNextPage") or page.get("endCursor") == after:
                    break
                after = page["endCursor"]
            wanted = [n for n in fresh if _kind(n)]
            wanted.sort(key=lambda n: n["date"])
            counts = {"new": 0, "merged": 0, "known": 0, "skipped": 0}
            # Oldest first in slices: if a long first run is interrupted, the next one carries on from there.
            for i in range(0, len(wanted), 200):
                part = wanted[i:i + 200]
                meta = _details(http, token, {n["metadataItem"]["id"] for n in part})
                shows = _details(http, token, {m["grandparentRatingKey"] for m in meta.values() if m.get("grandparentRatingKey")})
                for k, n in ingest.add_many(source, [_account_report(n, meta, shows) for n in part]).items():
                    counts[k] += n
        return counts


def _history(r):
    try:
        body = r.json()
    except ValueError:
        body = {}
    if body.get("errors"):
        said = str(body["errors"][0].get("message") or "an error")[:200]
        raise ValueError(f"Plex wouldn't give your watch history. It said: {said} {SYNC_HINT}")
    r.raise_for_status()
    user = (body.get("data") or {}).get("user") or {}
    if user.get("watchHistory") is None:
        raise ValueError(f"Plex has no watch history for this account. {SYNC_HINT}")
    return user["watchHistory"]


def _kind(node):
    kind = str((node.get("metadataItem") or {}).get("type") or "").lower()
    return kind if kind in ("movie", "episode") and node.get("date") else None


def _details(http, token, ids):
    """Plex's own details by ID. Several at a time, or one by one for any that didn't come back."""
    found, ids = {}, sorted(i for i in ids if re.fullmatch(r"[\w-]+", str(i)))

    def fetch(some):
        r = http.get(f"{METADATA}/{','.join(some)}", headers=plex.headers(token), params={"includeGuids": 1})
        if r.status_code in (400, 404):
            return
        r.raise_for_status()
        for m in r.json()["MediaContainer"].get("Metadata", []):
            found[str(m["ratingKey"])] = m
    for i in range(0, len(ids), 20):
        part = ids[i:i + 20]
        fetch(part)
        for one in part:
            if len(part) > 1 and one not in found:
                fetch([one])
    return found


def _web(url):
    return url if str(url or "").startswith("https://") else None


def _account_report(node, meta, shows):
    item, kind = node["metadataItem"], _kind(node)
    m = meta.get(item["id"], {})
    r = {"kind": kind, "title": m.get("title") or item.get("title"), "source_id": node["id"],
         "played_at": int(datetime.fromisoformat(node["date"].replace("Z", "+00:00")).timestamp()),
         "duration_ms": m.get("duration"), "ids": plex.guids(m) | {"plex": item["id"]}, "raw": node}
    if kind == "movie":
        return r | {"year": m.get("year"), "image": _web(m.get("thumb"))}
    show = shows.get(str(m.get("grandparentRatingKey")), {})
    return r | {"show": m.get("grandparentTitle"), "season": m.get("parentIndex"), "episode": m.get("index"),
                "show_ids": plex.guids(show) | {"plex": m.get("grandparentRatingKey")}, "show_year": show.get("year"),
                "show_image": _web(m.get("grandparentThumb") or show.get("thumb"))}


# ---------- servers shared with you ----------

class Shared:
    @staticmethod
    def turn_on(server_id, address=None):
        server = next((s for s in plex.servers(owned=False) if s["id"] == server_id), None)
        if not server:
            raise ValueError("That server isn't shared with your Plex account.")
        url = plex.reachable(server, address, away_first=True)
        if not url:
            raise ValueError(f"Can't reach {server['name']} from here. It may be switched off, or only reachable from "
                             "its own home network.")
        cfg = db.get("plex_shared") or {}
        cfg[server_id] = {"name": server["name"], "url": url, "token": server["token"], "manual": address or None,
                          "user": plex.who()["uuid"]}
        db.put("plex_shared", cfg)
        db.put("status_plex_shared", None)

    @staticmethod
    def turn_off(server_id):
        cfg = db.get("plex_shared") or {}
        cfg.pop(server_id, None)
        db.put("plex_shared", cfg or None)
        db.put("status_plex_shared", None)

    @staticmethod
    def poll():
        counts, problems = {"new": 0, "merged": 0, "known": 0, "skipped": 0}, []
        for server_id, s in (db.get("plex_shared") or {}).items():
            try:
                for k, n in _poll_shared(server_id, s).items():
                    counts[k] += n
            except (httpx.HTTPError, ValueError, KeyError) as e:
                # One friend's server being off mustn't stop the others.
                problems.append(f"{s['name']}: {_look_again(server_id, s, e)}")
        if problems:
            raise ValueError(" ".join(problems))
        return counts


def _look_again(server_id, s, error):
    """Find the server's new address or token for the next try. Returns what to tell the person."""
    try:
        server = next((x for x in plex.servers(owned=False) if x["id"] == server_id), None)
        if not server:
            return "This server is no longer shared with you. Turn it off in settings."
        url = plex.reachable(server, s.get("manual"), away_first=True)
        if not url:
            return "Can't reach this server at the moment."
        cfg = db.get("plex_shared") or {}
        if server_id in cfg:
            cfg[server_id] |= {"url": url, "token": server["token"]}
            db.put("plex_shared", cfg)
    except (httpx.HTTPError, ValueError, KeyError):
        return "Can't reach Plex at the moment."
    if isinstance(error, httpx.HTTPStatusError):
        return f"It answered with error {error.response.status_code}."
    return "The last check didn't finish."


def _poll_shared(server_id, s):
    source = f"plex-shared:{server_id[:12]}:{s['user'][:6]}"
    counts, headers = {"new": 0, "merged": 0, "known": 0, "skipped": 0}, plex.headers(s["token"])
    with plex.client(60) as http, db.read() as con:
        r = http.get(f"{s['url']}/library/sections", headers=headers)
        r.raise_for_status()
        for section in r.json()["MediaContainer"].get("Directory", []):
            if section.get("type") in SECTIONS:
                number, kind = SECTIONS[section["type"]]
                fresh = _section(http, con, f"{s['url']}/library/sections/{section['key']}/all", headers, number, source)
                for k, n in ingest.add_many(source, [_shared_report(m, kind, server_id) for m in fresh]).items():
                    counts[k] += n
    return counts


def _section(http, con, url, headers, number, source):
    known, fresh, start = _known(source), [], 0
    while True:
        r = http.get(url, headers=headers, params={
            "type": number, "sort": "lastViewedAt:desc", "includeGuids": 1,
            "X-Plex-Container-Start": start, "X-Plex-Container-Size": plex.PAGE})
        r.raise_for_status()
        page = r.json()["MediaContainer"].get("Metadata", [])
        caught_up = len(page) < plex.PAGE
        for m in page:
            if not m.get("lastViewedAt"):
                caught_up = True  # the rest has never been played
            elif not m.get("viewCount") or m.get("viewOffset"):
                continue  # started, but not finished
            elif known(con, _play_id(m)):
                caught_up = True
            elif not _same_count(con, source, m):
                fresh.append(m)
        if caught_up:
            return fresh
        start += len(page)


def _play_id(m):
    return f"{m['ratingKey']}|{m['viewCount']}|{m['lastViewedAt']}"


def _same_count(con, source, m):
    """True if the latest stored play has this count, so the item was only opened again, not finished again."""
    prefix = f"{m['ratingKey']}|"
    row = con.execute("SELECT source_id FROM events WHERE source=? AND source_id>=? AND source_id<? ORDER BY played_at DESC"
                      " LIMIT 1", (source, prefix, prefix[:-1] + "}")).fetchone()
    return bool(row) and row[0].split("|")[1] == str(m["viewCount"])


def _shared_report(m, kind, server_id):
    def picture(path):
        return f"plex@{server_id}:{path}" if str(path or "").startswith("/library/") else None
    r = {"kind": kind, "title": m.get("title"), "played_at": int(m["lastViewedAt"]), "source_id": _play_id(m),
         "duration_ms": m.get("duration"), "ids": plex.guids(m), "raw": {k: v for k, v in m.items() if k != "Media"}}
    if kind == "track":
        return r | {"artist": m.get("originalTitle") or m.get("grandparentTitle"), "album": m.get("parentTitle"), "ids": {},
                    "image": picture(m.get("parentThumb") or m.get("thumb"))}
    if kind == "episode":
        return r | {"show": m.get("grandparentTitle"), "season": m.get("parentIndex"), "episode": m.get("index"),
                    "show_ids": plex.guids({"guid": m.get("grandparentGuid")}), "show_image": picture(m.get("grandparentThumb"))}
    return r | {"year": m.get("year"), "image": picture(m.get("thumb"))}
