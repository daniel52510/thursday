"""Human-feeling voice turns (2026-11-10): a spoken reply's length budget and the reasoning-leak scrub."""
import pytest

from agent_stream import _ThinkScrub, strip_think
from voice_ws import REPLY_BUDGET, REPLY_BUDGET_DETAIL, REPLY_BUDGET_LONG, budget_end, reply_budget


@pytest.mark.parametrize("asked,want", [
    ("I'm taking a lunch after work.", REPLY_BUDGET),
    ("What do you think about drones?", REPLY_BUDGET),
    ("Explain how a jet engine works", REPLY_BUDGET_DETAIL),
    ("why does my squat feel off", REPLY_BUDGET_DETAIL),
    ("tell me the whole story", REPLY_BUDGET_LONG),
    ("keep going", REPLY_BUDGET_LONG),
])
def test_budget_by_what_he_asked(asked, want):
    assert reply_budget(asked, "voice") == want


def test_no_budget_for_alarms_and_briefings():
    assert reply_budget("wake him up", "wake") is None and reply_budget("x", "briefing") is None


def test_stops_at_a_sentence_end_past_the_budget():
    a = "Oh, nice. " + "Drones are hard because the control loop has to run fast and never miss a beat. " * 4
    end = budget_end(a, 300)
    assert end is not None and a[:end].endswith(".") and 180 <= end <= 340


def test_short_reply_runs_to_its_end():
    assert budget_end("Yeah. Keep going, what else?", 300) is None


def test_runaway_sentence_stops_at_a_comma():
    a = ("word " * 30 + ", ") * 4
    end = budget_end(a, 300)
    assert end is not None and end <= len(a)


def test_think_leak_dropped_from_stream():
    s = _ThinkScrub()
    out = "".join(s.feed(t) for t in ("own thought ", "</thi", "nk>That's a big ", "one. Here's my take on it.")) + s.flush()
    assert out == "That's a big one. Here's my take on it."


def test_clean_reply_passes_through():
    s = _ThinkScrub()
    out = "".join(s.feed(t) for t in ("Yeah.", " Go on.")) + s.flush()
    assert out == "Yeah. Go on."


def test_strip_think_on_saved_reply():
    assert strip_think("own thought </think>That's heavy.") == "That's heavy."
    assert strip_think("Fine. </think>") == "Fine. "  # nothing after the tag: keep the reply
    s = _ThinkScrub()
    assert (s.feed("Fine. </think>") + s.flush()) == "Fine."


# ---------- how he said it (voice_ws.delivery) ----------
import numpy as np

from voice_ws import _LISTENER_NOISE, delivery


def _speech(seconds: float, db: float) -> bytes:
    t = np.arange(int(16000 * seconds)) / 16000
    amp = 10 ** (db / 20) * np.sqrt(2)
    return (np.sin(2 * np.pi * 180 * t) * amp * 32767).astype(np.int16).tobytes()


def test_thinking_out_loud():
    text = ("so um I was thinking like you know maybe I could build something uh that flies on its own "
            "and like I don't know you know it just seems um kind of cool")
    note, level = delivery(_speech(12, -25), text, None)
    assert note and "thinking out loud" in note and level is not None


def test_quiet_and_slow_against_his_own_level():
    note, _ = delivery(_speech(4, -38), "I'm just tired today", baseline_db=-25)
    assert note and "quietly and slowly" in note


def test_fired_up():
    note, _ = delivery(_speech(3, -18), "Dude we actually did it the whole thing works first try", baseline_db=-26)
    assert note and "fired up" in note


def test_ordinary_turn_has_no_note():
    note, _ = delivery(_speech(3, -25), "What's the weather like tomorrow", baseline_db=-25)
    assert note is None


@pytest.mark.parametrize("said,noise", [("Yeah.", True), ("Mm-hmm.", True), ("Right, right.", True), ("Haha", True),
                                        ("Oh, wow.", True), ("Wait, no.", False), ("Stop.", False),
                                        ("Yeah but what about the cost?", False)])
def test_listener_noise(said, noise):
    assert bool(_LISTENER_NOISE.fullmatch(said)) is noise


from voice_ws import _unmenu


@pytest.mark.parametrize("said,want", [
    ('That sounds incredible. You thinking about the hardware side first, or more the software for the "brain" part?',
     "That sounds incredible. You thinking about the hardware side first?"),
    ("Are you thinking more about the hardware build, or the autonomy side of things?",
     "Are you thinking more about the hardware build?"),
    ("You want hardware first, or software for the brain, question?", "You want hardware first, question?"),
    ("Want me to play it now or later?", "Want me to play it now or later?"),
    ("Tea or coffee?", "Tea or coffee?"),
    ("Would you rather build the frame or write the flight code first?", "Would you rather build the frame or write the flight code first?"),
    ("That works. Nice.", "That works. Nice."),
])
def test_one_question_not_a_menu(said, want):
    assert _unmenu(said) == want


from voice_ws import HOLD_END_FRAMES, QUICK_END_FRAMES, _end_frames_for


@pytest.mark.parametrize("said,want", [
    ("What do you think about that?", QUICK_END_FRAMES),
    ("Honestly I'm kind of wiped out today.", None),  # a second sentence may follow: default wait
    ("So I was thinking about building a drone and um", HOLD_END_FRAMES),
    ("Okay.", None),
])
def test_end_of_turn_waits(said, want):
    assert _end_frames_for(said) == want


def test_voiced_ms():
    from voice_ws import _voiced_ms
    assert _voiced_ms(_speech(1.0, -25)) >= 900
    assert _voiced_ms(b"\x00\x00" * 16000) == 0


def test_question_gate_sees_whole_sentences():
    from voice_ws import _QuestionGate
    g = _QuestionGate()
    out = "".join(g.feed(t) for t in ("It was a wild time. Does that make sense, ", "or did you want to dive into ",
                                       "the actual mechanics of how they worked?")) + g.flush()
    assert out == "It was a wild time. Does that make sense?" and g.changed


@pytest.mark.parametrize("said,want", [
    ("It was a wild time. Does that make sense?", "It was a wild time."),
    ("Whittle patented it in 1930. Hope that helps!", "Whittle patented it in 1930."),
    ("Done. Let me know if you need anything else.", "Done."),
    ("Anything else?", "Anything else?"),
    ("That's a great question. Short answer: 1939.", "Short answer: 1939."),
    ("You want jacket, question? Does that make sense, question?", "You want jacket, question?"),
])
def test_no_help_desk_sign_offs(said, want):
    from voice_ws import humanize
    assert humanize(said) == want


def test_opener_dropped_while_streaming():
    from voice_ws import _QuestionGate
    g = _QuestionGate()
    out = "".join(g.feed(t) for t in ("That's a great ", "question. Short ", "answer: 1939. ", "Whittle first.")) + g.flush()
    assert out == "Short answer: 1939. Whittle first."
    g = _QuestionGate()
    assert g.feed("That's a great question.") + g.flush() == "That's a great question." and not g.changed


@pytest.mark.parametrize("said,want", [
    ("That sounds ambitious. Are you thinking of a hobbyist build?", "Are you thinking of a hobbyist build?"),
    ("That sounds like a massive engineering challenge. Where would you start?", "Where would you start?"),
    ("That sounds rough. Want to talk about it?", "That sounds rough. Want to talk about it?"),
    ("That sounds amazing!", "That sounds amazing!"),
])
def test_stock_praise_opener(said, want):
    from voice_ws import humanize
    assert humanize(said) == want


# ---------- casual "doing it now" claims (agent_stream._CLAIMED) ----------
from agent_stream import _CLAIMED


@pytest.mark.parametrize("reply,claim", [
    ("Okay, okay! Restarting Midnight Confession. It's worth the repeat.", True),   # 2026-11-10, no tool had run
    ("Alright, alright! Restarting Midnight Confession now.", True),               # same, the next turn
    ("Restarting it now.", True),
    ("You got it, playing that again.", True),
    ("Sure! Playing Midnight Confession again.", True),
    ("Putting it back on.", True),
    ("Try restarting your router first.", False),
    ("The song keeps restarting for me too, honestly.", False),
    ("It finally clicks into place, right?", False),
])
def test_casual_action_claims(reply, claim):
    assert bool(_CLAIMED.search(reply)) is claim


from agent_stream import _COOK_ASK, _GO_AHEAD, _MUSIC_ASK


@pytest.mark.parametrize("said,ask", [
    ("Come on, you gotta play Midnight Confession again. Do it. Come on.", True),   # 2026-11-10
    ("Run it back one more time.", True),
    ("Restart that song. So good.", True),
    ("Can you throw on some jazz?", True),
    ("Yo, put on Tame Impala", True),
    ("Play the new Kendrick album", True),
    ("Skip this one", True),
    ("I played tennis today.", False),
    ("How do you play chess?", False),
    ("This is that song for me.", False),
])
def test_casual_music_asks(said, ask):
    assert bool(_MUSIC_ASK.search(said)) is ask


@pytest.mark.parametrize("said,ask", [
    ("Can you help me make a prime rib?", True),   # 2026-12-25: she talked him through it from memory
    ("No, but just start the recipe.", True),
    ("Let's cook some chili tonight.", True),
    ("How do I bake sourdough?", True),
    ("Find me a recipe for carbonara", True),
    ("Cook that chili again", True),
    ("I want to make pancakes", True),
    ("Help me make a list for the trip.", False),
    ("Can you help me make a call?", False),
    ("Let's make it louder.", False),
    ("I cooked dinner already.", False),
    ("How do you make money on that?", False),
    ("Cook mode.", True),                 # 2026-12-25, from the iPhone
    ("Start cook mode", True),
    ("Let's start cooking", True),
    ("Start that recipe", True),
    ("I'm making chili tonight", True),
    ("Stop cook mode.", False),
    ("What is cook mode?", False),
    ("How does cook mode work?", False),
    ("Exit cooking mode", False),
    ("I'm making progress on it", False),
    ("I'm making coffee", False),
])
def test_cooking_asks(said, ask):
    assert bool(_COOK_ASK.search(said)) is ask


@pytest.mark.parametrize("said,no_dish", [
    ("Can you help me cook?", True), ("Help me cook.", True), ("Can you help me with cooking?", True),
    ("Can you help me cook dinner?", True), ("Help me cook something", True), ("Cook mode.", True),
    ("Can you help me cook a prime rib?", False), ("Can you help me cook chicken?", False), ("Stop cook mode", False),
])
def test_cooking_with_no_dish_named(said, no_dish):
    import agent_stream
    assert bool(agent_stream._COOK_MODE_ONLY.match(said)) is no_dish


@pytest.mark.parametrize("said,go", [("Come on, do it.", True), ("Do it, do it, go ahead.", True), ("go for it", True),
                                     ("Do it later maybe", True), ("I don't know", False)])
def test_go_ahead(said, go):
    assert bool(_GO_AHEAD.search(said)) is go


# ---------- his voice against his own normal (voice_ws.prosody, VoiceNorm, tone_note) ----------
from voice_ws import NORM_MIN, VoiceNorm, prosody, tone_note


def _voice(hz: list[float], seconds_each: float = 0.5, db: float = -25, gap_s: float = 0) -> bytes:
    amp = 10 ** (db / 20) * np.sqrt(2)
    parts = []
    for i, f in enumerate(hz):
        t = np.arange(int(16000 * seconds_each)) / 16000
        parts.append(np.sin(2 * np.pi * f * t) * amp)
        if gap_s and i == len(hz) // 2 - 1:
            parts.append(np.zeros(int(16000 * gap_s)))
    return (np.concatenate(parts) * 32767).astype(np.int16).tobytes()


@pytest.mark.parametrize("hz", [110, 180, 240])
def test_pitch_is_read_in_semitones(hz):
    feats = prosody(_voice([hz] * 8), "one two three four five six")
    assert abs(feats["f0"] - 12 * np.log2(hz / 100)) < 0.5 and feats["f0_spread"] < 0.5


def test_range_and_a_long_pause_inside_the_turn():
    feats = prosody(_voice([110, 150, 200, 130, 170, 120], gap_s=1.6), "so I was thinking about it and")
    assert feats["f0_spread"] > 4 and 1400 <= feats["pause_ms"] <= 1800


def test_flat_voice_gets_a_note_only_against_his_own_normal(tmp_path):
    norm = VoiceNorm(str(tmp_path / "voice_norm.json"))
    lively = [110, 150, 200, 130, 170, 120]
    for i in range(NORM_MIN):
        f = prosody(_voice([h * (1 + 0.03 * (i % 5)) for h in lively]), "a normal turn for him today")
        assert tone_note(f, norm.z("satellite", f)) is None or i >= NORM_MIN
        norm.add("satellite", f, {}, None)
    flat = prosody(_voice([105] * 6), "yeah it was fine I guess")
    note = tone_note(flat, norm.z("satellite", flat))
    assert note and "flatter than his normal" in note
    assert norm.z("web", flat) == {}  # another mic has no normal yet: nothing to compare
    assert (tmp_path / "voice_features.jsonl").read_text().count("\n") == NORM_MIN


def test_his_normal_turn_has_no_tone_note(tmp_path):
    norm = VoiceNorm(str(tmp_path / "n.json"))
    for i in range(NORM_MIN):
        f = prosody(_voice([110, 150, 200, 130, 170, 120][i % 3:] + [140] * (i % 3)), "a normal turn for him")
        norm.add("satellite", f, {}, None)
    f = prosody(_voice([110, 150, 200, 130, 170, 120]), "another normal turn here")
    assert tone_note(f, norm.z("satellite", f)) is None


def test_prosody_is_cheap():
    import time
    pcm = _voice([110, 150, 200, 130, 170, 120] * 3)  # 9 s
    t0 = time.perf_counter()
    for _ in range(10):
        prosody(pcm, "a long turn with plenty of words in it to read")
    assert (time.perf_counter() - t0) / 10 < 0.02


# ---------- end of turn from his pitch (voice_ws.final_fall) ----------
from voice_ws import final_fall


def test_a_falling_end_reads_as_a_fall():
    assert final_fall(_voice([150, 150, 150, 150, 150, 150, 150, 105], seconds_each=0.3)) >= 5


@pytest.mark.parametrize("end", [150, 175])
def test_a_level_or_rising_end_is_not_a_fall(end):
    assert final_fall(_voice([150, 150, 150, 150, 150, 150, 150, end], seconds_each=0.3)) <= 0.5


def test_too_little_pitch_has_no_reading():
    assert final_fall(_voice([150], seconds_each=0.2)) is None


# ---------- laughing with him (voice_ws.laugh_clip) ----------
from voice_ws import laugh_clip


def _laugh(bursts: int, on_s: float = 0.12, off_s: float = 0.1, db: float = -22) -> bytes:
    """"Ha-ha-ha": short loud bursts with quiet gaps (a cough is one burst)."""
    amp = 10 ** (db / 20) * np.sqrt(2)
    t = np.arange(int(16000 * on_s)) / 16000
    on, off = np.sin(2 * np.pi * 220 * t) * amp, np.zeros(int(16000 * off_s))
    return (np.concatenate([np.concatenate([on, off]) for _ in range(bursts)] + [off] * 3) * 32767).astype(np.int16).tobytes()


@pytest.mark.parametrize("bursts, clip", [(3, "chuckle"), (6, "laugh"), (12, "laugh-big")])
def test_a_laugh_gets_a_laugh_sized_to_it(bursts, clip):
    assert laugh_clip(_laugh(bursts, on_s=0.25)) == clip


def test_a_cough_is_not_a_laugh():
    assert laugh_clip(_laugh(1, on_s=0.5)) is None


def test_never_the_same_laugh_twice_in_a_row():
    assert laugh_clip(_laugh(3, on_s=0.25), last="chuckle") == "laugh"


# ---------- "hm" when a reply is really slow to start (voice_ws SLOW_HM) ----------
import asyncio
import time as _time

import voice_ws


def _bare_session(voice="tara", state="thinking"):
    s = voice_ws.Session.__new__(voice_ws.Session)
    s.state, s._speech_end, s.sent, s.said = state, _time.monotonic(), [], []
    s._style = lambda: {"voice": voice}

    async def set_state(st, again=False):
        s.state = st

    async def send_audio(wav, seg=None):
        s.sent.append(wav)
    s.set_state, s._send_audio = set_state, send_audio
    return s


@pytest.fixture
def quick_hm(monkeypatch):
    import night
    monkeypatch.setattr(voice_ws, "SLOW_HM_S", 0.01)
    monkeypatch.setattr(night, "is_night", lambda: False)
    monkeypatch.setattr(voice_ws, "pick_filler", lambda kind, voice="leo": f"{kind}-wav".encode())


@pytest.mark.parametrize("timing, voice, says", [({}, "tara", True),                    # no word yet: "hm"
                                                 ({"llm_ttft_ms": 300}, "tara", False),  # she's already talking
                                                 ({}, "leo", False)])                    # Rocky has his own ways
def test_hm_only_when_no_word_has_come(quick_hm, timing, voice, says):
    s = _bare_session(voice)
    asyncio.run(s._slow_hm(timing))
    assert (s.sent == [b"_slow-wav"]) is says and (timing.get("filler") == "_slow") is says


def test_a_tool_filler_can_still_follow_the_hm(quick_hm):
    s, timing = _bare_session(), {}
    asyncio.run(s._slow_hm(timing))
    asyncio.run(s._say_filler("web_search", timing))
    assert s.sent == [b"_slow-wav", b"web_search-wav"]
    asyncio.run(s._say_filler("get_weather", timing))  # still one tool filler a turn
    assert len(s.sent) == 2


# ---------- her pace toward his (voice_ws.tempo_for, rocky_voice tara tempo) ----------
from voice_ws import TEMPO_MAX, TEMPO_MIN, tempo_for


def test_pace_follows_his_only_when_he_is_clearly_off_his_normal():
    assert tempo_for({"wps": 0.5}) == 1.0
    assert tempo_for({}) == 1.0  # no normal yet
    slow = 1.0
    for _ in range(6):
        slow = tempo_for({"wps": -2.5}, slow)
    assert TEMPO_MIN <= slow < 0.95
    fast = tempo_for({"wps": 3.0})
    assert 1.0 < fast <= TEMPO_MAX and fast < 1.04  # smoothed: one turn moves it a little


def test_her_voice_slows_without_changing_pitch():
    import rocky_voice
    sr = 24000
    t = np.arange(sr) / sr
    x = (0.3 * np.sin(2 * np.pi * 200 * t)).astype(np.float32)
    y = rocky_voice.process(x, sr, "hi", final=True, style={"voice": "tara", "tempo": 0.93}, _cache={})
    assert len(y) > len(x) * 1.04  # longer: slower (WSOLA trims its 26 ms look-ahead)
    spec = np.abs(np.fft.rfft(y[2400:-2400]))
    assert abs(np.argmax(spec) * sr / (2 * len(spec) - 2) - 200) < 5  # same pitch
    same = rocky_voice.process(x, sr, "hi", final=True, style={"voice": "tara"}, _cache={})
    assert len(same) == len(x)


def test_streamed_slowed_voice_equals_the_whole_piece():
    import rocky_voice
    sr = 24000
    t = np.arange(int(sr * 1.5)) / sr
    x = (0.3 * np.sin(2 * np.pi * (180 + 40 * t) * t) * 32767).astype("<i2").tobytes()
    style = {"voice": "tara", "tempo": 0.95}
    st = rocky_voice.Stream(sr, "hello there", style)
    streamed = b"".join(st.feed(x[i:i + 3840]) for i in range(0, len(x), 3840)) + st.finish()
    whole = rocky_voice.process(np.frombuffer(x, "<i2").astype(np.float32) / 32768, sr, "hello there", final=True,
                                style=style, _cache={})
    got = np.frombuffer(streamed, "<i2").astype(np.float32) / 32767
    assert len(got) == len(whole) and np.abs(got - np.clip(whole, -1, 1)).max() < 1e-3


# ---------- "wait" gets "yeah?" at once (voice_ws HOLD) ----------
from voice_ws import _HOLD


@pytest.mark.parametrize("said", ["Wait.", "wait wait", "Hold on.", "Hang on!", "Oh, wait.", "One sec.",
                                  "Hold up.", "Wait a second.", "No, wait."])
def test_a_bare_hold_is_a_hold(said):
    assert _HOLD.fullmatch(said)


@pytest.mark.parametrize("said", ["Wait, what's the capital of Peru?", "Hold on to that thought for later",
                                  "No.", "Stop.", "Wait for me at the door."])
def test_anything_more_is_a_normal_turn(said):
    assert not _HOLD.fullmatch(said)


def test_hold_says_yeah_and_ends_its_audio(monkeypatch):
    monkeypatch.setattr(voice_ws, "pick_filler", lambda kind, voice="leo": f"{kind}-wav".encode())
    s = _bare_session()
    s._chunked, s.events = True, []

    class WS:
        async def send_json(self, ev):
            s.events.append(ev)
    s.ws = WS()
    timing = {}
    assert asyncio.run(s._hold_on(timing)) is True
    assert s.sent == [b"_hold-wav"] and s.events == [{"type": "audio_end", "chunks": 1}] and timing["hold"]


# ---------- her mood carries (voice_ws.mood_of, Session._carry_mood) ----------
from voice_ws import MOOD_TURNS, mood_of


@pytest.mark.parametrize("reply, mood", [("Oh no, I'm so sorry. That's rough.", "tender"),
                                         ("No way! You did it, I'm so proud.", "lifted"),
                                         ("It's 72 and sunny tomorrow.", None),
                                         ("No way, I'm so sorry, that's awful.", "tender")])  # gentleness wins
def test_her_reply_sets_her_mood(reply, mood):
    assert mood_of(reply) == mood


def test_a_mood_carries_then_fades():
    s = _bare_session()
    s._mood = None
    s._carry_mood("I'm so sorry, that's a lot.")
    assert s._mood == ("tender", MOOD_TURNS)
    for _ in range(MOOD_TURNS - 1):
        s._carry_mood("Okay. Tomorrow's at nine.")
    assert s._mood == ("tender", 1)
    s._carry_mood("Okay.")
    assert s._mood is None


# ---------- helping him find a word (voice_ws WORD_HELP, shadow) ----------
from voice_ws import is_searching, word_hit


@pytest.mark.parametrize("text", ["I was working on the thing with the, uh", "Can you remind me about my, um",
                                  "We should watch that movie with the uh", "I talked to the guy called um"])
def test_trailing_off_for_a_word(text):
    assert is_searching(text)


@pytest.mark.parametrize("text", ["um", "So I was thinking we could go tomorrow", "Uh, what time is it?", "Hey, um"])
def test_not_searching(text):
    assert not is_searching(text)


def test_a_guess_counts_only_if_he_says_it_next():
    partial = "I was working on the thing with the, uh"
    assert word_hit("the satellite", partial, "I was working on the thing with the, uh, satellite, the Pi one")
    assert not word_hit("the satellite", partial, "I was working on the thing with the, uh, garden hose")


# ---------- her first answer after a break (voice_ws keep_warm, spare conversation) ----------
class _Convs:
    PREMADE_TITLE = "⁣voice"

    def __init__(self):
        self.convs, self.n = {}, 0

    def create_conversation(self, title, user_id):
        self.n += 1
        cid = f"c{self.n}"
        self.convs[cid] = {"id": cid, "title": title, "updated_at": "2026-12-23T12:00:00+00:00"}
        return self.convs[cid]

    def get_conversation(self, cid, user_id):
        return self.convs.get(cid)

    def drop_premade(self, cid, user_id):
        return bool(self.convs.pop(cid, None))

    def purge_premades(self, user_id, older_than_h=6):
        return 0


@pytest.fixture
def warm_env(monkeypatch):
    db, warmed = _Convs(), []

    async def fake_warm(user, context=None, cid=None):
        warmed.append(cid)
    monkeypatch.setattr(voice_ws, "initalize_db", lambda: db)
    monkeypatch.setattr(voice_ws, "warm_cache", fake_warm)
    monkeypatch.setattr(voice_ws, "_stale", lambda uid, cid: False)
    monkeypatch.setattr(voice_ws, "_SPARE", {})
    monkeypatch.setattr(voice_ws, "_spare_warmed", {})
    return db, warmed


def test_a_spare_is_made_warm_and_the_next_session_takes_it(warm_env):
    db, warmed = warm_env
    owner = {"id": "owner"}
    asyncio.run(voice_ws._warm_spare(owner))
    spare = voice_ws._SPARE["owner"][0]
    assert warmed == [spare]
    asyncio.run(voice_ws._warm_spare(owner))
    assert warmed == [spare]  # warm already: not again until KEEP_WARM_S
    s = _bare_session()
    s.user, s._conversation_id, s._premade, s._warming, s._warmed_at, s._context = owner, None, None, None, 0.0, None

    async def take():
        s._warm(force=True)
        await s._warming
    asyncio.run(take())
    assert s._conversation_id == spare and "owner" not in voice_ws._SPARE and warmed[-1] == spare


def test_a_stale_spare_is_warmed_again(warm_env, monkeypatch):
    db, warmed = warm_env
    asyncio.run(voice_ws._warm_spare({"id": "owner"}))
    monkeypatch.setattr(voice_ws, "_stale", lambda uid, cid: True)
    asyncio.run(voice_ws._warm_spare({"id": "owner"}))
    assert len(warmed) == 2


def test_an_open_web_page_waiting_is_not_busy():
    s = _bare_session(state="listening")

    class EP:
        in_speech = False
    s.endpointer = EP()
    assert not voice_ws._busy(s)
    s.endpointer.in_speech = True
    assert voice_ws._busy(s)


# ---------- stand mode: the phone waits for "Hey THURSDAY" (voice_ws STAND_*) ----------
class _Scores:
    """A wake word that scores what it's told, one score per 80 ms."""
    def __init__(self, scores):
        self.scores, self.fed, self.gain, self.loud = list(scores), 0, 1.0, [328.0]

    def feed(self, data):
        n = len(data) // 2 // 1280
        self.fed += n
        return [self.scores.pop(0) if self.scores else 0.0 for _ in range(n)]

    def reset(self):
        pass


def _stand_session(scores):
    s = _bare_session(state="idle")
    s._stand, s._wake, s._wake_run, s._woke_at = True, _Scores(scores), 0, 0.0
    s._wake_best, s._near_at, s._wake_report = 0.0, 0.0, 0.0
    s._wake_tail, s._buf, s.events = bytearray(), bytearray(), []

    class WS:
        async def send_json(self, ev):
            s.events.append(ev)
    s.ws = WS()
    return s


def test_two_strong_steps_in_a_row_wake_her():
    s = _stand_session([0.1, 0.6, 0.2, 0.5, 0.7, 0.0])
    chunk = bytes(2560)  # 80 ms of 16 kHz int16
    for _ in range(6):
        s._buf.extend(chunk)
        asyncio.run(s._listen_for_wake())
    assert s.events == [{"type": "wake"}]  # 0.6 alone didn't, 0.5 then 0.7 did
    assert s._woke_at > 0


def test_what_he_says_after_the_wake_is_kept_for_the_turn():
    s = _stand_session([0.9, 0.9])
    s._buf.extend(bytes(5120))
    asyncio.run(s._listen_for_wake())
    s._buf.extend(b"\x01\x00" * 800)  # "...what's the weather"
    asyncio.run(s._listen_for_wake())
    assert s.events == [{"type": "wake"}] and bytes(s._wake_tail) == b"\x01\x00" * 800


def test_no_stand_mode_without_the_wake_model(monkeypatch):
    import wake
    monkeypatch.setattr(wake, "available", lambda model="hey_thursday": False)
    s = _stand_session([])
    s._stand = False
    asyncio.run(s._set_stand(True))
    assert s._stand is False and s.events[-1]["on"] is False and "wake model" in s.events[-1]["error"]


def test_music_reaches_a_phone_in_stand_mode():
    s = _stand_session([])
    s._music_q, s._music_sent, s._music_logged, s.role = None, 0, 0.0, "client"
    sent = []

    class WS:
        async def send_bytes(self, data):
            sent.append(data)

        async def send_json(self, ev):
            pass
    s.ws = WS()

    async def go():
        s.send_music(b"\x01\x00" * 480)
        await asyncio.sleep(0.05)
        s._music_sender.cancel()
    asyncio.run(go())
    assert sent and sent[0][:4] == b"MUS0" and len(sent[0]) == 4 + 960
