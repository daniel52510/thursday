"""The Mac's heat (diagnostics.hot / check_heat): words for what macOS is doing, and one push, not a stream."""
import diagnostics

COOL = {"thermal_warning": 0, "cpu_speed_limit": 100}
SLOWED = {"thermal_warning": 1, "cpu_speed_limit": 80}


def test_full_speed_is_quiet_and_slowing_down_is_said_plainly():
    assert diagnostics.hot(COOL) == "" and diagnostics.hot({}) == ""   # an old helper without the fields: quiet
    assert diagnostics.hot(SLOWED) == "slowed to 80% for heat"
    assert "thermal warning level 2" in diagnostics.hot({"thermal_warning": 2, "cpu_speed_limit": 100})


def test_two_hot_readings_push_once_then_not_again_for_hours(monkeypatch):
    monkeypatch.setattr(diagnostics, "_heat", {"hot_readings": 0, "pushed_at": -1e9})
    assert diagnostics.check_heat(SLOWED, 1000) is None            # one reading could be a blip
    message = diagnostics.check_heat(SLOWED, 1060)
    assert message and "nothing is at risk" in message and "vents" in message
    assert diagnostics.check_heat(SLOWED, 1120) is None            # already told him
    assert diagnostics.check_heat(COOL, 1180) is None
    assert diagnostics.check_heat(SLOWED, 1060 + diagnostics.HEAT_PUSH_EVERY_S) is None  # a new run: one reading
    assert diagnostics.check_heat(SLOWED, 1120 + diagnostics.HEAT_PUSH_EVERY_S)          # then it can tell him again
