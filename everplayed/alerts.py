"""Tells the owner when recording stops, so a broken connection doesn't turn into a gap.

Runs in its own thread, so it also notices if the poller itself gets stuck.
"""
import logging
import re
import threading
import time

import httpx

from . import db, poller, spotify

log = logging.getLogger("everplayed")
NAMES = poller.LABELS
GRACE = 30 * 60        # short outages, such as a Plex restart, aren't worth a message
STUCK = 60 * 60        # no completed check for this long counts as broken too
REMIND = 24 * 3600
RENEW_DAYS = (14, 3, 1)
IF_DOWN = {"spotify": "Spotify only remembers your last 50 tracks, so fix this soon to avoid a gap.",
           "plex": "Plays will be picked up from the server's history once it works again.",
           "plex_account": "Plays will be picked up from your Plex account once it works again.",
           "plex_shared": "Only the latest play of each item can be picked up later, so repeats may be missed.",
           "jellyfin": "Only the latest play of each item can be picked up later, so repeats may be missed.",
           "emby": "Only the latest play of each item can be picked up later, so repeats may be missed."}
IF_CAUGHT_UP = "Anything missed will be picked up once it works again."
IF_BACKUP = "Your history is still being recorded, and nightly copies are still kept on your own server."
started = time.time()


# What each service needs: url, token (a key for the app) and to (who gets it).
SERVICES = {
    "ntfy": ("ntfy", {"url"}), "pushover": ("Pushover", {"token", "to"}), "telegram": ("Telegram", {"token", "to"}),
    "discord": ("Discord", {"url"}), "slack": ("Slack", {"url"}), "gotify": ("Gotify", {"url", "token"}),
    "webhook": ("The webhook", {"url"})}


def _request(cfg, title, text, event):
    """The address and httpx arguments for one message."""
    kind, url, token = cfg["kind"], cfg.get("url"), cfg.get("token")
    if kind == "ntfy":
        auth = {"Authorization": f"Bearer {token}"} if token else {}
        return url, {"content": text.encode(), "headers": {"Title": title} | auth}
    if kind == "pushover":
        return "https://api.pushover.net/1/messages.json", {
            "data": {"token": token, "user": cfg["to"], "title": title, "message": text}}
    if kind == "telegram":
        return f"https://api.telegram.org/bot{token}/sendMessage", {"json": {"chat_id": cfg["to"], "text": f"{title}\n{text}"}}
    if kind == "gotify":
        return url.rstrip("/") + "/message", {"json": {"title": title, "message": text, "priority": 5},
                                              "headers": {"X-Gotify-Key": token}}
    if kind == "discord":
        return url, {"json": {"content": f"**{title}**\n{text}"}}
    if kind == "slack":
        return url, {"json": {"text": f"*{title}*\n{text}"}}
    return url, {"json": {"title": title, "message": text, "event": event}}


def send(cfg, title, text, event):
    url, request = _request(cfg, title, text, event)
    with httpx.Client(timeout=20) as http:
        http.post(url, **request).raise_for_status()


def configure(kind, url=None, token=None, to=None):
    """Save where alerts go, once a test message has got through."""
    label, needs = SERVICES[kind]
    cfg = {"kind": kind, "url": url or None, "token": token or None, "to": to or None}
    if any(not cfg[n] for n in needs):
        raise ValueError(f"Fill in every box for {label}.")
    if "url" in needs and not re.match(r"https?://[^\s/]+", cfg["url"]):
        raise ValueError("The address needs to start with http:// or https://.")
    if kind == "telegram" and not re.fullmatch(r"\d+:[\w-]+", cfg["token"]):
        raise ValueError("That doesn't look like a Telegram bot token. It has numbers, a colon, then letters.")
    try:
        send(cfg, "Everplayed alerts are on", "You'll get a message here if something stops being recorded.", "test")
    except httpx.HTTPStatusError as e:
        raise ValueError(f"{label} refused the test message (error {e.response.status_code}). Check what you entered."
                         + _reason(e.response)) from None
    with db.read() as con:
        newest = con.execute("SELECT COALESCE(MAX(id),0) FROM log").fetchone()[0]
    db.put("alerts", cfg)
    db.put("alert_state", {"log": newest})


def _reason(response):
    """The service's own explanation, where it gives one: Pushover lists errors, Telegram has a description."""
    try:
        body = response.json()
        why = "; ".join(body["errors"]) if isinstance(body.get("errors"), list) else body.get("description")
    except (ValueError, AttributeError, TypeError):
        why = None
    return f" It said: {str(why)[:200]}" if why else ""


def due(state, now):
    """Yield (title, text, event, change to remember once sent)."""
    for name, label in NAMES.items():
        sent = state.get(name)
        if not poller.connected(name):
            continue
        s = db.get(f"status_{name}") or {}
        since, why = s.get("failing_since"), s.get("error")
        if not why and s.get("ok_at") and now - max(s["ok_at"], started) > max(STUCK, 3 * poller.EVERY[name]):
            since, why = s["ok_at"], "Checks have stopped running. Restart Everplayed."
        backup = name.startswith("cloud_")
        if why:
            ready = s.get("sign_in") or now - since >= GRACE
            if ready and (not sent or now - sent >= REMIND):
                at = time.strftime("%d %b %H:%M", time.localtime(since))
                yield f"{label} has stopped" if backup else f"{label} {'aren' if name == 'plex_shared' else 'isn'}'t being recorded", f"{why} Failing since {at}. {IF_BACKUP if backup else IF_DOWN.get(name, IF_CAUGHT_UP)}", "down", {name: now}
        elif sent:
            yield f"{label} is working again" if backup else f"{label} {'are' if name == 'plex_shared' else 'is'} being recorded again", "The connection is working.", "up", {name: None}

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
