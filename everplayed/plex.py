"""Plex: sign in with plex.tv, then read the server's own play history. No webhooks or Plex Pass."""
import re
import secrets
from urllib.parse import urlencode

import httpx

from . import __version__, db, ingest

TV = "https://plex.tv/api/v2"
PAGE = 200
KINDS = {"track": "track", "movie": "movie", "episode": "episode"}


def client_id():
    cid = db.get("plex_client_id")
    if not cid:
        cid = secrets.token_hex(16)
        db.put("plex_client_id", cid)
    return cid


def headers(token=None):
    h = {"Accept": "application/json", "X-Plex-Product": "Everplayed", "X-Plex-Version": __version__,
         "X-Plex-Client-Identifier": client_id()}
    if token:
        h["X-Plex-Token"] = token
    return h


def client(timeout=30):
    return httpx.Client(timeout=timeout)


def begin() -> dict:
    with client() as http:
        r = http.post(f"{TV}/pins", params={"strong": "true"}, headers=headers())
        r.raise_for_status()
    pin = r.json()
    db.put("plex_pending", pin["id"])
    return {"url": "https://app.plex.tv/auth#?" + urlencode({
        "clientID": client_id(), "code": pin["code"], "context[device][product]": "Everplayed"})}


def check() -> bool:
    """True once the person has approved the sign-in on plex.tv."""
    pin = db.get("plex_pending")
    if not pin:
        return False
    with client() as http:
        r = http.get(f"{TV}/pins/{pin}", headers=headers())
        if r.status_code == 404:
            db.put("plex_pending", None)
            raise ValueError("That sign-in has expired. Start it again.")
        r.raise_for_status()
    token = r.json().get("authToken")
    if not token:
        return False
    db.put("plex", {"token": token})
    db.put("plex_pending", None)
    found = servers()
    if len(found) == 1:
        use_server(found[0]["id"])
    return True


def servers() -> list:
    """Plex servers this account owns. Only owners can read play history."""
    with client() as http:
        r = http.get(f"{TV}/resources", params={"includeHttps": 1}, headers=headers(db.get("plex")["token"]))
        r.raise_for_status()
    return [{"id": s["clientIdentifier"], "name": s["name"], "token": s.get("accessToken"),
             "connections": s.get("connections", [])}
            for s in r.json() if "server" in (s.get("provides") or "").split(",") and s.get("owned")]


def _reachable(server, manual=None):
    if manual:
        candidates = [manual.rstrip("/")]
    else:
        local = [c for c in server["connections"] if c.get("local")]
        away = [c for c in server["connections"] if not c.get("local") and not c.get("relay")]
        # Secure address first. Routers often block plex.direct names, so fall back to plain HTTP at home only.
        candidates = [c["uri"] for c in local] + [f"http://{c['address']}:{c['port']}" for c in local]
        candidates += [c["uri"] for c in away if c["uri"].startswith("https://")]
    with client(6) as http:
        for url in candidates:
            try:
                # /identity needs no token, so the token only ever goes to the right server.
                r = http.get(f"{url}/identity", headers={"Accept": "application/json"})
                if r.status_code == 200 and r.json()["MediaContainer"]["machineIdentifier"] == server["id"]:
                    return url
            except (httpx.HTTPError, ValueError, KeyError):
                continue


def use_server(server_id, manual=None):
    server = next((s for s in servers() if s["id"] == server_id), None)
    if not server:
        raise ValueError("That server isn't on your Plex account.")
    url = _reachable(server, manual)
    if not url:
        raise ValueError(f"Can't reach {server['name']} from here. Enter its address, such as http://192.168.1.10:32400.")
    cfg = {"token": db.get("plex")["token"], "server": server_id, "name": server["name"], "url": url,
           "manual": manual or None, "server_token": server["token"], "account": 1}  # 1 is always the owner
    db.put("plex", cfg)
    db.put("status_plex", None)


def accounts() -> list:
    cfg = db.get("plex")
    with client() as http:
        r = http.get(f"{cfg['url']}/accounts", headers=headers(cfg["server_token"]))
        r.raise_for_status()
    return [{"id": a["id"], "name": a.get("name") or "Owner"}
            for a in r.json()["MediaContainer"].get("Account", []) if a["id"]]


def _guids(meta):
    out = {}
    for g in meta.get("Guid") or []:
        m = re.match(r"(imdb|tmdb|tvdb)://(.+)", g.get("id", ""))
        if m:
            out[m[1]] = m[2]
    return out


def _metadata(http, cfg, keys):
    """Details for items still in the library, by rating key. Deleted ones are simply absent."""
    found, keys = {}, sorted(keys)
    for i in range(0, len(keys), 50):
        r = http.get(f"{cfg['url']}/library/metadata/{','.join(keys[i:i + 50])}", params={"includeGuids": 1},
                     headers=headers(cfg["server_token"]))
        if r.status_code == 404:
            continue
        r.raise_for_status()
        for m in r.json()["MediaContainer"].get("Metadata", []):
            found[str(m["ratingKey"])] = m
    return found


def _rating_key(h, prefix=""):
    direct = h.get(f"{prefix}ratingKey" if not prefix else f"{prefix}RatingKey")
    if direct:
        return str(direct)
    m = re.match(r"/library/metadata/(\d+)", h.get(f"{prefix}Key" if prefix else "key") or "")
    return m[1] if m else None


def _thumb(path):
    return f"plex:{path}" if path and path.startswith("/library/") else None


def to_report(h, meta):
    kind = KINDS.get(h.get("type"))
    if not kind or not h.get("viewedAt"):
        return None
    own = meta.get(_rating_key(h) or "", {})
    year = own.get("year") or (h.get("originallyAvailableAt") or "")[:4]
    r = {"kind": kind, "title": h.get("title"), "played_at": int(h["viewedAt"]), "source_id": h["historyKey"],
         "duration_ms": own.get("duration"), "ids": _guids(own), "raw": h}
    if kind == "track":
        r |= {"artist": own.get("originalTitle") or h.get("originalTitle") or h.get("grandparentTitle"),
              "album": h.get("parentTitle"), "image": _thumb(h.get("parentThumb") or h.get("thumb")), "ids": {}}
    elif kind == "episode":
        show = meta.get(_rating_key(h, "grandparent") or "", {})
        r |= {"show": h.get("grandparentTitle"), "season": h.get("parentIndex"), "episode": h.get("index"),
              "show_ids": _guids(show), "show_year": show.get("year"), "show_image": _thumb(h.get("grandparentThumb"))}
    else:
        r |= {"year": int(year) if year else None, "image": _thumb(h.get("thumb"))}
    return r


def poll():
    cfg = db.get("plex")
    if not cfg or not cfg.get("url"):
        raise ValueError("Choose a Plex server to finish setting up.")
    source = f"plex:{cfg['server'][:12]}:{cfg['account']}"
    fresh, start = [], 0
    with client() as http, db.read() as con:
        # Newest first, until a page holds something already stored. The first run reads everything.
        while True:
            try:
                r = http.get(f"{cfg['url']}/status/sessions/history/all",
                             params={"sort": "viewedAt:desc", "accountID": cfg["account"],
                                     "X-Plex-Container-Start": start, "X-Plex-Container-Size": PAGE},
                             headers=headers(cfg["server_token"]))
            except httpx.TransportError:
                _find_again(cfg)
                raise
            r.raise_for_status()
            page = r.json()["MediaContainer"].get("Metadata", [])
            seen = False
            for h in page:
                if h.get("accountID", cfg["account"]) != cfg["account"] or not h.get("historyKey"):
                    continue
                if con.execute("SELECT 1 FROM events WHERE source=? AND source_id=?",
                               (source, h["historyKey"])).fetchone():
                    seen = True
                else:
                    fresh.append(h)
            start += len(page)
            if seen or len(page) < PAGE:
                break
        keys = {_rating_key(h) for h in fresh}
        keys |= {_rating_key(h, "grandparent") for h in fresh if h.get("type") == "episode"}
        meta = _metadata(http, cfg, {k for k in keys if k}) if fresh else {}
    return ingest.add_many(source, [r for r in (to_report(h, meta) for h in fresh) if r])


def _find_again(cfg):
    """The server may have a new address; look it up for the next try."""
    try:
        server = next((s for s in servers() if s["id"] == cfg["server"]), None)
        url = server and _reachable(server, cfg.get("manual"))
        if url:
            db.put("plex", dict(cfg, url=url, server_token=server["token"]))
    except (httpx.HTTPError, ValueError, KeyError):
        pass


def image(path):
    cfg = db.get("plex")
    if not cfg or not cfg.get("url") or not re.fullmatch(r"/library/[\w/.-]+", path) or ".." in path:
        return None
    with client(15) as http:
        r = http.get(f"{cfg['url']}/photo/:/transcode",
                     params={"width": 300, "height": 450, "minSize": 1, "url": path},
                     headers=headers(cfg["server_token"]))
    kind = r.headers.get("content-type", "")
    return (r.content, kind) if r.status_code == 200 and kind.startswith("image/") else None
