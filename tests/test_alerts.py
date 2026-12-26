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
