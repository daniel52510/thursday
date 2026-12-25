"""Toward Samantha (2026-12-24): his news gets feeling first (NEWS_NOTE); questions about her get her inside
(ABOUT_HER_NOTE), not her nightly reading; everyday asks get neither."""
import agent_stream as A


def _notes(said):
    return A.turn_notes(said, [])


def test_his_news_gets_feeling_first():
    for said in ("So I went on a date tonight.", "I finally told my boss I'm leaving.", "I found a record player at a yard sale",
                 "Guess what, I got the promotion", "My sister's coming over this weekend."):
        assert A.NEWS_NOTE in _notes(said), said


def test_questions_about_her_are_answered_from_inside():
    for said in ("Tell me something about you I don't know.", "What are you thinking about right now?",
                 "what's on your mind", "Do you actually like talking to me?"):
        assert A.ABOUT_HER_NOTE in _notes(said), said


def test_everyday_asks_get_neither():
    for said in ("Set a timer for ten minutes", "What's the weather tomorrow?", "Play some jazz", "I got it, thanks"):
        notes = _notes(said)
        assert A.ABOUT_HER_NOTE not in notes, said
    for said in ("What's the weather tomorrow?", "I got it, thanks", "I got that, go on"):
        assert A.NEWS_NOTE not in _notes(said), said


def test_her_favorite_opener_is_noticed_the_turn_after():
    notes = A.turn_notes("I got a puppy", ["Wait, seriously? That's amazing."])
    assert 'opened with "Wait, seriously"' in notes
    assert "opened with" not in A.turn_notes("I got a puppy", ["That's amazing. What's its name?"])


def test_his_jokes_at_his_own_expense_get_played_with():
    for said in ("I'm sure it's a dumb question for me to ask since I have a degree in this.",
                 "I'm such an idiot, I locked my keys in the car", "I'm so bad at jokes"):
        assert A.SELF_JOKE_NOTE in _notes(said), said
    for said in ("What's a good question to ask at an interview?", "I have a meeting at three"):
        assert A.SELF_JOKE_NOTE not in _notes(said), said
