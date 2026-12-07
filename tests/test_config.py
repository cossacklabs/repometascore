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
