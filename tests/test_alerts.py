import json
import time

import httpx
import pytest

from everplayed import alerts, db

HOUR, DAY = 3600, 86400


@pytest.fixture
def sent(monkeypatch):
    out, real = [], httpx.Client

    def answer(r):
        if out and out[0] == "refuse":
            return httpx.Response(500)
        out.append((r.headers.get("title"), r.content.decode()))
        return httpx.Response(200)
    monkeypatch.setattr(alerts.httpx, "Client", lambda **k: real(transport=httpx.MockTransport(answer)))
    alerts.configure("ntfy", "https://ntfy.example/x")
    assert out.pop()[0] == "Everplayed alerts are on"
    return out


def plex(**status):
    db.put("plex", {"url": "http://p"})
    db.put("status_plex", status)


def test_outage_is_reported_once_then_daily_then_recovery(sent):
    now = time.time()
    plex(error="Couldn't connect.", failing_since=now)
    alerts.check(now + 600)
    assert sent == []                       # could be a restart
    for later in (0.6, 1, 5, 20):
        alerts.check(now + later * HOUR)
    assert [t for t, _ in sent] == ["Plex isn't being recorded"]
    assert "Couldn't connect." in sent[0][1]
    alerts.check(now + 25 * HOUR)
    assert len(sent) == 2
    plex(ok_at=now + 26 * HOUR, error=None)
    alerts.check(now + 26 * HOUR)
    alerts.check(now + 26 * HOUR + 60)
    assert [t for t, _ in sent][2:] == ["Plex is being recorded again"]


def test_ended_sign_in_is_reported_at_once(sent):
    now = time.time()
    db.put("spotify", {"signed_in_at": now - 181 * DAY})
    db.put("status_spotify", {"error": "Sign in again.", "failing_since": now, "sign_in": True})
    alerts.check(now)
    assert sent[0][0] == "Spotify isn't being recorded"


def test_stuck_checks_are_reported(sent, monkeypatch):
    now = time.time()
    plex(ok_at=now, error=None)
    alerts.check(now + HOUR - 60)
    assert sent == []
    alerts.check(now + 2 * HOUR)
    assert "stopped running" in sent[0][1]


def test_no_false_alarm_after_being_switched_off(sent, monkeypatch):
    now = time.time()
    plex(ok_at=now - 5 * DAY, error=None)
    monkeypatch.setattr(alerts, "started", now)
    alerts.check(now + 120)
    assert sent == []


def test_spotify_renewal_reminders(sent):
    now = time.time()
    db.put("spotify", {"signed_in_at": now})
    for day in range(180):
        db.put("status_spotify", {"ok_at": now + day * DAY, "error": None})
        alerts.check(now + day * DAY)
    assert [t for t, _ in sent] == ["Sign in to Spotify again soon"] * 3


def test_warnings_are_passed_on_and_retried(sent):
    db.note("spotify", "warning", "Some may be missing.")
    sent.append("refuse")
    with pytest.raises(httpx.HTTPError):
        alerts.check()
    assert "couldn't be sent" in db.get("alerts_error")
    sent.clear()
    alerts.check()
    alerts.check()
    assert [m for _, m in sent] == ["Some may be missing."]
    assert db.get("alerts_error") is None


def test_discord_and_webhook_formats(monkeypatch):
    got, real = [], httpx.Client
    monkeypatch.setattr(alerts.httpx, "Client", lambda **k: real(transport=httpx.MockTransport(
        lambda r: (got.append(json.loads(r.content)), httpx.Response(204))[1])))
    alerts.configure("discord", "https://discord.com/api/webhooks/1/x")
    alerts.configure("webhook", "http://ha/api/webhook/x")
    assert "content" in got[0] and got[1]["event"] == "test"


@pytest.fixture
def requests(monkeypatch):
    got, real = [], httpx.Client
    got_reply = {"r": httpx.Response(200, json={})}

    def answer(r):
        got.append(r)
        return got_reply["r"]
    monkeypatch.setattr(alerts.httpx, "Client", lambda **k: real(transport=httpx.MockTransport(answer)))
    return got, got_reply


def test_pushover(requests):
    got, _ = requests
    alerts.configure("pushover", token="APP", to="USER")
    form = dict(httpx.QueryParams(got[0].content.decode()))
    assert str(got[0].url) == "https://api.pushover.net/1/messages.json"
    assert (form["token"], form["user"], form["title"]) == ("APP", "USER", "Everplayed alerts are on")


def test_telegram_gotify_and_slack(requests):
    got, _ = requests
    alerts.configure("telegram", token="12:ab-C_d", to="99")
    alerts.configure("gotify", "http://g:8070/", "KEY")
    alerts.configure("slack", "https://hooks.slack.com/services/x")
    assert got[0].url.path == "/bot12:ab-C_d/sendMessage" and json.loads(got[0].content)["chat_id"] == "99"
    assert str(got[1].url) == "http://g:8070/message" and got[1].headers["x-gotify-key"] == "KEY"
    assert json.loads(got[2].content)["text"].startswith("*Everplayed")


def test_refusal_is_explained_and_nothing_saved(requests):
    _, reply = requests
    reply["r"] = httpx.Response(400, json={"status": 0, "errors": ["user identifier is not valid"]})
    with pytest.raises(ValueError, match="Pushover refused.*user identifier is not valid"):
        alerts.configure("pushover", token="SECRET", to="USER")
    reply["r"] = httpx.Response(404, text="no")
    with pytest.raises(ValueError, match="error 404") as e:
        alerts.configure("telegram", token="12:SECRET", to="9")
    assert "SECRET" not in str(e.value)
    assert db.get("alerts") is None


@pytest.mark.parametrize("args", [("pushover", None, "APP"), ("gotify", "http://g"), ("ntfy", ""), ("slack", "hooks.slack.com/x"),
                                  ("telegram", None, "../x", "1")])
def test_incomplete_details_are_refused_before_sending(requests, args):
    with pytest.raises(ValueError):
        alerts.configure(*args)
    assert requests[0] == []


def test_alerts_saved_by_the_first_version_still_send(requests):
    db.put("alerts", {"kind": "ntfy", "url": "https://ntfy.example/x", "token": None})
    db.note("plex", "warning", "Look.")
    alerts.check()
    assert requests[0][0].content == b"Look."
