import pytest

from repometascore.text import normalize_text


@pytest.mark.parametrize('text, expected', [
    ('ＭＯＳＣＯＷ', 'moscow'),
    ('Озёрск', 'озерск'),
    ('Straße', 'strasse'),
    ('🇷🇺', '🇷🇺'),
])
def test_normalize_text(text, expected):
    assert normalize_text(text) == expected

