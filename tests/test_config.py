"""Checks of the bundled rule configuration."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUNDLED = ROOT / 'repometascore' / 'data' / 'config.json'
EXAMPLE = ROOT / 'examples' / 'config.json'


def load(path):
    return json.loads(path.read_text(encoding='utf-8'))


def test_example_config_matches_bundled_config():
    # README tells users to copy examples/config.json, it must not drift from the default
    assert load(EXAMPLE) == load(BUNDLED)


def test_no_duplicate_triggers_within_a_rule():
    for field in load(BUNDLED)['fields']:
        for rule in field['rules']:
            duplicates = {t for t in rule['triggers'] if rule['triggers'].count(t) > 1}
            assert not duplicates, f"{field['name']} {rule['type']}: {sorted(duplicates)}"


def test_bundled_config_matches_schema():
    import jsonschema

    schema = load(ROOT / 'repometascore' / 'data' / 'config.schema.json')
    jsonschema.validate(load(BUNDLED), schema)


def test_rule_ids_are_unique():
    ids = [rule['id'] for field in load(BUNDLED)['fields'] for rule in field['rules']]
    assert len(ids) == len(set(ids))


def all_triggers():
    for field in load(BUNDLED)['fields']:
        if field['name'] == 'russian_text':  # its triggers name sources, not text
            continue
        for rule in field['rules']:
            for trigger in rule['triggers']:
                yield rule, trigger


def test_triggers_are_lowercase():
    # values are lowercased before matching, so a trigger with capitals never fires
    assert [(rule['id'], t) for rule, t in all_triggers() if t != t.lower()] == []


def test_triggers_have_no_stray_whitespace():
    # a single leading/trailing space is allowed: substring rules use it as a word boundary (' ru ')
    assert [(rule['id'], t) for rule, t in all_triggers() if not t.strip() or '  ' in t or any(c in t for c in '\t\r\n')] == []


# Short strong triggers match inside unrelated words and acronyms ('vk', 'sns', 'buy').
# They are listed here so that new ones are a deliberate decision; PR-18 moves them
# to an ambiguous tier that needs a second signal.
KNOWN_SHORT_STRONG = {
    'location.strong': {'🇷🇺', '.ru', '-ru', 'ru-', '-su', 'su-', 'bor', 'buy', 'dno', 'gay', 'kem', 'ob', 'osa', 'sim',
                        'ufa', 'аша', 'бор', 'буй', 'дно', 'гай', 'нея', 'обь', 'оха', 'оса', 'реж', 'шуя', 'сим', 'уфа',
                        'уяр', 'южа', 'зея',
                        # unambiguous abbreviations of the country and the two capitals
                        'рф', 'spb', 'msk', 'спб', 'мск'},
    'blog.strong': {'🇷🇺'},
    'names.strong': {'🇷🇺'},
    'bio.strong': {'🇷🇺'},
    'company.strong': {'🇷🇺', '.ru', 'ru', 'ros', 'rus', 'atv', 'mts', 'omz', 'rbc', 'sns', 'tmk', 'tns', 'uaz', 'vk',
                       'vtb', 'аст', 'зил', 'нкк', 'рбк', 'снс', 'тнс', 'уаз'},
}


def test_short_strong_triggers_are_known():
    new = [
        (rule['id'], t) for rule, t in all_triggers()
        # domain rules compare whole labels, a short zone like 'ru' cannot match inside a word
        if rule['risk_value'] >= 0.5 and rule.get('match') not in ('domain', 'country') and len(t.strip()) < 4 and t.strip() not in KNOWN_SHORT_STRONG.get(rule['id'], ())
    ]
    assert new == [], "short strong trigger: add it to KNOWN_SHORT_STRONG only if it cannot collide with common words"
