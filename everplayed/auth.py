"""One password for the web page, separate tokens for other apps. Only hashes are stored."""
import hashlib
import hmac
import secrets
import threading
import time

from . import db

COOKIE = "everplayed"
SESSION_DAYS = 90
_failures = []
_lock = threading.Lock()


def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def _scrypt(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1).hex()


def is_set_up():
    return db.get("password") is not None


def set_password(password):
    if len(password) < 8:
        raise ValueError("Use at least 8 characters.")
    salt = secrets.token_bytes(16)
    db.put("password", {"salt": salt.hex(), "hash": _scrypt(password, salt)})
    with db.write() as con:
        con.execute("DELETE FROM sessions")


def check_password(password):
    with _lock:
        now = time.time()
        _failures[:] = [t for t in _failures if t > now - 300]
        if len(_failures) >= 10:
            raise ValueError("Too many wrong passwords. Try again in five minutes.")
        saved = db.get("password")
        ok = bool(saved) and hmac.compare_digest(_scrypt(password, bytes.fromhex(saved["salt"])), saved["hash"])
        if not ok:
            _failures.append(now)
        return ok


def new_session():
    token = secrets.token_urlsafe(32)
    with db.write() as con:
        con.execute("DELETE FROM sessions WHERE expires<?", (time.time(),))
        con.execute("INSERT INTO sessions VALUES(?,?)", (_hash(token), int(time.time()) + SESSION_DAYS * 86400))
    return token


def end_session(token):
    with db.write() as con:
        con.execute("DELETE FROM sessions WHERE token_hash=?", (_hash(token or ""),))


def session_ok(token):
    if not token:
        return False
    with db.read() as con:
        return con.execute("SELECT 1 FROM sessions WHERE token_hash=? AND expires>?",
                           (_hash(token), time.time())).fetchone() is not None


def new_token(name):
    token = "evp_" + secrets.token_urlsafe(32)
    with db.write() as con:
        con.execute("INSERT INTO tokens(name,token_hash,created) VALUES(?,?,?)", (name, _hash(token), int(time.time())))
    return token


def token_owner(header):
    """The app name behind an `Authorization: Token ...` or `Bearer ...` header."""
    scheme, _, token = (header or "").partition(" ")
    if scheme.lower() not in ("token", "bearer") or not token.strip():
        return None
    digest, now = _hash(token.strip()), int(time.time())
    with db.read() as con:
        row = con.execute("SELECT id, name, last_used FROM tokens WHERE token_hash=?", (digest,)).fetchone()
    if row and (row["last_used"] or 0) < now - 3600:
        with db.write() as con:
            con.execute("UPDATE tokens SET last_used=? WHERE id=?", (now, row["id"]))
    return row and row["name"]
