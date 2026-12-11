"""The bundled rules carry a version; changing them without a new version is a test failure."""
import hashlib
import json
import os

from tests.conftest import DEFAULT_CONFIG

# settings that change scores; request and lookup settings do not
SCORING_KEYS = ('fields', 'risk_boundary_value', 'weak_risk_cap', 'field_risk_cap',
                'recency_half_life_weeks', 'risky_owner_min_score')

# rules_version -> hash of the scoring settings it was released with. After changing the
# rules: set a new rules_version in data/config.json and examples/config.json, describe the
# change in CHANGELOG.md, and add the version with the hash this test prints.
RECORDED = {
    '2026.12.1': 'b0b0e2a5afdac79f6264c6b260f9d1b8c9fb0d0d6cbc22dcb8d95a373f3b0f86',
}


def rules_hash(config: dict) -> str:
    scoring = {key: config[key] for key in SCORING_KEYS if key in config}
    return hashlib.sha256(json.dumps(scoring, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def test_changed_rules_have_a_new_version():
    with open(DEFAULT_CONFIG) as f:
        config = json.load(f)
    version, digest = config['rules_version'], rules_hash(config)
    assert version in RECORDED, f"rules_version {version} is not recorded: add '{version}': '{digest}'"
    assert RECORDED[version] == digest, (
        f"the rules changed but rules_version is still {version}: set a new version, "
        f"describe the change in CHANGELOG.md and record it with hash '{digest}'")


def test_changelog_describes_the_current_rules():
    with open(DEFAULT_CONFIG) as f:
        version = json.load(f)['rules_version']
    with open(os.path.join(os.path.dirname(__file__), '..', 'CHANGELOG.md'), encoding='utf-8') as f:
        assert f"Rules {version}" in f.read()
