"""The web server: page, API, and a ListenBrainz-compatible API for existing scrobblers."""
import csv
import io
import json
import logging
import mimetypes
import os
import re
import shutil
import tempfile
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

import httpx
from fastapi import Depends, FastAPI, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from . import __version__, alerts, artwork, auth, cloud, db, importers, ingest, insights, jellyfin, plex, plexuser, poller, portable, repair, spotify, stats, sync

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
STATIC = Path(__file__).parent / "static"
BUILD = re.sub(r"\W", "", os.environ.get("EVERPLAYED_BUILD", ""))[:7] or "dev"  # the commit the image was made from
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")


@asynccontextmanager
async def lifespan(_):
    db.connect().close()
    repair.run()
    stop = poller.start() if os.environ.get("EVERPLAYED_POLL", "1") != "0" else None
    if stop:
        alerts.start(stop)
        artwork.start(stop)
    yield
    if stop:
        stop.set()


app = FastAPI(title="Everplayed", version=__version__, lifespan=lifespan,
              description="Your own listening and watching history. Send `Authorization: Bearer <token>`; "
                          "create tokens on the Settings page.")


@app.exception_handler(ValueError)
async def bad_value(_, e):
    return JSONResponse({"detail": str(e)}, 400)


@app.exception_handler(httpx.HTTPError)
async def upstream(_, e):
    return JSONResponse({"detail": poller.describe(e)}, 502)


@app.middleware("http")
async def harden(request: Request, call_next):
    r = await call_next(request)
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["Referrer-Policy"] = "no-referrer"
    r.headers["X-Frame-Options"] = "DENY"
    if not request.url.path.startswith("/docs"):
        r.headers["Content-Security-Policy"] = ("default-src 'self'; img-src 'self' https: data:; "
                                                "style-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
    if request.url.path.startswith("/static/"):
        r.headers["Cache-Control"] = "no-cache"  # browsers must ask, or they show the old page after an update
    if request.url.path.startswith("/api/") and "cache-control" not in r.headers:
        r.headers["Cache-Control"] = "no-store"
    return r


def user(request: Request) -> str:
    """Signed in on the page, or an app with a token."""
    name = auth.token_owner(request.headers.get("authorization"))
    if name:
        return name
    if auth.session_ok(request.cookies.get(auth.COOKIE)):
        return "web"
    raise HTTPException(401, "Sign in, or send an API token.")


def owner(request: Request):
    """Settings need the page's own sign-in; app tokens can't change them."""
    if not auth.session_ok(request.cookies.get(auth.COOKIE)):
        raise HTTPException(401, "Sign in first.")


Web, App = [Depends(owner)], [Depends(user)]

# ---------- signing in ----------


class Password(BaseModel):
    password: str
    current: str | None = None


def _sign_in(request, response):
    secure = request.url.scheme == "https" or PUBLIC_URL.startswith("https://")
    response.set_cookie(auth.COOKIE, auth.new_session(), max_age=auth.SESSION_DAYS * 86400, httponly=True,
                        samesite="lax", secure=secure)
    return {"ok": True}


@app.get("/api/session", include_in_schema=False)
def session(request: Request):
    return {"set_up": auth.is_set_up(), "signed_in": auth.session_ok(request.cookies.get(auth.COOKIE)),
            "version": __version__}


@app.post("/api/setup", include_in_schema=False)
def setup(body: Password, request: Request, response: Response):
    with db.WRITE_LOCK:
        if auth.is_set_up():
            raise HTTPException(409, "A password is already set.")
        auth.set_password(body.password)
    return _sign_in(request, response)


@app.post("/api/login", include_in_schema=False)
def login(body: Password, request: Request, response: Response):
    if not auth.check_password(body.password):
        raise HTTPException(401, "That password isn't right.")
    return _sign_in(request, response)


@app.post("/api/logout", include_in_schema=False)
def logout(request: Request, response: Response):
    auth.end_session(request.cookies.get(auth.COOKIE))
    response.delete_cookie(auth.COOKIE)
    return {"ok": True}


@app.post("/api/password", include_in_schema=False, dependencies=Web)
def password(body: Password, request: Request, response: Response):
    if not auth.check_password(body.current or ""):
        raise HTTPException(400, "Your current password isn't right.")
    auth.set_password(body.password)
    return _sign_in(request, response)


# ---------- history ----------

TYPE = Query(None, alias="type", description="music, movie or tv")
FROM = Query(None, alias="from", description="Date (2026-01-31) or Unix time")
TO = Query(None, description="Date (included) or Unix time")


def filters(kind: str | None = TYPE, start: str | None = FROM, to: str | None = TO, artist: str | None = None,
            album: str | None = None, show_id: int | None = None, item_id: int | None = None,
            q: str | None = Query(None, description="Words to find")):
    return dict(kind=kind, start=stats.when(start), end=stats.when(to, end=True), artist=artist, album=album,
                show_id=show_id, item_id=item_id, q=q)


@app.get("/api/history", dependencies=App, tags=["History"])
def get_history(f=Depends(filters), limit: int = Query(50, ge=1, le=1000), before: str | None = None, ids: bool = False,
                undated: bool = Query(False, description="Only what was watched on an unknown date, which is otherwise left out")):
    """Plays, newest first. Pass `next` back as `before` for the next page; `ids=true` adds IMDb, TMDB and other IDs."""
    with db.read() as con:
        return stats.history(con, limit, before, ids, undated, **f)


@app.get("/api/totals", dependencies=App, tags=["History"])
def get_totals(f=Depends(filters)):
    with db.read() as con:
        return stats.totals(con, **f)


@app.get("/api/timeline", dependencies=App, tags=["History"])
def get_timeline(f=Depends(filters), bucket: str = "auto"):
    """Plays per day, month or year."""
    with db.read() as con:
        return stats.timeline(con, bucket, **f)


@app.get("/api/top/{by}", dependencies=App, tags=["History"])
def get_top(by: str, f=Depends(filters), limit: int = Query(20, ge=1, le=500)):
    """Most played `artist`, `album`, `track`, `movie` or `show`."""
    f.pop("kind")
    with db.read() as con:
        return stats.top(con, by, limit, **f)


@app.get("/api/insights", dependencies=App, tags=["History"])
def get_insights(kind: str = Query("music", alias="type", description="music, movie or tv"), start: str | None = FROM, to: str | None = TO):
    """Patterns and records for a period: when you play things, favourites over time, streaks and the like."""
    with db.read() as con:
        return insights.insights(con, kind, stats.when(start), stats.when(to, end=True))


@app.get("/api/search", dependencies=App, tags=["History"])
def get_search(q: str = Query(min_length=1, max_length=200)):
    with db.read() as con:
        return stats.search(con, q)


@app.get("/api/export", dependencies=App, tags=["History"])
def export(format: str = Query("json", pattern="^(json|csv)$")):
    """The whole history as one file: JSON (one play per line, with IDs) or CSV."""
    def pages():
        with db.read() as con:
            for undated in (False, True):
                before = None
                while True:
                    page = stats.history(con, 1000, before, format == "json", undated)
                    yield page["plays"]
                    before = page["next"]
                    if not before:
                        break

    def body():
        cols = ["played_at", "kind", "title", "artist", "album", "show", "season", "episode", "year", "source"]
        if format == "csv":
            yield ",".join(cols) + "\n"
        for page in pages():
            if format == "json":
                yield "".join(json.dumps(p, ensure_ascii=False) + "\n" for p in page)
            else:
                out = io.StringIO()
                csv.DictWriter(out, cols, extrasaction="ignore").writerows(
                    p | {"played_at": f"before {portable.iso(p['watched_by'])}"} if p["undated"] else p for p in page)
                yield out.getvalue()
    name = f"everplayed-{time.strftime('%Y-%m-%d')}.{'jsonl' if format == 'json' else 'csv'}"
    return StreamingResponse(body(), media_type="application/x-ndjson" if format == "json" else "text/csv",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})


class Scrobble(BaseModel):
    kind: str = Field(description="track, movie or episode")
    title: str
    played_at: int | None = Field(None, description="Unix seconds when it started; now if left out")
    artist: str | None = None
    album: str | None = None
    show: str | None = None
    season: int | None = None
    episode: int | None = None
    year: int | None = None
    duration_ms: int | None = None
    ids: dict[str, Any] | None = Field(None, description='Such as {"imdb": "tt0133093", "tmdb": 603}')
    show_ids: dict[str, Any] | None = None
    source_id: str | None = Field(None, description="Your own ID for this play, so a retry isn't counted twice")


@app.post("/api/scrobble", tags=["Scrobble"])
def scrobble(body: Scrobble | list[Scrobble], who: str = Depends(user)):
    """Record one play, or a list of them."""
    counts = {"new": 0, "merged": 0, "known": 0}
    reports = []
    for s in body if isinstance(body, list) else [body]:
        r = s.model_dump()
        r["raw"] = s.model_dump(exclude_none=True)
        r["played_at"] = r["played_at"] or int(time.time())
        if why := ingest.problem(r):
            raise HTTPException(422, why)
        r["source_id"] = r["source_id"] or "|".join(
            str(r[k] or "") for k in ("kind", "played_at", "artist", "show", "season", "episode", "title"))
        reports.append(r)
    with db.write() as con:
        for r in reports:
            counts[ingest.add(con, f"app:{who}", r)] += 1
    return counts


@app.delete("/api/plays/{play_id}", dependencies=App, tags=["History"])
def delete_play(play_id: int):
    """Remove a play. No later check or import brings it back, whichever service it comes from."""
    with db.write() as con:
        if not con.execute("UPDATE plays SET hidden=1 WHERE id=? AND NOT hidden", (play_id,)).rowcount:
            raise HTTPException(404, "No such play.")
    return {"ok": True}


@app.post("/api/plays/{play_id}/undate", dependencies=App, tags=["History"])
def undate_play(play_id: int):
    """Keep a film or episode as watched, but on an unknown date."""
    with db.write() as con:
        if not any(ingest.forget_dates(con, [play_id], bulk=False)):
            raise HTTPException(404, "No such film or episode with a date.")
    return {"ok": True}


@app.get("/api/marked", include_in_schema=False, dependencies=Web)
def get_marked():
    with db.read() as con:
        return [{k: v for k, v in g.items() if k != "play_ids"} for g in stats.marked_together(con)]


class Marked(BaseModel):
    ids: list[str]


@app.post("/api/marked", include_in_schema=False, dependencies=Web)
def undate_marked(body: Marked):
    with db.write() as con:
        plays = [p for g in stats.marked_together(con) if g["id"] in body.ids for p in g["play_ids"]]
        changed, repeats = ingest.forget_dates(con, plays)
    return {"changed": changed, "repeats": repeats}


def _image(row):
    where, _, path = ((row and row[0]) or "").partition(":")
    kind, _, server = where.partition("@")
    got = plex.image(path, server or None) if kind == "plex" else jellyfin.image(kind, path) if kind in jellyfin.NAMES else None
    if not got:
        raise HTTPException(404, "No picture.")
    return Response(got[0], media_type=got[1], headers={"Cache-Control": "private, max-age=604800"})


@app.get("/api/image/show/{show_id}", dependencies=App, include_in_schema=False)
def show_image(show_id: int):
    with db.read() as con:
        row = con.execute("SELECT image FROM shows WHERE id=?", (show_id,)).fetchone()
    return _image(row)


@app.get("/api/image/{item_id}", dependencies=App, include_in_schema=False)
def item_image(item_id: int):
    with db.read() as con:
        row = con.execute("SELECT COALESCE(i.image, s.image) FROM items i LEFT JOIN shows s ON s.id=i.show_id"
                          " WHERE i.id=?", (item_id,)).fetchone()
    return _image(row)


@app.get("/api/art/{file}", dependencies=App, include_in_schema=False)
def found_image(file: str):
    path = artwork.folder() / file
    if not re.fullmatch(r"[0-9a-f]{32}\.(jpg|png|webp)", file) or not path.is_file():
        raise HTTPException(404, "No picture.")
    return FileResponse(path, headers={"Cache-Control": "private, max-age=604800"})


class Switch(BaseModel):
    on: bool


@app.post("/api/artwork", include_in_schema=False, dependencies=Web)
def set_artwork(body: Switch):
    db.put("artwork", body.on)
    if body.on:
        artwork.look_again()
    return {"ok": True}


# ---------- connections ----------

@app.get("/api/status", dependencies=App, tags=["Status"])
def status():
    """Whether each connection is recording."""
    sp, px = db.get("spotify"), db.get("plex")
    now, ends = time.time(), spotify.expires_at()
    out = {
        "build": BUILD,
        "spotify": {"connected": bool(sp), "client_id": (sp or {}).get("client_id"), "sign_in_ends": ends,
                    "renew_soon": bool(ends and ends < now + 21 * 86400), **(db.get("status_spotify") or {})},
        "plex": {"connected": poller.connected("plex"), "signed_in": bool((px or {}).get("token")), "server": (px or {}).get("name"),
                 "account": (px or {}).get("account"), **(db.get("status_plex") or {})},
        **{name: {"connected": poller.connected(name), **(db.get(f"status_{name}") or {})}
           for name in ("plex_account", "plex_shared", "listenbrainz", "simkl")},
        **{name: {"connected": poller.connected(name), **{k: (db.get(name) or {}).get(k) for k in ("name", "username")},
                  **(db.get(f"status_{name}") or {})} for name in jellyfin.NAMES},
        "alerts": {"kind": (db.get("alerts") or {}).get("kind"), "error": db.get("alerts_error")},
        "artwork": artwork.status(),
        "cloud": cloud.status(),
        "last_backup": db.get("last_backup"), "redirect_uri": redirect_uri(), "import": importers.job,
        "last_imports": db.get("last_imports") or {}, "listenbrainz_user": db.get("listenbrainz_user")}
    with db.read() as con:
        out["plex_account"]["has_plays"] = con.execute("SELECT 1 FROM events WHERE source=? LIMIT 1",
                                                       (plexuser.Account.source(),)).fetchone() is not None
        out["log"] = [dict(r) for r in con.execute("SELECT at, source, level, message FROM log ORDER BY id DESC LIMIT 20")]
    return out


def redirect_uri():
    # Spotify only allows https addresses or 127.0.0.1. Without https, the page asks for the address to be pasted back.
    return f"{PUBLIC_URL if PUBLIC_URL.startswith('https://') else 'http://127.0.0.1:8484'}/spotify/callback"


class SpotifyStart(BaseModel):
    client_id: str = Field(pattern=r"^\s*[0-9a-zA-Z]{32}\s*$")


class SpotifyFinish(BaseModel):
    url: str


@app.post("/api/spotify/start", include_in_schema=False, dependencies=Web)
def spotify_start(body: SpotifyStart):
    return {"url": spotify.begin(body.client_id.strip(), redirect_uri())}


@app.post("/api/spotify/finish", include_in_schema=False, dependencies=Web)
def spotify_finish(body: SpotifyFinish):
    spotify.finish(body.url)
    return poller.run("spotify")


@app.post("/api/{name}/check", include_in_schema=False, dependencies=Web)
def check_now(name: str):
    if name not in poller.MODULES or not poller.connected(name):
        raise HTTPException(404, "Not connected.")
    return poller.run(name)


@app.delete("/api/connections/{name}", include_in_schema=False, dependencies=Web)
def disconnect(name: str):
    if name not in poller.MODULES:
        raise HTTPException(404, "No such connection.")
    if name in jellyfin.NAMES:
        jellyfin.disconnect(name)
    if name == "simkl":
        sync.sign_out_simkl()
    # Both of the other Plex routes use the same sign-in.
    for n in ("plex", "plex_account", "plex_shared") if name == "plex" else (name,):
        db.put(n, None)
        db.put(f"status_{n}", None)
    return {"ok": True}


@app.post("/api/plex/start", include_in_schema=False, dependencies=Web)
def plex_start():
    return plex.begin()


@app.get("/api/plex/pin", include_in_schema=False, dependencies=Web)
def plex_pin():
    if not plex.check():
        return {"signed_in": False}
    artwork.look_again()
    try:
        plexuser.signed_in()
    except (httpx.HTTPError, KeyError) as e:  # signed in all the same; these can be turned on by hand
        db.put("status_plex_account", None)
        db.note("plex_account", "error", f"Couldn't set up account history. {poller.describe(e)}")
    return {"signed_in": True}


@app.post("/api/plex/history", include_in_schema=False, dependencies=Web)
def plex_history(body: Switch):
    if not body.on:
        db.put("plex_account", None)
        db.put("status_plex_account", None)
        return {"ok": True}
    plexuser.Account.turn_on()
    return poller.run("plex_account")


@app.get("/api/plex/shared", include_in_schema=False, dependencies=Web)
def plex_shared():
    on = db.get("plex_shared") or {}
    found = {s["id"]: s["name"] for s in plex.servers(owned=False)}
    return [{"id": i, "name": n, "on": i in on} for i, n in ({k: v["name"] for k, v in on.items()} | found).items()]


class SharedServer(Switch):
    id: str


@app.post("/api/plex/shared", include_in_schema=False, dependencies=Web)
def set_plex_shared(body: SharedServer):
    if not body.on:
        plexuser.Shared.turn_off(body.id)
        return {"ok": True}
    plexuser.Shared.turn_on(body.id)
    artwork.look_again()
    return poller.run("plex_shared")


@app.get("/api/plex/servers", include_in_schema=False, dependencies=Web)
def plex_servers():
    return [{"id": s["id"], "name": s["name"]} for s in plex.servers()] if (db.get("plex") or {}).get("token") else []


@app.get("/api/plex/accounts", include_in_schema=False, dependencies=Web)
def plex_accounts():
    return plex.accounts() if poller.connected("plex") else []


@app.get("/api/plex/who", include_in_schema=False, dependencies=Web)
def plex_who():
    if not (db.get("plex") or {}).get("token"):
        raise HTTPException(404, "Not signed in to Plex.")
    return plex.who()


class PlexAddress(BaseModel):
    address: str = Field(pattern=r"^\s*https?://[^\s?#]+\s*$")
    token: str | None = None


@app.post("/api/plex/address", include_in_schema=False, dependencies=Web)
def plex_address(body: PlexAddress):
    plex.use_address(body.address, (body.token or "").strip() or None)
    artwork.look_again()
    return poller.run("plex")


class PlexServer(BaseModel):
    id: str
    address: str | None = Field(None, pattern=r"^(https?://[^\s/]+/?)?$")


@app.post("/api/plex/server", include_in_schema=False, dependencies=Web)
def plex_server(body: PlexServer):
    plex.use_server(body.id, body.address)
    artwork.look_again()
    return {"ok": True}


class PlexAccount(BaseModel):
    id: int


@app.post("/api/plex/account", include_in_schema=False, dependencies=Web)
def plex_account(body: PlexAccount):
    db.put("plex", dict(db.get("plex"), account=body.id))
    return {"ok": True}


class MediaServer(BaseModel):
    address: str = Field(pattern=r"^\s*https?://[^\s?#]+\s*$")
    username: str = Field(min_length=1, max_length=200)
    password: str = Field("", max_length=1000)


@app.post("/api/jellyfin/connect", include_in_schema=False, dependencies=Web)
def connect_jellyfin(body: MediaServer):
    return poller.run(jellyfin.connect(body.address, body.username.strip(), body.password))


# ---------- alerts ----------

class Alerts(BaseModel):
    kind: Literal["ntfy", "pushover", "telegram", "discord", "slack", "gotify", "webhook"]
    url: str = ""
    token: str = ""
    to: str = ""


@app.post("/api/alerts", include_in_schema=False, dependencies=Web)
def set_alerts(body: Alerts):
    alerts.configure(body.kind, body.url.strip(), body.token.strip(), body.to.strip())
    db.put("alerts_error", None)
    return {"ok": True}


@app.delete("/api/alerts", include_in_schema=False, dependencies=Web)
def stop_alerts():
    db.put("alerts", None)
    db.put("alerts_error", None)
    return {"ok": True}


# ---------- backups ----------

def _temporary(prefix):
    fd, tmp = tempfile.mkstemp(prefix=prefix, suffix=".zip", dir=db.DATA_DIR)
    os.close(fd)
    return Path(tmp)


@app.get("/api/backup", include_in_schema=False, dependencies=Web)
def download_backup():
    path = _temporary("download-")
    try:
        portable.create(path)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return FileResponse(path, media_type="application/zip", filename=portable.name(), background=BackgroundTask(path.unlink, missing_ok=True))


@app.post("/api/restore", include_in_schema=False, dependencies=Web)
def restore_backup(file: UploadFile):
    path = _temporary("upload-")
    try:
        with open(path, "wb") as out:
            shutil.copyfileobj(file.file, out, 1 << 20)
        return portable.restore(path)
    finally:
        path.unlink(missing_ok=True)


def _cloud(key):
    service = cloud.SERVICES.get(key)
    if not service:
        raise HTTPException(404, "No such service.")
    return service


class CloudApp(BaseModel):
    client_id: str = Field("", max_length=300)


class CloudCode(BaseModel):
    code: str = Field("", max_length=500)


@app.post("/api/cloud/{key}/start", include_in_schema=False, dependencies=Web)
def cloud_start(key: str, body: CloudApp):
    shown = _cloud(key).start(body.client_id.strip())
    if shown.get("done"):
        cloud_now(key)
    return shown


@app.get("/api/cloud/google/script", include_in_schema=False, dependencies=Web)
def google_script():
    return cloud.SERVICES["google"].script()


@app.post("/api/cloud/{key}/finish", include_in_schema=False, dependencies=Web)
def cloud_finish(key: str, body: CloudCode):
    service = _cloud(key)
    if not service.finish(body.code):
        return {"signed_in": False}
    cloud_now(key)
    return {"signed_in": True}


@app.post("/api/cloud/{key}/now", include_in_schema=False, dependencies=Web)
def cloud_now(key: str):
    """Back up now. It can take a while, so it carries on in the background."""
    name = _cloud(key).name
    if not poller.connected(name):
        raise HTTPException(404, "Not connected.")
    db.put(f"status_{name}", (db.get(f"status_{name}") or {}) | {"running": True})
    threading.Thread(target=poller.run, args=(name,), daemon=True, name=name).start()
    return {"ok": True}


# ---------- app tokens ----------

class TokenName(BaseModel):
    name: str = Field(min_length=1, max_length=60)


@app.get("/api/tokens", include_in_schema=False, dependencies=Web)
def tokens():
    with db.read() as con:
        return [dict(r) for r in con.execute("SELECT id, name, created, last_used FROM tokens ORDER BY id")]


@app.post("/api/tokens", include_in_schema=False, dependencies=Web)
def create_token(body: TokenName):
    return {"token": auth.new_token(body.name.strip())}


@app.delete("/api/tokens/{token_id}", include_in_schema=False, dependencies=Web)
def delete_token(token_id: int):
    with db.write() as con:
        con.execute("DELETE FROM tokens WHERE id=?", (token_id,))
    return {"ok": True}


# ---------- imports ----------

class RemoteImport(BaseModel):
    user: str = Field(min_length=1, max_length=100)
    key: str | None = None


@app.post("/api/sync/listenbrainz", include_in_schema=False, dependencies=Web)
def sync_listenbrainz(body: Switch):
    user = db.get("listenbrainz_user")
    if body.on and not user:
        raise HTTPException(400, "Import from ListenBrainz first.")
    db.put("listenbrainz", {"user": user} if body.on else None)
    db.put("status_listenbrainz", None)
    return poller.run("listenbrainz") if body.on else {"ok": True}


class SimklStart(BaseModel):
    client_id: str


@app.post("/api/import/file", include_in_schema=False, dependencies=Web)
def import_file(file: UploadFile, profile: str = Form("", max_length=200)):
    db.DATA_DIR.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix="import-", dir=db.DATA_DIR)
    path = Path(name)
    try:
        with os.fdopen(fd, "wb") as out:
            while chunk := file.file.read(1 << 20):
                out.write(chunk)
        importers.from_file(path, file.filename or "upload", profile.strip() or None)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return {"ok": True}


@app.post("/api/import/listenbrainz", include_in_schema=False, dependencies=Web)
def import_listenbrainz(body: RemoteImport):
    return {"listens": importers.from_listenbrainz(body.user.strip())}


@app.post("/api/import/lastfm", include_in_schema=False, dependencies=Web)
def import_lastfm(body: RemoteImport):
    if not (body.key or "").strip():
        raise HTTPException(400, "Enter your Last.fm API key.")
    importers.from_lastfm(body.user.strip(), body.key.strip())
    return {"ok": True}


@app.post("/api/import/simkl/start", include_in_schema=False, dependencies=Web)
def import_simkl(body: SimklStart):
    cid = body.client_id.strip()
    if not cid:
        raise HTTPException(400, "Enter your Simkl client ID.")
    return importers.simkl_begin(cid)


@app.post("/api/import/simkl/check", include_in_schema=False, dependencies=Web)
def import_simkl_check():
    return {"signed_in": importers.simkl_check()}


# ---------- ListenBrainz-compatible ----------

@app.get("/1/validate-token", tags=["ListenBrainz-compatible"])
def lb_validate(request: Request):
    name = auth.token_owner(request.headers.get("authorization"))
    if not name:
        return {"code": 200, "message": "Token invalid.", "valid": False}
    return {"code": 200, "message": "Token valid.", "valid": True, "user_name": "everplayed"}


@app.post("/1/submit-listens", tags=["ListenBrainz-compatible"])
def lb_submit(body: dict[str, Any], who: str = Depends(user)):
    """What ListenBrainz scrobblers send. "Playing now" is accepted and ignored."""
    if body.get("listen_type") == "playing_now":
        return {"status": "ok"}
    if body.get("listen_type") not in ("single", "import") or not isinstance(body.get("payload"), list):
        raise HTTPException(400, "Invalid listen_type or payload.")
    try:
        reports = [importers.listenbrainz_row(x) for x in body["payload"]]
    except (AttributeError, TypeError, ValueError):
        raise HTTPException(400, "Invalid payload.") from None
    if not all(reports) or any(ingest.problem(r[1]) for r in reports):
        raise HTTPException(400, "Each listen needs listened_at, artist_name and track_name.")
    with db.write() as con:
        for _, r in reports:
            ingest.add(con, f"app:{who}", r)
    return {"status": "ok"}


@app.get("/1/user/{name}/listens", dependencies=App, tags=["ListenBrainz-compatible"])
def lb_listens(name: str, count: int = Query(25, ge=1, le=1000), max_ts: int | None = None, min_ts: int | None = None):
    with db.read() as con:
        plays = stats.history(con, count, kind="music", start=min_ts and min_ts + 1, end=max_ts)["plays"]
    return {"payload": {"count": len(plays), "user_id": name, "listens": [
        {"listened_at": p["played_at"], "user_name": name, "track_metadata": {
            "artist_name": p["artist"], "track_name": p["title"], "release_name": p["album"],
            "additional_info": {"duration_ms": p["duration_ms"]}}} for p in plays]}}


@app.get("/1/user/{name}/listen-count", dependencies=App, tags=["ListenBrainz-compatible"])
def lb_count(name: str):
    with db.read() as con:
        return {"payload": {"count": stats.totals(con, kind="music")["plays"]}}


# ---------- page ----------

@app.get("/health", include_in_schema=False)
def health():
    with db.read() as con:
        con.execute("SELECT 1 FROM plays LIMIT 1").fetchone()
    return {"ok": True}


@app.get("/", include_in_schema=False)
@app.get("/spotify/callback", include_in_schema=False)  # the page itself completes the sign-in
def page():
    # The build in each address makes a browser fetch the page's files again after an update.
    text = (STATIC / "index.html").read_text(encoding="utf-8").replace("v=BUILD", f"v={BUILD}")
    return HTMLResponse(text, headers={"Cache-Control": "no-cache"})


@app.get("/sw.js", include_in_schema=False)  # has to be at the top level to cover the whole app
def service_worker():
    return FileResponse(STATIC / "sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})


mimetypes.add_type("application/manifest+json", ".webmanifest")
app.mount("/static", StaticFiles(directory=STATIC), name="static")
