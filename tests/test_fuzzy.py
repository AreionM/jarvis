import pytest

from jarvis.fuzzy import best_match, normalize

GAMES = ["HELLDIVERS™ 2", "Counter-Strike 2", "Baldur's Gate 3", "Deep Rock Galactic", "Hades II", "Hades"]


def test_normalize_handles_symbols_and_numbers():
    assert normalize("HELLDIVERS™ 2") == "helldivers 2"
    assert normalize("Helldivers two") == "helldivers 2"
    assert normalize("Hades II") == "hades 2"
    assert normalize("Play the Baldur's Gate three") == "play baldur s gate 3"


@pytest.mark.parametrize(
    "spoken, expected",
    [
        ("helldivers 2", "HELLDIVERS™ 2"),
        ("hell divers two", "HELLDIVERS™ 2"),
        ("helldivers", "HELLDIVERS™ 2"),
        ("counter strike", "Counter-Strike 2"),
        ("baldurs gate", "Baldur's Gate 3"),
        ("deep rock", "Deep Rock Galactic"),
        ("hades 2", "Hades II"),
        ("hades", "Hades"),
    ],
)
def test_spoken_names_find_the_right_game(spoken, expected):
    assert best_match(spoken, GAMES)[0] == expected


def test_nothing_close_returns_none():
    assert best_match("minecraft", GAMES) is None
    assert best_match("", GAMES) is None
