"""Text normalization for rule matching."""
import unicodedata
from functools import lru_cache


@lru_cache(maxsize=65536)
def normalize_text(text: str) -> str:
    """NFKC, casefold and 'ё' -> 'е': 'ＭＯＳＣＯＷ' -> 'moscow', 'Озёрск' -> 'озерск'.

    Applied to values and triggers alike, so neither needs to be written in a canonical form.
    """
    return unicodedata.normalize('NFKC', str(text)).casefold().replace('ё', 'е')

