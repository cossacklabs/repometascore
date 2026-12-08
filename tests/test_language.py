import pytest

from repometascore.language import is_russian, russian_share


@pytest.mark.parametrize('text', [
    'Исправлена ошибка в парсере',
    'Добавил поддержку новых форматов',          # ы
    'Обновлён README',                            # ё
    'Мелкие правки, это для релиза',              # Russian-only word
    'fix: исправлена ошибка при сборке',          # mixed with English
    'Пишу на Go и немного на Rust',               # Russian-only word, no ы э ё
])
def test_russian(text):
    assert is_russian(text)


@pytest.mark.parametrize('text', [
    'Виправлено помилку в парсері',               # Ukrainian (і)
    'Додано підтримку нових форматів',            # Ukrainian (і)
    'Выпраўлена памылка',                         # Belarusian (ў)
    'Поправена грешка в парсера',                 # Bulgarian
    'Пиша на Go и малко на Rust, благодаря',      # Bulgarian
    'Исправљена грешка у парсеру',                # Serbian (љ)
    'fix typo in README',                         # English
    'Ок',                                         # too short
    'Москва',                                     # too short, a name rather than text
    'Додано тести для модуля',                    # Ukrainian without і ї є ґ
    'Уже додано тести',                           # Ukrainian
    'Кыргызстандын түштүгүндө жашайм',            # Kyrgyz (ы, ү)
    'Қазақстан Республикасының астанасы',        # Kazakh
    'Нужно е да се оправи бързо',                 # Bulgarian
])
def test_not_russian(text):
    assert not is_russian(text)


def test_russian_share():
    assert russian_share(['Исправлена ошибка в парсере', 'fix typo', '', None, 'bump deps']) == (1, 3)
