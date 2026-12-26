"""Finds missing pictures: from Plex first, then from services that need no account and allow copies to be kept.

Plex: anything in a connected library, and films and TV from its online service (which has no music). Album covers:
MusicBrainz and the Cover Art Archive. Artist photos: Wikimedia Commons, found through MusicBrainz and Wikidata.
TV posters: TVmaze. A small copy of each is saved, so pictures last even if a service doesn't. Only names (and
TV IDs) are sent, never what was played when. The most played come first; the wait between requests is their rule.
"""
import hashlib
import logging
import re
import threading
import time
from urllib.parse import quote

import httpx

from . import __version__, db, plex, plexuser
from .ingest import clean_ids, norm, norm_artist, norm_show

log = logging.getLogger("everplayed")
# MusicBrainz and Wikimedia ask for a way to reach whoever maintains the app.
AGENT = {"User-Agent": f"Everplayed/{__version__} (https://github.com/Adman1020/everplayed)"}
MB = "https://musicbrainz.org/ws/2"
RETRY_AFTER = 90 * 86400  # look again for things that had no picture
MAX_BYTES = 3 << 20
TYPES = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}
_last = {}


def folder():
    return db.DATA_DIR / "artwork"


def enabled():
    return db.get("artwork", True)


def album_name(title):
    """"Mezzanine (Deluxe) [2019 Remaster]" and "Mezzanine - Remastered" are both "mezzanine"."""
    plain = re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", title or "")
    plain = re.sub(r"\s+-\s+[^-]*\b(?:remaster(?:ed)?|deluxe|edition|version|ep|single)\b.*$", "", plain, flags=re.I)
    return norm(plain) or norm(title)


def album_key(artist_key, album):
    return f"{artist_key}|{album_name(album)}"


# ---------- finding ----------

def _picture(r, credit=None, page=None):
    return r.content, r.headers.get("content-type", "").split(";")[0], credit, page


def _get(http, url, gap=0.0, **params):
    host = httpx.URL(url).host
    for attempt in range(12):
        wait = _last.get(host, 0) + gap - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        r = http.get(url, params=params or None)
        _last[host] = time.monotonic()
        if r.status_code not in (429, 503):
            break
        # MusicBrainz turns requests away whenever it's busy, and says how long to wait.
        after = r.headers.get("retry-after", "")
        time.sleep(min(max(int(after) if after.isdigit() else 5, 2 + attempt // 2), 60))
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r


def _mb(http, path, **params):
    r = _get(http, f"{MB}/{path}", gap=1.1, fmt="json", **params)
    return r.json() if r else {}


def _quoted(text):
    return '"' + re.sub(r'(["\\])', r"\\\1", text) + '"'


def _releases(http, artist, album):
    """MusicBrainz release groups that really are this album by this artist, as (id, artist id)."""
    plain = re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", album).strip() or album
    found = _mb(http, "release-group", limit=10, query=f"releasegroup:{_quoted(plain)} AND artist:{_quoted(artist)}")
    out = []
    for g in found.get("release-groups") or []:
        credit = [c for c in g.get("artist-credit") or [] if isinstance(c, dict)]
        who = next((c["artist"]["id"] for c in credit
                    if norm_artist(artist) in (norm_artist(c.get("name")), norm_artist(c["artist"].get("name")))), None)
        if who and album_name(g.get("title")) == album_name(album):
            out.append((g["id"], who))
    return out


def find_album(http, artist, album):
    for group, _ in _releases(http, artist, album)[:3]:
        r = _get(http, f"https://coverartarchive.org/release-group/{group}/front-250")
        if r:
            return _picture(r, "Cover Art Archive", f"https://musicbrainz.org/release-group/{group}")


def find_artist(http, artist, albums):
    # Several artists can share a name, so go by an album of theirs that was played.
    who = None
    for album in albums[:2]:
        who = next((a for _, a in _releases(http, artist, album)), None)
        if who:
            break
    if not who:
        found = _mb(http, "artist", limit=10, query=f"artist:{_quoted(artist)}").get("artists") or []
        same = [a["id"] for a in found if norm_artist(a.get("name")) == norm_artist(artist)]
        if len(same) != 1:
            return None  # no picture is better than someone else's
        who = same[0]
    links = _mb(http, f"artist/{who}", inc="url-rels").get("relations") or []
    entity = next((m[1] for x in links if x.get("type") == "wikidata"
                   and (m := re.search(r"/(Q\d+)$", x["url"]["resource"]))), None)
    if not entity:
        return None
    r = _get(http, "https://www.wikidata.org/w/api.php", gap=0.5, action="wbgetclaims", entity=entity, property="P18", format="json")
    try:
        name = r.json()["claims"]["P18"][0]["mainsnak"]["datavalue"]["value"].replace(" ", "_")
    except (KeyError, IndexError, AttributeError):
        return None
    r = _get(http, f"https://commons.wikimedia.org/wiki/Special:FilePath/{quote(name)}", gap=0.5, width=330)
    return r and _picture(r, "Wikimedia Commons", f"https://commons.wikimedia.org/wiki/File:{quote(name)}")


def find_show(http, title, ids):
    show = None
    for theirs, ours in (("thetvdb", "tvdb"), ("imdb", "imdb")):
        if ids.get(ours) and not show:
            r = _get(http, "https://api.tvmaze.com/lookup/shows", gap=0.6, **{theirs: ids[ours]})
            show = r and r.json()
    if not show and not ids:
        r = _get(http, "https://api.tvmaze.com/search/shows", gap=0.6, q=title)
        same = [x["show"] for x in (r.json() if r else []) if norm_show(x["show"]["name"]) == norm_show(title)]
        show = same[0] if len(same) == 1 else None
    image = ((show or {}).get("image") or {}).get("medium")
    r = image and _get(http, image, gap=0.6)
    return r and _picture(r, "TVmaze", show["url"])


class Library:
    """Pictures of everything in the connected Plex libraries, listed once and kept for a day."""
    KINDS = {"movie": ((1, "movie"),), "show": ((2, "show"),), "artist": ((8, "artist"), (9, "album"))}

    def __init__(self):
        self.where, self.listed, self.servers = {}, 0, None

    def refresh(self):
        own, shared = db.get("plex") or {}, db.get("plex_shared") or {}
        servers = [(None, own["url"], own["server_token"])] if own.get("url") else []
        servers += [(i, s["url"], s["token"]) for i, s in shared.items()]
        names = [(i, url) for i, url, _ in servers]
        if names == self.servers and time.time() - self.listed < 86400:
            return
        self.where, complete = {}, True
        for server, url, token in servers:
            try:
                self._list(server, url, token)
            except (httpx.HTTPError, KeyError, ValueError):
                complete = False  # that server is off; the poller reports it
        self.servers, self.listed = names, time.time() if complete else time.time() - 86400 + 1800

    def _list(self, server, url, token):
        with plex.client(60) as http:
            def rows(path, **params):
                start = 0
                while True:
                    r = http.get(f"{url}{path}", headers=plex.headers(token), params=params | {
                        "X-Plex-Container-Start": start, "X-Plex-Container-Size": 1000})
                    r.raise_for_status()
                    box = r.json()["MediaContainer"]
                    page = box.get("Directory") or box.get("Metadata") or []
                    yield from page
                    start += len(page)
                    if len(page) < 1000 or "type" not in params:
                        return
            for section in list(rows("/library/sections")):
                for number, kind in self.KINDS.get(section.get("type"), ()):
                    for m in rows(f"/library/sections/{section['key']}/all", type=number, includeGuids=1):
                        if str(m.get("thumb") or "").startswith("/library/"):
                            for key in self._keys(kind, m):
                                self.where.setdefault((kind, key), (server, m["thumb"]))

    @staticmethod
    def _keys(kind, m):
        if kind == "artist":
            return [norm_artist(m.get("title"))]
        if kind == "album":
            return [album_key(norm_artist(m.get("parentTitle")), m.get("title"))]
        name = norm_show(m.get("title")) if kind == "show" else f"{norm(m.get('title'))}|{m.get('year') or ''}"
        return [name] + [f"{p}:{v}" for p, v in plex.guids(m).items()]

    def find(self, w):
        kind = w["kind"]
        if kind in ("artist", "album"):
            keys = [w["key"]]
        else:
            name = norm_show(w["title"]) if kind == "show" else f"{norm(w['title'])}|{w['year'] or ''}"
            keys = [f"{p}:{v}" for p, v in w["ids"].items()] + [name]
        for key in keys:
            if (kind, key) in self.where:
                server, path = self.where[kind, key]
                got = plex.image(path, server)
                if got:
                    return got[0], got[1].split(";")[0], None, None


library = Library()


def find_online(http, w):
    """Film or TV poster from Plex's online service, which uses the Plex sign-in."""
    token = (db.get("plex") or {}).get("token")
    if not token:
        return None
    ids, kind, found = w["ids"], w["kind"], []
    if ids.get("plex"):
        found = list(plexuser.details(http, token, {ids["plex"]}).values())
    guid = next((f"{p}://{ids[p]}" for p in ("tmdb", "tvdb", "imdb") if ids.get(p)), None)
    if not found:
        body = {"type": 1 if kind == "movie" else 2, "title": w["title"], "year": w.get("year"), "guid": guid}
        r = http.post(f"{plexuser.METADATA}/matches", headers=plex.headers(token), json={k: v for k, v in body.items() if v})
        if r.status_code == 404:
            return None
        r.raise_for_status()
        for m in r.json()["MediaContainer"].get("Metadata") or []:
            shared = set(plex.guids(m).items()) & set(ids.items())
            named = norm_show(m.get("title")) == norm_show(w["title"]) and (
                not w.get("year") or not m.get("year") or abs(int(m["year"]) - w["year"]) <= 1)
            if shared or named:
                found.append(m)
    thumb = next((m["thumb"] for m in found if str(m.get("thumb") or "").startswith("https://")), None)
    r = thumb and _get(http, thumb)  # a public address, so no token goes with it
    return r and _picture(r, "Plex", None)


# ---------- keeping ----------

def save(kind, key, found):
    """Store a picture, or the fact that there isn't one."""
    file = credit = page = None
    if found:
        content, kind_of, credit, page = found
        if kind_of in TYPES and len(content) <= MAX_BYTES:
            folder().mkdir(parents=True, exist_ok=True)
            file = f"{hashlib.sha256(f'{kind}|{key}'.encode()).hexdigest()[:32]}.{TYPES[kind_of]}"
            tmp = folder() / f"{file}.tmp"
            tmp.write_bytes(content)
            tmp.replace(folder() / file)
    with db.write() as con:
        con.execute("INSERT INTO art(kind,key,file,credit,page,checked) VALUES(?,?,?,?,?,?) ON CONFLICT(kind,key) DO UPDATE"
                    " SET file=excluded.file, credit=excluded.credit, page=excluded.page, checked=excluded.checked",
                    (kind, key, file, credit if file else None, page if file else None, int(time.time())))
    return bool(file)


def wanted(limit=60):
    """What still needs a picture, most played first."""
    with db.read() as con:
        done = {(r[0], r[1]) for r in con.execute("SELECT kind, key FROM art WHERE file IS NOT NULL OR checked>?",
                                                  (time.time() - RETRY_AFTER,))}
        base = " FROM live p JOIN items i ON i.id=p.item_id"
        albums = con.execute(f"SELECT i.artist_key, MIN(i.artist) AS artist, p.album, COUNT(*) AS n, MAX(i.image) AS image{base}"
                             " WHERE i.kind='track' GROUP BY i.artist_key, p.album").fetchall()
        films = con.execute("SELECT i.id, i.title, i.year, COUNT(*) AS n FROM live p JOIN items i ON i.id=p.item_id"
                            " WHERE i.kind='movie' AND i.image IS NULL GROUP BY i.id").fetchall() if db.get("plex") else []
        shows = con.execute("SELECT s.id, s.title, s.year, COUNT(*) AS n FROM live p JOIN items i ON i.id=p.item_id"
                            " JOIN shows s ON s.id=i.show_id WHERE s.image IS NULL GROUP BY s.id").fetchall()
        ids = {}
        for r in con.execute("SELECT kind, ref, provider, value FROM ids WHERE kind IN ('show','movie')"):
            ids.setdefault((r[0], r[1]), {})[r[2]] = r[3]
    out, artists = {}, {}
    for r in albums:
        a = artists.setdefault(r["artist_key"], {"kind": "artist", "key": r["artist_key"], "artist": r["artist"], "n": 0, "albums": []})
        a["n"] += r["n"]
        if r["album"]:
            a["albums"].append((r["n"], r["album"]))
            if not r["image"]:
                key = album_key(r["artist_key"], r["album"])
                seen = out.setdefault(("album", key), {"kind": "album", "key": key, "artist": r["artist"], "album": r["album"], "n": 0})
                seen["n"] += r["n"]
    for a in artists.values():
        a["albums"] = [name for _, name in sorted(a["albums"], reverse=True)]
        out["artist", a["key"]] = a
    for kind, rows in (("show", shows), ("movie", films)):
        for r in rows:
            # Counted for more, because films and shows have far fewer plays than artists.
            out[kind, str(r["id"])] = {"kind": kind, "key": str(r["id"]), "title": r["title"], "year": r["year"],
                                       "ids": clean_ids(ids.get((kind, r["id"]))), "n": r["n"] * 10}
    todo = sorted((v for k, v in out.items() if k not in done), key=lambda v: -v["n"])
    return todo[:limit], len(todo)


def look_up(http, w):
    kind = w["kind"]
    found = library.find(w)
    if not found and kind == "album":
        found = find_album(http, w["artist"], w["album"])
    elif not found and kind == "artist":
        found = find_artist(http, w["artist"], w["albums"])
    elif not found:
        found = (find_show(http, w["title"], w["ids"]) if kind == "show" else None) or find_online(http, w)
    return save(kind, w["key"], found)


progress = {"waiting": None, "error": None}


def look_again():
    """Forget what had no picture, because there is somewhere new to look."""
    with db.write() as con:
        con.execute("DELETE FROM art WHERE file IS NULL")
    library.listed = 0


def work(stop):
    """Look up one batch. Returns how long to rest."""
    todo, progress["waiting"] = wanted()
    if not todo:
        progress["error"] = None
        return 900
    library.refresh()
    down = {}
    with httpx.Client(timeout=30, headers=AGENT, follow_redirects=True) as http:
        for w in todo:
            if stop.is_set() or not enabled():
                return 5
            music = w["kind"] in ("artist", "album")
            if music in down:
                continue
            try:
                look_up(http, w)
            except httpx.HTTPError as e:
                # Busy or down. Nothing is saved, so this one is tried again. Music and video use different services.
                down[music] = httpx.URL(str(e.request.url)).host
                continue
            except (KeyError, TypeError, ValueError, AttributeError):
                log.warning("picture lookup: unexpected answer for %s %s", w["kind"], w["key"])
                save(w["kind"], w["key"], None)
            progress["waiting"] -= 1
    progress["error"] = f"{' and '.join(down.values())} can't be reached or is busy. Trying again soon." if down else None
    return 120 if down else 5


def _loop(stop):
    rest = 20
    while not stop.wait(rest):
        try:
            rest = work(stop) if enabled() else 10
        except Exception:
            log.exception("picture lookup")
            rest = 600


def start(stop):
    threading.Thread(target=_loop, args=(stop,), daemon=True, name="artwork").start()


# ---------- showing ----------

def saved(con, kind, key):
    """(address, credit) of a saved picture, or None."""
    r = con.execute("SELECT file, credit, page FROM art WHERE kind=? AND key=? AND file IS NOT NULL", (kind, str(key))).fetchone()
    return r and (f"/api/art/{r['file']}", {"name": r["credit"], "url": r["page"]} if r["credit"] else None)


def any_album(con, artist_key):
    r = con.execute("SELECT key FROM art WHERE kind='album' AND key>=? AND key<? AND file IS NOT NULL LIMIT 1",
                    (artist_key + "|", artist_key + "}")).fetchone()
    return r and saved(con, "album", r[0])


def status():
    with db.read() as con:
        found = con.execute("SELECT COUNT(*) FROM art WHERE file IS NOT NULL").fetchone()[0]
    return {"on": enabled(), "found": found, **progress}
