"""Background thread: polls each connected service and makes the nightly backup."""
import logging
import os
import threading
import time

import httpx

from . import db, jellyfin, plex, plexuser, spotify

log = logging.getLogger("everplayed")
EVERY = {"spotify": int(os.environ.get("SPOTIFY_MINUTES", 5)) * 60, "plex": int(os.environ.get("PLEX_MINUTES", 5)) * 60}
EVERY["plex_account"] = EVERY["plex_shared"] = EVERY["plex"]
EVERY["jellyfin"] = EVERY["emby"] = int(os.environ.get("JELLYFIN_MINUTES", 5)) * 60
MODULES = {"spotify": spotify, "plex": plex, "plex_account": plexuser.Account, "plex_shared": plexuser.Shared,
           "jellyfin": jellyfin.Source("jellyfin"), "emby": jellyfin.Source("emby")}
LABELS = {"spotify": "Spotify", "plex": "Plex", "plex_account": "Plex account history", "plex_shared": "Shared Plex servers",
          "jellyfin": "Jellyfin", "emby": "Emby"}
_locks = {name: threading.Lock() for name in MODULES}
_next = dict.fromkeys(MODULES, 0.0)


def register(name, module, label, seconds):
    MODULES[name], LABELS[name], EVERY[name] = module, label, seconds
    _locks[name], _next[name] = threading.Lock(), 0.0


def _due(name):
    if time.time() < _next[name]:
        return False
    # Restarting shouldn't mean asking again for something that's only checked now and then.
    last = (db.get(f"status_{name}") or {}).get("ok_at") or 0
    return EVERY[name] < 3600 or time.time() - last >= EVERY[name]


def connected(name):
    cfg = db.get(name)
    if name in ("plex_account", "plex_shared"):
        return bool(cfg and (db.get("plex") or {}).get("token"))
    return bool(cfg and (name != "plex" or cfg.get("url")))


def describe(e):
    if isinstance(e, httpx.HTTPStatusError):
        code = e.response.status_code
        return f"{e.request.url.host} answered with error {code}." + (
            " Check that the app's owner still has Spotify Premium." if code == 403 and "spotify" in e.request.url.host else "")
    if isinstance(e, httpx.TransportError):
        return f"Couldn't connect ({type(e).__name__})."
    return str(e) or type(e).__name__


def run(name):
    """Poll one service now and record how it went."""
    with _locks[name]:
        now, status = int(time.time()), db.get(f"status_{name}") or {}
        _next[name] = time.time() + EVERY[name]
        try:
            counts = MODULES[name].poll()
            if status.get("error"):
                db.note(name, "info", "Working again.")
            status = {"ok_at": now, "error": None}
            if counts["new"]:
                log.info("%s: %s new plays", name, counts["new"])
        except Exception as e:
            message = describe(e)
            if status.get("error") != message:
                db.note(name, "error", message)
            status = dict(status, running=False, error=message, failing_since=status.get("failing_since") or now,
                          sign_in=isinstance(e, spotify.NeedsSignIn))
            _next[name] = time.time() + getattr(MODULES[name], "retry", EVERY[name])
            wait = getattr(getattr(e, "response", None), "headers", {}).get("retry-after", "")
            if wait.isdigit():
                _next[name] = max(_next[name], time.time() + int(wait))
            if not isinstance(e, (httpx.HTTPError, ValueError, spotify.NeedsSignIn)):
                log.exception("%s poll failed", name)
        db.put(f"status_{name}", status)
        return status


def _loop(stop):
    while not stop.wait(5):
        try:
            for name in list(MODULES):
                if connected(name) and _due(name) and not (db.get(f"status_{name}") or {}).get("sign_in"):
                    if name.startswith("cloud_"):  # a long upload mustn't hold up recording
                        _next[name] = time.time() + 3600
                        threading.Thread(target=run, args=(name,), daemon=True, name=name).start()
                    else:
                        run(name)
            today = time.strftime("%Y-%m-%d")
            if time.localtime().tm_hour >= 3 and db.get("last_backup") != today:
                db.put("last_backup", today)
                try:
                    db.backup()
                except Exception as e:
                    db.note("backup", "warning", f"Last night's backup failed: {e}")
                    raise
        except Exception:
            log.exception("background loop")
            stop.wait(30)


def start():
    stop = threading.Event()
    for name in MODULES:  # nothing can still be running from before a restart
        status = db.get(f"status_{name}") or {}
        if status.pop("running", None):
            db.put(f"status_{name}", status)
    threading.Thread(target=_loop, args=(stop,), daemon=True, name="poller").start()
    return stop
