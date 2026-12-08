"""Detects Russian text, as opposed to other languages written in Cyrillic."""
import re
import unicodedata

_CYRILLIC_WORD = re.compile(r'[а-яёіїєґўјљњћђџѓќѕ]+')
# letters Russian does not have: Ukrainian і ї є ґ, Belarusian і ў, Serbian/Macedonian ј љ њ ћ ђ џ ѓ ќ ѕ
_NOT_RUSSIAN = frozenset('іїєґўјљњћђџѓќѕ')
# Russian letters that Ukrainian and Bulgarian do not have (Belarusian has them, but also і/ў)
_RUSSIAN_ONLY = frozenset('ыэё')
# frequent words of Russian (commit messages included) that are not words in Ukrainian,
# Belarusian or Bulgarian; written with е, ё is folded to е before the lookup
_RUSSIAN_WORDS = frozenset({
    'что', 'это', 'для', 'который', 'которые', 'если', 'только', 'уже', 'было', 'когда', 'чтобы',
    'также', 'теперь', 'потому', 'нет', 'сейчас', 'исправлен', 'исправлена', 'исправлено',
    'исправление', 'исправления', 'добавлен', 'добавлена', 'добавлено', 'удален', 'удалена',
    'удалено', 'изменения', 'ошибка', 'ошибки', 'ошибку',
    'немного', 'очень', 'где', 'можно', 'нужно', 'надо', 'спасибо', 'привет', 'сделал', 'сделано',
    'работаю', 'занимаюсь',
})
MIN_LETTERS = 8


def is_russian(text) -> bool:
    """True for Russian text: at least MIN_LETTERS Cyrillic letters, none that Russian lacks,
    and either a letter only Russian has (ы э ё) or a frequent Russian-only word.

    'Исправлена ошибка' -> True; 'Виправлено помилку' (Ukrainian) -> False;
    'Поправена грешка' (Bulgarian) -> False; 'fix typo' -> False.
    """
    text = unicodedata.normalize('NFC', str(text or '')).casefold()
    words = _CYRILLIC_WORD.findall(text)
    letters = ''.join(words)
    if len(letters) < MIN_LETTERS or _NOT_RUSSIAN.intersection(letters):
        return False
    if _RUSSIAN_ONLY.intersection(letters):
        return True
    return any(word.replace('ё', 'е') in _RUSSIAN_WORDS for word in words)


def russian_share(texts) -> tuple:
    """(number of Russian texts, number of texts) for a list of texts."""
    texts = [t for t in texts if t and str(t).strip()]
    return sum(1 for t in texts if is_russian(t)), len(texts)
