"""GET /api/alarms/next "ringing": the alarm going off now (the Watch shows it), until it's dismissed, snoozed or
gives up."""
import alarms


def _alarm(aid="a1", time="07:05", user="owner"):
    return {"id": aid, "time": time, "user_id": user}


def test_ringing_from_ring_until_dismissed_or_snoozed(monkeypatch):
    monkeypatch.setattr(alarms, "_ringing", {})
    assert alarms.ringing("owner") is None
    alarms._rang(_alarm())
    r = alarms.ringing("owner")
    assert r["id"] == "a1" and r["label"] == "7:05 AM" and isinstance(r["since"], int)
    alarms.end_wakeup("owner")  # dismiss and snooze both end the wake-up
    assert alarms.ringing("owner") is None


def test_a_wake_up_that_gives_up_stops_ringing_but_not_a_newer_alarm(monkeypatch):
    monkeypatch.setattr(alarms, "_ringing", {})
    alarms._rang(_alarm("a1"))
    alarms._quiet(_alarm("a1"))
    assert alarms.ringing("owner") is None
    alarms._rang(_alarm("a2", "19:30"))
    alarms._quiet(_alarm("a1"))  # the old one's wake-up ending doesn't silence the new one
    assert alarms.ringing("owner")["label"] == "7:30 PM"
