"""Tells the owner when recording stops, so a broken connection doesn't turn into a gap.

Runs in its own thread, so it also notices if the poller itself gets stuck.
"""
import logging
import threading
import time

import httpx

from . import db, poller, spotify

log = logging.getLogger("everplayed")
NAMES = {"spotify": "Spotify", "plex": "Plex"}
GRACE = 30 * 60        # short outages, such as a Plex restart, aren't worth a message
STUCK = 60 * 60        # no completed check for this long counts as broken too
REMIND = 24 * 3600
RENEW_DAYS = (14, 3, 1)
IF_DOWN = {"spotify": "Spotify only remembers your last 50 tracks, so fix this soon to avoid a gap.",
           "plex": "Plays will be picked up from the server's history once it works again."}
started = time.time()


def send(cfg, title, text, event):
    with httpx.Client(timeout=20) as http:
        if cfg["kind"] == "ntfy":
            auth = {"Authorization": f"Bearer {cfg['token']}"} if cfg.get("token") else {}
            r = http.post(cfg["url"], content=text.encode(), headers={"Title": title} | auth)
        elif cfg["kind"] == "discord":
            r = http.post(cfg["url"], json={"content": f"**{title}**\n{text}"})
        else:
            r = http.post(cfg["url"], json={"title": title, "message": text, "event": event})
    r.raise_for_status()


def configure(kind, url, token=None):
    """Save where alerts go, once a test message has got through."""
    cfg = {"kind": kind, "url": url, "token": token or None}
    send(cfg, "Everplayed alerts are on", "You'll get a message here if Spotify or Plex stops being recorded.", "test")
    with db.read() as con:
        newest = con.execute("SELECT COALESCE(MAX(id),0) FROM log").fetchone()[0]
    db.put("alerts", cfg)
    db.put("alert_state", {"log": newest})


def due(state, now):
    """Yield (title, text, event, change to remember once sent)."""
    for name, label in NAMES.items():
        sent = state.get(name)
        if not poller.connected(name):
            continue
        s = db.get(f"status_{name}") or {}
        since, why = s.get("failing_since"), s.get("error")
        if not why and s.get("ok_at") and now - max(s["ok_at"], started) > STUCK:
            since, why = s["ok_at"], "Checks have stopped running. Restart Everplayed."
        if why:
            ready = s.get("sign_in") or now - since >= GRACE
            if ready and (not sent or now - sent >= REMIND):
                at = time.strftime("%d %b %H:%M", time.localtime(since))
                yield f"{label} isn't being recorded", f"{why} Failing since {at}. {IF_DOWN[name]}", "down", {name: now}
        elif sent:
            yield f"{label} is being recorded again", "The connection is working.", "up", {name: None}

    ends = spotify.expires_at()
    if ends and ends > now:
        left = (ends - now) / 86400
        step = next((d for d in sorted(RENEW_DAYS) if left <= d), None)
        if step and state.get("renew") != [ends, step]:
            yield ("Sign in to Spotify again soon", f"Your Spotify sign-in ends on {time.strftime('%d %b', time.localtime(ends))}. "
                   "Open Everplayed's settings and sign in again to avoid a gap.", "renew", {"renew": [ends, step]})

    with db.read() as con:
        rows = con.execute("SELECT id, source, message FROM log WHERE level='warning' AND id>? ORDER BY id",
                           (state.get("log", 0),)).fetchall()
    for r in rows:
        yield f"Check your {NAMES.get(r['source'], r['source'])} history", r["message"], "warning", {"log": r["id"]}


def check(now=None):
    cfg = db.get("alerts")
    if not cfg:
        return
    state = db.get("alert_state") or {}
    for title, text, event, change in list(due(state, now or time.time())):
        try:
            send(cfg, title, text, event)
        except httpx.HTTPError as e:
            # Nothing is marked as sent, so it is tried again.
            db.put("alerts_error", f"The last alert couldn't be sent. {poller.describe(e)}")
            raise
        state |= change
        db.put("alert_state", state)
        db.put("alerts_error", None)


def _loop(stop):
    wait = 60
    while not stop.wait(wait):
        try:
            check()
            wait = 60
        except Exception as e:
            log.warning("alert not sent: %s", type(e).__name__)
            wait = 600


def start(stop):
    threading.Thread(target=_loop, args=(stop,), daemon=True, name="alerts").start()
