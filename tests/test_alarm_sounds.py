"""The alarm sound he picks in Settings (mind.ALARM_SOUNDS, scripts/make_alarm_sounds.py)."""
import importlib.util
from pathlib import Path

import mind

ROOT = Path(__file__).resolve().parent.parent


class FakeDB:
    def __init__(self, settings):
        self.settings = settings

    def get_settings(self, user_id):
        return self.settings


def test_every_pickable_sound_has_a_generator():
    spec = importlib.util.spec_from_file_location("make_alarm_sounds", ROOT / "scripts" / "make_alarm_sounds.py")
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    assert set(mind.ALARM_SOUNDS) <= set(gen.SOUNDS)
    assert all(name.isalpha() for name in mind.ALARM_SOUNDS)  # the satellite only plays plain names


def test_bridge_is_the_default_and_a_saved_pick_wins(monkeypatch):
    monkeypatch.setattr(mind, "initalize_db", lambda: FakeDB({}))
    assert mind.alarm_sound("owner") == "bridge"
    monkeypatch.setattr(mind, "initalize_db", lambda: FakeDB({"alarm_sound": mind.ALARM_SOUNDS.index("helm")}))
    assert mind.alarm_sound("owner") == "helm"


def test_a_stale_choice_falls_back_to_bridge(monkeypatch):
    monkeypatch.setattr(mind, "initalize_db", lambda: FakeDB({"alarm_sound": 99}))
    assert mind.alarm_sound("owner") == "bridge"
