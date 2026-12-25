"""Tara's CSM voice (voice_csm.py): what the core sends, cleaned for a voice that reads everything aloud."""
import voice_csm


def test_tags_and_markdown_go_words_stay():
    assert voice_csm.clean("<laugh> Okay, that's *really* funny.") == "Okay, that's really funny."
    assert voice_csm.clean("<nod> ## Hey _there_") == "Hey there"


def test_nothing_left_to_say_is_nothing():
    assert voice_csm.clean("<nod> **") == "" and voice_csm.clean("...") == ""
