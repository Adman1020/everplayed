"""Jellyfin and Emby: sign in to a server, then watch for items whose last played date has changed.

The two share their history, so one class covers both. Neither keeps a log of every play without a plugin. They hold how
often and when each person last finished each item, so plays from before connecting are limited to the latest of each.
Any user can read their own; nobody has to own the server. The password is used once and never stored.
"""
import re
import secrets
from datetime import datetime

import httpx

from . import __version__, db, ingest

PAGE = 200
KINDS = {"Movie": "movie", "Episode": "episode", "Audio": "track"}
NAMES = {"jellyfin": "Jellyfin", "emby": "Emby"}
IDS = {"Imdb": "imdb", "Tmdb": "tmdb", "Tvdb": "tvdb"}


def client(timeout=60):
    return httpx.Client(timeout=timeout)


def _headers(kind, token=None):
    device = db.get("jellyfin_device")
    if not device:
        device = secrets.token_hex(16)
        db.put("jellyfin_device", device)
    who = f'MediaBrowser Client="Everplayed", Device="Everplayed", DeviceId="{device}", Version="{__version__}"'
    if kind == "emby":
        return {"X-Emby-Authorization": who} | ({"X-Emby-Token": token} if token else {})
    return {"Authorization": who + (f', Token="{token}"' if token else "")}


def connect(address, username, password):
    """Sign in, and return which of the two it turned out to be."""
    url = re.sub(r"/web(/.*)?$", "", address.strip().rstrip("/"))
    with client(20) as http:
        try:
            r = http.get(f"{url}/System/Info/Public", follow_redirects=True)
            r.raise_for_status()
            info = r.json()
            server, name = info["Id"], info.get("ServerName")
        except httpx.TransportError:
            raise ValueError(f"Nothing answered at {url}. Check the address, such as http://192.168.1.10:8096.") from None
        except (httpx.HTTPStatusError, ValueError, KeyError, TypeError):
            raise ValueError(f"Something answered at {url}, but it isn't a Jellyfin or Emby server.") from None
        kind = "jellyfin" if "jellyfin" in str(info.get("ProductName")).lower() else "emby"
        url = str(r.url).split("/System/Info/Public")[0]  # a proxy may have moved us to https
        r = http.post(f"{url}/Users/AuthenticateByName", headers=_headers(kind), json={"Username": username, "Pw": password})
        if r.status_code in (400, 401, 403, 500):  # Emby answers a wrong name or password with any of these
            raise ValueError(f"{NAMES[kind]} didn't accept that username and password.")
        r.raise_for_status()
    got = r.json()
    db.put(kind, {"url": url, "server": server, "name": name or NAMES[kind], "token": got["AccessToken"],
                  "user": got["User"]["Id"], "username": got["User"].get("Name") or username})
    db.put(f"status_{kind}", None)
    return kind


def disconnect(kind):
    """End the session on the server too, if it can be reached."""
    cfg = db.get(kind)
    if cfg:
        try:
            with client(5) as http:
                http.post(f"{cfg['url']}/Sessions/Logout", headers=_headers(kind, cfg["token"]))
        except httpx.HTTPError:
            pass


def _epoch(text):
    # Dates come with seven decimal places.
    return int(datetime.fromisoformat(re.sub(r"\.\d+", "", text).replace("Z", "+00:00")).timestamp())


def _ids(item):
    given = {k.lower(): v for k, v in (item.get("ProviderIds") or {}).items()}
    return {ours: given.get(theirs.lower()) for theirs, ours in IDS.items()}


def _play_id(item):
    return f"{item['Id']}|{item['UserData']['LastPlayedDate']}"


def _still_the_same(con, source, item):
    """The date can move during one play, for example while the credits run. Another play can't start that soon."""
    row = con.execute("SELECT played_at FROM events WHERE source=? AND source_id>=? AND source_id<? ORDER BY played_at DESC LIMIT 1",
                      (source, f"{item['Id']}|", f"{item['Id']}}}")).fetchone()
    length = (item.get("RunTimeTicks") or 0) // 10_000_000
    return bool(row) and _epoch(item["UserData"]["LastPlayedDate"]) - row[0] < length / 2


class Source:
    def __init__(self, kind):
        self.kind = kind

    def _items(self, http, cfg, **params):
        # Jellyfin is retiring the older address, and Emby only has that one.
        path = f"/Users/{cfg['user']}/Items" if self.kind == "emby" else "/Items"
        r = http.get(cfg["url"] + path, headers=_headers(self.kind, cfg["token"]), params={"userId": cfg["user"]} | params)
        if r.status_code in (401, 403):
            raise ValueError(f"{NAMES[self.kind]} no longer accepts this sign-in. Sign in again.")
        r.raise_for_status()
        return r.json().get("Items") or []

    def poll(self):
        cfg = db.get(self.kind)
        source = f"{self.kind}:{cfg['server'][:12]}:{cfg['user'][:12]}"
        fresh, start, caught_up = [], 0, False
        with client() as http, db.read() as con:
            # Most recently played first, until something already stored turns up. The first run reads everything.
            while not caught_up:
                page = self._items(http, cfg, Recursive="true", IncludeItemTypes="Movie,Episode,Audio", Filters="IsPlayed",
                                   SortBy="DatePlayed", SortOrder="Descending", Fields="ProviderIds", EnableUserData="true",
                                   StartIndex=start, Limit=PAGE)
                for item in page:
                    data = item.get("UserData") or {}
                    if item.get("Type") not in KINDS or not data.get("LastPlayedDate") or not data.get("Played") \
                            or data.get("PlaybackPositionTicks"):
                        continue  # ticked off without a date, or part way through again
                    if con.execute("SELECT 1 FROM events WHERE source=? AND source_id=?", (source, _play_id(item))).fetchone():
                        caught_up = True
                    elif not _still_the_same(con, source, item):
                        fresh.append(item)
                start += len(page)
                caught_up = caught_up or len(page) < PAGE
            shows, wanted = {}, sorted({i["SeriesId"] for i in fresh if i.get("SeriesId")})
            for i in range(0, len(wanted), 50):
                shows |= {s["Id"]: s for s in self._items(http, cfg, Ids=",".join(wanted[i:i + 50]), Fields="ProviderIds")}
        return ingest.add_many(source, [self._report(i, shows) for i in fresh])

    def _report(self, item, shows):
        kind = KINDS[item["Type"]]

        def picture(item_id):
            return f"{self.kind}:{item_id}"
        r = {"kind": kind, "title": item.get("Name"), "played_at": _epoch(item["UserData"]["LastPlayedDate"]),
             "source_id": _play_id(item), "duration_ms": (item.get("RunTimeTicks") or 0) // 10_000 or None,
             "ids": _ids(item), "raw": item}
        own = item["Id"] if (item.get("ImageTags") or {}).get("Primary") else None
        if kind == "track":
            cover = item.get("AlbumId") if item.get("AlbumPrimaryImageTag") else own
            return r | {"artist": (item.get("Artists") or [None])[0] or item.get("AlbumArtist"), "album": item.get("Album"),
                        "ids": {}, "image": cover and picture(cover)}
        if kind == "episode":
            show = shows.get(item.get("SeriesId"), {})
            poster = item.get("SeriesId") if item.get("SeriesPrimaryImageTag") else None
            return r | {"show": item.get("SeriesName"), "season": item.get("ParentIndexNumber"), "episode": item.get("IndexNumber"),
                        "show_ids": _ids(show), "show_year": show.get("ProductionYear"), "show_image": poster and picture(poster)}
        return r | {"year": item.get("ProductionYear"), "image": own and picture(own)}


def image(kind, item_id):
    cfg = db.get(kind)
    if not cfg or not re.fullmatch(r"[\w-]+", item_id):
        return None
    with client(15) as http:
        r = http.get(f"{cfg['url']}/Items/{item_id}/Images/Primary", params={"maxWidth": 300, "quality": 90},
                     headers=_headers(kind, cfg["token"]))
    content = r.headers.get("content-type", "")
    return (r.content, content) if r.status_code == 200 and content.startswith("image/") else None
