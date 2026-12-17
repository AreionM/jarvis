"""Forgiving name matching for games, playlists and apps.

Speech-to-text writes "helldivers two", "hell divers 2" or "Helldivers II";
all of them should find "HELLDIVERS™ 2".
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from difflib import SequenceMatcher

_NUMBER_WORDS = {
    "zero": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
    "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10",
    "eleven": "11", "twelve": "12",
}
_ROMAN = {"ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6", "vii": "7", "viii": "8", "ix": "9", "x": "10"}
_FILLER = {"the", "a", "an", "game", "playlist", "my", "please"}


def normalize(text: str) -> str:
    text = re.sub(r"[™®©]", "", text)  # before NFKD, which would turn ™ into "TM"
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.lower().replace("&", " and ")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    words: list[str] = []
    for w in text.split():
        w = _NUMBER_WORDS.get(w, w)
        w = _ROMAN.get(w, w) if words else w  # "X" alone could be a name; only map after a word
        if w not in _FILLER:
            words.append(w)
    return " ".join(words)


def _score(query: str, name: str) -> float:
    if query == name:
        return 1.0
    q_compact, n_compact = query.replace(" ", ""), name.replace(" ", "")
    if q_compact == n_compact:
        return 0.98  # "hell divers 2" vs "helldivers 2"
    ratio = SequenceMatcher(None, q_compact, n_compact).ratio()
    q_words, n_words = set(query.split()), set(name.split())
    if q_words and q_words <= n_words:
        # Every spoken word is in the name: "helldivers" -> "helldivers 2".
        ratio = max(ratio, 0.85 + 0.1 * len(q_words) / len(n_words))
    elif n_compact.startswith(q_compact) and len(q_compact) >= 4:
        ratio = max(ratio, 0.85)
    return ratio


def best_match(query: str, names: Iterable[str], min_score: float = 0.7) -> tuple[str, float] | None:
    """Return (original name, score) of the best match, or None if nothing is close."""
    q = normalize(query)
    if not q:
        return None
    best: tuple[str, float] | None = None
    for name in names:
        s = _score(q, normalize(name))
        if best is None or s > best[1]:
            best = (name, s)
    if best and best[1] >= min_score:
        return best
    return None
