import pytest

from repometascore.text import normalize_text, word_phrase


@pytest.mark.parametrize('text, expected', [
    ('ＭＯＳＣＯＷ', 'moscow'),
    ('Озёрск', 'озерск'),
    ('Straße', 'strasse'),
    ('🇷🇺', '🇷🇺'),
    ('🇧🇷🇺🇾🇮🇹', '🇧🇷 🇺🇾 🇮🇹'),
    ('🇷🇺🇺🇦', '🇷🇺 🇺🇦'),
])
def test_normalize_text(text, expected):
    assert normalize_text(text) == expected


@pytest.mark.parametrize('text, expected', [
    ('Saint-Petersburg', ' saint petersburg '),
    ('Engineer\nMoscow', ' engineer moscow '),
    ('St.Petersburg, RU', ' st petersburg ru '),
    ('Moscow 🇷🇺!', ' moscow 🇷🇺 '),
    ('dev 🇧🇷🇺🇾', ' dev 🇧🇷 🇺🇾 '),
    ('Ростов-на-Дону', ' ростов на дону '),
    ('  ', ''),
])
def test_word_phrase(text, expected):
    assert word_phrase(text) == expected
