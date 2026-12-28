"""Nightly backups to the owner's own cloud storage.

Everyone uses something of their own, as with Spotify, so no copy of Everplayed depends on anyone else's. For Google Drive
that's a small script in their Google account (google/Code.gs), because Google makes registering an app too much work. For
OneDrive and Dropbox it's an app they registered: Microsoft gives a short code to type in, and Dropbox one to paste back.
All of them can only see the files they put there.
"""
import base64
import hashlib
import json
import os
import re
import secrets
import tempfile
import time
from pathlib import Path
from urllib.parse import urlencode

import httpx

from . import db, poller, portable

CHUNK = 10 << 20  # a multiple of both 256 KiB (Google) and 320 KiB (Microsoft)
KEEP_DAILY, KEEP_MONTHLY = 7, 6
DEVICE = "urn:ietf:params:oauth:grant-type:device_code"
SIGN_IN_AGAIN = "The sign-in has ended. Connect it again under Settings > Backups."


def _chunks(path):
    size, start = path.stat().st_size, 0
    with open(path, "rb") as f:
        while data := f.read(CHUNK):
            yield data, start, start + len(data), size
            start += len(data)


class Service:
    """Shared parts: signing in with a code, renewing, and keeping a sensible number of backups."""
    key = label = place = token_url = ""
    retry = 3600

    @property
    def name(self):
        return f"cloud_{self.key}"

    def start(self, client_id=""):
        """Begin signing in with the person's own app. Blanks mean the one used last time."""
        saved = db.get(f"{self.name}_app") or {}
        app = {"client_id": client_id or saved.get("client_id")}
        if not app["client_id"]:
            raise ValueError(f"Enter the details of your {self.label} app first.")
        with httpx.Client(timeout=30) as http:
            pending, show = self.begin(http, app["client_id"])
        db.put(f"{self.name}_pending", pending | {"app": app})
        return show

    @staticmethod
    def _device(r, label):
        if r.status_code in (400, 401, 403):
            raise ValueError(f"{label} didn't accept that client ID. Check it, and that the app was created as described.")
        r.raise_for_status()
        d = r.json()
        return {"device_code": d["device_code"]}, {
            "url": d.get("verification_url") or d["verification_uri"], "code": d["user_code"], "every": d.get("interval", 5)}

    def _keep(self, token, old=None):
        cfg = (old or {}) | {"access": token["access_token"], "expires": int(time.time()) + int(token.get("expires_in", 3600)) - 120}
        if token.get("refresh_token"):
            cfg["refresh"] = token["refresh_token"]
        db.put(self.name, cfg)
        return cfg

    def finish(self, answer=None):
        """True once the person has approved the sign-in."""
        pending = db.get(f"{self.name}_pending")
        if not pending:
            return False
        with httpx.Client(timeout=30) as http:
            r = http.post(self.token_url, data=pending["app"] | self._claim(pending, answer))
        body = r.json() if "json" in r.headers.get("content-type", "") else {}
        if body.get("error") in ("authorization_pending", "slow_down"):
            return False
        if body.get("error") in ("invalid_client", "unauthorized_client"):
            db.put(f"{self.name}_pending", None)
            raise ValueError(f"{self.label} didn't accept the app's details. Check " + (
                "that it allows public client flows." if self.key == "onedrive" else "the app key."))
        if r.status_code != 200:
            if self.key != "dropbox":
                db.put(f"{self.name}_pending", None)
            raise ValueError("That code wasn't accepted. Copy it again." if self.key == "dropbox"
                             else f"{self.label} sign-in was cancelled or ran out of time. Start it again.")
        db.put(f"{self.name}_pending", None)
        db.put(f"status_{self.name}", None)
        db.put(f"{self.name}_app", pending["app"])
        self._keep(body, {"app": pending["app"]})
        return True

    def _claim(self, pending, _answer):
        return {"grant_type": DEVICE, "device_code": pending["device_code"]}

    def _signed_in(self, http):
        cfg = db.get(self.name)
        if cfg["expires"] < time.time():
            r = http.post(self.token_url, data=cfg["app"] | {"grant_type": "refresh_token", "refresh_token": cfg["refresh"]} | self._renewal())
            if r.status_code in (400, 401):
                raise ValueError(SIGN_IN_AGAIN)
            r.raise_for_status()
            cfg = self._keep(r.json(), cfg)
        http.headers["Authorization"] = f"Bearer {cfg['access']}"

    def _renewal(self):
        return {}

    def poll(self):
        """Make a backup and send it. The poller calls this once a day, and hourly after a failure."""
        with db.read() as con:
            if not con.execute("SELECT 1 FROM live LIMIT 1").fetchone():
                return {"new": 0}  # an empty Everplayed mustn't push out good backups
        fd, tmp = tempfile.mkstemp(prefix="upload-", suffix=".zip", dir=db.DATA_DIR)
        os.close(fd)
        path = Path(tmp)
        try:
            made = portable.create(path)
            with httpx.Client(timeout=httpx.Timeout(60, write=600, read=600)) as http:
                self._signed_in(http)
                name, size = portable.name(), path.stat().st_size
                self.upload(http, path, name)
                files = self.files(http)
                if not any(f["name"] == name and f["size"] == size for f in files):
                    raise ValueError(f"{self.label} didn't keep the whole file. Trying again in an hour.")
                before = (db.get(self.name) or {}).get("plays") or 0
                if made["plays"] >= before / 2:  # if a lot of history has vanished, leave the older backups alone
                    for f in surplus(files, name, size):
                        self.delete(http, f)
                    files = [f for f in files if f not in surplus(files, name, size)]
            db.put(self.name, db.get(self.name) | {"plays": made["plays"], "size": size, "count": len(files)})
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 507 or "quota" in e.response.text.lower() or "insufficient_space" in e.response.text:
                raise ValueError(f"Your {self.label} is full.") from None
            if e.response.status_code == 401:
                raise ValueError(SIGN_IN_AGAIN) from None
            raise
        finally:
            path.unlink(missing_ok=True)
        return {"new": 0}


def surplus(files, today, size):
    """Backups to delete: all but the last few days and the newest of each recent month. Never anything else's files."""
    mine = sorted((f for f in files if portable.NAME.fullmatch(f["name"])), key=lambda f: (f["name"], f["size"] == size), reverse=True)
    keep, days, months = [], set(), set()
    for f in mine:
        month = portable.NAME.fullmatch(f["name"])[1]
        if f["name"] in days:
            continue  # an earlier copy from the same day
        if len(days) < KEEP_DAILY or month not in months and len(months) < KEEP_MONTHLY:
            keep.append(f)
        days.add(f["name"])
        months.add(month)
    return [f for f in mine if f not in keep]


class Google(Service):
    """Through the person's own Apps Script, which opens uploads, lists backups and removes old ones."""
    key, label, place = "google", "Google Drive", "a folder called Everplayed, which you can move or rename"
    link = re.compile(r"https://script\.google\.com/(?:a/)?macros/(?:[\w.-]+/)?s/[\w-]+/exec")

    def script(self):
        """The two files to paste into Google, with a key made for this copy of Everplayed."""
        key = db.get("cloud_google_key")
        if not key:
            key = secrets.token_urlsafe(32)
            db.put("cloud_google_key", key)
        here = Path(__file__).parent / "google"
        return {"code": (here / "Code.gs").read_text(encoding="utf-8").replace("PUT-KEY-HERE", key),
                "manifest": (here / "appsscript.json").read_text(encoding="utf-8")}

    def start(self, client_id=""):
        if not self.link.fullmatch(client_id):
            raise ValueError("That isn't the web app's link. It starts with https://script.google.com/macros/ and ends with /exec.")
        self._ask(client_id, "check")
        db.put(self.name, {"url": client_id})
        db.put(f"status_{self.name}", None)
        return {"done": True}

    def _signed_in(self, _http):
        if not (db.get(self.name) or {}).get("url"):
            raise ValueError("Set up Google Drive again under Settings > Backups.")

    def _ask(self, url, action, **more):
        # Google passes the answer on through a second address. The key goes only to the first.
        with httpx.Client(timeout=120, follow_redirects=True) as http:
            r = http.post(url, json={"key": db.get("cloud_google_key"), "action": action} | more)
        if "json" not in r.headers.get("content-type", ""):
            if r.status_code >= 500 or r.status_code == 429:
                r.raise_for_status()
            raise ValueError("Google didn't let Everplayed reach the script. Check that it's deployed as a web app, that “Who has "
                             "access” is set to Anyone, and that you allowed access when Google asked.")
        got = r.json()
        why = str(got.get("error") or "")
        if why == "wrong key":
            raise ValueError("The script has a different key. Copy it from here again, then deploy a new version.")
        if "storageQuotaExceeded" in why:
            raise ValueError("Your Google Drive is full.")
        if why:
            raise ValueError(f"The script in your Google account had a problem. {why[:300]}")
        return got

    def _script(self, action, **more):
        return self._ask(db.get(self.name)["url"], action, **more)

    def upload(self, _http, path, name):
        place = self._script("upload", name=name, size=path.stat().st_size)["url"]
        if httpx.URL(place).host != "www.googleapis.com":
            raise ValueError("The script gave an address that isn't Google's.")
        with httpx.Client(timeout=600) as http:
            for data, start, end, size in _chunks(path):
                r = http.put(place, content=data, headers={"Content-Range": f"bytes {start}-{end - 1}/{size}"})
                if r.status_code != 308:
                    r.raise_for_status()

    def files(self, _http):
        return [{"id": f["id"], "name": f["name"], "size": int(f.get("size") or 0)} for f in self._script("list")["files"]]

    def delete(self, _http, f):
        self._script("remove", id=f["id"])


class OneDrive(Service):
    key, label, place = "onedrive", "OneDrive", "Apps > Everplayed"
    token_url = "https://login.microsoftonline.com/consumers/oauth2/v2.0/token"
    api = "https://graph.microsoft.com/v1.0/me/drive"
    scope = "Files.ReadWrite.AppFolder offline_access"

    def begin(self, http, client_id):
        return self._device(http.post("https://login.microsoftonline.com/consumers/oauth2/v2.0/devicecode", data={
            "client_id": client_id, "scope": self.scope}), self.label)

    def _renewal(self):
        return {"scope": self.scope}

    def upload(self, http, path, name):
        r = http.post(f"{self.api}/special/approot:/{name}:/createUploadSession", json={"item": {"@microsoft.graph.conflictBehavior": "replace"}})
        r.raise_for_status()
        with httpx.Client(timeout=600) as plain:  # the upload address is its own permission, and refuses a sign-in as well
            for data, start, end, size in _chunks(path):
                plain.put(r.json()["uploadUrl"], content=data, headers={"Content-Range": f"bytes {start}-{end - 1}/{size}"}).raise_for_status()

    def files(self, http):
        r = http.get(f"{self.api}/special/approot/children", params={"$select": "id,name,size", "$top": 500})
        r.raise_for_status()
        return [{"id": f["id"], "name": f["name"], "size": f.get("size") or 0} for f in r.json()["value"]]

    def delete(self, http, f):
        http.delete(f"{self.api}/items/{f['id']}").raise_for_status()


class Dropbox(Service):
    key, label, place = "dropbox", "Dropbox", "Apps > Everplayed"
    token_url = "https://api.dropboxapi.com/oauth2/token"

    def begin(self, _http, client_id):
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        return {"verifier": verifier}, {"paste": True, "url": "https://www.dropbox.com/oauth2/authorize?" + urlencode({
            "client_id": client_id, "response_type": "code", "token_access_type": "offline", "code_challenge": challenge,
            "code_challenge_method": "S256"})}

    def _claim(self, pending, answer):
        return {"grant_type": "authorization_code", "code": (answer or "").strip(), "code_verifier": pending["verifier"]}

    def _send(self, http, what, arg, data):
        r = http.post(f"https://content.dropboxapi.com/2/files/upload_session/{what}", content=data,
                      headers={"Dropbox-API-Arg": json.dumps(arg), "Content-Type": "application/octet-stream"})
        r.raise_for_status()
        return r.json() if r.content else None

    def upload(self, http, path, name):
        session = self._send(http, "start", {"close": False}, b"")["session_id"]
        for data, start, end, size in _chunks(path):
            cursor = {"session_id": session, "offset": start}
            if end < size:
                self._send(http, "append_v2", {"cursor": cursor, "close": False}, data)
            else:
                self._send(http, "finish", {"cursor": cursor, "commit": {"path": f"/{name}", "mode": "overwrite", "mute": True}}, data)

    def files(self, http):
        r = http.post("https://api.dropboxapi.com/2/files/list_folder", json={"path": "", "limit": 2000})
        r.raise_for_status()
        return [{"id": f["path_lower"], "name": f["name"], "size": f.get("size") or 0} for f in r.json()["entries"] if f[".tag"] == "file"]

    def delete(self, http, f):
        http.post("https://api.dropboxapi.com/2/files/delete_v2", json={"path": f["id"]}).raise_for_status()


SERVICES = {s.key: s for s in (Google(), OneDrive(), Dropbox())}
for _s in SERVICES.values():
    poller.register(_s.name, _s, f"{_s.label} backup", 86400)


def status():
    out = {}
    for key, s in SERVICES.items():
        cfg = db.get(s.name)
        out[key] = {"label": s.label, "place": s.place, "client_id": (db.get(f"{s.name}_app") or {}).get("client_id"), "connected": bool(cfg),
                    **{k: (cfg or {}).get(k) for k in ("size", "count")}, **(db.get(f"status_{s.name}") or {})}
    return out
