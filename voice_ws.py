"""Real-time voice endpoint. A client (the browser page or the Pi satellite)
streams 16 kHz mono int16 PCM and gets THURSDAY's reply back as WAV.

One Session per connection, one turn at a time:

    idle --"start"--> listening --VAD end--> thinking --audio sent--> speaking
      ^                   |   ^                 |          |             |
      +---- no speech ----+   +--- barge-in ----+----------+             |
      +------------------------- failure -------+---- "playback_ended" --+

Barge-in: clients keep streaming the mic while she thinks and speaks. Once
the user clearly starts talking (vad.BargeIn) the turn is cancelled, the
client is told to stop her audio, and listening carries on with the speech
already captured. Her saved reply is cut down to what was actually heard.

Protocol
  client -> server  binary: PCM frames (any size; re-sliced into 32 ms frames)
                    text:   {"type": "start" | "playback_started" | "playback_ended"}
                            "start" may carry "chunked": true (see below)
  server -> client  text:   {"type": "state", "state": ...}
                            {"type": "transcript" | "reply", "text": ...}
                            {"type": "caption", "text": ..., "cps": ...}   before a piece's first WAV
                            {"type": "audio_end", "chunks": n}   chunked only, after the last WAV
                            {"type": "barge_in"}   stop playing her audio now; "listening" follows
                            {"type": "overlay", "clip": ..., "gain": ...}   satellite: a backchannel clip
                              while the user talks; it answers {"type": "overlay_ended"}
                            {"type": "error", "stage": ..., "message": ...}
                    binary: one WAV per reply, or with "chunked" one WAV per
                            sentence, sent while later ones are synthesized.
                            Clients play them in order and send
                            playback_started on the first, playback_ended
                            after the last (once audio_end has arrived).
"""
import asyncio
import collections
import io
import json
import logging
import os
import random
import re
import time
import wave
from datetime import datetime, timezone

import httpx
import numpy as np
from fastapi import APIRouter, WebSocket, status

import accounts
import cook
import interject
import mind
import missions
import music
import rocky_voice
import watch
import speech_text
import speaker
import telephony
from agent_stream import (VOICE_TAG, ask_allowed, checkin_backstop, initalize_db, is_checkin, recent_replies, record_cut_off,
                          record_spoken, strip_voice_tags, stream_prompt, warm_cache)
from vad import FRAME_BYTES, FRAME_MS, SAMPLE_RATE, BargeIn, Endpointer, VADConfig

STT_BASE_URL = os.getenv("STT_BASE_URL", "http://thursday-stt:9200").rstrip("/")
# Used when STT_BASE_URL can't be reached (the native STT isn't running).
STT_FALLBACK_URL = os.getenv("STT_FALLBACK_URL", "").rstrip("/")
TTS_BASE_URL = os.getenv("TTS_BASE_URL", "http://host.docker.internal:9000").rstrip("/")
# The old shared token: at startup it becomes the satellite's device token (see accounts).
VOICE_TOKEN = os.getenv("VOICE_TOKEN", "")
NO_SPEECH_TIMEOUT_S = float(os.getenv("VOICE_NO_SPEECH_TIMEOUT_MS", "8000")) / 1000
# Talking over her stops her (BARGE_PROB / BARGE_MS in vad.py tune how readily). 0 = tap only.
BARGE_IN = os.getenv("BARGE_IN", "1") != "0"
# Speculative STT: after this much silence, transcribe the utterance so far in the
# background. If no speech follows before the endpoint (VAD_END_SILENCE_MS), the
# final audio is identical, so the turn reuses that transcript instead of waiting
# ~800 ms for STT after the endpoint. Speech resuming throws it away.
SPECULATE_FRAMES = max(1, round(float(os.getenv("STT_SPECULATE_MS", "250")) / FRAME_MS))
# Full duplex, slice 2: transcribe what the user has said so far every this many ms of speech,
# while they're still talking, and log it (cost, and how close it was to the final transcript).
# Nothing acts on partials yet. 0 = off. Each partial can delay a colliding final STT by ~45 ms.
PARTIAL_FRAMES = round(float(os.getenv("VOICE_PARTIAL_MS", "0")) / FRAME_MS)
# Full duplex, slice 3: a short "Mm." / "Right." from the satellite at a pause mid-thought, so a long
# story isn't told to a wall. A rule, no LLM: after BACKCHANNEL_MIN_MS of speech, at a
# BACKCHANNEL_PAUSE_MS pause (under VAD_END_SILENCE_MS), when the speculative transcript of that pause
# isn't a question or a closer. At most one per utterance and one per BACKCHANNEL_GAP_S. The clips live
# on the Pi (satellite/sounds/thursday-bc-*.wav, make_sat_lines.py). The Pi has no echo cancellation,
# so it sends silence while a clip plays; the server pauses its endpoint clock until the clip ends, or
# that silence would end the turn mid-clip. A turn that got one ends ~0.5 s later. Satellites only. 0 = off.
BACKCHANNEL = os.getenv("VOICE_BACKCHANNEL", "0") != "0"
BC_PAUSE_FRAMES = max(SPECULATE_FRAMES + 2, round(float(os.getenv("BACKCHANNEL_PAUSE_MS", "400")) / FRAME_MS))
BC_MIN_FRAMES = round(float(os.getenv("BACKCHANNEL_MIN_MS", "3000")) / FRAME_MS)
BC_GAP_S = float(os.getenv("BACKCHANNEL_GAP_S", "6"))
BC_CLIPS = ("mm", "right", "go-on", "copy")
# Laughing with him (2026-12-23): a laugh with no words right after she spoke is him laughing at what she said
# (Parakeet writes nothing for it). Friends laugh back, sized to the laugh: a chuckle, a laugh, a big one, in her
# voice (assets/sounds/thursday-tara-bc-<clip>.wav). A single burst (a cough, a door) isn't a laugh. Off at night.
LAUGH_BACK = os.getenv("VOICE_LAUGH_BACK", "1") != "0"
LAUGH_WINDOW_S = 8.0  # from the end of her reply to the end of his laugh
LAUGH_CLIPS = (("chuckle", 900), ("laugh", 1800), ("laugh-big", 10**9))  # by how long he laughed, ms
LAUGH_DEAF_S = 2.2  # the Pi has no echo cancellation: the longest clip plus room echo
LAUGH_BACK_GAP_S = 90.0
LAUGH_BACK_ODDS = 0.5
# Talking over him, the way people do (2026-11-10): his voice drops at once, like someone trailing off; a real
# interruption (still talking after SOFT_MAX_MS, or words that aren't a listener's noise) stops him; "yeah",
# "mm-hm", a laugh or a cough brings him back up and he carries on. The web page and the Pi both duck.
SOFT_BARGE = os.getenv("VOICE_SOFT_BARGE", "1") != "0"
SOFT_MAX_FRAMES = round(float(os.getenv("VOICE_SOFT_BARGE_MAX_MS", "1000")) / FRAME_MS)
SOFT_PAUSE_FRAMES = round(float(os.getenv("VOICE_SOFT_BARGE_PAUSE_MS", "320")) / FRAME_MS)
DUCK_GAIN = 0.25
_LISTENER_NOISE = re.compile(
    r"(?:(?:mm+|m-?hm+|mhm+|hmm+|uh[- ]?huh|yeah+|yep|yup|yes|right|okay|ok|sure|totally|exactly|true|nice|wow|oh|ah|"
    r"ha(?:ha)*|cool|got it|i see|for sure|of course|no way|interesting|damn|huh|word|facts|bet|same)[\s,.!-]*)+", re.I)
BC_GAIN = 0.7
BC_DEAF_MAX_S = 1.5  # stop ignoring the mic even if the satellite never says the clip ended
BC_TAIL_S = 0.1      # room echo after the clip
WARM_EVERY_S = 60.0  # Ollama cache warm-ups at most this often per session (announcements force one)
# Full duplex, slice 4, shadow mode: at each pause (and each partial, if VOICE_PARTIAL_MS is on) a small
# second model (interject.py, VOICE_EVALUATOR_MODEL) judges whether THURSDAY should cut in. Logged only:
# nothing is said. Each call is ~0.4 s on the Mac's GPU while the user talks; replies never wait on it. 0 = off.
EVALUATOR = os.getenv("VOICE_EVALUATOR", "0") != "0"
# Who is talking (speaker.py), on the satellite: "enforce" logs each turn's verdict and sensitive tools (calendar,
# approvals, code jobs...) need his voice; "shadow" only logs; "off" skips it.
# It runs beside the reply, never before it, so it costs a turn nothing.
SPEAKER_ID = os.getenv("SPEAKER_ID", "enforce")  # "enforce": sensitive tools need his voice (speaker.gate)
SPEAKER_CARRY_S = 90.0  # a short clip keeps the session's last match this long ("carried")
# Smart endpoint: the speculative transcript of a pause (STT_SPECULATE_MS) decides how long to wait.
# A finished question ends the turn after QUICK ms; a trailing "and", "so", "um" or comma means they're
# mid-thought, so wait HOLD ms; anything else keeps VAD_END_SILENCE_MS. 0 = off (always the fixed wait).
SMART_ENDPOINT = os.getenv("VOICE_SMART_ENDPOINT", "0") != "0"
QUICK_END_FRAMES = round(float(os.getenv("VOICE_ENDPOINT_QUICK_MS", "350")) / FRAME_MS)
HOLD_END_FRAMES = round(float(os.getenv("VOICE_ENDPOINT_HOLD_MS", "1200")) / FRAME_MS)
_TRAILING = re.compile(r"(?:,|\b(?:and|but|or|so|because|like|um+|uh+|er+|then|with|the|a|an|to|of|my|your|if|when|that|"
                       r"which|is|was|i|i'm|we|for|about|just)\W*)$", re.I)
# A short dry line after the answer gets a beat of silence first: comic timing ("...windy. [beat]
# Character-building walk."). It becomes its own TTS piece, which adds the voice's own sentence gap too.
BEAT_MS = int(os.getenv("VOICE_BEAT_MS", "150"))
BEAT_MAX_WORDS = 8
# House state or actions he can't have (no tool ran this turn): the sentence is dropped before it's spoken.
# The prompt forbids these too; the model still slips ("I've cleared your evening", "the thermostat's at 68").
_INVENTED = re.compile(
    r"\b(?:i'?ve|i\s+have|i\s+just)\s+(?:cleared|set|scheduled|adjusted|turned|dimmed|locked|unlocked|queued|"
    r"started|booked|ordered|muted|lowered|raised|put\s+on)\b"
    r"|\b(?:thermostat|water\s+heater|sleep\s+mode|smart\s+lock)\b"
    r"|\bthe\s+(?:lights?|doors?|blinds|heat|ac)\s+(?:are|is)\s+(?:on|off|locked|unlocked|dimmed|open|closed|set)\b"
    r"|\bthe\s+house\s+is\s+(?:at|set)\b"
    # Music (no music tool ran): "John Wick music, playing." / "Music, off." changed nothing.
    r"|,\s*playing\b|\bnow\s+playing\b|\bmusic,?\s+(?:off|paused|stopped|on)\b"
    # His own voice: "Voice at twenty." with no voice_setting run changed nothing; a tool call written out as text.
    r"|\bvoice\s+(?:at|to|is\s+at)\s+\w+|\b\w+_\w+\s*[{(]"
    r"|\bwhispering\s+(?:now|on|sentence|mode)\b|\bwhisper\s+(?:is\s+)?on\b|\btalking\s+normally\s+now\b", re.I)


def _end_frames_for(text: str) -> int | None:
    """The smart endpoint's wait for a pause after `text`; None keeps the default."""
    text = text.strip()
    if not text:
        return None
    if text.endswith("?") and len(text.split()) >= 3:
        return QUICK_END_FRAMES
    if _TRAILING.search(text.rstrip(".…")) or text.endswith("..."):
        return HOLD_END_FRAMES
    # Not shorter for a finished statement: 450 ms (2026-11-10) answered between two sentences of his and lost the
    # second ("...wiped out today. [pause] Work was a lot."). The default 600 ms stays.
    return None


# "You thinking about the hardware side first, or more the software for the brain part?" ended every reply in
# the first live test (2026-11-10), against the prompt. People ask one thing; the long second option goes. A real
# short choice ("now or later?", "tea or coffee?") and "would you rather / either / whether" stay.
_MENU = re.compile(r"^(?P<ask>.*?\S)\s*,?\s+or\s+(?P<alt>(?:\S+\s+){2,}\S+?)\?\s*$", re.S | re.I)
_QUESTION_TAG = re.compile(r",\s*question\?\s*$", re.I)  # Rocky's ending (eridian.py)
_LAST_SENTENCE = re.compile(r"^(?P<head>.*[.!…]\s+)?(?P<last>[^.!…]+\?\s*)$", re.S)


def _unmenu(piece: str) -> str:
    m = _LAST_SENTENCE.match(piece)
    if not m:
        return piece
    tag = bool(_QUESTION_TAG.search(m["last"]))
    if not (q := _MENU.match(_QUESTION_TAG.sub("?", m["last"]))):
        return piece
    if len(q["ask"].split()) < 4 or re.search(r"\b(?:rather|either|whether|prefer)\b", q["ask"], re.I):
        return piece
    return (m["head"] or "") + q["ask"].rstrip(" ,") + (", question" if tag else "") + "?"


# Two questions back to back (2026-12-24): "How are you doing? How was the flight?" in greeting after greeting, with
# "never two questions in one reply" in her rules. A generic check-in followed straight by another question goes; the
# specific one is the one he'd answer. A check-in on its own stays.
_GENERIC_ASK = re.compile(r"(?:so,?\s+|and\s+)?(?:how(?:'s|\s+is|\s+are|\s+have)?\s+(?:it going|you(?:\s+been|\s+doing)?"
                          r"(?:\s+today)?|things(?:\s+going)?(?:\s+with you)?|everything(?:\s+going)?(?:\s+on your end|\s+with you)?|"
                          r"your (?:day|night|morning)(?:\s+going)?)|what'?s up(?:\s+with you)?|you good)\s*\?", re.I)


# Help-desk sign-offs no one says across a table (2026-11-10: "Does that make sense, or did you want to...?").
# Dropped when there's something before them; a reply that is only "Anything else?" stays.
_HELPDESK = re.compile(r"(?:does (?:that|this|it) (?:make sense|help|answer your question)|(?:i )?hope (?:that|this) helps|"
                       r"let me know if [^.!?]*|feel free to [^.!?]*|is there anything else[^.!?]*|anything else i can [^.!?]*)"
                       r"(?:, question)?[.!?]*", re.I)
# ...and the help-desk opener, dropped when the reply goes on past it.
# Also stock praise ("That sounds ambitious.", "That sounds like a massive engineering challenge.": every test
# reply opened so, 2026-11-10), but never empathy ("That sounds rough." stays).
_OPENER = re.compile(r"(?:(?:that's|that is|what) a (?:great|good|fantastic|excellent|interesting) question|"
                     r"(?:that|this|it) sounds (?:so |really |super |incredibly )?(?:ambitious|massive|incredible|amazing|"
                     r"huge|awesome|exciting|epic|fascinating|like (?:a|an) (?:\w+ ){0,2}(?:project|challenge|undertaking|"
                     r"idea|plan|goal|build|endeavor)))[.!]*", re.I)


def humanize(text: str, delivery: bool = False, ask_ok: bool = True) -> str:
    """The same cleanup the voice applies sentence by sentence (_QuestionGate), for the saved reply."""
    g = _QuestionGate(delivery, ask_ok)
    return (g.feed(text) + g.flush()).strip()


class _QuestionGate:
    """Passes the reply on a sentence at a time, so a question reaches _unmenu whole: the speaker splits a long
    sentence at its commas, and "Does that make sense, / or did you want to dive into...?" slipped through in two
    pieces. A sentence is held only until its end arrives, which the first audio piece waits for anyway.
    After a piece he asked for (delivery), a short question is held until more follows, and dropped if nothing does:
    "Ready for more, or did that hit too close to home?" (agent_stream.is_checkin). A joke's setup still plays."""

    def __init__(self, delivery: bool = False, ask_ok: bool = True) -> None:
        self.held, self.changed, self.said, self.opener = "", False, False, ""
        self.delivery, self.ask_ok, self.pending = delivery, ask_ok, ""
        self.generic = ""  # a generic check-in, held until we know whether a question follows (_GENERIC_ASK)

    def feed(self, text: str) -> str:
        self.held += text
        ends = [m.end() for m in _BUDGET_END.finditer(self.held) if m.end() < len(self.held)]
        if not ends:
            return ""
        out, self.held = self.held[:ends[-1]], self.held[ends[-1]:]
        return self._pass(out)

    def flush(self) -> str:
        out, self.held = self.held, ""
        out = self._pass(out)
        if self.generic:  # nothing followed the check-in: it stays
            out, self.generic = out + self.generic, ""
        if self.pending:  # nothing followed the closing check-in: it goes
            self.pending, self.changed = "", True
        if self.opener and not self.said:  # the opener was the whole reply: say it after all
            out, self.changed = self.opener + out, False  # nothing else was said, so nothing else changed
        return out

    def _pass(self, text: str) -> str:
        parts = re.split(r"(?<=[.!?…])(\s+)", text)
        out = []
        for p in parts:
            if not self.said and not self.opener and _OPENER.fullmatch(p.strip()):
                self.opener, self.changed = p, True  # held: dropped once something follows
                continue
            if self.opener and not self.said:
                p = p.lstrip()  # the space after the held opener
                if not p:
                    continue
            if self.generic:
                if not p.strip():
                    self.generic += p
                    continue
                if p.rstrip().endswith("?"):
                    self.generic, self.changed = "", True  # two questions: the specific one stays
                else:
                    out.append(self.generic)
                    self.generic = ""
            if p.rstrip().endswith("?") and _GENERIC_ASK.fullmatch(VOICE_TAG.sub(" ", p).strip()):
                self.generic = p
                continue
            if (_HELPDESK.fullmatch(p.strip()) or is_checkin(p)) and self.said:  # "Too much, or just right?"
                if out and not out[-1].strip():
                    out.pop()  # the space before it goes too
                continue
            if self.pending:
                if not p.strip():
                    self.pending += p
                    continue
                out.append(self.pending)  # something followed: it was part of the piece
                self.pending = ""
            if (self.delivery or not self.ask_ok) and self.said and is_checkin(p, self.delivery, self.ask_ok):
                self.pending = p
                continue
            p = _unmenu(p) if p.rstrip().endswith("?") else p
            self.said = self.said or bool(p.strip())
            out.append(p)
        fixed = "".join(out)
        self.changed = self.changed or fixed != text
        return fixed


def _drop_invented(piece: str) -> str:
    kept = [s for s in re.split(r"(?<=[.!?])\s+", piece) if not _INVENTED.search(s)]
    if len(kept) != len(re.split(r"(?<=[.!?])\s+", piece)):
        logger.info("dropped an invented house claim: %r", piece)
    return " ".join(kept)


def _with_beat(piece: str, last: bool, after_audio: bool, streamed: bool = False) -> list[tuple[str, bool]]:
    """[(text, beat before it)]: the reply's closing short line split off with a beat, when it has one.
    When streaming, each split costs a ~450 ms TTS cold start, so only split after a long head (>=140 chars)
    that has built enough playback lead to cover the second request."""
    if BEAT_MS and last and not streamed:
        ends = [m.end() for m in _SENTENCE_END.finditer(piece)]
        if ends:
            head, tail = piece[:ends[-1]].strip(), piece[ends[-1]:].strip()
            last_word = head.rstrip(".!?…\"')]").rsplit(None, 1)[-1:] or [""]
            if (head and tail and len(tail.split()) <= BEAT_MAX_WORDS and not tail.endswith("?")
                    and last_word[0].lower() not in _ABBREVIATIONS and not _INITIALISM.fullmatch(last_word[0])):
                return [(head, False), (tail, True)]
        elif after_audio and len(piece.split()) <= BEAT_MAX_WORDS and not piece.endswith("?"):
            return [(piece, True)]
    return [(piece, False)]
# A whole utterance like "nevermind" / "I'm good" / "no thanks" ends the conversation: no reply,
# straight back to the wake word. Answering it opened another follow-up window, which looped.
_CLOSER = re.compile(
    r"^\W*(?:(?:hey|hi|oh|ok(?:ay)?|alright|all\s+right|well|so|no|nah|yeah|yep|um+|uh+|er+|please|wait|hold\s+on|thursday)\W+)*"
    r"(?:never\s*mind|thanks?(?:\s+a\s+lot)?|thank\s+you(?:\s+(?:so|very)\s+much)?|much\s+appreciated|appreciate\s+it|"
    r"i'?m\s+good|i\s+am\s+good|i'?m\s+okay|i'?m\s+all\s+set|all\s+set|all\s+good|"
    r"no\s+thanks?|no\s+thank\s+you|that'?s\s+(?:all|it|enough|good)|that\s+(?:is|will\s+be)\s+(?:all|it|enough)|that'?ll\s+do|"
    r"forget\s+it|scratch\s+that|cancel(?:\s+that)?|abort|"
    r"stop(?:\s+(?:listening|talking|speaking|it|now|that))?|quiet|be\s+quiet|shut\s+up|enough|hush|silence|go\s+to\s+sleep|"
    r"i'?m\s+done|we'?re\s+done|nothing(?:\s+else)?|noted|got\s+it|copy(?:\s+that)?|cool|good\s+talk|bye|goodbye|see\s+ya)"
    r"(?:\W+(?:thanks?|thank\s+you|so\s+much|very\s+much|a\s+lot|thursday|man|bro|bud|buddy|pal|for\s+now|then|please|now|right\s+now|already|that'?s\s+(?:all|it)))*\W*$",
    re.I,
)
# When a TV or room chatter bleeds a few extra words onto a closer ("Never mind uh that uh Osborne"),
# still treat it as a closer if it begins or ends with an explicit stop/closer phrase and has no question pivot.
_CLOSER_EDGE = re.compile(
    r"(?:^\W*(?:(?:hey|oh|ok(?:ay)?|alright|all\s+right|no|nah|um+|uh+|please|thursday)\W+)*"
    r"(?:never\s*mind|forget\s+it|stop\s+(?:listening|talking|speaking)|shut\s+up|be\s+quiet|"
    r"that'?s\s+(?:all|it|enough)|i'?m\s+(?:good|done)|we'?re\s+done|no\s+thanks?|no\s+thank\s+you|"
    r"thank\s+you(?:\s+(?:so\s+much|very\s+much|thursday))?|thanks\s+(?:a\s+lot|thursday))\b)"
    r"|(?:\b(?:never\s*mind|stop\s+(?:listening|talking|speaking)|shut\s+up|be\s+quiet|that'?s\s+(?:all|it|enough)|"
    r"thank\s+you\s+thursday|thanks\s+thursday)\W*$)",
    re.I,
)
_CLOSER_PIVOT = re.compile(
    r"\b(?:actually|instead|or\s+scratch\s+that|can\s+you|could\s+you|would\s+you|will\s+you|"
    r"what|who|where|when|why|how|tell\s+me|search|look\s+up|find|check|set|play)\b|\?",
    re.I,
)


# A spoken turn's length, backed up in code (agent_stream.CONVERSATION asks for it in words): a person says a
# thing or two and hands the turn back. Characters of reply text; ~16 characters a second when spoken.
REPLY_BUDGET = int(os.getenv("VOICE_REPLY_BUDGET", "300"))         # ~15-20 s: most turns
REPLY_BUDGET_DETAIL = int(os.getenv("VOICE_REPLY_BUDGET_DETAIL", "700"))  # "explain", "how does", "why"
REPLY_BUDGET_LONG = int(os.getenv("VOICE_REPLY_BUDGET_LONG", "1600"))     # "tell me the story", "read it", "keep going"
_ASKS_LONG = re.compile(r"\b(?:story|read (?:me|it|that|this|out)|recipe|step[- ]by[- ]step|all the steps|"
                        r"everything (?:about|you know)|in (?:full|detail)|long version|go on|keep going|continue|"
                        r"elaborate|the whole thing|full (?:list|rundown|briefing))\b", re.I)
_ASKS_DETAIL = re.compile(r"\b(?:explain|walk me through|how (?:do|does|did|can|could|would|should|is|are) |"
                          r"why (?:do|does|did|is|are|would|should|was|were) |what(?:'s| is) the difference|"
                          r"tell me (?:more|about)|more about|break (?:it|that|this) down|details?|summari[sz]e|"
                          r"what (?:happened|did .{1,30} say))\b", re.I)
_BUDGET_END = re.compile(r"[.!?…][\"')\]]*(?=\s|$)")


def reply_budget(asked: str, mode: str) -> int | None:
    """How much of a spoken reply to say before handing the turn back (None: no budget)."""
    if mode != "voice":
        return None  # alarms, briefings and announcements have their own shapes
    if _ASKS_LONG.search(asked):
        return REPLY_BUDGET_LONG
    return REPLY_BUDGET_DETAIL if _ASKS_DETAIL.search(asked) else REPLY_BUDGET


def budget_end(text: str, budget: int) -> int | None:
    """Where to stop: the first sentence end past 60 % of the budget, once the reply is near it; a reply that runs
    long with no sentence end stops at its last comma. None: keep going."""
    if len(text) < budget * 0.6:
        return None
    for m in _BUDGET_END.finditer(text):
        if m.end() >= budget * 0.6:
            return m.end()
    if len(text) > budget * 1.6:
        cut = max(text.rfind(", "), text.rfind("; "), text.rfind(" — "))
        return cut + 1 if cut > budget * 0.6 else len(text)
    return None


# How he said it, read from the audio (2026-11-10): people answer the tone as much as the words. Loudness is
# compared with his own level earlier in the session (each mic differs), pace is words per second, and a run of
# "um / like / you know" over a long turn means he's thinking out loud. A note for the model, never said aloud.
_FILLER_WORDS = re.compile(r"\b(?:um+|uh+|er+|erm|like|you know|i mean|kind of|kinda|sort of|i guess)\b", re.I)


def delivery(pcm: bytes, text: str, baseline_db: float | None) -> tuple[str | None, float | None]:
    """(a note on how he said it, or None; this turn's speaking level in dBFS, or None for too little speech)."""
    import numpy as np
    x = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype=np.int16).astype(np.float32) / 32768
    n = len(x) // (SAMPLE_RATE * FRAME_MS // 1000)
    words = len(text.split())
    if n < 10 or words < 3:
        return None, None
    frames = x[: n * (len(x) // n)].reshape(n, -1)
    db = 10 * np.log10(np.mean(frames * frames, axis=1) + 1e-12)
    voiced = db[db > -50]
    if len(voiced) < 8:
        return None, None
    level = float(np.percentile(voiced, 70))
    wps = words / max(len(voiced) * FRAME_MS / 1000, 0.5)  # per second of actual speech, not pauses
    fillers = len(_FILLER_WORDS.findall(text))
    notes = []
    if words >= 25 and fillers / words >= 0.05:
        notes.append("He's thinking out loud, working something out as he talks. Help him think: a short "
                     "reaction and one thought or one question. Don't lecture or wrap it up for him.")
    if baseline_db is not None:
        d = level - baseline_db
        if d <= -6 and wps < 2.4:
            notes.append("He said it quietly and slowly, lower energy than usual; he may be tired or down. "
                         "Be gentle and brief.")
        elif d <= -6:
            notes.append("He said it quietly, more softly than usual.")
        elif d >= 5 and wps >= 2.8:
            notes.append("He said it fast and loud; he sounds fired up. Match his energy.")
    return (" ".join(notes) or None), level


# How his voice moves, against his own normal (2026-12-23). In its first week the note above fired only for
# thinking out loud: fixed dB thresholds rarely trip. So each turn logs a few numbers (never audio or words) to
# brain/voice_features.jsonl, and keeps a running mean and spread per feature and per mic (VoiceNorm). Once a mic has
# NORM_MIN turns, a turn far off his normal gets a note that says what was heard; she decides what it means.
# Pitch is autocorrelation over 32 ms frames (70-400 Hz), a few ms per turn.
F0_MIN, F0_MAX = 70, 400
NORM_MIN = int(os.getenv("VOICE_NORM_MIN", "25"))
NORM_Z = 1.8  # how far off his normal, in standard deviations, before it counts
LONG_PAUSE_MS = 1200
# His words into her cache while he talks (2026-12-23): at each pause the speculative transcript is sent ahead
# (agent_stream.prefill_ahead, one token), so the real turn resumes inside his message: 165 -> 80 ms to her first
# token, and a 1.6 s cache hiccup became 0.12 s. One in flight at a time. 0 = off.
PREFILL_AHEAD = os.getenv("VOICE_PREFILL_AHEAD", "1") != "0"

# Helping him find a word (2026-12-23): "the thing with the... uh..." and a long pause; a friend offers "the
# satellite?". Shadow first: in such a pause she guesses (agent_stream.guess_word: his own cached prompt, ~150 ms,
# cancelled if he goes on) and brain/word_help.jsonl logs the guess against the words he actually said next.
# Live test: 5 of 5 right ("satellite", "Radiohead", his dog's name), 180-235 ms on a warm cache. Saying it aloud
# isn't built: both clients only play named clips while he talks, and a live guess needs a new "say" message on the
# Pi and the page. That waits for the log to show she's right often enough. "off" skips the guessing.
WORD_HELP = os.getenv("VOICE_WORD_HELP", "shadow")
WORD_PAUSE_FRAMES = round(float(os.getenv("VOICE_WORD_PAUSE_MS", "900")) / FRAME_MS)
_SEARCHING = re.compile(r"\b(?:uh+|um+|er+|erm)\b(?:\W+\w+){0,3}?\W*$|\b(?:the|a|an|my|that|this|his|her|our|your|with|"
                        r"called)\W+(?:uh+|um+|er+)\W*$", re.I)
_FILLER_ONLY = re.compile(r"^\W*(?:uh+|um+|er+|erm|so|like)?\W*$", re.I)
_WORD_LOG = os.path.join(os.getenv("THURSDAY_BRAIN_DIR", "./brain"), "word_help.jsonl")


def is_searching(text: str) -> bool:
    """He trailed off reaching for a word: a filler near the end, after at least a few words of sentence."""
    words = text.split()
    return len(words) >= 4 and bool(_SEARCHING.search(text.rstrip(".…"))) and not _FILLER_ONLY.match(text)


def word_hit(guess: str, partial: str, final: str) -> bool:
    """Did the guess show up in the next few words he said after the pause?"""
    head = re.sub(r"\W+", " ", partial.lower()).split()
    tail = re.sub(r"\W+", " ", final.lower()).split()[len(head):][:6]
    return any(w in tail for w in re.sub(r"\W+", " ", guess.lower()).split() if len(w) >= 3)


# Meeting his energy (2026-12-23): people drift toward each other's pace. When he talks clearly faster or slower than
# his own normal (VoiceNorm z of words per second), her speech follows a little: TEMPO_PER_Z per SD, smoothed across
# turns, at most TEMPO_MIN..TEMPO_MAX, through rocky_voice's WSOLA (her pitch stays hers). 0 = off.
TEMPO_PER_Z = float(os.getenv("VOICE_TEMPO_PER_Z", "0.03"))
TEMPO_MIN, TEMPO_MAX = 0.93, 1.05
TEMPO_Z_MIN = 1.0
# Her mood carries (2026-12-23): a feeling doesn't reset between sentences. After she comforts him (or his voice
# came out low and flat) she stays gentle, a little slower, for MOOD_TURNS replies; after good news, a little
# quicker. Pace only, never pitch ("!" already lifts her pitch, heard as too high). 0 turns = off.
MOOD_TURNS = int(os.getenv("VOICE_MOOD_TURNS", "2"))
MOOD_TEMPO = {"tender": 0.95, "lifted": 1.03}
_TENDER = re.compile(r"\b(?:i'?m\s+(?:so\s+|really\s+)?sorry|that'?s\s+(?:rough|hard|awful|heavy|terrible|brutal|a\s+lot)|"
                     r"that\s+sucks|i'?m\s+(?:right\s+)?here|go\s+easy\s+on\s+yourself|be\s+gentle\s+with\s+yourself|"
                     r"that\s+must\s+(?:hurt|be\s+hard)|i'?ve\s+got\s+you)\b", re.I)
_LIFTED = re.compile(r"\b(?:no\s+way|that'?s\s+(?:amazing|awesome|incredible|huge|so\s+good)|congrat\w*|so\s+proud|"
                     r"let'?s\s+go|hell\s+yes|love\s+that|you\s+did\s+it)\b", re.I)


def mood_of(reply: str) -> str | None:
    """The feeling her reply leaves her in: "tender", "lifted" or None (gentleness wins a tie)."""
    return "tender" if _TENDER.search(reply or "") else "lifted" if _LIFTED.search(reply or "") else None
# End of turn from his pitch (2026-12-23). A finished statement waits the default VAD_END_SILENCE_MS (600 ms):
# 450 ms for every statement cut him off between two sentences (2026-11-10). A clear fall at the end of a statement
# is how people hear "done", so that one ends after PITCH_END_MS; a level or rising end ("so I went there.") waits
# PITCH_HOLD_MS. Every pause is logged (fall, kind, how long it lasted, whether he went on) to
# brain/endpoint_pauses.jsonl; scripts/endpoint_report.py says what a threshold would have saved and cut off.
# "shadow" (default) logs only; "on" acts; "off" skips it.
PITCH_ENDPOINT = os.getenv("VOICE_PITCH_ENDPOINT", "shadow")
PITCH_FALL_ST = float(os.getenv("VOICE_PITCH_FALL_ST", "3.0"))
PITCH_LEVEL_ST = 0.5
PITCH_END_FRAMES = round(float(os.getenv("VOICE_PITCH_END_MS", "400")) / FRAME_MS)
PITCH_HOLD_FRAMES = round(float(os.getenv("VOICE_PITCH_HOLD_MS", "800")) / FRAME_MS)
FALL_FRAMES = 8


def _pitch_track(pcm: bytes):
    """Per 32 ms frame: (audible, pitched, semitones above 100 Hz where pitched), or None for too little sound."""
    x = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype=np.int16).astype(np.float32) / 32768
    size = SAMPLE_RATE * FRAME_MS // 1000
    n = len(x) // size
    if n < 10:
        return None
    frames = x[: n * size].reshape(n, size)
    db = 10 * np.log10(np.mean(frames * frames, axis=1) + 1e-12)
    sound = db > -50
    if sound.sum() < 8:
        return None
    f = frames - frames.mean(axis=1, keepdims=True)
    spec = np.fft.rfft(f, 2 * size, axis=1)
    ac = np.fft.irfft(spec * np.conj(spec), axis=1)[:, :size]
    lo, hi = SAMPLE_RATE // F0_MAX, SAMPLE_RATE // F0_MIN
    lag = lo + np.argmax(ac[:, lo:hi], axis=1)
    strength = ac[np.arange(n), lag] / (ac[:, 0] + 1e-12)
    pitched = sound & (strength > 0.45)
    return sound, pitched, 12 * np.log2(SAMPLE_RATE / lag / 100)


def prosody(pcm: bytes, text: str) -> dict | None:
    """Pitch (semitones above 100 Hz: median and spread), pace, longest pause inside the turn and the longest
    audible-but-unpitched stretch at its end (a breath out or sigh: logged only, not trusted yet). None: too little."""
    track = _pitch_track(pcm)
    words = len(text.split())
    if track is None or words < 3:
        return None
    sound, pitched, all_semis = track
    if pitched.sum() < 5:
        return None
    semis = all_semis[pitched]
    on = np.flatnonzero(sound)
    inside = ~sound[on[0]: on[-1] + 1]
    runs = np.diff(np.flatnonzero(np.diff(np.concatenate(([0], inside.astype(int), [0])))))[::2]
    tail = 0
    for i in range(on[-1], on[0] - 1, -1):  # from the last sound back: audible, not pitched
        if not sound[i] or pitched[i]:
            break
        tail += 1
    return {"f0": round(float(np.median(semis)), 2),
            "f0_spread": round(float(np.percentile(semis, 90) - np.percentile(semis, 10)), 2),
            "wps": round(words / max(sound.sum() * FRAME_MS / 1000, 0.5), 2),
            "pause_ms": int(runs.max() * FRAME_MS) if len(runs) else 0,
            "breath_ms": tail * FRAME_MS}


def final_fall(pcm: bytes) -> float | None:
    """How far his pitch fell at the end, in semitones: the utterance's median minus its last ~250 ms of pitched
    frames. People end a turn on a fall; "so I was thinking..." stays level or rises. None: too little pitch."""
    track = _pitch_track(pcm)
    if track is None:
        return None
    _, pitched, semis = track
    voiced = semis[pitched]
    if len(voiced) < 12:
        return None
    return round(float(np.median(voiced) - np.median(voiced[-FALL_FRAMES:])), 2)


class VoiceNorm:
    """His running normal per mic (Welford mean and variance), saved in brain/voice_norm.json."""
    FEATURES = ("f0", "f0_spread", "wps", "pause_ms")

    def __init__(self, path: str | None = None) -> None:
        brain = os.getenv("THURSDAY_BRAIN_DIR", "./brain")
        self.path = path or os.path.join(brain, "voice_norm.json")
        self.log_path = os.path.join(os.path.dirname(self.path), "voice_features.jsonl")
        try:
            with open(self.path, encoding="utf-8") as f:
                self.data = json.load(f)
        except (OSError, ValueError):
            self.data = {}

    def z(self, mic: str, feats: dict) -> dict:
        out = {}
        for k in self.FEATURES:
            s = self.data.get(mic, {}).get(k)
            if s and s["n"] >= NORM_MIN and s["m2"] > 0:
                out[k] = round((feats[k] - s["mean"]) / (s["m2"] / (s["n"] - 1)) ** 0.5, 2)
        return out

    def add(self, mic: str, feats: dict, z: dict, note: str | None) -> None:
        for k in self.FEATURES:
            s = self.data.setdefault(mic, {}).setdefault(k, {"n": 0, "mean": 0.0, "m2": 0.0})
            s["n"] += 1
            d = feats[k] - s["mean"]
            s["mean"] += d / s["n"]
            s["m2"] += d * (feats[k] - s["mean"])
        try:
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump(self.data, f)
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "mic": mic,
                                    **feats, "z": z, "note": bool(note)}) + "\n")
        except OSError:
            logger.warning("voice norm not saved", exc_info=True)


_VOICE_NORM = VoiceNorm()
_ENDPOINT_LOG = os.path.join(os.getenv("THURSDAY_BRAIN_DIR", "./brain"), "endpoint_pauses.jsonl")


def tempo_for(z: dict, prev: float = 1.0) -> float:
    """Her speaking pace for the next reply: toward his, smoothed (0.6 old, 0.4 new)."""
    zw = z.get("wps", 0.0)
    target = 1.0 + TEMPO_PER_Z * zw if TEMPO_PER_Z and abs(zw) >= TEMPO_Z_MIN else 1.0
    return round(min(TEMPO_MAX, max(TEMPO_MIN, 0.6 * prev + 0.4 * target)), 3)


def tone_note(feats: dict, z: dict) -> str | None:
    """What was heard, said plainly, when it's well off his normal. No advice: she reads it like a person would."""
    f0, spread, pause = z.get("f0", 0), z.get("f0_spread", 0), z.get("pause_ms", 0)
    notes = []
    if spread <= -NORM_Z and f0 <= -1:
        notes.append("His voice was lower and flatter than his normal, with little rise and fall.")
    elif spread <= -NORM_Z:
        notes.append("His voice was flatter than his normal, more monotone.")
    elif spread >= NORM_Z and f0 >= 1:
        notes.append("His voice was higher and more animated than his normal, lots of rise and fall.")
    elif f0 >= NORM_Z:
        notes.append("His voice was pitched higher than his normal.")
    if pause >= NORM_Z and feats["pause_ms"] >= LONG_PAUSE_MS:
        notes.append(f"He stopped for {feats['pause_ms'] / 1000:.1f} s in the middle, longer than he usually does.")
    return " ".join(notes) or None


def _bursts(pcm: bytes) -> int:
    """Separate loud bursts (within 12 dB of the loudest frame, 100 ms apart): a laugh is several, a cough one."""
    x = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype=np.int16).astype(np.float32) / 32768
    size = SAMPLE_RATE * FRAME_MS // 1000
    n = len(x) // size
    if n < 3:
        return 0
    db = 10 * np.log10(np.mean(x[: n * size].reshape(n, size) ** 2, axis=1) + 1e-12)
    db = np.convolve(db, np.ones(2) / 2, mode="same")
    loud = db > max(db.max() - 12, -45)
    count, last = 0, -10
    for i in np.flatnonzero(loud[1:] & ~loud[:-1]) + 1:
        if i - last >= 3:
            count += 1
        last = i
    return count + bool(loud[0])


def laugh_clip(pcm: bytes, last: str = "") -> str | None:
    """Which laugh to answer his with, or None when the sound isn't a laugh."""
    if _bursts(pcm) < 2:
        return None
    ms = _voiced_ms(pcm)
    clip = next(name for name, upto in LAUGH_CLIPS if ms < upto)
    if clip == last:  # the same clip twice in a row sounds canned
        clip = "laugh" if clip != "laugh" else "chuckle"
    return clip


def _voiced_ms(pcm: bytes) -> int:
    """How much of a clip is clearly sound (32 ms frames above -45 dBFS)."""
    x = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype=np.int16).astype(np.float32) / 32768
    n = len(x) // (SAMPLE_RATE * FRAME_MS // 1000)
    if n == 0:
        return 0
    frames = x[: n * (len(x) // n)].reshape(n, -1)
    return int(np.sum(10 * np.log10(np.mean(frames * frames, axis=1) + 1e-12) > -45)) * FRAME_MS


def _is_closer(text: str) -> bool:
    if not text:
        return False
    if _CLOSER.match(text):
        return True
    words = text.split()
    if len(words) <= 12 and not _CLOSER_PIVOT.search(text) and _CLOSER_EDGE.search(text):
        return True
    return False
STT_TIMEOUT = httpx.Timeout(30, connect=5)
TTS_TIMEOUT = httpx.Timeout(60, connect=5)
# A TTS server that can stream (the CSM voice from the thursday-voice project)
# sends raw PCM while it is still generating: the first sound comes ~0.3 s after
# the text instead of after the whole piece. Qwen can't; it keeps /speak/file.
TTS_CAPS_TTL_S = 30
STREAM_MIN_BYTES = 7680  # 160 ms of 24 kHz int16: the smallest WAV we forward
STREAM_FIRST_BYTES = 3840  # 80 ms: the first one goes out sooner
# A reply's first WAV waits until this much audio is ready. An 80 ms start ran the satellite dry
# ~110 ms in on nearly every reply: Rocky holds back its 80 ms look-ahead and its +2 st shift
# shortens the audio ~12%, so the next WAV couldn't land in time (a stutter). With Rocky's capped
# passes (rocky_voice.STREAM_PASS_MAX_S), 250 ms made 9/10 test sentences gapless, for about
# +160 ms to first audio on a reply's first piece only (measured 2026-11-01). 0 = off.
PREROLL_MS = int(os.getenv("VOICE_PREROLL_MS", "350"))
# A short first piece ending in "question?" waits for this much more: Rocky's chime tail (0.5 s,
# rocky_voice.Stream) only arrives when the TTS finishes. 2026-11-05 logs: 0.3-0.8 s stutters.
QUESTION_PREROLL_MS = int(os.getenv("VOICE_QUESTION_PREROLL_MS", "500"))
QUESTION_SHORT_S = 3.5  # estimated seconds of speech; longer pieces build enough lead on their own
# Streamed pieces stay under this. Orpheus stops a piece at max_tokens=1400 (~16 s of audio), so a 320-char
# piece lost its ending and the next piece started: "jumping". Past ~240 chars it also rushed or dropped
# words (19-23 chars/s vs ~14 normally, 2026-11-05 logs). Cuts stay at sentence ends where one fits.
STREAM_PIECE_CHARS = int(os.getenv("VOICE_STREAM_PIECE_CHARS", "180"))
ROCKY_FEED_BYTES = 3840  # Rocky reprocesses the piece every 80 ms of new audio
# Glitch hunting: when set, every streamed piece is saved twice here, as the TTS sent it (-raw.wav) and in
# Rocky's voice (-rocky.wav). A glitch in -raw is the TTS's; only in -rocky, the DSP's; in neither, delivery.
# Inside the core container, use a path under /app/brain (the mounted volume), e.g. /app/brain/voice_debug.
DEBUG_WAV_DIR = os.getenv("VOICE_DEBUG_WAV_DIR", "")
_debug_n = 0
_tts_caps = {"at": 0.0, "stream": False, "rate": 24000, "engine": "", "voices": ()}

# The voice goes cold when it sits idle (2026-12-24): after a quiet stretch her first piece took 2.57 s to its first
# audio against 0.27 s warm, and it took two pieces to warm back up. So it's warmed ahead, only when it's gone cold:
# when his page opens or comes back to the front (/api/voice/warm), when a voice session connects, and when he
# starts talking after a quiet stretch (his own words give it the time). A real piece cancels a warm-up still running,
# so a warm-up never holds her voice up.
TTS_COLD_S = float(os.getenv("TTS_COLD_S", "90"))
TTS_WARM_LINES = ("Mm.", "Okay, sure.")
_tts_used = {"at": 0.0}
_tts_warming: dict = {"task": None}


def warm_tts(reason: str) -> bool:
    """Warm the voice in the background if it has gone cold. True when a warm-up started."""
    task = _tts_warming["task"]
    if time.monotonic() - _tts_used["at"] < TTS_COLD_S or (task and not task.done()):
        return False
    _tts_warming["task"] = asyncio.create_task(_warm_tts(reason))
    return True


async def _warm_tts(reason: str) -> None:
    started, firsts = time.monotonic(), []
    try:
        async with httpx.AsyncClient() as http:
            for line in TTS_WARM_LINES:
                t, first = time.monotonic(), None
                async with http.stream("POST", f"{TTS_BASE_URL}/speak/stream", json={"text": line, "voice": TARA_TTS_VOICE},
                                       timeout=TTS_TIMEOUT) as resp:
                    async for _ in resp.aiter_bytes():
                        first = first or time.monotonic() - t
                firsts.append(round((first or 0) * 1000))
        _tts_used["at"] = time.monotonic()
        logger.info("voice warmed (%s): first audio %s ms, %d ms in all", reason, " -> ".join(map(str, firsts)),
                    round((time.monotonic() - started) * 1000))
    except asyncio.CancelledError:
        logger.info("voice warm-up (%s) gave way to a real piece after %d ms", reason, round((time.monotonic() - started) * 1000))
        raise
    except Exception as exc:  # the voice server is down: the real piece will say so
        logger.info("voice warm-up (%s) failed: %s", reason, type(exc).__name__)


def _tts_busy() -> None:
    """A real piece: the voice is in use (warm), and a warm-up still running gives way to it."""
    _tts_used["at"] = time.monotonic()
    task = _tts_warming["task"]
    if task and not task.done():
        task.cancel()

logger = logging.getLogger("thursday.voice")
# Its own stream handler, not "any handler": diagnostics.py adds a warnings recorder to this logger, and when it
# was imported first the old `if not logger.handlers` skipped this one, so every INFO line (turn timings, calls,
# health uploads) silently stopped reaching `docker logs` (2026-11-06).
if not any(type(h) is logging.StreamHandler for h in logger.handlers):
    # uvicorn only configures its own loggers; give ours a handler so the
    # per-turn timing lines reach `docker logs`.
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False


class _RedactToken(logging.Filter):
    """uvicorn logs the WebSocket path with its query string; keep the token out of logs."""

    _pattern = re.compile(r"(token=)[^&\s\"']+")

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple) and record.args:  # uvicorn.access formats its 5 args itself: redact in place
            record.args = tuple(self._pattern.sub(r"\1***", a) if isinstance(a, str) else a for a in record.args)
        elif "token=" in str(record.msg):
            record.msg = self._pattern.sub(r"\1***", str(record.msg))
        return True


for _name in ("uvicorn.error", "uvicorn.access"):
    logging.getLogger(_name).addFilter(_RedactToken())

router = APIRouter()
SATELLITES: set["Session"] = set()  # connected satellites, for server-initiated speech (alarms)
SESSIONS: set["Session"] = set()  # every open voice session (keep_warm)
# A thought of hers waiting on his stand (2026-12-23): instead of saying it into the room, the stand shows a warm dot by
# the planet and she says it when he taps it. One per user, dropped after THOUGHT_KEEP_S. proactive.share uses it.
THOUGHTS: dict[str, dict] = {}
THOUGHT_KEEP_S = 6 * 3600


def _his_stands(user_id: str) -> list["Session"]:
    return [s for s in SESSIONS if s._stand and s.user["id"] == user_id and getattr(s, "role", "") != "satellite"]


async def hold_thought(user_id: str, line: str, audio: list[bytes], conversation_id: str | None) -> bool:
    """Leave a thought on his stand (the dot) if his phone is on one; False if there's no stand to leave it on."""
    stands = _his_stands(user_id)
    if not stands or not audio:
        return False
    THOUGHTS[user_id] = {"line": line, "audio": audio, "cid": conversation_id, "at": time.monotonic()}
    for s in stands:
        await s.ws.send_json({"type": "thought", "on": True})
    return True


def _pending_thought(user_id: str) -> dict | None:
    t = THOUGHTS.get(user_id)
    if t and time.monotonic() - t["at"] > THOUGHT_KEEP_S:
        THOUGHTS.pop(user_id, None)
        return None
    return t
# Her first answer after a break (2026-12-23): a conversation's first turn, or the first after 2 h idle (its memory
# note is rebuilt then, agent_stream.NOTE_REFRESH_H), reads ~3.6 s of prompt that no warm-up had read, and the
# warm-up only started when he started talking. keep_warm does that work while nobody is talking: each idle session's
# conversation the moment its note goes stale and every KEEP_WARM_S, plus one spare pre-made conversation per owner
# that the next session without one takes over (warm: ~190 ms; the cache keeps several prompts, measured). 0 = off.
# Stand mode (2026-12-23): his phone on a stand, voice mode open, waits like the satellite. Between conversations the
# page keeps streaming the mic and the Mac listens for "Hey THURSDAY" (wake.py: the satellite's model, the same scores
# to 0.001); a wake tells the page to ping and listen, and what he said right after the wake is replayed into that
# turn. Follow-up windows are marked like the satellite's (SKIP_NOTE), and stand sessions get the music relay.
# The model: v2 (trained with 90% of his real recordings) found 25 of the held-out 26 against v1's 14, even at an eighth
# of the volume, with the same false wakes (1 an hour through constant TV, music and talk), 2026-12-23.
STAND_WAKE_MODEL = os.getenv("STAND_WAKE_MODEL", "hey_thursday_v2")
STAND_LEVEL_DBFS = -44.7  # the loudest 80 ms of his real recordings on the satellite, median
STAND_WAKE_THRESHOLD = float(os.getenv("STAND_WAKE_THRESHOLD", "0.4"))
STAND_WAKE_FRAMES = int(os.getenv("STAND_WAKE_FRAMES", "2"))
WAKE_TAIL_S = 2.0  # what he says after "Hey THURSDAY" until the page's "start" arrives, replayed into the turn
# The camera (2026-12-23). Show her: while it's on, the page sends a frame every ~1.5 s while he talks and one as he
# stops; the newest (≤ CAMERA_FRAME_MAX_S old) rides on his turn (agent_stream camera, ~0.3 s for 768 px). Watch:
# the page sends a small frame when the scene changes or every few minutes; a glance (watch.py) runs only while nobody
# talks, one at a time, at most every GLANCE_EVERY_S. Owner only. Frames live in memory, never on disk.
CAMERA_FRAME_MAX_S = 4.0
GLANCE_EVERY_S = 15.0
FRAME_MAX_B64 = 400_000  # ~300 KB of JPEG: a 768 px frame is ~45 KB
# Every 3 minutes, not 15 (2026-12-24): background jobs on the same model (greetings, check-ins, her nightly time)
# knock her ~22.5k-token prompt out of Ollama's cache, and a cold first turn re-read all of it (12-30 s). A pass on a
# warm cache costs ~0.5 s of GPU; on a cold one it's exactly the re-read his first words would have waited for.
KEEP_WARM_S = float(os.getenv("VOICE_KEEP_WARM_S", "180"))
KEEP_WARM_CHECK_S = 60.0
SPARE_MAX_AGE_S = 5 * 3600  # before purge_premades (6 h) would take it
_SPARE: dict[str, tuple[str, float]] = {}  # user id -> (pre-made conversation, created)
_spare_warmed: dict[str, float] = {}
RECENT_TURNS: collections.deque = collections.deque(maxlen=50)  # numeric turn timings, for diagnostics.system_status
# Every turn's timings on disk too (brain/turns.jsonl, one JSON object a line), for the latency chart: time to first
# audio is the number that matters (CLAUDE.md), so its history has to survive restarts. Trimmed to TURNS_KEEP lines.
TURNS_FILE = os.path.join(os.getenv("THURSDAY_BRAIN_DIR", "./brain"), "turns.jsonl")
TURNS_KEEP = 5000


def _keep_turn(row: dict) -> None:
    try:
        with open(TURNS_FILE, "a") as f:
            f.write(json.dumps(row) + "\n")
        if os.path.getsize(TURNS_FILE) > TURNS_KEEP * 600:  # ~600 bytes a line: trim now and then, not every turn
            with open(TURNS_FILE) as f:
                lines = f.readlines()[-TURNS_KEEP:]
            with open(TURNS_FILE, "w") as f:
                f.writelines(lines)
    except OSError as exc:
        logger.warning("turn timing not saved: %s", exc)


def turn_history(hours: float) -> list[dict]:
    since = time.time() - hours * 3600
    try:
        with open(TURNS_FILE) as f:
            rows = [json.loads(line) for line in f if line.strip()]
    except (OSError, ValueError):
        return []
    return [r for r in rows if r.get("at", 0) >= since]


def same_origin(origin: str | None, host: str | None) -> bool:
    """A browser request sent by THURSDAY's own page (or by a non-browser client, which sends
    no Origin). Login cookies ride along on cross-site requests too; this check stops another
    website from acting with them."""
    return not origin or origin.split("://", 1)[-1] == (host or "")


def ws_user(ws: WebSocket) -> dict | None:
    """Who opened /ws/voice: the page's login cookie, or a device's token (satellites)."""
    if ws.cookies.get(accounts.COOKIE):
        if not same_origin(ws.headers.get("origin"), ws.headers.get("host")):
            return None
        return accounts.shared().session_user(ws.cookies.get(accounts.COOKIE))
    return accounts.shared().device_user(ws.query_params.get("token"))


def _ms(since: float) -> int:
    return round((time.monotonic() - since) * 1000)


# Sentence end: punctuation (optionally closing quotes/brackets) then whitespace.
_SENTENCE_END = re.compile(r"[.!?…]+[\"')\]]*\s+")
_ABBREVIATIONS = {"mr", "mrs", "ms", "dr", "st", "vs", "etc", "jr", "sr", "no", "approx"}
_CLAUSE_BREAK = re.compile(r" (?=(and|but|with|which|because|while|after|before|so|according to) )", re.I)
_SOFT_BREAK = re.compile(r"[,;:](?=\s)")
_INITIALISM = re.compile(r"(?:[A-Za-z]\.)+[A-Za-z]?")  # U.S, e.g, p.m
# Chunked TTS pacing (see Session._speak_chunks). The first piece is short so
# audio starts fast; the guesses are replaced by measurements after one piece.
FIRST_PIECE_CHARS = 60
# Streaming TTS: every break between pieces costs ~1 s (the voice generates its own lead-in
# and trailing silence at about real time), while the LLM finishes a voice reply ~0.5-0.7 s
# after its first token. So the first piece waits up to this long after the first sentence
# is complete for the rest, and short replies go out as one piece with no breaks.
FIRST_PIECE_WAIT_S = 0.6
# Orpheus takes ~400-500 ms to start each piece and runs near real time after Rocky's pitch shift
# (~0.9-1.0x), so splitting a 2-sentence reply into separate pieces risks running dry between them.
# Waiting up to 450 ms after the first sentence lets the LLM finish most replies (~200-300 ms total)
# so they stream through Orpheus as one continuous piece.
ORPHEUS_FIRST_PIECE_WAIT_S = float(os.getenv("ORPHEUS_FIRST_PIECE_WAIT_MS", "650")) / 1000
TTS_RTF_GUESS = 0.85        # synthesis seconds per second of audio (1.7B on MPS)
TTS_CHARS_PER_S_GUESS = 16  # characters of text per second of speech
PIECE_SAFETY = 0.85         # aim to finish each piece with ~15% of the lead to spare


class SentenceChunker:
    """Holds streamed LLM text and hands out speakable pieces for chunked TTS.

    The speaker pulls a piece with a character budget. Qwen3-TTS 1.7B on MPS
    synthesizes at roughly real time, so a piece is only ready before the
    audio queued ahead of it runs out if it is short enough; the speaker sizes
    the budget from that lead (see Session._speak_chunks). Within the budget a
    piece ends at the latest sentence end, else a comma, else before a joining
    word: never mid-phrase, so prosody stays natural. Pieces grow as the lead
    builds, so longer replies settle into whole sentences.
    """

    MIN_CHARS = 12
    MAX_CHARS = 320

    def __init__(self) -> None:
        self._buf = ""
        self.closed = False
        self._changed = asyncio.Event()

    def feed(self, text: str) -> None:
        self._buf += text
        self._changed.set()

    def close(self) -> None:
        """The LLM is done: whatever is left can go out without a boundary."""
        self.closed = True
        self._changed.set()

    @property
    def empty(self) -> bool:
        return not self._buf.strip()

    async def settle(self, wait_s: float) -> None:
        """Wait for a first complete sentence, then up to wait_s more for the LLM to finish,
        so a short reply can go to TTS whole instead of in pieces."""
        loop = asyncio.get_running_loop()
        deadline = None
        while not self.closed:
            if deadline is None and self._sentence_ends():
                deadline = loop.time() + wait_s
            timeout = None if deadline is None else deadline - loop.time()
            if timeout is not None and timeout <= 0:
                return
            self._changed.clear()
            try:
                await asyncio.wait_for(self._changed.wait(), timeout)
            except asyncio.TimeoutError:
                return

    async def next_piece(self, max_chars: int) -> str | None:
        """The next piece within max_chars when possible; None once all text is spoken."""
        while True:
            piece = self._take(max_chars)
            if piece:
                return piece
            if self.closed:
                rest, self._buf = self._buf.strip(), ""
                return rest or None
            self._changed.clear()
            await self._changed.wait()

    def _sentence_ends(self) -> list[int]:
        ends = []
        for m in _SENTENCE_END.finditer(self._buf):
            last_word = self._buf[:m.end()].rstrip().rstrip(".!?…\"')]").rsplit(None, 1)[-1:] or [""]
            # "Dr. Smith", "U.S. Open", "3 p.m. today": not the end of a sentence ("People.com." is).
            if last_word[0].lower() not in _ABBREVIATIONS and not _INITIALISM.fullmatch(last_word[0]):
                ends.append(m.end())
        return ends

    def _take(self, max_chars: int) -> str | None:
        buf = self._buf
        fits = lambda i: self.MIN_CHARS <= len(buf[:i].strip()) <= max_chars  # noqa: E731
        ends = self._sentence_ends()
        if self.closed and buf.strip() and (not ends or ends[-1] < len(buf.rstrip())):
            ends.append(len(buf))  # the reply's end is a sentence end (no whitespace follows it)
        cut = next((i for i in reversed(ends) if fits(i)), None)
        if cut is None and not self.closed and len(buf) < max_chars:
            return None  # the sentence may still end within budget: wait for more text
        if cut is None:
            # The sentence is longer than the budget: break at a comma or before a joining word.
            soft = sorted([m.start() + 1 for m in _SOFT_BREAK.finditer(buf)] + [m.start() for m in _CLAUSE_BREAK.finditer(buf)])
            soft = [i for i in soft if len(buf[:i].strip()) >= self.MIN_CHARS and (not ends or i < ends[0])]
            cut = max((i for i in soft if fits(i)), default=None)
            if cut is None and soft and (ends or self.closed or len(buf) >= max_chars):
                cut = soft[0]  # nothing fits: the earliest natural break overshoots least
        if cut is None and ends:
            cut = ends[0]  # no break inside the sentence at all: the whole sentence, gap or not
        if cut is None:
            return None  # a long run with no break yet; wait (close() flushes it)
        piece, self._buf = buf[:cut].strip(), buf[cut:].lstrip()
        return piece


# Qwen3-TTS pads each clip with 0.1-0.5 s of silence at both ends; between
# chunks that stacks into pauses far longer than the punctuation calls for.
# Trim to the speech (keeping a little margin for soft onsets and breaths)
# and add back a pause sized like natural speech.
SILENCE_FLOOR = 0.02   # fraction of the clip's peak treated as silence
EDGE_MARGIN_MS = 40
PAUSE_SENTENCE_MS = 300
PAUSE_CLAUSE_MS = 150
PAUSE_JOIN_MS = 60


def _pause_after(piece: str) -> int:
    end = piece.rstrip("\"')]")[-1:]
    if end in ".!?…":
        return PAUSE_SENTENCE_MS
    if end in ",;:":
        return PAUSE_CLAUSE_MS
    return PAUSE_JOIN_MS  # cut before a joining word: speech carries straight on


def _trim_wav(wav: bytes, lead_ms: int, pause_ms: int) -> bytes:
    try:
        with wave.open(io.BytesIO(wav)) as w:
            params, frames = w.getparams(), w.readframes(w.getnframes())
    except (wave.Error, EOFError):
        return wav
    if params.sampwidth != 2 or not frames:
        return wav
    samples = np.frombuffer(frames, dtype="<i2").reshape(-1, params.nchannels)
    level = np.abs(samples.astype(np.int32)).max(axis=1)
    loud = np.flatnonzero(level > SILENCE_FLOOR * max(int(level.max()), 1))
    if loud.size == 0:
        return wav
    per_ms = params.framerate / 1000
    start = max(0, int(loud[0] - EDGE_MARGIN_MS * per_ms))
    end = min(len(samples), int(loud[-1] + EDGE_MARGIN_MS * per_ms))
    pad = lambda ms: np.zeros((int(ms * per_ms), params.nchannels), dtype="<i2")  # noqa: E731
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(params.nchannels)
        w.setsampwidth(2)
        w.setframerate(params.framerate)
        w.writeframes(np.concatenate([pad(lead_ms), samples[start:end], pad(pause_ms)]).tobytes())
    return out.getvalue()


# Spoken fillers: when she reaches for a tool, a short line in her own voice
# ("Ooh, let me see.") covers the wait instead of a looping cue, and a soft
# "Hmm." covers a plain reply that's slow to start. Audio only: they never
# appear in the written reply. Rendered once per process (CSM takes ~0.5 s a
# line) and kept in memory, so one plays the instant it's needed.
FILLERS = {
    "web_search": ["I search.", "Checking.", "Moment. I look.", "You watch, I work."],
    "sports_scores": ["I check score.", "Moment.", "Looking at game."],
    "launch_schedule": ["Rockets! I check.", "Checking launches.", "My favorite. Moment."],
    "get_weather": ["I check sky.", "Looking at forecast."],
    "calendar_events": ["I check schedule.", "Moment."],
    "calendar_create": ["I set it up.", "Moment."],
    "calendar_delete": ["I find it.", "Moment."],
    "code_ask": ["I look at my code.", "Checking my code."],
    "recipe_find": ["I search.", "Moment. I look."],
    "cook_start": ["Moment."],
    # Asked to think it over: reasoning first takes ~30-40 s with his full prompt, so he says so up front.
    "_deliberate": ["Big question. I think. Thirty seconds.", "I think hard now. Half a minute."],
    "_hold": ["Yes?", "I listen."],  # HOLD
}
# Tara's fillers: plain, casual English (her voice has no Eridian).
FILLERS_TARA = {
    "web_search": ["Let me look.", "One sec.", "Okay, checking.", "Hang on, let me find it."],
    "sports_scores": ["Let me check the score.", "One sec."],
    "launch_schedule": ["Oh, launches. One sec.", "Let me check."],
    "get_weather": ["Let me check the sky.", "One sec, weather."],
    "calendar_events": ["Let me look at your calendar.", "One sec."],
    "calendar_create": ["Okay, setting it up.", "One sec."],
    "calendar_delete": ["Let me find it.", "One sec."],
    "code_ask": ["Let me look at my code.", "Oh, okay, let me check."],
    "recipe_find": ["Let me look.", "Hang on, let me find it."],  # lines she already has: nothing new to render
    "cook_start": ["One sec."],
    "_deliberate": ["Oh, good one. Give me like thirty seconds.", "Let me really think about that. Half a minute."],
    "_slow": ["Hm.", "Mm."],  # SLOW_HM ("Hmm." rendered at a third of her level: too quiet on the Pi)
    "_hold": ["Yeah?", "What's up?"],  # HOLD ("Mm?" rendered too quiet)
}
# A reply that's really slow to start (2026-12-23): a person who needs a second says "hm", not a chime. Her first
# audio is usually ~1.35 s after he stops, so "slow" means no word from the model at all SLOW_HM_MS after he stopped
# (a cold cache, a hard question); then she says one (a "_slow" filler, both clients), and a tool's "let me look" can
# still follow it. Tara only; never at night or in a whisper. 0 = off.
SLOW_HM_S = float(os.getenv("VOICE_SLOW_HM_MS", "1200")) / 1000
# Cut off with "wait" / "hold on" (2026-12-23): a person stops and says "yeah?" at once. A bare hold right after he
# talked over her gets a "_hold" filler and she keeps listening: no model turn (that took ~1.3 s and once answered
# "Wait." with "You okay?"). Anything more ("wait, what's X?") is a normal turn.
HOLD_WINDOW_S = 6.0
_HOLD = re.compile(r"\W*(?:(?:oh|ok(?:ay)?|no|um+|uh+)\W+)?(?:wait(?:\W+wait)*|hold\s+(?:on|up)|hang\s+on|one\s+sec(?:ond)?|"
                   r"just\s+a\s+sec(?:ond)?|wait\s+a\s+(?:sec(?:ond)?|minute)|hold\s+on\s+a\s+sec(?:ond)?)\W*", re.I)
_FILLERS_BY_VOICE = {"leo": FILLERS, "tara": FILLERS_TARA}
_filler_audio: dict[tuple[str, str], bytes] = {}  # (voice, line)
_filler_task: asyncio.Task | None = None
_last_filler = ""


# Kept on disk: rendered only in memory, every restart of this server sent ~40 clips to the voice server at once
# when the satellite reconnected, and his first replies queued behind them (5-20 s of silence, 2026-11-08).
# Delete brain/fillers/ after retuning a voice to render them again.
FILLER_DIR = os.path.join(os.getenv("THURSDAY_BRAIN_DIR", "./brain"), "fillers")


def _filler_path(voice: str, line: str) -> str:
    import hashlib
    spoken_by = TARA_TTS_VOICE if voice == "tara" else voice  # cached per actual voice: a switch re-renders them
    return os.path.join(FILLER_DIR, spoken_by, hashlib.sha1(line.encode()).hexdigest()[:16] + ".wav")


async def _render_fillers() -> None:
    rendered = 0
    async with httpx.AsyncClient() as http:
        for voice, fillers in _FILLERS_BY_VOICE.items():
            for line in {line for lines in fillers.values() for line in lines}:
                if (voice, line) in _filler_audio:
                    continue
                path = _filler_path(voice, line)
                try:
                    with open(path, "rb") as f:
                        _filler_audio[(voice, line)] = f.read()
                    continue
                except OSError:
                    pass
                try:
                    wav = await _tts(http, line, {"voice": voice})
                except Exception as exc:  # voice server down: try again with the next session
                    logger.warning("filler %r not rendered: %s", line, exc)
                    return
                if wav:
                    _filler_audio[(voice, line)] = clip = _trim_wav(wav, EDGE_MARGIN_MS, PAUSE_CLAUSE_MS)
                    rendered += 1
                    try:
                        os.makedirs(os.path.dirname(path), exist_ok=True)
                        with open(path, "wb") as f:
                            f.write(clip)
                    except OSError as exc:
                        logger.warning("filler not saved: %s", exc)
    logger.info("spoken fillers ready (%d, %d rendered now)", len(_filler_audio), rendered)


def warm_fillers() -> None:
    global _filler_task
    total = sum(len({ln for lines in f.values() for ln in lines}) for f in _FILLERS_BY_VOICE.values())
    if (_filler_task is None or _filler_task.done()) and len(_filler_audio) < total:
        _filler_task = asyncio.create_task(_render_fillers())


def pick_filler(kind: str, voice: str = "leo") -> bytes | None:
    """A ready line for this tool (or "_deliberate") in this voice, never the one said last."""
    global _last_filler
    ready = [line for line in _FILLERS_BY_VOICE.get(voice, FILLERS).get(kind, []) if (voice, line) in _filler_audio]
    fresh = [line for line in ready if line != _last_filler] or ready
    if not fresh:
        return None
    _last_filler = random.choice(fresh)
    return _filler_audio[(voice, _last_filler)]


# Clock times as she'd say them: the voice reads "8:15" digit by digit around the
# colon, so every piece of reply text is rewritten before it reaches TTS
# ("8:15" -> "eight fifteen", "8:05" -> "eight oh five", "8:00" -> "eight o'clock").
# "PM" / "p.m." / "pm": only the dotted form's own dots are consumed, so "at 4:25 PM." keeps its full stop.
_TIME = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)(?:\s*(?:([AaPp])\.\s?[Mm]\.|([AaPp])\s?[Mm]\b))?")
_UNITS = ("zero one two three four five six seven eight nine ten eleven twelve thirteen "
          "fourteen fifteen sixteen seventeen eighteen nineteen").split()
_TENS = {2: "twenty", 3: "thirty", 4: "forty", 5: "fifty"}


def _number_words(n: int) -> str:
    if n < 20:
        return _UNITS[n]
    tens, ones = divmod(n, 10)
    return _TENS[tens] + (f"-{_UNITS[ones]}" if ones else "")


def _say_time(m: re.Match) -> str:
    hour, minute, half = int(m.group(1)), int(m.group(2)), (m.group(3) or m.group(4) or "").upper()
    # "p.m." ending a sentence was also its full stop: put it back.
    rest = m.string[m.end():]
    stop = "." if m.group(3) and (not rest.strip() or rest.lstrip()[:1].isupper()) else ""
    if not half and hour >= 13:  # 24-hour clock: "18:30" -> "six thirty PM"
        hour, half = hour - 12, "P"
    elif not half and hour == 0:
        hour, half = 12, "A"
    words = _number_words(hour)
    if minute:
        words += f" oh {_UNITS[minute]}" if minute < 10 else f" {_number_words(minute)}"
    elif not half:
        words += " o'clock"
    return (f"{words} {half}M" if half else words) + stop


def _speakable(text: str) -> str:
    # <laugh>/<sigh> tags are for Orpheus; any other voice would read the word out.
    if _tts_caps["engine"] != "orpheus" and VOICE_TAG.search(text):
        text = strip_voice_tags(text)
    # Tags she makes up ("<whisper>", 2026-12-22) aren't Orpheus's: it got them as text to read.
    text = re.sub(r"\s*<(?!(?:laugh|chuckle|sigh|gasp|cough|sniffle|groan|yawn)>)/?[a-z_]{2,15}>\s*", " ", text, flags=re.I).strip()
    return speech_text.say(_TIME.sub(_say_time, text))  # units, money, dates said the way a person would


# The voice her persona speaks with on the voice server. Since 2026-11-10 "cara", the conversational fine-tune
# (~/thursday-voice DEVLOG S3; it won Daniel's blind A/B); "tara" is the stock Orpheus voice to roll back to.
TARA_TTS_VOICE = os.getenv("TARA_TTS_VOICE", "cara")


# Her trained styles (2026-12-25, training/tara_voice_styles_colab.ipynb): at night she speaks in her soft voice
# (cara_soft; he chose it over the trained whisper, cara_whisper, the same night) instead of the hushed effect, and a
# piece where she laughs is said by cara_laugh (picked blind 3 of 3), the laugh in her own voice instead of a spliced
# clip. Used only when the voice server lists them; "" turns one off.
TARA_NIGHT_VOICE = os.getenv("TARA_NIGHT_VOICE", "cara_soft")
TARA_LAUGH_VOICE = os.getenv("TARA_LAUGH_VOICE", "cara_laugh")


def tara_voice(text: str, style: dict | None) -> str:
    """Which of her voices says this piece ("" when it isn't hers)."""
    if (style or {}).get("voice") != "tara":
        return ""
    if style.get("whisper") and TARA_NIGHT_VOICE in _tts_caps["voices"]:
        return TARA_NIGHT_VOICE
    if not style.get("whisper") and TARA_LAUGH_VOICE in _tts_caps["voices"] and _LAUGH_TAG.search(text):
        return TARA_LAUGH_VOICE
    return TARA_TTS_VOICE


def _styled(text: str, style: dict | None) -> tuple[str, dict | None]:
    """Her voice for this piece, and the style to process it with: her night voice isn't hushed again (rocky_voice)."""
    voice = tara_voice(text, style)
    return voice, ({**style, "whispered": True} if voice and voice == TARA_NIGHT_VOICE else style)


def _tts_body(text: str, style: dict | None, voice: str = "") -> dict:
    """The TTS request: her voice when she's picked (mind.voice_style), else the server's default (Rocky's leo)."""
    if (style or {}).get("voice") != "tara":
        return {"text": text}
    return {"text": text, "voice": voice or TARA_TTS_VOICE}


def _laugh_said(text: str, voice: str) -> list[str] | None:
    """cara_laugh laughs as she talks: the piece goes whole, its tags dropped (no clip spliced in). None otherwise."""
    return [_LAUGH_TAG.sub(" ", text).strip()] if voice and voice == TARA_LAUGH_VOICE else None


# Her laughs (2026-12-24): he picked the laughing "More Samantha" delivery by ear, then said he didn't hear any laughs.
# cara renders <laugh> as a short breath 15-20 dB under her speech. A tag is now a real laugh in her voice: the clips
# she laughs back at him with (assets/sounds), at her speaking level, each time a little different (pitch and pace
# within a few percent, level within ~1.5 dB) so it never sounds like the same recording twice. Orpheus voices only.
LAUGH_IN = {"laugh": ("laugh", "laugh-big"), "chuckle": ("chuckle",)}
LAUGH_GAIN = 0.55  # softer than her speech (the clips run ~3 dB above it): a laugh under the words, not a sound effect
LAUGH_FADE_S = (0.03, 0.12)  # in, out: no edge where the recording starts or stops
SOUNDS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "sounds")
_LAUGH_TAG = re.compile(r"\s*<(laugh|chuckle)>\s*", re.I)
_laugh_wavs: dict[str, np.ndarray] = {}
_laugh_rng = random.Random()


def laugh_parts(text: str) -> list[str]:
    """The piece cut at its laugh tags: text, "laugh" / "chuckle", text... Parts with nothing to say are left out."""
    if _tts_caps["engine"] not in ("orpheus", ""):
        return [text]
    out = []
    for i, part in enumerate(_LAUGH_TAG.split(text)):
        if i % 2:
            out.append(part.lower())
        elif re.search(r"\w", part):
            out.append(part.strip())
    return out or [text]


def laugh_pcm(kind: str, rate: int = 24000) -> bytes:
    name = _laugh_rng.choice(LAUGH_IN[kind])
    if name not in _laugh_wavs:
        with wave.open(os.path.join(SOUNDS_DIR, f"thursday-tara-bc-{name}.wav")) as w:
            x = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768
            _laugh_wavs[name] = np.interp(np.arange(0, len(x), w.getframerate() / rate), np.arange(len(x)), x)
    x = _laugh_wavs[name]
    step = _laugh_rng.uniform(0.95, 1.05)  # a touch higher and quicker, or lower and slower
    y = np.interp(np.arange(0, len(x) - 1, step), np.arange(len(x)), x) * LAUGH_GAIN * _laugh_rng.uniform(0.85, 1.0)
    fade_in, fade_out = (min(len(y) // 4, int(t * rate)) for t in LAUGH_FADE_S)
    y[:fade_in] *= np.linspace(0, 1, fade_in)
    y[len(y) - fade_out:] *= np.linspace(1, 0, fade_out)
    return (np.clip(y, -1, 1) * 32767).astype("<i2").tobytes()


def _no_opening_laugh(parts: list[str]) -> list[str]:
    """A recorded laugh as the very first sound of a reply is the one that sounds canned: it goes (the words stay)."""
    return parts[1:] if len(parts) > 1 and parts[0] in LAUGH_IN else parts


async def _tts(http: httpx.AsyncClient, text: str, style: dict | None = None) -> bytes | None:
    text = _speakable(text)
    if not text:
        return None
    _tts_busy()
    voice, style = _styled(text, style)
    parts = _laugh_said(text, voice) or _no_opening_laugh(laugh_parts(text))  # pieces made ahead are a reply's opening
    if len(parts) > 1 or parts[0] in LAUGH_IN:  # a real laugh in it: her words around it, then one WAV
        rate, pcm = _tts_caps["rate"], b""
        for part in parts:
            if part in LAUGH_IN:
                pcm += laugh_pcm(part, rate)
                continue
            r = await http.post(f"{TTS_BASE_URL}/speak/file", json=_tts_body(part, style, voice), timeout=TTS_TIMEOUT)
            r.raise_for_status()
            if r.status_code != 204:
                with wave.open(io.BytesIO(r.content)) as w:
                    rate, pcm = w.getframerate(), pcm + w.readframes(w.getnframes())
        return await asyncio.to_thread(rocky_voice.process_wav, _pcm_to_wav(pcm, rate), text, style) if pcm else None
    # /speak/file returns the WAV itself: one round trip instead of two.
    resp = await http.post(f"{TTS_BASE_URL}/speak/file", json=_tts_body(parts[0], style, voice), timeout=TTS_TIMEOUT)
    resp.raise_for_status()
    if resp.status_code == 204:  # nothing speakable after cleanup
        return None
    # Every word he says is Rocky's (rocky_voice.py): replies, fillers, briefings, announcements, calls.
    # ~18 ms of NumPy per 2.5 s sentence, off the event loop.
    out = await asyncio.to_thread(rocky_voice.process_wav, resp.content, text, style)
    if DEBUG_WAV_DIR:
        try:
            with wave.open(io.BytesIO(resp.content)) as raw, wave.open(io.BytesIO(out)) as rocky:
                _debug_dump(text, raw.readframes(raw.getnframes()), rocky.readframes(rocky.getnframes()),
                            rocky.getframerate())
        except (wave.Error, EOFError):
            pass
    return out


# The first words of every business call (Twilio, when it lands): Florida needs every party's
# consent to record, and the FCC treats AI voices as artificial, so the call says both up front.
# The transcript IS kept (telephony._save_transcript), so the line says so instead of promising it isn't;
# staying on the line after hearing it is the consent. Short on purpose: a pizza shop hears one sentence, then
# the reason for the call.
# Rendered once at startup as 8 kHz mu-law, so it plays the instant the call connects; the call's
# objective follows, spoken live.
PHONE_DISCLOSURE = (f"Hi, this is THURSDAY, {accounts.OWNER_FULL_NAME}'s AI assistant. "
                    "I keep a written note of this call.")




AHEAD_MAX_CHARS = 160


async def synthesize_ahead(http: httpx.AsyncClient, text: str, style: dict | None = None) -> list[bytes]:
    """All of `text` as trimmed WAVs, one per whole sentence, for audio made
    before anyone is listening (alarm briefings). With no listener to keep
    ahead of, there's no pacing: whole sentences sound the most natural."""
    chunker = SentenceChunker()
    chunker.feed(text)
    chunker.close()
    pieces = []
    # About a sentence per request: Orpheus stops at ~17 s of audio and drifts off the chosen speaker toward its
    # default (Tara) on long generations; a call's 276-character opening was cut mid-sentence and sounded like
    # her (2026-11-06). Short pieces, joined with natural pauses, avoid both.
    while (piece := await chunker.next_piece(AHEAD_MAX_CHARS)) is not None:
        pieces.append(piece)
    audio = []
    for i, piece in enumerate(pieces):
        wav = await _tts(http, piece, style)
        if wav:
            audio.append(_trim_wav(wav, lead_ms=0, pause_ms=0 if i == len(pieces) - 1 else _pause_after(piece)))
    return audio


def _wav_seconds(wav: bytes) -> float:
    try:
        with wave.open(io.BytesIO(wav)) as w:
            return w.getnframes() / w.getframerate()
    except (wave.Error, EOFError, ZeroDivisionError):
        return 0.0


# Her voice on the Pi (2026-12-24): the voice server's replies peak at only -19 to -5 dBFS (RMS -28 to -21), and the
# Pi's mixer was already at full, so she was too quiet in the room. Replies to a satellite get SAT_VOICE_GAIN_DB more,
# with a peak limiter holding them under SAT_VOICE_CEILING. Its envelope carries across a reply's pieces (one per
# session), so a sentence split for streaming never jumps in level. Phones and the web have their own volume.
SAT_VOICE_GAIN_DB = float(os.getenv("SAT_VOICE_GAIN_DB", "9"))
SAT_VOICE_CEILING = 0.89          # -1 dBFS
_LIFT_BLOCK = 48                  # 2 ms at 24 kHz
_LIFT_RELEASE = 0.995             # per block: about 0.8 s to let go fully, so speech doesn't pump


class _Lift:
    def __init__(self, gain_db: float = SAT_VOICE_GAIN_DB) -> None:
        self.gain = 10 ** (gain_db / 20)
        self.reduce = 1.0  # the limiter's gain now

    def __call__(self, wav: bytes) -> bytes:
        if self.gain == 1.0:
            return wav
        try:
            with wave.open(io.BytesIO(wav)) as w:
                if w.getsampwidth() != 2 or w.getnchannels() != 1:
                    return wav
                rate, pcm = w.getframerate(), w.readframes(w.getnframes())
        except (wave.Error, EOFError):
            return wav
        x = np.frombuffer(pcm, dtype="<i2").astype(np.float32) * (self.gain / 32768)
        n = len(x) // _LIFT_BLOCK * _LIFT_BLOCK
        gains = np.empty(len(x) // _LIFT_BLOCK + 1, dtype=np.float32)
        for i, block in enumerate(range(0, n, _LIFT_BLOCK)):
            peak = float(np.max(np.abs(x[block:block + _LIFT_BLOCK]))) or 1e-9
            # Down at once for a peak (that block included), back up slowly.
            self.reduce = min(SAT_VOICE_CEILING / peak, 1 - (1 - self.reduce) * _LIFT_RELEASE, 1.0)
            gains[i] = self.reduce
        if len(x) > n:
            peak = float(np.max(np.abs(x[n:]))) or 1e-9
            self.reduce = min(SAT_VOICE_CEILING / peak, self.reduce)
        gains[-1] = self.reduce
        x *= np.repeat(gains, _LIFT_BLOCK)[: len(x)]
        y = np.clip(x, -1.0, 1.0) * 32767
        return _pcm_to_wav(y.astype("<i2").tobytes(), rate)


def _pcm_to_wav(pcm: bytes, rate: int = SAMPLE_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


async def _tts_streams(http: httpx.AsyncClient) -> bool:
    """Whether the TTS server can stream (its /health says so). Re-checked every
    TTS_CAPS_TTL_S, so switching TTS servers needs no restart here."""
    if time.monotonic() - _tts_caps["at"] > TTS_CAPS_TTL_S:
        try:
            info = (await http.get(f"{TTS_BASE_URL}/health", timeout=5)).json()
            _tts_caps.update(stream=bool(info.get("streaming")), rate=int(info.get("sample_rate") or 24000),
                             engine=str(info.get("engine") or ""), voices=tuple(info.get("voices") or ()))
        except Exception:
            _tts_caps["stream"] = False
        _tts_caps["at"] = time.monotonic()
    return _tts_caps["stream"]


def _debug_dump(text: str, raw: bytes, rocky: bytes, rate: int) -> None:
    """One piece's audio before and after Rocky, for listening side by side (DEBUG_WAV_DIR)."""
    global _debug_n
    if not DEBUG_WAV_DIR:
        return
    try:
        os.makedirs(DEBUG_WAV_DIR, exist_ok=True)
        _debug_n += 1
        stem = os.path.join(DEBUG_WAV_DIR, f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{_debug_n:03d}")
        for suffix, pcm in (("raw", raw), ("rocky", rocky)):
            with open(f"{stem}-{suffix}.wav", "wb") as f:
                f.write(_pcm_to_wav(pcm, rate))
        with open(f"{stem}.txt", "w") as f:
            f.write(text + "\n")
    except OSError as exc:  # debugging aid only: never let it stop a reply
        logger.warning("debug WAV dump failed: %s", exc)


# Orpheus sometimes gets stuck on one sound mid-sentence: a joke went "ooooo" for ~4 s (2026-12-22, 159 chars
# came back as 17.1 s of audio; 18 retakes of the same text ran 7-11 s, so it's chance, not the words). Normal takes
# hold one steady sound 0.42 s at most; past STUCK_MAX_S the rest of it is dropped and the sentence goes on.
STUCK_MAX_S = 0.8
STUCK_FLUX = 0.35   # spectral change between 20 ms frames below this, and audible: the same sound still going
STUCK_RMS = 0.02


class _Unstick:
    """Drops the part of a held sound past STUCK_MAX_S from a piece's raw PCM, with 5 ms fades at the seams.
    Holds back one 20 ms frame so the sound before a cut can be faded."""

    def __init__(self, rate: int) -> None:
        self.n, self.ctx_n = rate // 50, 1024
        self.win = np.hanning(self.ctx_n).astype(np.float32)
        self.ramp = np.linspace(0, 1, rate // 200, dtype=np.float32)
        self.tail = np.zeros(self.ctx_n - self.n, np.float32)
        self.pending, self.hold, self.prev = b"", None, None
        self.run, self.max_run, self.dropped, self.cut = 0, int(STUCK_MAX_S * 50), 0, False

    def feed(self, pcm: bytes) -> bytes:
        self.pending += pcm
        out = []
        while len(self.pending) >= self.n * 2:
            frame = np.frombuffer(self.pending[:self.n * 2], "<i2").astype(np.float32) / 32768
            self.pending = self.pending[self.n * 2:]
            ctx = np.concatenate([self.tail, frame])
            self.tail = ctx[-(self.ctx_n - self.n):]
            spec = np.abs(np.fft.rfft(ctx * self.win)) + 1e-9
            spec /= spec.sum()
            steady = (self.prev is not None and float(np.abs(spec - self.prev).sum()) < STUCK_FLUX
                      and float(np.sqrt((frame * frame).mean())) > STUCK_RMS)
            self.prev = spec
            self.run = self.run + 1 if steady else 0
            if self.run > self.max_run:
                if self.hold is not None:  # the last kept frame fades out into the cut
                    self.hold[-len(self.ramp):] *= self.ramp[::-1]
                    out.append(self.hold)
                    self.hold = None
                self.dropped, self.cut = self.dropped + 1, True
                continue
            if self.cut:  # speech again: fade in
                frame = frame.copy()
                frame[:len(self.ramp)] *= self.ramp
                self.cut = False
            if self.hold is not None:
                out.append(self.hold)
            self.hold = frame
        return self._pcm(out)

    def finish(self) -> bytes:
        rest = [self.hold] if self.hold is not None else []
        self.hold = None
        return self._pcm(rest) + self.pending

    @staticmethod
    def _pcm(frames: list) -> bytes:
        return (np.clip(np.concatenate(frames), -1, 1) * 32767).astype("<i2").tobytes() if frames else b""


async def _tts_stream(http: httpx.AsyncClient, text: str, first_bytes: int = STREAM_FIRST_BYTES,
                      style: dict | None = None, rocky_state: dict | None = None):
    """Yield one piece as WAVs while the server is still generating it, in Rocky's voice:
    rocky_voice.Stream processes as audio arrives (bit-identical to processing the whole piece)
    and holds back only its filters' look-ahead. The first WAV goes out at STREAM_FIRST_BYTES,
    the rest at STREAM_MIN_BYTES. Leaving early (barge-in) closes the request, which stops the
    server's generation. Logs one "piece:" line with the TTS's speed and Rocky's CPU cost."""
    text = _speakable(text)
    _tts_busy()
    rate = _tts_caps["rate"]
    voice, style = _styled(text, style)
    rocky = rocky_voice.Stream(rate, text, style, state=rocky_state)  # style: his voice volume / whisper (mind.voice_style)
    unstick = _Unstick(rate)
    started, first_byte, out_bytes = time.monotonic(), None, 0
    sent: list[bytes] = []  # Rocky's output, kept only for DEBUG_WAV_DIR
    parts = _laugh_said(text, voice) or laugh_parts(text)
    if rocky_state is not None and not rocky_state.get("said"):  # the reply's first piece
        parts = _no_opening_laugh(parts)
    if rocky_state is not None:
        rocky_state["said"] = True

    async def audio():
        """The piece's sound in order: the voice server's words, and a real laugh where she wrote one (laugh_parts).
        Leaving early closes the request being streamed, which stops the server's generation."""
        for part in parts:
            if part in LAUGH_IN:
                yield laugh_pcm(part, rate)
                continue
            async with http.stream("POST", f"{TTS_BASE_URL}/speak/stream", json=_tts_body(part, style, voice),
                                   timeout=TTS_TIMEOUT) as resp:
                if resp.status_code == 204:  # nothing speakable after cleanup
                    continue
                resp.raise_for_status()
                async for data in resp.aiter_bytes():
                    yield data

    if True:  # (kept at this depth: the piece's whole pipeline below is unchanged)
        buf, ready, first = b"", b"", True
        async for data in audio():
            if first_byte is None:
                first_byte = time.monotonic()
            buf += data
            if len(buf) >= ROCKY_FEED_BYTES:
                cut = len(buf) - len(buf) % 2  # whole int16 samples only
                if clean := unstick.feed(buf[:cut]):
                    ready += await asyncio.to_thread(rocky.feed, clean)
                buf = buf[cut:]
                if len(ready) >= (first_bytes if first else STREAM_MIN_BYTES):
                    out_bytes += len(ready)
                    if DEBUG_WAV_DIR:
                        sent.append(ready)
                    yield _pcm_to_wav(ready, rate)
                    ready, first = b"", False
        rest = unstick.feed(buf[: len(buf) - len(buf) % 2]) + unstick.finish()
        if len(rest) >= 2:
            ready += await asyncio.to_thread(rocky.feed, rest[: len(rest) - len(rest) % 2])
        if unstick.dropped:
            logger.warning("voice stuck on one sound: dropped %.1f s of it in %r", unstick.dropped / 50, text[:80])
        ready += await asyncio.to_thread(rocky.finish)
        if len(ready) >= 2:
            out_bytes += len(ready)
            if DEBUG_WAV_DIR:
                sent.append(ready)
            yield _pcm_to_wav(ready, rate)
    # Only reached when the piece finished (a barge-in closes the generator before this).
    wall = time.monotonic() - started
    raw_s, out_s = len(rocky.x) / rate, out_bytes / 2 / rate
    # tts_rtf > 1: the TTS made audio slower than real time. play_rtf > 1: slower than Rocky's (shorter)
    # audio plays, so the listener runs dry unless a lead was built up.
    logger.info("piece: chars=%d tts_first_ms=%d wall_ms=%d raw_s=%.2f out_s=%.2f tts_rtf=%.2f play_rtf=%.2f "
                "rocky_passes=%d rocky_cpu_ms=%d rocky_max_pass_ms=%d",
                len(text), round(((first_byte or started) - started) * 1000), round(wall * 1000), raw_s, out_s,
                wall / raw_s if raw_s else 0, wall / out_s if out_s else 0,
                rocky.passes, round(rocky.cpu_s * 1000), round(rocky.max_pass_s * 1000))
    if DEBUG_WAV_DIR:
        _debug_dump(text, (np.clip(rocky.x, -1, 1) * 32767).astype("<i2").tobytes(), b"".join(sent), rate)


class Session:
    def __init__(self, ws: WebSocket, user: dict):
        self.ws = ws
        # What he's talking to her on: the satellite says so in its hello; a phone (Safari, or the app's native
        # connection) shows in its user agent.
        agent = ws.headers.get("user-agent", "")
        self.device = "phone" if any(k in agent for k in ("iPhone", "Android", "CFNetwork")) else "desktop"
        self._loop = asyncio.get_running_loop()  # for messages sent from her tools' threads
        self.user = user  # every turn on this connection is theirs
        self.state = "idle"
        self.idle_since = time.monotonic()  # alarms nudge again after enough quiet (alarms.py)
        self._partial: asyncio.Task | None = None  # one partial transcript in flight (PARTIAL_FRAMES)
        self._since_partial = 0
        self._partials: list[tuple[int, str]] = []  # (ms of speech, text) for the current utterance
        self._bc_sent = False  # a backchannel this utterance (BACKCHANNEL)
        self._bc_window: tuple[int, str] | None = None  # a mid-thought pause the smart endpoint is holding open
        self._soft: dict | None = None  # talking over a reply, not yet judged (SOFT_BARGE)
        self._premade: str | None = None  # a conversation made ahead for a warm first turn (_warm)
        self._nonverbal = False  # the last turn was a sound with no words (a laugh): the next one closes it
        self._level_base: float | None = None  # his speaking level this session (delivery), dBFS
        self._level_turns = 0
        self._bc_at = 0.0
        self._bc_clip = ""
        self._deaf_until = 0.0  # mic frames before this are ignored: our own clip is playing
        self._eval: asyncio.Task | None = None  # one evaluator call in flight (EVALUATOR)
        self._eval_text = ""
        self._evals: list[tuple[int, dict]] = []  # (ms of speech, decision) for the current utterance
        self._end_set = -1  # endpointer.voiced at the pause the smart endpoint last decided
        self._spoke_until = 0.0
        self._tempo = 1.0  # her speaking pace this session, toward his (tempo_for)
        self._barged_at = 0.0  # when he last talked over her (HOLD)
        self._cam_on = self._watching = False  # the page's camera (Show her) and ambient watch (watch.py)
        self._frame: tuple[float, str] | None = None  # (when, base64 JPEG): the newest frame for his turn
        self._glance: asyncio.Task | None = None
        self._glanced_at = self._watch_paused_until = 0.0
        self._watch_paused = False  # what the page was last told
        self._considered_at = 0.0  # when she last weighed speaking up (watch.CONSIDER_EVERY_S)
        self._stand = False  # stand mode (STAND_*): the Mac listens for the wake word while idle
        self._music_sent, self._music_logged = 0, 0.0
        self._wake = None  # wake.WakeWord, made when stand mode turns on
        self._wake_run, self._woke_at, self._wake_tail = 0, 0.0, bytearray()
        self._wake_best, self._near_at, self._wake_report = 0.0, 0.0, time.monotonic()
        self._prefill: asyncio.Task | None = None  # his partial sentence going into the cache (PREFILL_AHEAD)
        self._word: dict | None = None  # a searching pause and her guess (WORD_HELP), until the turn's transcript
        self._mood: tuple[str, int] | None = None  # her feeling and how many more replies it carries (MOOD_TURNS)
        self._pause: dict | None = None  # that pause's pitch reading, until he goes on or the turn ends (_log_pause)
        self._turn_tools = False  # a tool ran this turn: house claims may be real
        self.endpointer = Endpointer(VADConfig.from_env())
        self.barge = BargeIn(self.endpointer.cfg) if BARGE_IN else None
        self.http = httpx.AsyncClient()
        self._buf = bytearray()
        self._listen_started = 0.0
        self._turn: asyncio.Task | None = None
        self._spec: tuple[asyncio.Task, int] | None = None  # (speculative STT, endpointer.voiced at snapshot)
        # Filled by a turn; logged when the client reports playback started.
        self._timing: dict | None = None
        self._speech_end = 0.0
        # What she has said this turn, for cutting her saved reply to what was heard:
        # [{"text", "start", "end", "done"}] on the client's playback clock (estimated
        # here: each WAV plays as soon as it arrives or the previous one ends).
        # None until the reply starts (the user's message is saved by then).
        self._said: list[dict] | None = None
        self._play_end = 0.0
        self._play_ended_at = 0.0  # when the client last reported playback_ended; deafens the room tail
        self._chars_per_s = TTS_CHARS_PER_S_GUESS
        self._conversation_id: str | None = None  # sent by the client with "start"; a turn may create one
        self._context: dict | None = None  # {"timezone", "location"}, also sent with "start"
        self._warmed_at = 0.0  # last Ollama cache warm-up (warm_cache)
        self._alarm_until = 0.0  # a wake-up is speaking: his alarm voice (mind.alarm_style), not night-quiet
        self._no_wake = False   # the current listening window opened without the wake word (a follow-up)
        self._speaker_last: tuple[str | None, float] = (None, 0.0)  # last confident speaker match, when
        self._warming: asyncio.Task | None = None
        self._chunked = False  # client asked for one WAV per sentence
        self.role = "client"   # "satellite" after its hello
        self.sat_status: dict = {}  # a satellite's latest "status" report, for /api/info
        self.heard_at = 0.0  # last time the user said something; alarms check on them instead of re-waking
        self._music_q: asyncio.Queue | None = None  # music frames for a satellite (send_music)
        self.phone_music = False  # the app plays "This iPhone" from this socket while voice mode is open
        self._aac: music.AacStream | None = None  # ...as AAC when it asked ("codec": "aac"), not raw PCM
        self._laughed_back_at = 0.0  # LAUGH_BACK_GAP_S
        self._lift = _Lift()  # her voice on a satellite: louder, limited

    def send_music(self, frame: bytes) -> None:
        """A music frame (music.serve_tap) for this satellite, "MUS0" + PCM (or "MUA0" + AAC for an app that
        asked, music.AacStream). Queued and sent by one task so a slow Wi-Fi link drops music frames instead of
        holding up the tap or a reply."""
        if (aac := getattr(self, "_aac", None)) is not None:
            aac.feed(frame)
        else:
            self._queue_music(b"MUS0" + frame)

    def _queue_music(self, data: bytes) -> None:
        if self._music_q is None:
            self._music_q = asyncio.Queue(maxsize=50)  # ~2 s of PCM frames
            self._music_sender = asyncio.create_task(self._send_music())
        try:
            self._music_q.put_nowait(data)
        except asyncio.QueueFull:
            pass
        self._music_sent += 1
        if time.monotonic() - self._music_logged >= 30:  # is music reaching this device? (a stand phone heard none)
            self._music_logged = time.monotonic()
            logger.info("music: %d frames to this %s so far", self._music_sent, "stand phone" if self._stand else self.role)

    async def _send_music(self) -> None:
        while True:
            data = await self._music_q.get()
            try:
                await self.ws.send_bytes(data)
            except Exception:  # the satellite left: its session goes, and this task with it
                return

    async def set_state(self, state: str, again: bool = False) -> None:
        was, self.state = self.state, state
        if was == "speaking" and state != "speaking":
            self._spoke_until = time.monotonic()  # when her voice stopped: a laugh right after is at her line
        if state == "listening":
            self._word = None  # a new utterance: any old searching pause is gone
            warm_tts("he's talking")  # after a quiet stretch the voice is cold: warm it while he speaks
        if state != "listening":
            self._pause = None  # a pause the turn never resolved (idle, barge-in): not his to log
        if self._soft is not None and state != "speaking":
            self._soft = None  # the reply ended (or was cut) while he talked over it: full volume for what's next
            await self.ws.send_json({"type": "duck", "gain": 1.0})
        if state == "speaking" and was != "speaking" and self.barge:
            self.barge.reset()  # her voice starts now: the settle window measures its echo before anything counts
        if state in ("thinking", "speaking") or (state == "listening" and self.role == "satellite"):
            missions.touch()  # keep the GPU for the voice while anyone's mid-conversation
        if state == "thinking" and self.role == "satellite":
            # Its own cues and clips follow his voice volume too (replies already have it, from rocky_voice).
            style = self._style()  # volume, and whose voice (the Pi picks its own clips by it)
            await self.ws.send_json({"type": "voice", "volume": style.get("volume", 1.0), "name": style.get("voice", "leo")})
        # Music down while anyone talks to him, back once nobody does (music.settle); off the event loop: it's HTTP.
        if music.talking(self, state != "idle"):
            self._music_task = asyncio.create_task(asyncio.to_thread(music.settle))  # kept: unreferenced tasks can vanish
        if state == "idle":
            self.idle_since = time.monotonic()
        await self.ws.send_json({"type": "state", "state": state, **({"again": True} if again else {})})

    async def on_control(self, msg: dict) -> None:
        kind = msg.get("type")
        if kind == "start" and self.state == "idle":
            self._drop_spec()
            if self.role == "satellite":
                # Follow-up windows open automatically after every reply: use a firmer dBFS floor (-43 dBFS)
                # so a background TV across the room doesn't loop forever, while explicit wakes use -52 dBFS.
                follow_up = bool(msg.get("follow_up"))
                self._no_wake = follow_up  # this window opened by itself after a reply: was it said to him? (_run_turn)
                self.endpointer.cfg.min_dbfs = float(
                    os.getenv("VOICE_SAT_FOLLOWUP_MIN_DBFS", "-43.0") if follow_up
                    else os.getenv("VOICE_SAT_VAD_MIN_DBFS", "-52.0")
                )
            elif self._stand:  # like the satellite: a window that opened by itself after a reply
                self._no_wake = bool(msg.get("follow_up"))
            self.endpointer.reset()
            self._buf.clear()
            now = time.monotonic()
            if self._wake_tail and now - self._woke_at < WAKE_TAIL_S + 1:
                self._buf.extend(self._wake_tail)  # "Hey THURSDAY, what's..." in one breath: the words go first
            self._wake_tail = bytearray()
            self._listen_started = now
            self._since_partial, self._partials = 0, []
            # Ignore the first 250 ms of mic audio right after a reply finishes so speaker reverb in the room
            # can't start a phantom turn.
            tail_until = self._play_ended_at + 0.25 if now - self._play_ended_at < 0.3 else 0.0
            self._bc_sent, self._bc_window, self._deaf_until = False, None, tail_until
            self._evals, self._eval_text = [], ""
            self._barge_pcm = bytearray() if msg.get("barge_speech") else None
            self._conversation_id = msg.get("conversation_id") or self._conversation_id
            self._chunked = bool(msg.get("chunked"))
            self._context = msg.get("context")
            self._warm()  # he's talking now: the prefill runs while he does
            await self.set_state("listening")
        elif kind == "playback_started" and self._timing is not None:
            self._timing["speech_end_to_playback_ms"] = _ms(self._speech_end)
            if not self._chunked:  # chunked turns are still synthesizing; log at the end
                self._log_timing()
        elif kind == "playback_ended" and self.state == "speaking":
            self._play_ended_at = time.monotonic()
            if self._timing is not None:
                if msg.get("underruns") is not None:
                    self._timing["client_underruns"] = int(msg["underruns"])
                    self._timing["client_dry_ms"] = int(msg.get("dry_ms") or 0)
                self._log_timing()
            await self.set_state("idle")
        elif kind == "hello":
            # Satellites say so on connect; the alarm scheduler speaks only through them.
            if msg.get("role") == "satellite":
                self.role = "satellite"
                self.device = "satellite"
                # The satellite only streams after the wake word (or in a follow-up window), and far-field
                # speech across a room lands around -40 to -50 dBFS on the HAT mic.
                self.endpointer.cfg.min_dbfs = float(os.getenv("VOICE_SAT_VAD_MIN_DBFS", "-52.0"))
                # Timezone/location for briefings, before any spoken turn sets them.
                self._context = msg.get("context") or self._context
                SATELLITES.add(self)
                logger.info("satellite registered (%d connected, min_dbfs=%.1f)",
                            len(SATELLITES), self.endpointer.cfg.min_dbfs)
                import greetings
                if greetings.clips:  # this hour's wake greetings, so its first wake already has one
                    await self.ws.send_json(greetings.message())
                import night
                await self.ws.send_json(night.message())  # night or day, from the start (night.py)
                self._warm()
            elif self.user["id"] == accounts.OWNER:
                import timers
                await self.ws.send_json(timers.snapshot())  # his page draws running timers from the start
        elif kind == "stand":
            await self._set_stand(bool(msg.get("on")))
        elif kind == "phone_music":
            # The app with "This iPhone" on and voice mode open (2026-12-24): the music comes here, with her voice,
            # so the phone's echo cancellation keeps it out of the mic and voice mode ducks it at once.
            self.phone_music = bool(msg.get("on"))
            if self._aac is not None:
                self._aac.close()
                self._aac = None
            if self.phone_music and msg.get("codec") == "aac":  # ~29 MB an hour instead of 173 (music.AacStream)
                self._aac = music.AacStream(msg.get("kbps"), lambda data: self._queue_music(b"MUA0" + data))
        elif kind == "thought":  # he tapped the dot: she says what was on her mind
            t = _pending_thought(self.user["id"])
            if t and await self.announce(audio=t["audio"], conversation_id=t["cid"], cue="announce"):
                THOUGHTS.pop(self.user["id"], None)
                for s in _his_stands(self.user["id"]) + [self]:
                    try:
                        await s.ws.send_json({"type": "thought", "on": False})
                    except Exception:
                        pass
                logger.info("thought: said on his tap (%r)", t["line"][:60])
        elif kind == "camera" and self.user["id"] == accounts.OWNER:
            was = self._watching
            self._cam_on, self._watching = bool(msg.get("on")), bool(msg.get("on") and msg.get("watch"))
            if self._watching != was:
                asyncio.create_task(asyncio.to_thread(_tell_phone_watching, self._watching))
            if not self._cam_on:
                self._frame = None
            logger.info("camera %s%s", "on" if self._cam_on else "off", ", watching" if self._watching else "")
        elif kind == "frame" and self._cam_on and self.user["id"] == accounts.OWNER:
            jpeg = str(msg.get("jpeg") or "")
            if 0 < len(jpeg) <= FRAME_MAX_B64:
                if msg.get("purpose") == "glance":
                    self._maybe_glance(jpeg)
                else:
                    self._frame = (time.monotonic(), jpeg)
        elif kind == "diag":
            # The phone's own audio state, a few times as voice mode opens: whether its audio runs, the mic is
            # live, it's the home-screen app, how many mic frames it has sent. "Connected but deaf" explains itself.
            logger.info("voice client: %s", " ".join(f"{k}={str(v)[:24]}" for k, v in list(msg.items())[1:10]))
        elif kind == "status" and self.role == "satellite":
            # Room, mic mute, Wi-Fi, wake stats: shown in the web UI's sidebar.
            self.sat_status = {k: v for k, v in msg.items() if k != "type"} | {"seen": time.time()}
            # Satellites send this every 30 s; log it when the wake-word numbers move,
            # so the wake threshold can be tuned from real use (scores per wake / near miss).
            key = (msg.get("wakes"), msg.get("near_misses"), msg.get("barge_ins"))
            if key != getattr(self, "_status_key", None):
                self._status_key = key
                logger.info("satellite %s: wakes=%s near_misses=%s barge_ins=%s threshold=%s "
                            "wake_scores=%s near_miss_scores=%s wifi=%sdBm",
                            msg.get("room"), *key, msg.get("wake_threshold"), msg.get("wake_scores"),
                            msg.get("near_miss_scores"), msg.get("wifi_dbm"))
        elif kind == "overlay_ended" and self._deaf_until:
            self._deaf_until = time.monotonic() + BC_TAIL_S
        elif kind == "stop" and self.state == "listening":
            await self.set_state("idle")  # mic muted
        elif kind == "interrupt":
            # Tap-to-interrupt: drop the turn wherever it is. Cancelling the task
            # closes stream_prompt's HTTP stream, so Ollama stops generating too.
            if self.state in ("thinking", "speaking"):
                self._cut_turn("tap")
            await self.set_state("idle")

    async def on_audio(self, data: bytes) -> None:
        self._buf.extend(data)
        if self.state in ("thinking", "speaking") and self.barge:
            while len(self._buf) >= FRAME_BYTES:
                frame = bytes(self._buf[:FRAME_BYTES])
                del self._buf[:FRAME_BYTES]
                if (soft := self._soft) is not None:  # he's talking over him: interruption, or "mm-hm"?
                    soft["frames"].append(frame)
                    if self.barge.probe(frame):
                        soft["voiced"], soft["silent"] = soft["voiced"] + 1, 0
                    else:
                        soft["silent"] += 1
                    if soft["voiced"] >= SOFT_MAX_FRAMES:
                        self._soft = None
                        logger.info("soft barge-in: still talking after %d ms, a real interruption",
                                    SOFT_MAX_FRAMES * FRAME_MS)
                        await self._barge_in(soft["frames"])
                        break
                    if soft["silent"] >= SOFT_PAUSE_FRAMES and not soft["judging"]:
                        soft["judging"] = True
                        soft["task"] = asyncio.create_task(self._judge_soft(soft))
                    continue
                if (speech := self.barge.feed(frame)) is not None:
                    if SOFT_BARGE and self.state == "speaking":
                        self._soft = {"frames": list(speech), "voiced": 0, "silent": 0, "judging": False}
                        await self.ws.send_json({"type": "duck", "gain": DUCK_GAIN})
                        continue
                    await self._barge_in(speech)
                    break  # the rest of the buffer is listened to below
        if self.state == "idle" and self._stand and self._wake is not None:
            await self._listen_for_wake()
            return
        if self.state != "listening":
            self._buf.clear()  # idle, or no barge-in: the audio is dropped
            return
        while len(self._buf) >= FRAME_BYTES:
            frame = bytes(self._buf[:FRAME_BYTES])
            del self._buf[:FRAME_BYTES]
            if self._deaf_until:
                if time.monotonic() < self._deaf_until:
                    continue  # our clip is playing (the Pi sends silence): not the user going quiet
                self._deaf_until = 0.0
            utterance = self.endpointer.feed(frame)
            if utterance is not None:
                if self._pause:
                    self._log_pause("ended", self._pause["applied"] * FRAME_MS)
                self._barge_pcm = None
                self._speech_end = time.monotonic()
                self._said = None  # the last turn's; this one's starts with its reply
                if self._eval and not self._eval.done():
                    self._eval.cancel()  # they're done talking: don't share the GPU with the real reply
                if self.barge:
                    self.barge.reset()
                await self.set_state("thinking")
                self._turn = asyncio.create_task(self._run_turn(utterance, self._take_spec()))
                return
            ep = self.endpointer
            if (w := self._word) and ep.in_speech:
                if ep.voiced > w["voiced"]:  # he found it himself: a guess still running would only take GPU
                    if w["task"] and not w["task"].done():
                        w["task"].cancel()
                elif w["task"] is None and ep.silence_frames >= WORD_PAUSE_FRAMES:
                    import agent_stream
                    w["task"] = asyncio.create_task(agent_stream.guess_word(self.user, self._conversation_id,
                                                                            w["partial"], self._context))
            if self._pause and ep.in_speech:
                if ep.voiced > self._pause["voiced"]:
                    self._log_pause("continued", self._pause["max_sil"] * FRAME_MS)
                else:
                    self._pause["max_sil"] = max(self._pause["max_sil"], ep.silence_frames)
            if ep.in_speech:
                self._barge_pcm = None
                missions.touch()
            elif getattr(self, "_barge_pcm", None) is not None:
                self._barge_pcm.extend(frame)
                # If the user barged in with a short "thank you" / "never mind" (~0.6 s) that already
                # ended inside the AEC-cancelled preroll before Silero's 5-frame start_prob fired,
                # transcribe the 1.5 s barge-in buffer directly instead of hanging in listening for 8 s.
                if len(self._barge_pcm) >= 48 * FRAME_BYTES:
                    barge_bytes, self._barge_pcm = bytes(self._barge_pcm), None
                    self._speech_end = time.monotonic()
                    self._said = None
                    await self.set_state("thinking")
                    self._turn = asyncio.create_task(self._run_turn(barge_bytes, barge_fallback=True))
                    return
            # Early closer check: if a speculative or early snapshot already transcribed a closer
            # ("never mind", "thank you", "stop"), end the conversation immediately without waiting
            # for 600 ms of silence (which a background TV can prevent indefinitely).
            if ep.in_speech and self._spec and self._spec[0].done() and not getattr(self._spec[0], "_closer_checked", False):
                spec_task = self._spec[0]
                spec_task._closer_checked = True
                spec_text = (spec_task.result() if not spec_task.cancelled() and spec_task.exception() is None else "").strip()
                if _is_closer(spec_text):
                    self._drop_spec()
                    if self._eval and not self._eval.done():
                        self._eval.cancel()
                    self.endpointer.reset()
                    self._buf.clear()
                    self.heard_at = time.monotonic()
                    await self.ws.send_json({"type": "transcript", "text": spec_text})
                    logger.info("closer (early) %r: conversation over, back to the wake word", spec_text)
                    await self.set_state("idle")
                    return
            # Once per pause (or once at ~1.2 s of continuous speech if a background TV prevents a pause):
            if ep.in_speech and ep.silence_frames == SPECULATE_FRAMES and (self._spec is None or self._spec[0].done()):
                self._drop_spec()
                self._spec = (asyncio.create_task(self._transcribe(ep.snapshot())), ep.voiced)
            elif ep.in_speech and ep.voiced == 38 and self._spec is None:
                self._spec = (asyncio.create_task(self._transcribe(ep.snapshot())), -1)
            if PARTIAL_FRAMES and ep.in_speech:
                self._since_partial += 1
                # One at a time: a partial still running is skipped, never queued behind.
                if self._since_partial >= PARTIAL_FRAMES and (self._partial is None or self._partial.done()):
                    self._since_partial = 0
                    self._partial = asyncio.create_task(self._log_partial(ep.snapshot()))
            if (SMART_ENDPOINT and ep.in_speech and self._end_set != ep.voiced and self._spec
                    and self._spec[1] == ep.voiced and self._spec[0].done()):
                self._end_set = ep.voiced  # once per pause
                spec = self._spec[0]
                text = spec.result() if not spec.cancelled() and spec.exception() is None else ""
                frames = _end_frames_for(text)
                # A plain "next" while he cooks is as finished as a question, and never reaches the model.
                cook_move = self.user["id"] == accounts.OWNER and cook.wants(text) is not None
                if cook_move:
                    frames = QUICK_END_FRAMES
                if PREFILL_AHEAD and not cook_move and text.strip() and self._conversation_id and \
                        (self._prefill is None or self._prefill.done()):
                    import agent_stream
                    self._prefill = asyncio.create_task(agent_stream.prefill_ahead(
                        self.user, self._conversation_id, text,
                        no_wake=self._no_wake and (self.role == "satellite" or self._stand),
                        ctx=self._context))  # exactly as _respond will ask, or the prefixes part ways
                if PITCH_ENDPOINT != "off" and not cook_move and self.user["id"] == accounts.OWNER and text.strip():
                    frames = self._pitch_end(ep, text, frames)
                if frames is not None:
                    ep.end_frames = frames
                    logger.info("smart endpoint: %d ms after %r", frames * FRAME_MS, text[-50:])
                    if frames == HOLD_END_FRAMES:
                        self._bc_window = (ep.voiced, text)  # mid-thought: the moment a listener says "mm"
                        if WORD_HELP != "off" and self.user["id"] == accounts.OWNER and is_searching(text):
                            self._word = {"voiced": ep.voiced, "partial": text, "task": None}
            if ep.in_speech and ep.silence_frames == BC_PAUSE_FRAMES and EVALUATOR and self._spec \
                    and self._spec[0].done() and not self._spec[0].cancelled() and self._spec[0].exception() is None:
                self._start_eval(self._spec[0].result(), ep.voiced * FRAME_MS)
            if (BACKCHANNEL and ep.in_speech and self._bc_window and self._bc_window[0] == ep.voiced
                    and ep.silence_frames >= BC_PAUSE_FRAMES):
                text, self._bc_window = self._bc_window[1], None
                await self._maybe_backchannel(text)
        if not self.endpointer.in_speech and time.monotonic() - self._listen_started > NO_SPEECH_TIMEOUT_S:
            await self.set_state("idle")

    async def _maybe_backchannel(self, text: str) -> None:
        """A listener's "mm" / "right" in a mid-thought pause (BACKCHANNEL): the smart endpoint read the pause's
        transcript as unfinished ("...and, um") and is holding the turn open, so the clip lands in a pause he means
        to fill. (Until 2026-11-10 it waited for a fresh transcript within 150 ms of the pause, which a long
        utterance never makes: 0 backchannels in 3 days.) At most one every BC_GAP_S."""
        now, ep = time.monotonic(), self.endpointer
        if now - self._bc_at < BC_GAP_S or ep.voiced < BC_MIN_FRAMES:
            return
        text = text.strip()
        if not text or text.endswith("?") or _is_closer(text):
            return  # a question wants an answer, not "Mm."
        clip = random.choice([c for c in BC_CLIPS if c != self._bc_clip])
        self._bc_sent, self._bc_at, self._bc_clip = True, now, clip
        if self.role == "satellite":
            self._deaf_until = now + BC_DEAF_MAX_S  # no echo cancellation on the Pi: don't hear our own "mm"
        await self.ws.send_json({"type": "overlay", "clip": clip, "gain": BC_GAIN,
                                 "voice": self._style().get("voice") or "leo"})
        # Logged only: a backchannel is never an assistant turn in the conversation.
        logger.info("backchannel %r at %d ms of speech, after ...%r", clip, ep.voiced * FRAME_MS, text[-60:])

    def _take_spec(self) -> asyncio.Task | None:
        """The speculative transcript, if the user stayed silent since it was taken."""
        spec, self._spec = self._spec, None
        if spec and spec[1] == self.endpointer.last_voiced:
            return spec[0]
        if spec:
            spec[0].cancel()
        return None

    def _drop_spec(self) -> None:
        if self._spec:
            self._spec[0].cancel()
            self._spec = None

    async def _judge_soft(self, soft: dict) -> None:
        """He talked over THURSDAY briefly and stopped: a listener's noise ("yeah", "mm-hm", a laugh: Parakeet
        writes nothing for a cough) means carry on at full voice; anything else is an interruption."""
        try:
            text = await asyncio.wait_for(self._transcribe(b"".join(soft["frames"])), 1.2)
        except Exception:
            text = None  # unsure: treat it as an interruption, the safe side
        if self._soft is not soft:
            return  # decided meanwhile (he kept talking, or the turn ended)
        self._soft = None
        said = (text or "").strip()
        if text is not None and (not said or _LISTENER_NOISE.fullmatch(said)):
            await self.ws.send_json({"type": "duck", "gain": 1.0})
            logger.info("soft barge-in: %r is a listener's noise, carrying on", said)
            return
        logger.info("soft barge-in: %r, an interruption", said[:60])
        await self._barge_in(soft["frames"])

    async def _hold_on(self, timing: dict) -> bool:
        """He stopped her with "wait": "Yeah?" at once, then she listens (HOLD). False: no clip, a normal turn."""
        style = self._style()
        if not self._chunked or style.get("whisper") or (clip := pick_filler("_hold", style.get("voice", "leo"))) is None:
            return False
        if style.get("volume", 1.0) < 1.0:
            clip = rocky_voice.scale_wav(clip, style["volume"])
        self._barged_at = 0.0
        timing["hold"] = True
        self._timing = timing
        await self.set_state("speaking")
        await self._send_audio(clip)
        await self.ws.send_json({"type": "audio_end", "chunks": 1})
        logger.info("held on: %r after he cut in", _last_filler)
        return True

    async def _barge_in(self, speech: list[bytes]) -> None:
        """The user talked over her: stop, and listen from where they started."""
        self._barged_at = time.monotonic()  # a bare "wait" now gets "yeah?" (HOLD)
        self._cut_turn("voice")
        await self.ws.send_json({"type": "barge_in"})
        self._drop_spec()
        self.endpointer.reset()
        for frame in speech:  # replayed, so the endpointer has the first words too
            self.endpointer.feed(frame)
        self._listen_started = time.monotonic()
        await self.set_state("listening")

    def _cut_turn(self, how: str) -> None:
        """Cancel the turn (LLM and TTS stop with it) and keep only the part of
        her reply the user heard in the saved history."""
        at = time.monotonic()
        finished = self._turn is None or self._turn.done()
        if not finished:
            self._turn.cancel()
        self._timing = None
        said, self._said = self._said, None
        if said is None:
            logger.info("turn interrupted (%s) in state %s, before the reply", how, self.state)
            return
        if finished and all(seg.get("done") and seg["end"] <= at for seg in said):
            return  # she had already said all of it
        heard = self._heard(said, at)
        total = sum(len(seg["text"].split()) for seg in said)
        logger.info("turn interrupted (%s) in state %s; heard %d of %d+ words",
                    how, self.state, len(heard.split()), total)
        record_cut_off(self._conversation_id, strip_voice_tags(heard), self.user["id"])

    def _heard(self, said: list[dict], at: float) -> str:
        out = []
        for seg in said:
            start = seg.get("start")
            if start is None or start >= at:
                break
            if seg.get("done") and at >= seg["end"]:
                out.append(seg["text"])
                continue
            # Mid-piece: words in proportion to the time played. A piece still being
            # generated has an unknown length; estimate it from her speaking rate.
            dur = seg["end"] - start
            if not seg.get("done"):
                dur = max(dur, len(seg["text"]) / self._chars_per_s)
            words = seg["text"].split()
            out.append(" ".join(words[: int(len(words) * (at - start) / dur)]))
            break
        return " ".join(w for w in out if w)

    def _segment(self, text: str) -> dict:
        seg = {"text": text}
        if self._said is not None:
            self._said.append(seg)
        return seg

    async def _send_audio(self, wav: bytes, seg: dict | None = None) -> None:
        """Every WAV goes through here, so the play clock covers fillers too."""
        start = max(self._play_end, time.monotonic())
        self._play_end = start + _wav_seconds(wav)
        if seg is not None:
            if "start" not in seg:
                # Live captions: the text of the WAVs that follow, until the next caption.
                await self.ws.send_json({"type": "caption", "text": seg["text"],
                                         "cps": round(self._chars_per_s, 1)})
            seg.setdefault("start", start)
            seg["end"] = self._play_end
        if self.role == "satellite":
            wav = self._lift(wav)  # louder in the room (_Lift)
        await self.ws.send_bytes(wav)

    async def _run_turn(self, pcm: bytes, spec: asyncio.Task | None = None, barge_fallback: bool = False) -> None:
        timing = {
            "speech_ms": len(pcm) // 2 * 1000 // SAMPLE_RATE,
            "endpoint_wait_ms": self.endpointer.cfg.end_silence_ms,
        }
        stage, input_desc, started = "STT", f"{len(pcm) // 1024} KB PCM", time.monotonic()
        try:
            text = None
            if spec:
                try:
                    text = await spec
                    timing["stt_spec"] = "hit"
                except asyncio.CancelledError:
                    raise
                except Exception:  # the speculative call failed: transcribe normally
                    timing["stt_spec"] = "failed"
            if text is None:
                text = await self._transcribe(pcm)
            timing["stt_ms"] = _ms(started)  # from the endpoint; ~0 when the speculative transcript was ready
            if not text:
                if barge_fallback:
                    await self.set_state("idle")
                    return
                # A mumble or a false wake isn't a failure: end the turn quietly (the satellite's close
                # sound), not "something breaks on my side" (it did, until 2026-11-06).
                # Clear sound but no words is usually him laughing at what THURSDAY said (Parakeet writes nothing
                # for a laugh): a person keeps the conversation open. Once in a row, so a TV can't hold it open.
                if _voiced_ms(pcm) >= 400 and not self._nonverbal:
                    self._nonverbal = True
                    logger.info("a sound but no words (a laugh?): still listening")
                    await self.set_state("idle", again=True)
                    await self._laugh_back(pcm)
                    return
                logger.info("no speech recognized; back to idle")
                await self.set_state("idle")
                return
            self._nonverbal = False
            self.heard_at = time.monotonic()
            self._log_word_guess(text)
            self._log_partials_vs(text)
            self._log_evals(text, len(pcm) // 32)
            await self.ws.send_json({"type": "transcript", "text": text})
            if _is_closer(text) and not (self.user["id"] == accounts.OWNER and cook.wants(text)):  # "I'm done, next"
                # Idle without a reply: the satellite goes back to the wake word, no follow-up window.
                logger.info("closer %r: conversation over, back to the wake word", text)
                await self.set_state("idle")
                return
            if time.monotonic() - self._barged_at < HOLD_WINDOW_S and _HOLD.fullmatch(text) and \
                    await self._hold_on(timing):
                return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await self._fail(stage, f"{type(exc).__name__}: {exc}", input_desc, started)
            return
        if SPEAKER_ID != "off" and self.role == "satellite":
            self._speaker_task = asyncio.create_task(self._log_speaker(pcm, text))  # kept: unreferenced tasks can vanish
            if SPEAKER_ID == "enforce":  # sensitive tools this turn wait for the verdict (speaker.gate)
                speaker.CURRENT.set(self._speaker_task)
            if self._no_wake and SPEAKER_ID == "enforce":
                # No wake word: a voice that's clearly someone else's is someone else's conversation. ~50-150 ms,
                # follow-up turns only.
                try:
                    who = await asyncio.wait_for(asyncio.shield(self._speaker_task), timeout=0.5)
                except asyncio.TimeoutError:
                    who = None
                if who and who.get("verdict") == "unknown":
                    logger.info("follow-up not for me: another voice (score %.2f)", who.get("score", 0))
                    timing["skipped"] = "voice"
                    self._timing = timing
                    self._log_timing()
                    await self.set_state("idle")
                    return
        note, level = delivery(pcm, text, self._level_base if self._level_turns >= 2 else None)
        if level is not None:
            self._level_base = level if self._level_base is None else 0.8 * self._level_base + 0.2 * level
            self._level_turns += 1
        if (tone := self._tone(pcm, text)):
            note = f"{note} {tone}" if note else tone
        if note:
            logger.info("delivery: %s", note[:80])
        await self._respond(text, timing, no_wake=self._no_wake and (self.role == "satellite" or self._stand),
                            delivery=note)

    def _maybe_glance(self, jpeg: str) -> None:
        """A watch frame: looked at only if nobody's talking, none is running, and the last was GLANCE_EVERY_S ago."""
        now = time.monotonic()
        if not self._watching or (self._glance and not self._glance.done()) or now - self._glanced_at < GLANCE_EVERY_S:
            return
        if any(_busy(s) for s in SESSIONS):
            return  # a conversation has the GPU: this one can wait for the next frame
        if now < self._watch_paused_until and now - self._glanced_at < watch.PAUSE_S:
            return  # someone else was here: one look every PAUSE_S to see whether they've gone
        self._glanced_at = now
        self._glance = asyncio.create_task(self._look(jpeg))

    async def _look(self, jpeg: str) -> None:
        try:
            got = await asyncio.to_thread(watch.glance, jpeg)
            what = await asyncio.to_thread(watch.record, got)
        except Exception as exc:
            logger.info("watch: glance failed (%s)", type(exc).__name__)
            return
        paused = what == "pause"
        if what == "seen":
            self._maybe_speak_up(got)
        self._watch_paused_until = time.monotonic() + watch.PAUSE_S if paused else 0.0
        if paused != self._watch_paused:  # what the page shows, not the timer: a pause that ran out still says "paused"
            self._watch_paused = paused
            await self.ws.send_json({"type": "watch", "paused": paused})
        logger.info("watch: %s", "someone else is here: paused" if paused else what)

    def _maybe_speak_up(self, g: dict) -> None:
        """After a glance: maybe she says something unprompted (watch.may_speak's rules, then her own call)."""
        import night
        now = time.monotonic()
        if now - self._considered_at < watch.CONSIDER_EVERY_S or night.is_night() or self.state != "idle":
            return
        last_talk = time.time() - (now - max(self.heard_at or 0.0, self._spoke_until or 0.0))
        if not watch.may_speak(g, last_talk):
            return
        self._considered_at = now
        asyncio.create_task(self._speak_up(int((time.time() - last_talk) // 60)))

    async def _speak_up(self, quiet_min: int) -> None:
        import agent_stream
        line = await agent_stream.speak_up_line(self.user, self._conversation_id, self._context, quiet_min)
        if not line or self.state != "idle":
            return
        audio = await synthesize_ahead(self.http, line, self._style())
        if audio and await self.announce(audio=audio, cue="announce", conversation_id=self._conversation_id):
            watch.mark_spoke()
            if self._conversation_id:  # in the conversation, so his answer has it
                initalize_db().log_message(role="assistant", content=line, conversation_id=self._conversation_id)
            logger.info("watch: she spoke up: %r", line[:80])

    def _music_here(self) -> None:
        """From her music tool's thread: tell this phone's page to start playing (it asked for the music)."""
        loop = self._loop
        if loop is not None:
            asyncio.run_coroutine_threadsafe(self.ws.send_json({"type": "music_here"}), loop)

    async def _set_stand(self, on: bool) -> None:
        """Stand mode on or off for this session (the page's stand button)."""
        import wake
        if on and not wake.available(STAND_WAKE_MODEL):
            await self.ws.send_json({"type": "stand", "on": False, "error": "no wake model on the Mac (brain/wake)"})
            return
        self._stand = on
        if on and self._wake is None:
            self._wake = await asyncio.to_thread(wake.WakeWord, STAND_WAKE_MODEL, STAND_LEVEL_DBFS)
        self._wake_run, self._wake_tail = 0, bytearray()
        if self._wake is not None:
            self._wake.reset()
        logger.info("stand mode %s", "on" if on else "off")
        await self.ws.send_json({"type": "stand", "on": on})
        if on and _pending_thought(self.user["id"]):
            await self.ws.send_json({"type": "thought", "on": True})

    async def _listen_for_wake(self) -> None:
        """Idle in stand mode: his mic goes to the wake word; after a wake, it's kept for the turn (WAKE_TAIL_S)."""
        data, self._buf = bytes(self._buf), bytearray()
        if not data:
            return
        if self._woke_at and time.monotonic() - self._woke_at < WAKE_TAIL_S:
            self._wake_tail.extend(data)  # waiting for the page's "start": his first words
            return
        now = time.monotonic()
        for score in self._wake.feed(data):
            self._wake_best = max(self._wake_best, score)
            if 0.15 <= score < STAND_WAKE_THRESHOLD and now - self._near_at > 2:
                self._near_at = now
                logger.info("stand: near miss (score %.2f, gain x%.1f)", score, self._wake.gain)
            self._wake_run = self._wake_run + 1 if score >= STAND_WAKE_THRESHOLD else 0
            if self._wake_run >= STAND_WAKE_FRAMES:
                self._wake_run, self._woke_at, self._wake_tail = 0, time.monotonic(), bytearray()
                self._wake.reset()
                logger.info("stand: wake (score %.2f)", score)
                await self.ws.send_json({"type": "wake"})
                return
        if now - self._wake_report >= 60:  # once a minute while waiting: how loud he comes in, how close it got
            level = 20 * np.log10(max(self._wake.loud, default=1e-9) / 32768)
            logger.info("stand: waiting, mic peak %.1f dBFS, gain x%.1f, best score %.2f", level, self._wake.gain,
                        self._wake_best)
            self._wake_report, self._wake_best = now, 0.0

    async def _laugh_back(self, pcm: bytes) -> None:
        """He laughed at what she just said: she laughs with him (LAUGH_BACK)."""
        import night
        if time.monotonic() - self._spoke_until > LAUGH_WINDOW_S:
            return
        if not (clip := laugh_clip(pcm, self._bc_clip)):
            return
        if self.user["id"] == accounts.OWNER:  # what landed (mind.learn_from_him), night or day, laughed back or not
            mind.log_reaction(self.user["id"], self._conversation_id, "laughed")
        if not LAUGH_BACK or self._style().get("voice") != "tara" or night.is_night():
            return
        # Organic (2026-12-24, "the laugh felt pre-recorded and scripted"): a small chuckle, not a full recorded laugh,
        # at most once every LAUGH_BACK_GAP_S and then only some of the time, like a friend who doesn't laugh at
        # every single thing.
        if time.monotonic() - self._laughed_back_at < LAUGH_BACK_GAP_S or random.random() > LAUGH_BACK_ODDS:
            return
        self._laughed_back_at = time.monotonic()
        clip = "chuckle"
        self._bc_clip = clip
        if self.role == "satellite":
            self._deaf_until = time.monotonic() + LAUGH_DEAF_S
        await self.ws.send_json({"type": "overlay", "clip": clip, "gain": 1.0, "voice": "tara", "laugh": True})
        logger.info("laughing with him: %r after %d ms of his laugh", clip, _voiced_ms(pcm))

    def _pitch_end(self, ep, text: str, frames: int | None) -> int | None:
        """The pitch's say on this pause (PITCH_ENDPOINT): logged always, acted on only when "on"."""
        kind = "question" if frames == QUICK_END_FRAMES else "trailing" if frames == HOLD_END_FRAMES else "statement"
        try:
            fall = final_fall(ep.snapshot())
        except Exception:
            logger.warning("pitch fall failed", exc_info=True)
            fall = None
        pitch = None
        if kind == "statement" and fall is not None:
            pitch = PITCH_END_FRAMES if fall >= PITCH_FALL_ST else PITCH_HOLD_FRAMES if fall <= PITCH_LEVEL_ST else None
        use = pitch if PITCH_ENDPOINT == "on" and pitch is not None else frames
        self._pause = {"voiced": ep.voiced, "kind": kind, "fall": fall, "words": len(text.split()),
                       "decided_ms": ep.silence_frames * FRAME_MS, "max_sil": ep.silence_frames,
                       "pitch_ms": pitch * FRAME_MS if pitch else None,
                       "applied": use if use is not None else ep.end_frames}
        if pitch is not None:
            logger.info("pitch endpoint (%s): fall %.1f st -> %d ms", PITCH_ENDPOINT, fall, pitch * FRAME_MS)
        return use

    def _log_pause(self, outcome: str, silence_ms: int) -> None:
        """One pause's numbers (no words) and what happened: he went on, or the turn ended."""
        p, self._pause = self._pause, None
        row = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "mic": self.role or "web",
               "mode": PITCH_ENDPOINT, "outcome": outcome, "silence_ms": silence_ms,
               **{k: p[k] for k in ("kind", "fall", "words", "decided_ms", "pitch_ms")},
               "applied_ms": p["applied"] * FRAME_MS}
        try:
            with open(_ENDPOINT_LOG, "a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")
        except OSError:
            logger.warning("pause log not saved", exc_info=True)

    def _tone(self, pcm: bytes, text: str) -> str | None:
        """His pitch, range and pauses against his own normal on this mic (VoiceNorm). Only his turns teach it: the
        owner's connection, and never a voice the speaker check already called someone else's. ~3 ms."""
        if self.user["id"] != accounts.OWNER:
            return None
        task = getattr(self, "_speaker_task", None)
        if task and task.done() and not task.cancelled() and not task.exception() and \
                (task.result() or {}).get("verdict") == "unknown":
            return None
        try:
            feats = prosody(pcm, text)
            if not feats:
                return None
            mic = self.role or "web"
            z = _VOICE_NORM.z(mic, feats)
            self._tempo = tempo_for(z, self._tempo)
            note = tone_note(feats, z)
            if MOOD_TURNS and note and "lower and flatter" in note:
                self._mood = ("tender", MOOD_TURNS)  # he sounds down: gentle from this reply on
            _VOICE_NORM.add(mic, feats, z, note)
            return note
        except Exception:
            logger.warning("tone reading failed", exc_info=True)
            return None

    async def _log_speaker(self, pcm: bytes, text: str) -> dict | None:
        """Who the voice sounds like, logged with the turn (no words: just the first few); the verdict is
        what speaker.gate checks in enforce mode."""
        try:
            started = time.monotonic()
            who = await asyncio.to_thread(speaker.identify, pcm)
            # "Yeah." / "Sure." is too little voice to judge (a third of turns, 2026-11-05 logs). Within one
            # conversation, the last confident match still stands; a longer unknown clip ends it.
            last_user, last_at = self._speaker_last
            if who["verdict"] == "match":
                self._speaker_last = (who["user"], time.monotonic())
            elif who.get("short") and last_user and time.monotonic() - last_at < SPEAKER_CARRY_S:
                who = {**who, "verdict": "carried", "user": last_user}
            elif not who.get("short"):
                self._speaker_last = (None, 0.0)
            logger.info("speaker (%s): %s %s score=%.2f (%d ms, %.1f s of audio) %r", SPEAKER_ID, who["verdict"], who["user"] or "-",
                        who["score"], _ms(started), len(pcm) / 2 / SAMPLE_RATE, " ".join(text.split()[:3]))
            # Kept across rebuilds (docker logs aren't): verdict, score, length, time. Never his words.
            with open(os.path.join(os.getenv("THURSDAY_BRAIN_DIR", "brain"), "speaker_shadow.log"), "a") as f:
                f.write(f"{datetime.now(timezone.utc).isoformat(timespec='seconds')} {who['verdict']} {who['user'] or '-'} "
                        f"{who['score']:.2f} {len(pcm) / 2 / SAMPLE_RATE:.1f}s\n")
            return who
        except Exception as exc:  # unrecognised then: sensitive tools say no, chat goes on
            logger.info("speaker: failed: %s", type(exc).__name__)
            return None

    async def _respond(self, text: str, timing: dict, mode: str = "voice", context: dict | None = None,
                       no_wake: bool = False, delivery: str | None = None) -> None:
        """LLM + TTS for one user message, or for a prompt the server writes
        itself (the alarm briefing's live fallback)."""
        stage, input_desc, started = "LLM", f"{len(text)} chars", time.monotonic()
        slow = asyncio.create_task(self._slow_hm(timing)) if SLOW_HM_S and mode == "voice" and self._chunked else None
        try:
            # Chunked clients get one WAV per piece, synthesized while the LLM
            # is still writing; the rest get the whole reply as one WAV.
            chunker = SentenceChunker() if self._chunked else None
            speaker = asyncio.create_task(self._speak_chunks(chunker, timing)) if chunker else None
            self._said = None
            self._turn_tools = False
            telephony.FROM_SATELLITE.set(self.role == "satellite")  # where a call's report gets spoken
            music.ORIGIN.set(self.device)  # "play X" plays where he asked from
            music.HERE.set(self._music_here)
            budget = reply_budget(text, mode) if chunker else None
            mine = recent_replies(self._conversation_id)
            ask_ok = ask_allowed(text, mine)  # backstops only: she sees her habits first (agent_stream.turn_notes)
            backstop = checkin_backstop(text, mine)
            gate = _QuestionGate(delivery=backstop, ask_ok=ask_ok)
            spoken, cut, exact = "", False, False
            frame = self._frame if mode == "voice" and self._cam_on else None
            camera = frame[1] if frame and time.monotonic() - frame[0] <= CAMERA_FRAME_MAX_S else None
            replies = stream_prompt(text, mode=mode, conversation_id=self._conversation_id,
                                    context=self._context if context is None else context, user=self.user,
                                    no_wake=no_wake, **({"delivery": delivery} if delivery else {}),
                                    **({"camera": camera} if camera else {}))
            try:
                speak_text = ""
                async for ev in replies:
                    if ev["type"] == "skip":  # said in the room, not to him: no reply, back to the wake word
                        logger.info("follow-up not for me: %r", " ".join(text.split()[:6]))
                        timing["skipped"] = "content"
                        self._said = None
                        if speaker:
                            speaker.cancel()
                        await self.set_state("idle")
                        self._timing = timing
                        self._log_timing()
                        return
                    if ev["type"] == "conversation":
                        self._conversation_id = ev["id"]
                        await self.ws.send_json(ev)
                    elif ev["type"] == "delta":
                        timing.setdefault("llm_ttft_ms", _ms(started))
                        if self._said is None:
                            self._said = []
                        piece = ev["text"]
                        exact = exact or bool(ev.get("exact"))  # a recipe step (cook.line): all of it, as written
                        if budget and not exact:
                            before, spoken = len(spoken), spoken + piece
                            if (end := budget_end(spoken, budget)) is not None:
                                piece, spoken, cut = spoken[before:end], spoken[:end], True
                        if chunker and piece and (piece := piece if exact else gate.feed(piece)):
                            chunker.feed(piece)
                        if cut:
                            break  # said enough: hand the turn back (the LLM stops below)
                    elif ev["type"] == "gesture":  # body language: the device acts it out (voice orb now, Reachy later)
                        await self.ws.send_json({"type": "body", "gesture": ev["name"]})
                    elif ev["type"] == "deliberating":
                        if chunker and mode not in ("briefing", "wake"):
                            await self._say_filler("_deliberate", timing)
                    elif ev["type"] == "tool":
                        self._turn_tools = True
                        if self._said is None:
                            self._said = []
                        await self.ws.send_json({"type": "tool", "name": ev["name"]})
                        if chunker and mode not in ("briefing", "wake"):
                            await self._say_filler(ev["name"], timing)
                    elif ev["type"] == "done":
                        speak_text = ev["reply"]
                        if ev["timing"].get("prefill"):
                            timing["llm_prefill"] = "+".join(ev["timing"]["prefill"])
                if cut:
                    await replies.aclose()  # closes Ollama's stream: no tokens written past what's said
                    speak_text = strip_voice_tags(spoken).strip()
                    timing["budget_cut"] = f"{len(speak_text)}/{budget}"
                    record_spoken(self._conversation_id, speak_text, self.user["id"])
                    logger.info("reply budget: said %d chars of a %d budget, turn handed back", len(speak_text), budget)
                timing["llm_ms"] = _ms(started)
                await self.ws.send_json({"type": "reply", "text": speak_text})
                if speaker:
                    if rest := gate.flush():
                        chunker.feed(rest)
                    chunker.close()
                    sent = await speaker
                    if gate.changed and speak_text and not cut:  # history holds what was said
                        record_spoken(self._conversation_id, humanize(speak_text, backstop, ask_ok), self.user["id"])
                    if sent == 0:
                        await self.set_state("idle")
                        self._timing = timing
                        self._log_timing()
                    return
            finally:
                if speaker and not speaker.done():
                    speaker.cancel()

            stage, input_desc, started = "TTS", f"{len(speak_text)} chars", time.monotonic()
            audio = await self._synthesize(speak_text)
            timing["tts_ms"] = _ms(started)
            if not audio:
                await self.set_state("idle")
                self._timing = timing
                self._log_timing()
                return

            # Store before sending: the client's playback_started can arrive
            # while send_bytes is still yielding to the event loop.
            self._timing = timing
            await self.set_state("speaking")
            timing["speech_end_to_audio_sent_ms"] = _ms(self._speech_end)
            seg = self._segment(speak_text)
            await self._send_audio(audio, seg)
            seg["done"] = True
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await self._fail(stage, f"{type(exc).__name__}: {exc}", input_desc, started)
        finally:
            if slow:
                slow.cancel()
            self._carry_mood(" ".join(str(seg.get("text", "")) if isinstance(seg, dict) else str(seg)
                                      for seg in self._said or []))

    def _log_word_guess(self, final: str) -> None:
        """WORD_HELP's shadow log: her guess in his searching pause, and whether he then said it."""
        w, self._word = self._word, None
        if not w or not w["task"] or not w["task"].done() or w["task"].cancelled() or not (guess := w["task"].result()):
            return
        row = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "mode": WORD_HELP, "guess": guess,
               "said_next": " ".join(final.split()[len(w["partial"].split()):][:6]),
               "hit": word_hit(guess, w["partial"], final)}
        logger.info("word help (%s): guessed %r, %s", WORD_HELP, guess, "hit" if row["hit"] else "miss")
        try:
            with open(_WORD_LOG, "a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")
        except OSError:
            pass

    def _carry_mood(self, reply: str) -> None:
        """After a reply: a new feeling starts MOOD_TURNS replies of it; otherwise the last one fades by one."""
        if MOOD_TURNS and (mood := mood_of(reply)):
            self._mood = (mood, MOOD_TURNS)
        elif self._mood:
            self._mood = (self._mood[0], self._mood[1] - 1) if self._mood[1] > 1 else None

    async def _slow_hm(self, timing: dict) -> None:
        """Her "hm" when the reply is slow to start (SLOW_HM_S after he stopped talking)."""
        import night
        await asyncio.sleep(max(0.0, SLOW_HM_S - (time.monotonic() - (self._speech_end or time.monotonic()))))
        if self.state == "thinking" and "llm_ttft_ms" not in timing and self._style().get("voice") == "tara" \
                and not night.is_night():
            await self._say_filler("_slow", timing)

    async def _log_partial(self, pcm: bytes) -> None:
        """What the user has said so far, while they're still talking (full duplex, slice 2: logged only)."""
        started = time.monotonic()
        try:
            text = await self._transcribe(pcm)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.info("partial STT failed: %s", type(exc).__name__)
            return
        speech_ms = len(pcm) // 32  # 16 kHz int16
        self._partials.append((speech_ms, text))
        if EVALUATOR:
            self._start_eval(text, speech_ms)
        logger.info("partial at %d ms of speech: stt_ms=%d %r", speech_ms, _ms(started), text)

    def _start_eval(self, text: str, speech_ms: int) -> None:
        """Ask the evaluator about what's been said so far (one call at a time, never the same text twice)."""
        text = text.strip()
        if text == self._eval_text or (self._eval and not self._eval.done()):
            return
        self._eval_text = text
        self._eval = asyncio.create_task(self._shadow_eval(text, speech_ms))

    async def _shadow_eval(self, text: str, speech_ms: int) -> None:
        started = time.monotonic()
        decision = await interject.evaluate(self.http, text)
        if decision is None:
            return
        self._evals.append((speech_ms, decision))
        if decision["action"] == "INTERJECT":
            logger.info("evaluator (shadow): INTERJECT %s at %d ms of speech, eval_ms=%d: ...%r%s", "+".join(decision["why"]),
                        speech_ms, _ms(started), text[-80:], f" (truth: {decision['truth']!r})" if decision["truth"] else "")

    def _log_evals(self, final: str, speech_ms: int) -> None:
        """Per utterance: where the evaluator would have cut in, and how much more the user said after."""
        if not EVALUATOR:
            return
        hits = [ms for ms, d in self._evals if d["action"] == "INTERJECT"]
        logger.info("evaluator (shadow): %d calls, interject at %s of %d ms of speech: %r", len(self._evals),
                    hits or "never", speech_ms, final[:120])
        self._evals, self._eval_text = [], ""

    def _log_partials_vs(self, final: str) -> None:
        """How much of the final transcript the last partial already had: what an evaluator would have seen."""
        if not self._partials:
            return
        words = lambda s: re.findall(r"[a-z0-9']+", s.lower())
        last_ms, last = self._partials[-1]
        fin, got = words(final), words(last)
        shared = sum(1 for a, b in zip(fin, got) if a == b)  # leading words that already matched
        logger.info("partials: %d, last at %d ms had %d/%d of the final words in place", len(self._partials),
                    last_ms, shared, len(fin))
        self._partials = []

    async def _transcribe(self, pcm: bytes) -> str:
        files = {"audio": ("utterance.wav", _pcm_to_wav(pcm), "audio/wav")}
        try:
            resp = await self.http.post(f"{STT_BASE_URL}/transcribe", files=files, timeout=STT_TIMEOUT)
        except httpx.ConnectError:
            if not STT_FALLBACK_URL:
                raise
            logger.warning("STT at %s unreachable; using %s", STT_BASE_URL, STT_FALLBACK_URL)
            resp = await self.http.post(f"{STT_FALLBACK_URL}/transcribe", files=files, timeout=STT_TIMEOUT)
        resp.raise_for_status()
        payload = resp.json()
        if not payload.get("ok"):
            raise RuntimeError(payload.get("error") or "STT returned ok=false")
        return str(payload.get("text") or "").strip()

    async def _speak_chunks(self, chunker: SentenceChunker, timing: dict) -> int:
        """Pull pieces from the chunker, synthesize them in order (the TTS
        server runs one at a time anyway) and send each WAV as soon as it
        exists. Returns how many were sent; -1 after a TTS failure, which it
        has already reported.

        Each piece is sized so it can be synthesized before the audio already
        sent finishes playing: budget = lead seconds / TTS real-time factor,
        in characters. Both rates are measured on every piece.
        """
        sent = 0
        rtf, chars_per_s = TTS_RTF_GUESS, TTS_CHARS_PER_S_GUESS
        max_chars = FIRST_PIECE_CHARS
        gap_s = 0.0
        dry_count, dry_max_s = 0, 0.0  # times the client (by our estimate) ran out of audio mid-reply
        self._play_end = 0.0

        async def send(audio: bytes, started: float, seg: dict) -> None:
            nonlocal sent, gap_s, dry_count, dry_max_s
            if sent == 0:
                timing["tts_first_ms"] = _ms(started)
                timing["speech_end_to_audio_sent_ms"] = _ms(self._speech_end)
                # Store before sending: playback_started can arrive while send_bytes yields.
                self._timing = timing
                await self.set_state("speaking")
            now = time.monotonic()
            if sent and now > self._play_end:
                gap_s += now - self._play_end  # the client ran dry before this audio arrived
                dry_count += 1
                dry_max_s = max(dry_max_s, now - self._play_end)
            await self._send_audio(audio, seg)
            sent += 1

        try:
            rocky_state: dict = {}
            if await _tts_streams(self.http):
                await chunker.settle(ORPHEUS_FIRST_PIECE_WAIT_S if _tts_caps["engine"] == "orpheus" else FIRST_PIECE_WAIT_S)
                max_chars = STREAM_PIECE_CHARS
            while (piece := await chunker.next_piece(max_chars)) is not None:
                started = time.monotonic()
                if not self._turn_tools and not (piece := _drop_invented(piece)):
                    continue
                if await _tts_streams(self.http):
                    # Forward audio while it's generated. The voice ends each piece
                    # with its own short pause, so no trim / added pause here.
                    audio_s = 0.0
                    for text, beat in _with_beat(piece, chunker.closed and chunker.empty, sent > 0, streamed=True):
                        seg = self._segment(text)
                        if beat:
                            await self._send_audio(_pcm_to_wav(bytes(_tts_caps["rate"] * BEAT_MS // 1000 * 2),
                                                               _tts_caps["rate"]))
                        # The reply's first audio waits for PREROLL_MS of it: see PREROLL_MS.
                        preroll_ms = PREROLL_MS
                        if (sent == 0 and self._style().get("voice") != "tara" and rocky_voice._QUESTION.search(text.strip())
                                and len(text) / chars_per_s < QUESTION_SHORT_S):
                            # Rocky holds a question's last 0.5 s (its chime) until the TTS finishes; a short
                            # piece streams near real time, so playback caught up and stuttered before it.
                            preroll_ms += QUESTION_PREROLL_MS
                            timing["question_preroll"] = 1
                        first_bytes = max(STREAM_FIRST_BYTES, _tts_caps["rate"] * 2 * preroll_ms // 1000) \
                            if sent == 0 else STREAM_FIRST_BYTES
                        async for audio in _tts_stream(self.http, text, first_bytes, self._style(), rocky_state):
                            audio_s += _wav_seconds(audio)
                            await send(audio, started, seg)
                        seg["done"] = True
                    synth_s = time.monotonic() - started
                    streamed = True
                else:
                    seg = self._segment(piece)
                    audio = await self._synthesize(piece)
                    if not audio:
                        continue
                    synth_s = time.monotonic() - started
                    audio_s = _wav_seconds(audio)
                    streamed = False
                    # Swap the clip's padding for the pause its last punctuation calls for.
                    last = chunker.closed and chunker.empty
                    await send(_trim_wav(audio, lead_ms=0, pause_ms=0 if last else _pause_after(piece)), started, seg)
                seg["done"] = True
                if audio_s > 0:
                    rtf = (rtf + synth_s / audio_s) / 2
                    chars_per_s = (chars_per_s + len(piece) / audio_s) / 2
                    self._chars_per_s = chars_per_s
                lead_s = self._play_end - time.monotonic()
                max_chars = int(lead_s * PIECE_SAFETY / rtf * chars_per_s)
                max_chars = max(FIRST_PIECE_CHARS, min(SentenceChunker.MAX_CHARS, max_chars))
                if streamed:
                    # Streaming starts audio fast whatever the piece length, so after the
                    # first piece cut only at sentence ends: each extra cut costs ~0.5 s of
                    # silence and a falling, end-of-sentence tone mid-sentence.
                    max_chars = STREAM_PIECE_CHARS
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await self._fail("TTS", f"{type(exc).__name__}: {exc}", f"chunk {sent + 1}", time.monotonic())
            return -1
        timing["tts_chunks"] = sent
        timing["gap_ms"] = round(gap_s * 1000)
        timing["dry_count"] = dry_count
        timing["dry_max_ms"] = round(dry_max_s * 1000)
        timing["tts_rtf"] = round(rtf, 2)
        if sent:
            await self.ws.send_json({"type": "audio_end", "chunks": sent})
        return sent

    async def _say_filler(self, kind: str, timing: dict) -> None:
        """At most one filler a turn, and only before any of the reply's own audio:
        chunked clients queue it ahead of the reply, back to back."""
        style = self._style()
        after_hm = timing.get("filler") == "_slow" and "tts_first_ms" not in timing and kind != "_slow"
        if (self.state != "thinking" and not after_hm) or (filler := pick_filler(kind, style.get("voice", "leo"))) is None:
            return
        if style.get("whisper"):
            return  # a full-voice "let me see" would break the whisper
        if style.get("volume", 1.0) < 1.0:
            filler = rocky_voice.scale_wav(filler, style["volume"])
        self._timing = timing  # before sending: playback_started may arrive first
        timing["filler"] = kind
        timing["filler_ms"] = _ms(self._speech_end)
        await self.set_state("speaking")
        await self._send_audio(filler)

    async def _synthesize(self, text: str) -> bytes | None:
        return await _tts(self.http, text, self._style())

    def _style(self) -> dict:
        """His voice for whoever is talking: volume and whisper (mind.voice_setting). Read per piece, so a
        change made this turn is already in the reply that confirms it."""
        try:
            if time.monotonic() < self._alarm_until:
                return mind.alarm_style(self.user["id"])
            style = mind.voice_style(self.user["id"])
            pace = self._tempo * (MOOD_TEMPO[self._mood[0]] if self._mood else 1.0)
            if abs(pace - 1.0) > 0.01 and style.get("voice") == "tara":
                style = {**style, "tempo": style.get("tempo", 1.0) * pace}  # his pace and her mood, on top of his setting
            return style
        except Exception:  # settings are a nicety: never let them stop a reply
            return {}

    async def _fail(self, stage: str, message: str, input_desc: str, started: float) -> None:
        logger.error(
            "%s failed after %.1fs (input: %s) - %s", stage, time.monotonic() - started, input_desc, message
        )
        await self.ws.send_json({"type": "error", "stage": stage, "message": message})
        await self.set_state("idle")

    def _log_timing(self) -> None:
        logger.info("turn timing: device=%s %s", self.device, " ".join(f"{k}={v}" for k, v in self._timing.items()))
        row = {"at": time.time(), "role": self.role, "device": self.device,
               **{k: v for k, v in self._timing.items() if isinstance(v, (int, float))}}
        RECENT_TURNS.append(row)
        _keep_turn(row)
        self._timing = None

    async def announce(self, *, audio: list[bytes] | None = None, prompt: str = "",
                       conversation_id: str | None = None, context: dict | None = None,
                       cue: str = "alarm", mode: str = "briefing", alarm_try: int = 0,
                       chime: float | None = None) -> bool:
        """Server-initiated speech (alarms): an "alarm" cue, then either audio
        made ahead of time or a live reply to `prompt` (mode "briefing"). The
        session continues in `conversation_id`, so follow-up questions have the
        briefing as context. The client reports playback_ended as usual, and a
        satellite in follow-up mode starts listening right after. `cue` picks
        the satellite's opening sound: "alarm" (the chime) or "announce" (the
        soft ping). Only from idle; returns False if the session is busy."""
        if self.state != "idle" or (self._turn and not self._turn.done()):
            return False
        self._said = None
        if self.barge:
            self.barge.reset()
        if alarm_try:  # an alarm (alarms.py): its own chime level, and the wake-up isn't night-quiet or whispered
            self._alarm_until = time.monotonic() + 180
            await self.ws.send_json({"type": "alarm", "cue": cue, "alarm": True, "sound": mind.alarm_sound(self.user["id"]),
                                     "chime_gain": round(mind.alarm_chime(self.user["id"], alarm_try) if chime is None
                                                         else chime, 3)})
        else:
            await self.ws.send_json({"type": "alarm", "cue": cue})
        self._speech_end = time.monotonic()
        self._chunked = True
        if conversation_id:
            self._conversation_id = conversation_id
        if audio:
            self._turn = asyncio.create_task(self._send_prepared(audio))
            # A mission or briefing just had the GPU: re-warm while the report plays, so his reply
            # to it isn't a cold 5-7 s prefill. Forced: the cache is gone whenever the last warm was.
            self._warm(force=True)
        else:
            self._turn = asyncio.create_task(self._respond(prompt, {"alarm": 1}, mode=mode, context=context))
        return True

    def _warm(self, force: bool = False) -> None:
        """Prefill this conversation's prompt in Ollama in the background (warm_cache).
        At most once a minute unless forced, and never on top of another warm-up."""
        if self._warming and not self._warming.done():
            return
        if not force and time.monotonic() - self._warmed_at < WARM_EVERY_S:
            return
        import agent_stream
        if agent_stream.warming() and not force:
            return  # another read of her prompt is running (his page opening): one at a time
        self._warmed_at = time.monotonic()
        if self._conversation_id is None:
            # The first turn of a new conversation brings its own memory note: warmed without it, that turn re-read
            # ~2k tokens (2.2-2.6 s to his voice instead of ~1 s, 2026-11-10). Make the conversation now, so the
            # warm-up caches exactly the prompt his first words will extend; keep_warm's spare is already warm.
            db = initalize_db()
            spare = _SPARE.pop(self.user["id"], (None, 0.0))[0]
            conv = db.get_conversation(spare, self.user["id"]) if spare else None
            if conv and conv["title"] == db.PREMADE_TITLE:
                self._conversation_id = self._premade = spare
                logger.info("took the warm spare conversation")
            else:
                db.purge_premades(self.user["id"])
                self._conversation_id = self._premade = db.create_conversation(db.PREMADE_TITLE, self.user["id"])["id"]
        self._warming = asyncio.create_task(warm_cache(self.user, self._context, self._conversation_id))

    async def _send_prepared(self, audio: list[bytes]) -> None:
        self._timing = {"alarm": 1, "prepared_chunks": len(audio)}
        await self.set_state("speaking")
        for wav in audio:
            await self._send_audio(wav)
        await self.ws.send_json({"type": "audio_end", "chunks": len(audio)})

    async def close(self) -> None:
        if self._watching:  # the page went away while watching: say it stopped
            self._watching = False
            asyncio.create_task(asyncio.to_thread(_tell_phone_watching, False))
        SATELLITES.discard(self)
        SESSIONS.discard(self)
        if self._aac is not None:
            self._aac.close()
        if music.talking(self, False):  # it went mid-turn: the music comes back up
            self._music_task = asyncio.create_task(asyncio.to_thread(music.settle))
        if self._premade:
            initalize_db().drop_premade(self._premade, self.user["id"])  # nobody spoke in it
        if self._turn and not self._turn.done():
            self._turn.cancel()
        await self.http.aclose()


_watch_push = {"at": 0.0, "on": None}


def _tell_phone_watching(on: bool) -> None:
    """A push to his iPhone whenever watching starts or stops, so he always knows (his ask, 2026-12-23). A flip back
    within a minute only sends the latest."""
    import approvals
    now = time.monotonic()
    if _watch_push["on"] == on and now - _watch_push["at"] < 60:
        return
    _watch_push.update(at=now, on=on)
    if on:
        approvals.push("THURSDAY is watching", "Ambient watch is on: she glances now and then and keeps notes in words. "
                       "Tap the eye in voice mode to stop.", tags=("eyes",), priority=3)
    else:
        approvals.push("THURSDAY stopped watching", "Ambient watch is off.", tags=("no_entry_sign",), priority=2)
    logger.info("watch: phone told watching is %s", "on" if on else "off")


def _busy(s: "Session") -> bool:
    """Talking or being answered. The web page sits in "listening" all through voice mode, so that alone isn't."""
    return s.state in ("thinking", "speaking") or (s.state == "listening" and s.endpointer.in_speech)


def _stale(user_id: str, cid: str) -> bool:
    import agent_stream
    conv = initalize_db().get_conversation(cid, user_id)
    return bool(conv) and agent_stream._note_stale(conv)


def warm_model(user: dict, reason: str) -> bool:
    """His page opened (/api/voice/warm): her prompt read now, so it's cached by the time he talks. Cheap when it's
    warm already (a cache hit and one token); skipped while anyone's mid-turn or another read is running."""
    import agent_stream
    if agent_stream.warming() or any(_busy(s) for s in SESSIONS) or time.monotonic() - _model_warmed["at"] < 60:
        return False
    _model_warmed["at"] = time.monotonic()
    _model_warmed["task"] = asyncio.create_task(_warm_spare(user, force=True))
    logger.info("warming her prompt (%s)", reason)
    return True


_model_warmed: dict = {"at": -1e9, "task": None}


async def _warm_spare(user: dict, force: bool = False) -> None:
    """One pre-made conversation for his next session, warm: made, or remade before it's purged, and re-warmed when
    its note goes stale or KEEP_WARM_S has passed (force: now)."""
    db, uid, now = initalize_db(), user["id"], time.monotonic()
    cid, made = _SPARE.get(uid, (None, 0.0))
    if cid and (now - made > SPARE_MAX_AGE_S or not db.get_conversation(cid, uid)):
        db.drop_premade(cid, uid)
        cid = None
    if not cid:
        cid = db.create_conversation(db.PREMADE_TITLE, uid)["id"]
        _SPARE[uid] = (cid, now)
        _spare_warmed.pop(uid, None)
    if force or now - _spare_warmed.get(uid, -1e9) >= KEEP_WARM_S or _stale(uid, cid):
        _spare_warmed[uid] = now
        await warm_cache(user, None, cid)


async def keep_warm() -> None:
    """Her prompts stay read while nobody's talking (KEEP_WARM_S): started with the server."""
    if not KEEP_WARM_S:
        return
    while True:
        await asyncio.sleep(KEEP_WARM_CHECK_S)
        try:
            if any(_busy(s) for s in SESSIONS):
                continue  # someone's talking: their turn has the GPU
            for s in list(SESSIONS):
                if s.user["id"] != accounts.OWNER or not s._conversation_id:
                    continue
                if time.monotonic() - s._warmed_at >= KEEP_WARM_S or _stale(s.user["id"], s._conversation_id):
                    s._warm(force=True)
                    if s._warming:
                        await s._warming
            if owner := accounts.shared().get_user(accounts.OWNER):
                await _warm_spare(owner)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("keep_warm pass failed", exc_info=True)


@router.websocket("/ws/music-tap")
async def music_tap(ws: WebSocket) -> None:
    """The Mac's music tap (mac/music_tap): YouTube Music's sound, relayed to the satellites."""
    await music.serve_tap(ws)


@router.websocket("/ws/voice")
async def voice_ws(ws: WebSocket) -> None:
    # Accept first so the client receives the 1008 close code; rejecting during
    # the handshake would surface in the browser only as a generic 1006.
    await ws.accept()
    user = ws_user(ws)
    if not user:
        logger.warning("Rejected /ws/voice from %s: not logged in, or a bad device token",
                       ws.client.host if ws.client else "?")
        await ws.close(code=status.WS_1008_POLICY_VIOLATION, reason="not logged in")
        return

    session = Session(ws, user)
    SESSIONS.add(session)
    logger.info("voice session opened for %s (frame=%dms, vad=%s)", user["username"], FRAME_MS, session.endpointer.cfg)
    warm_fillers()
    warm_tts("session")
    try:
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                break
            if msg.get("bytes"):
                await session.on_audio(msg["bytes"])
            elif msg.get("text"):
                await session.on_control(json.loads(msg["text"]))
    finally:
        await session.close()
        logger.info("voice session closed")
