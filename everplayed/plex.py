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
    old = db.get("plex") or {}
    db.put("plex_pending", None)
    if old.get("direct"):
        db.put("plex", dict(old, token=token))
        db.put("status_plex", None)
        return True
    db.put("plex", {"token": token})
    found = servers()
    if any(s["id"] == old.get("server") for s in found):
        use_server(old["server"], old.get("manual"))
        db.put("plex", dict(db.get("plex"), account=old["account"]))
        return True
    if len(found) == 1:
        use_server(found[0]["id"])
    return True


def who() -> dict:
    """The signed-in account's name, and the servers others share with it."""
    h = headers(db.get("plex")["token"])
    with client() as http:
        r = http.get(f"{TV}/user", headers=h)
        r.raise_for_status()
        shared = http.get(f"{TV}/resources", headers=h)
        shared.raise_for_status()
    u = r.json()
    return {"uuid": u["uuid"], "name": u.get("username") or u.get("title") or u.get("email"),
            "shared": [s["name"] for s in shared.json()
                       if "server" in (s.get("provides") or "").split(",") and not s.get("owned")]}


def servers(owned=True) -> list:
    """Plex servers plex.tv says this account owns, or those shared with it. Only owners can read the play log."""
    with client() as http:
        r = http.get(f"{TV}/resources", params={"includeHttps": 1}, headers=headers(db.get("plex")["token"]))
        r.raise_for_status()
    return [{"id": s["clientIdentifier"], "name": s["name"], "token": s.get("accessToken"),
             "connections": s.get("connections", [])}
            for s in r.json() if "server" in (s.get("provides") or "").split(",") and bool(s.get("owned")) == owned]


def reachable(server, manual=None, away_first=False):
    if manual:
        candidates = [manual.rstrip("/")]
    else:
        local = [c for c in server["connections"] if c.get("local")]
        away = [c for c in server["connections"] if not c.get("local") and not c.get("relay")]
        # Secure address first. Routers often block plex.direct names, so fall back to plain HTTP at home only.
        candidates = [c["uri"] for c in local] + [f"http://{c['address']}:{c['port']}" for c in local]
        remote = [c["uri"] for c in away if c["uri"].startswith("https://")]
        candidates = remote + candidates if away_first else candidates + remote
        candidates += [c["uri"] for c in server["connections"] if c.get("relay") and c["uri"].startswith("https://")]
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
    url = reachable(server, manual)
    if not url:
        raise ValueError(f"Can't reach {server['name']} from here. Enter its address, such as http://192.168.1.10:32400.")
    cfg = {"token": db.get("plex")["token"], "server": server_id, "name": server["name"], "url": url,
           "manual": manual or None, "server_token": server["token"], "account": 1}  # 1 is always the owner
    db.put("plex", cfg)
    db.put("status_plex", None)


def use_address(address, token=None):
    """Connect straight to a server, whatever plex.tv says about who owns it."""
    url, old = address.strip().rstrip("/"), db.get("plex") or {}
    if url.endswith("/web"):
        url = url[:-4]
    with client(10) as http:
        try:
            r = http.get(f"{url}/identity", headers={"Accept": "application/json"})
            r.raise_for_status()
            me = r.json()["MediaContainer"]
            server = me["machineIdentifier"]
        except httpx.TransportError:
            raise ValueError(f"Nothing answered at {url}. Use the server's home network address, "
                             "such as http://192.168.1.10:32400.") from None
        except (httpx.HTTPStatusError, ValueError, KeyError, TypeError):
            raise ValueError(f"Something answered at {url}, but it isn't a Plex server. A login page in front of it, "
                             "such as Cloudflare Access, would cause this. Use its home network address.") from None
        # The token that was typed, then the signed-in account, then none (servers can trust the home network).
        for t in dict.fromkeys([token] if token else [old.get("token"), None]):
            r = http.get(f"{url}/status/sessions/history/all", headers=headers(t),
                         params={"X-Plex-Container-Start": 0, "X-Plex-Container-Size": 1})
            if r.status_code == 200:
                break
        else:
            if token:
                raise ValueError("The server didn't accept that token. It has to belong to the server's owner.")
            if me.get("claimed") in (False, 0, "0"):
                raise ValueError("Found the server, but it isn't linked to any Plex account, so it can't tell who you are. "
                                 "Open its own page at home, go to Settings > General, and sign in or claim it there. Then try again.")
            raise ValueError("Found the server, but it belongs to a different Plex account from the one signed in here. "
                             "Sign in with the account that set the server up, or enter that account's token below.")
        try:
            name = http.get(f"{url}/", headers=headers(t)).json()["MediaContainer"]["friendlyName"]
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            name = url
    db.put("plex", {"token": old.get("token"), "server": server, "name": name, "url": url, "manual": url,
                    "direct": True, "server_token": t, "account": 1})
    db.put("status_plex", None)


def accounts() -> list:
    cfg = db.get("plex")
    with client() as http:
        r = http.get(f"{cfg['url']}/accounts", headers=headers(cfg["server_token"]))
        r.raise_for_status()
    return [{"id": a["id"], "name": a.get("name") or "Owner"}
            for a in r.json()["MediaContainer"].get("Account", []) if a["id"]]


def guids(meta):
    out = {}
    for g in meta.get("Guid") or []:
        m = re.match(r"(imdb|tmdb|tvdb)://(.+)", g.get("id", ""))
        if m:
            out[m[1]] = m[2]
    own = re.match(r"plex://(?:movie|episode|show)/(\w+)", meta.get("guid") or "")
    if own:
        out["plex"] = own[1]  # the same on every server and in the account's history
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
         "duration_ms": own.get("duration"), "ids": guids(own), "raw": h}
    if kind == "track":
        r |= {"artist": own.get("originalTitle") or h.get("originalTitle") or h.get("grandparentTitle"),
              "album": h.get("parentTitle"), "image": _thumb(h.get("parentThumb") or h.get("thumb")), "ids": {}}
    elif kind == "episode":
        show = meta.get(_rating_key(h, "grandparent") or "", {})
        r |= {"show": h.get("grandparentTitle"), "season": h.get("parentIndex"), "episode": h.get("index"),
              "show_ids": guids(show), "show_year": show.get("year"), "show_image": _thumb(h.get("grandparentThumb"))}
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
    if cfg.get("direct"):
        return
    try:
        server = next((s for s in servers() if s["id"] == cfg["server"]), None)
        url = server and reachable(server, cfg.get("manual"))
        if url:
            db.put("plex", dict(cfg, url=url, server_token=server["token"]))
    except (httpx.HTTPError, ValueError, KeyError):
        pass


def image(path, server=None):
    cfg = (db.get("plex_shared") or {}).get(server) if server else db.get("plex")
    if not cfg or not cfg.get("url") or not re.fullmatch(r"/library/[\w/.-]+", path) or ".." in path:
        return None
    with client(15) as http:
        r = http.get(f"{cfg['url']}/photo/:/transcode",
                     params={"width": 300, "height": 450, "minSize": 1, "url": path},
                     headers=headers(cfg["token"] if server else cfg["server_token"]))
    kind = r.headers.get("content-type", "")
    return (r.content, kind) if r.status_code == 200 and kind.startswith("image/") else None
