"""Spotify: sign in once, then poll recently played tracks."""
import base64
import hashlib
import secrets
import time
from datetime import datetime
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from . import db, ingest

ACCOUNTS = "https://accounts.spotify.com"
API = "https://api.spotify.com/v1"
SCOPE = "user-read-recently-played"
SIGN_IN_LIFETIME = 180 * 86400  # Spotify ends every sign-in after 180 days, however often it is used


class NeedsSignIn(Exception):
    pass


def client():
    return httpx.Client(timeout=30)


def begin(client_id: str, redirect_uri: str) -> str:
    verifier, state = secrets.token_urlsafe(64), secrets.token_urlsafe(24)
    db.put("spotify_pending", {"client_id": client_id, "verifier": verifier, "state": state,
                               "redirect_uri": redirect_uri, "at": int(time.time())})
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return f"{ACCOUNTS}/authorize?" + urlencode({
        "client_id": client_id, "response_type": "code", "redirect_uri": redirect_uri, "scope": SCOPE,
        "state": state, "code_challenge_method": "S256", "code_challenge": challenge})


def finish(returned_url: str):
    """Complete sign-in from the address Spotify sent the browser to."""
    query = parse_qs(urlparse(returned_url.strip()).query)
    pending = db.get("spotify_pending")
    if not pending or pending["at"] < time.time() - 3600:
        raise ValueError("That sign-in has expired. Start it again.")
    if query.get("error"):
        raise ValueError(f"Spotify said: {query['error'][0]}")
    if not query.get("code") or not secrets.compare_digest(query.get("state", [""])[0], pending["state"]):
        raise ValueError("That isn't the address from this sign-in. Copy the whole address and try again.")
    with client() as http:
        r = http.post(f"{ACCOUNTS}/api/token", data={
            "grant_type": "authorization_code", "code": query["code"][0], "redirect_uri": pending["redirect_uri"],
            "client_id": pending["client_id"], "code_verifier": pending["verifier"]})
    if r.status_code != 200:
        raise ValueError(f"Spotify refused the sign-in ({r.status_code}). Start it again.")
    _store(r.json(), {"client_id": pending["client_id"], "signed_in_at": int(time.time())})
    db.put("spotify_pending", None)
    db.put("status_spotify", None)


def _store(token, current):
    current = dict(current, access_token=token["access_token"],
                   access_expires=int(time.time()) + int(token.get("expires_in", 3600)) - 60)
    if token.get("refresh_token"):  # may be replaced at any refresh; the old one then stops working
        current["refresh_token"] = token["refresh_token"]
    db.put("spotify", current)
    return current


def _access(http, force=False):
    auth = db.get("spotify")
    if not auth:
        raise NeedsSignIn("Not signed in to Spotify.")
    if force or auth["access_expires"] < time.time():
        r = http.post(f"{ACCOUNTS}/api/token", data={
            "grant_type": "refresh_token", "refresh_token": auth["refresh_token"], "client_id": auth["client_id"]})
        if r.status_code == 400 and "invalid_grant" in r.text:
            raise NeedsSignIn("Your Spotify sign-in has ended. Sign in again to carry on recording.")
        r.raise_for_status()
        auth = _store(r.json(), auth)
    return auth["access_token"]


def to_report(entry):
    t = entry["track"]
    album = t.get("album") or {}
    images = album.get("images") or []
    for thing in (t, album):
        thing.pop("available_markets", None)
    return {
        "kind": "track", "title": t["name"], "artist": t["artists"][0]["name"], "album": album.get("name"),
        "played_at": int(datetime.fromisoformat(entry["played_at"].replace("Z", "+00:00")).timestamp()),
        "source_id": f"{entry['played_at']}|{t.get('uri')}", "duration_ms": t.get("duration_ms"),
        "image": images[min(1, len(images) - 1)]["url"] if images else None,
        "ids": {"spotify": t.get("id")}, "raw": entry}


def poll():
    with client() as http:
        def fetch(force=False):
            return http.get(f"{API}/me/player/recently-played", params={"limit": 50},
                            headers={"Authorization": f"Bearer {_access(http, force)}"})
        r = fetch()
        if r.status_code == 401:
            r = fetch(force=True)
        r.raise_for_status()
    entries = [e for e in r.json().get("items", []) if e.get("track") and e["track"].get("artists")]
    with db.read() as con:
        had_before = con.execute("SELECT 1 FROM events WHERE source='spotify' LIMIT 1").fetchone()
    counts = ingest.add_many("spotify", [to_report(e) for e in entries])
    if had_before and len(entries) >= 50 and not counts["known"]:
        db.note("spotify", "warning", "More than 50 tracks were played since the last check, so some may be missing. "
                "Importing your Spotify extended history will fill the gap.")
    return counts


def expires_at():
    auth = db.get("spotify")
    return auth["signed_in_at"] + SIGN_IN_LIFETIME if auth else None
