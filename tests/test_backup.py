import csv
import io
import json
import re
import sqlite3
import time
import zipfile
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

from everplayed import alerts, cloud, db, main, poller, portable
from .conftest import T
from .test_app import token, web  # noqa: F401

FILM = {"kind": "movie", "title": "Amélie, \"the\" film", "year": 2001, "ids": {"imdb": "tt0211915", "tmdb": 194}, "played_at": T}
EP = {"kind": "episode", "show": "Lost", "season": 1, "episode": 1, "title": "Pilot", "show_ids": {"tvdb": 73739}, "played_at": T + 9000}
SONG = {"kind": "track", "title": "Halo", "artist": "Björk", "album": "LP", "played_at": T + 20000}


@pytest.fixture
def filled(web):  # noqa: F811
    app = token(web, "phone app")
    web.post("/api/scrobble", json=[FILM, EP, SONG])
    TestClient(main.app).post("/api/scrobble", json=SONG | {"played_at": T + 20060}, headers=app)
    web.post("/api/scrobble", json=SONG | {"title": "Oops", "played_at": T + 50000})
    web.delete(f"/api/plays/{web.get('/api/history').json()['plays'][0]['id']}")
    db.put("spotify", {"client_id": "c", "access_token": "SECRET-TOKEN", "refresh_token": "SECRET-TOKEN", "access_expires": 0, "signed_in_at": 1})
    db.put("spotify", None)  # deleted values must not survive in unused space either
    db.put("plex", {"token": "SECRET-TOKEN"})
    return web


def download(web):  # noqa: F811
    r = web.get("/api/backup")
    assert r.status_code == 200 and re.search(r"everplayed-backup-\d{4}-\d\d-\d\d\.zip", r.headers["content-disposition"])
    return r.content


def test_backup_is_open_complete_and_documented(filled, tmp_path):
    import hashlib
    z = zipfile.ZipFile(io.BytesIO(download(filled)))
    guide, manifest = z.read("README.md").decode(), json.loads(z.read("manifest.json"))
    assert set(z.namelist()) == {"README.md", "plays.csv", "removed-plays.csv", "reports.jsonl", "everplayed.db", "schema.sql", "manifest.json"}
    assert all(f"`{n}`" in guide for n in z.namelist() if n != "README.md")
    assert all(hashlib.sha256(z.read(n)).hexdigest() == sha for n, sha in manifest["sha256"].items()) and len(manifest["sha256"]) == 6

    rows = list(csv.DictReader(io.StringIO(z.read("plays.csv").decode("utf-8-sig"))))
    assert all(f"`{c}`" in guide for c in rows[0])
    song, ep, film = rows
    assert (film["title"], film["year"], film["imdb"], film["tmdb"], film["played_at"]) == (FILM["title"], "2001", "tt0211915", "194", "2025-06-15T15:06:40Z")
    assert (ep["show"], ep["season"], ep["show_tvdb"]) == ("Lost", "1", "73739")
    assert song["artist"] == "Björk" and song["reported_by"] == "app:phone-app app:web"
    assert [r["title"] for r in csv.DictReader(io.StringIO(z.read("removed-plays.csv").decode("utf-8-sig")))] == ["Oops"]
    reports = [json.loads(x) for x in z.read("reports.jsonl").decode().splitlines()]
    assert len(reports) == 5 and reports[-1]["report"]["title"] == FILM["title"]
    assert (manifest["plays"], manifest["removed_plays"], manifest["reports"]) == (3, 1, 5)

    # The guide's own example has to work, and the database has to stand alone.
    z.extract("everplayed.db", tmp_path)
    con = sqlite3.connect(tmp_path / "everplayed.db")
    assert con.execute(re.search(r"```sql\n(.+?)```", guide, re.S)[1]).fetchall() == [("Björk", 1)]
    fresh = sqlite3.connect(":memory:")
    fresh.executescript(z.read("schema.sql").decode())
    assert {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")} == set(portable.TABLES)


def test_backup_has_no_secrets(filled):
    z = zipfile.ZipFile(io.BytesIO(download(filled)))
    everything = b"".join(z.read(n) for n in z.namelist())
    with db.read() as con:
        hashes = [r[0].encode() for r in con.execute("SELECT token_hash FROM tokens UNION SELECT token_hash FROM sessions")]
    assert hashes and not any(secret in everything for secret in [b"SECRET-TOKEN", *hashes])
    assert not list(db.DATA_DIR.glob("*.zip")) and not list(db.DATA_DIR.glob("backup-*"))


def restore(web, data):  # noqa: F811
    return web.post("/api/restore", files={"file": ("b.zip", data)})


def test_restore_into_a_new_one(filled, tmp_path, monkeypatch):
    data = download(filled)
    assert "already has history" in restore(filled, data).json()["detail"]
    assert "Use Restore" in _import_error(filled, data)
    want = filled.get("/api/history?ids=true").json()
    monkeypatch.setattr(db, "DATA_DIR", tmp_path / "new")
    new = TestClient(main.app)
    new.post("/api/setup", json={"password": "a new password"})
    assert restore(new, b"nonsense").status_code == 400
    broken = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as old, zipfile.ZipFile(broken, "w") as z:
        for n in old.namelist():
            z.writestr(n, old.read(n) if n != "everplayed.db" else old.read(n)[:-1] + b"x")
    assert "damaged" in restore(new, broken.getvalue()).json()["detail"]
    assert restore(new, data).json()["plays"] == 3
    assert new.get("/api/history?ids=true").json() == want
    assert new.post("/api/scrobble", json=SONG | {"title": "Oops", "played_at": T + 50000}).json()["new"] == 0  # still removed
    assert new.get("/api/tokens").json() == []


def _import_error(web, data):  # noqa: F811
    from .test_app import finish_import, upload
    upload(web, "b.zip", data)
    return finish_import()["error"]


# ---------- cloud ----------

class Drive:
    """Google Drive, OneDrive and Dropbox, near enough."""
    def __init__(self):
        self.saved, self.parts, self.approved, self.broken, self.asked, self.access = {}, b"", False, None, [], "one"

    def token(self, r):
        q = {k: v[0] for k, v in parse_qs(r.content.decode()).items()}
        assert q["client_id"] == "ID"
        if q["grant_type"] == "refresh_token":
            self.access = "two"
            return httpx.Response(400) if self.broken == "revoked" else {"access_token": "two", "expires_in": 3600}
        if q["grant_type"] == "authorization_code":
            if q["code"] != "good":
                return httpx.Response(400, json={"error": "invalid_grant"})
        elif not self.approved:
            return httpx.Response(400, json={"error": "authorization_pending"})
        return {"access_token": "one", "refresh_token": "R", "expires_in": 3600}

    def keep(self, name):
        self.saved[name], self.parts = self.parts, b""

    def script(self, r):
        """What google/Code.gs does."""
        ask = json.loads(r.content)
        if self.broken == "private":
            return httpx.Response(200, text="<html>Sign in</html>", headers={"content-type": "text/html"})
        if ask["key"] != db.get("cloud_google_key") or self.broken == "revoked":
            return {"error": "wrong key"}
        if self.broken == "full":
            return {"error": "Google Drive said: storageQuotaExceeded"}
        if ask["action"] == "upload":
            self.name = ask["name"]
            return {"url": "https://www.googleapis.com/upload/drive/v3/files?upload_id=1"}
        if ask["action"] == "remove":
            return {"removed": bool(self.saved.pop(ask["id"]))}
        return {"folder": "F"} if ask["action"] == "check" else {"files": [{"id": n, "name": n, "size": str(len(d))} for n, d in self.saved.items()]}

    def __call__(self, r):
        host, path, method = r.url.host, r.url.path, r.method
        self.asked.append((method, host + path))
        if host == "script.google.com":                                           # answers through a second address
            self.answer = self.script(r)
            return httpx.Response(302, headers={"location": "https://script.googleusercontent.com/macros/echo?x=1"})
        if host == "script.googleusercontent.com":
            assert method == "GET" and not r.content
            return self.answer
        if "device" in path:
            if b"client_id=BAD" in r.content:
                return httpx.Response(401, json={"error": "invalid_client"})
            return {"device_code": "D", "user_code": "ABCD", "verification_url": "https://g/device", "verification_uri": "https://m/device", "interval": 5}
        if "token" in path:
            return self.token(r)
        if host == "upload.example" or path.startswith("/upload/"):
            assert "authorization" not in r.headers
            start, end, size = map(int, re.match(r"bytes (\d+)-(\d+)/(\d+)", r.headers["content-range"]).groups())
            assert start == len(self.parts) and (end + 1 == size or (end + 1 - start) % (320 << 10) == 0 == (end + 1 - start) % (256 << 10))
            self.parts += r.content
            if end + 1 < size:
                return httpx.Response(308 if "google" in host else 202)
            self.keep(self.name)
            return httpx.Response(201, json={})
        assert r.headers["authorization"] == f"Bearer {self.access}"
        if self.broken == "full":
            return httpx.Response(507)
        body = json.loads(r.content) if r.content and "json" in r.headers.get("content-type", "") else {}
        listing = [{"id": n, "name": n, "size": len(d)} for n, d in self.saved.items()]
        if host == "graph.microsoft.com":
            if path.endswith("createUploadSession"):
                self.name = path.split(":/")[1].rstrip(":")
                return {"uploadUrl": "https://upload.example/ms"}
            if method == "DELETE":
                self.saved.pop(path.split("/")[-1])
                return httpx.Response(204)
            return {"value": listing}
        if host == "content.dropboxapi.com":
            arg = json.loads(r.headers["dropbox-api-arg"])
            if path.endswith("start"):
                return {"session_id": "S"}
            assert arg["cursor"]["offset"] == len(self.parts)
            self.parts += r.content
            if path.endswith("finish"):
                self.keep(arg["commit"]["path"][1:])
            return httpx.Response(200, json=None)
        if path.endswith("delete_v2"):
            self.saved.pop(body["path"])
            return {}
        return {"entries": [{".tag": "file", "path_lower": f["name"], **f} for f in listing]}


@pytest.fixture(params=["google", "onedrive", "dropbox"])
def drive(request, filled, monkeypatch):
    fake, real = Drive(), httpx.Client

    def answer(r):
        got = fake(r)
        return got if isinstance(got, httpx.Response) else httpx.Response(200, json=got)
    monkeypatch.setattr(cloud.httpx, "Client", lambda **k: real(transport=httpx.MockTransport(answer), **k))
    service = cloud.SERVICES[request.param]
    monkeypatch.setattr(main, "cloud_now", lambda key: None)  # run by hand below, not in a thread
    fake.key, fake.web, fake.job = request.param, filled, service.name
    return fake


LINK = "https://script.google.com/macros/s/AKfycb-x_1/exec"


def connect(d, app=None):
    if d.key == "google":
        assert d.web.post("/api/cloud/google/start", json={"client_id": f" {LINK} "}).json() == {"done": True}
        return
    app = {"client_id": " ID "} if app is None else app
    start = d.web.post(f"/api/cloud/{d.key}/start", json=app).json()
    if d.key == "dropbox":
        q = parse_qs(urlparse(start["url"]).query)
        assert start["paste"] and "redirect_uri" not in q and q["token_access_type"] == ["offline"]
        assert d.web.post("/api/cloud/dropbox/finish", json={"code": "bad"}).status_code == 400
    else:
        assert start["code"] == "ABCD" and d.web.post(f"/api/cloud/{d.key}/finish", json={}).json() == {"signed_in": False}
        d.approved = True
    assert d.web.post(f"/api/cloud/{d.key}/finish", json={"code": " good "}).json() == {"signed_in": True}


def test_cloud_backup(drive, monkeypatch):
    monkeypatch.setattr(cloud, "CHUNK", 1280 << 10)
    db.put("padding", None)
    connect(drive)
    drive.saved = {"holiday.zip": b"mine", "everplayed-backup-2020-01-01.zip": b"old"}
    assert poller.run(drive.job)["error"] is None
    assert set(drive.saved) == {"holiday.zip", "everplayed-backup-2020-01-01.zip", portable.name()}
    z = zipfile.ZipFile(io.BytesIO(drive.saved[portable.name()]))
    assert z.testzip() is None and json.loads(z.read("manifest.json"))["plays"] == 3
    s = drive.web.get("/api/status").json()["cloud"][drive.key]
    assert s["connected"] and s["count"] and "access" not in s and "refresh" not in s
    db.put(drive.job, db.get(drive.job) | {"expires": 0})
    assert poller.run(drive.job)["error"] is None                                 # the same day again, after renewing
    assert drive.key == "google" or drive.access == "two"
    assert not list(db.DATA_DIR.glob("*.zip"))


def test_large_backups_go_in_pieces(drive, monkeypatch, tmp_path):
    monkeypatch.setattr(cloud, "CHUNK", 1280 << 10)
    connect(drive)
    big = tmp_path / "big"
    big.write_bytes(bytes(range(256)) * 12000)
    with cloud.httpx.Client() as http:
        cloud.SERVICES[drive.key]._signed_in(http)
        cloud.SERVICES[drive.key].upload(http, big, "big.zip")
    assert drive.saved["big.zip"] == big.read_bytes()


def test_cloud_problems_are_explained(drive):
    connect(drive)
    drive.broken = "full"
    assert "is full" in poller.run(drive.job)["error"]
    drive.broken = "revoked"
    db.put(drive.job, db.get(drive.job) | {"expires": 0})
    now = time.time()
    assert ("different key" if drive.key == "google" else "Connect it again") in poller.run(drive.job)["error"]
    assert 3000 < poller._next[drive.job] - now < 4000                            # tried again within the hour
    title, text, *_ = next(alerts.due({}, now + 7200))
    assert "backup has stopped" in title and "still being recorded" in text


def test_an_emptied_history_never_replaces_good_backups(drive):
    connect(drive)
    old = [f"everplayed-backup-2020-01-{d:02}.zip" for d in range(1, 15)]
    drive.saved = dict.fromkeys(old, b"good")
    db.put(drive.job, db.get(drive.job) | {"plays": 5000})
    poller.run(drive.job)
    assert set(old) <= set(drive.saved)                                           # nothing cleared out after a big drop
    with db.write() as con:
        con.execute("UPDATE plays SET hidden=1")
    drive.asked.clear()
    assert poller.run(drive.job)["error"] is None and drive.asked == []


def test_which_backups_are_kept():
    names = [f"everplayed-backup-{y}-{m:02}-{d:02}.zip" for y in (2024, 2025) for m in range(1, 13) for d in (1, 15, 28)]
    files = [{"id": n, "name": n, "size": 1} for n in [*names, "photo.zip", "everplayed.zip"]]
    gone = {f["name"] for f in cloud.surplus(files, names[-1], 1)}
    kept = [n for n in names if n not in gone]
    assert not {"photo.zip", "everplayed.zip"} & gone
    assert kept[-7:] == names[-7:] and {n[18:25] for n in kept} == {f"2025-{m:02}" for m in range(7, 13)}


def test_everyone_brings_their_own_app(drive):
    if drive.key == "google":
        return
    start = f"/api/cloud/{drive.key}/start"
    assert "Enter the details" in drive.web.post(start, json={}).json()["detail"]
    if drive.key != "dropbox":
        assert "didn't accept that client ID" in drive.web.post(start, json={"client_id": "BAD"}).json()["detail"]
    connect(drive)
    drive.web.delete(f"/api/connections/{drive.job}")
    drive.approved = False
    connect(drive, {})                                                            # signing in again needs nothing typed in
    assert poller.run(drive.job)["error"] is None


@pytest.mark.parametrize("drive", ["google"], indirect=True)
def test_google_script(drive):
    got = drive.web.get("/api/cloud/google/script").json()
    key = db.get("cloud_google_key")
    assert f'KEY = "{key}"' in got["code"] and "PUT-KEY" not in got["code"] and len(key) > 40
    assert drive.web.get("/api/cloud/google/script").json() == got                # the same key each time it's looked at
    manifest = json.loads(got["manifest"])
    assert "https://www.googleapis.com/auth/drive" not in manifest["oauthScopes"]  # only its own files
    for wrong in ("", "https://script.google.com/macros/s/x/dev", "https://evil.example/macros/s/x/exec", LINK + "?x=https://evil"):
        assert "isn't the web app's link" in drive.web.post("/api/cloud/google/start", json={"client_id": wrong}).json()["detail"]
    drive.broken = "private"
    assert "set to Anyone" in drive.web.post("/api/cloud/google/start", json={"client_id": LINK}).json()["detail"]
    assert not poller.connected("cloud_google")
    drive.broken = None
    connect(drive)
    shown = drive.web.get("/api/status").text
    assert key not in shown and "AKfycb" not in shown
    assert key.encode() not in b"".join(zipfile.ZipFile(io.BytesIO(download(drive.web))).read(n) for n in ("everplayed.db", "reports.jsonl"))
    assert TestClient(main.app).get("/api/cloud/google/script").status_code == 401


def test_nothing_is_built_in():
    from pathlib import Path
    root = Path(main.__file__).parent.parent
    text = "".join((root / f).read_text() for f in ("Dockerfile", ".github/workflows/build.yml", "everplayed/cloud.py"))
    assert "GOOGLE_ID" not in text and "googleusercontent" not in text and "environ" not in text
