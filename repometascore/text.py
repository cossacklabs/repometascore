"""Text normalization for rule matching."""
import re
import unicodedata
from functools import lru_cache

# words, plus runs of regional indicator symbols, so a flag emoji is a token of its own
_WORD_RE = re.compile(r'\w+|[\U0001F1E6-\U0001F1FF]+')
# a flag is a pair of regional indicators, paired from the start of a run: in '🇧🇷🇺🇾' the
# middle 'R' and 'U' belong to two different flags and must not read as '🇷🇺'
_FLAG_PAIR_RE = re.compile(r'([\U0001F1E6-\U0001F1FF]{2})(?=[\U0001F1E6-\U0001F1FF])')


@lru_cache(maxsize=65536)
def normalize_text(text: str) -> str:
    """NFKC, casefold and 'ё' -> 'е': 'ＭＯＳＣＯＷ' -> 'moscow', 'Озёрск' -> 'озерск'.

    Adjacent flags are split by a space ('🇧🇷🇺🇾' -> '🇧🇷 🇺🇾'), so a flag never matches across two.
    Applied to values and triggers alike, so neither needs to be written in a canonical form.
    """
    text = unicodedata.normalize('NFKC', str(text)).casefold().replace('ё', 'е')
    return _FLAG_PAIR_RE.sub(r'\1 ', text)


@lru_cache(maxsize=65536)
def word_phrase(text: str) -> str:
    """Normalized words of `text` joined by single spaces and padded with spaces.

    Punctuation, hyphens and line breaks all separate words, so ' saint petersburg ' is the
    phrase of 'Saint-Petersburg' and of 'Saint Petersburg'. A phrase is found in another one
    if it is a substring: whole words only.
    """
    words = _WORD_RE.findall(normalize_text(text))
    return ' ' + ' '.join(words) + ' ' if words else ''
