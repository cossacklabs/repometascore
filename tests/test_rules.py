"""Characterization tests for rule matching with the bundled config.

Known scoring defects are marked xfail(strict=True) with the roadmap PR that fixes them,
so the test starts failing (and must be unmarked) once the fix lands.
"""
import pytest

from repometascore.contributor import Contributor
from repometascore.repo_meta_score import RepoMetaScore
from tests.conftest import DEFAULT_CONFIG


@pytest.fixture
async def score():
    rms = RepoMetaScore(config=DEFAULT_CONFIG)

    async def _score(**profile) -> Contributor:
        contributor = Contributor({'login': 'someone', 'url': 'https://api.github.com/users/someone', **profile})
        return await rms._RepoMetaScore__check_contributor(contributor)
    yield _score
    await rms.close()


async def test_clean_profile_scores_zero(score):
    c = await score(location='Berlin, Germany', email='dev@example.org', company='Acme', bio='I write Go')
    assert c.risk_rating == 0
    assert c.triggered_rules == []


async def test_location_full_phrase_match(score):
    c = await score(location='Moscow, Russia')
    assert c.risk_rating >= 1.0
    assert {r.field_name for r in c.triggered_rules} == {'location'}


async def test_location_does_not_match_inside_words(score):
    c = await score(location='Rustenburg')
    assert c.risk_rating == 0


async def test_email_provider_match(score):
    c = await score(email='someone@yandex.ru')
    assert c.risk_rating >= 1.0


@pytest.mark.xfail(strict=True, reason='substring email match, fixed by PR-16 (exact domain matching)')
async def test_email_local_part_is_not_a_domain(score):
    c = await score(email='alice.ross@gmail.com')
    assert c.risk_rating == 0


@pytest.mark.xfail(strict=True, reason='overlapping triggers are counted twice, fixed by PR-17')
async def test_overlapping_triggers_count_once(score):
    c = await score(location='Saint Petersburg')
    assert c.risk_rating == 1.0


async def test_weak_hits_alone_stay_below_threshold(score, default_config):
    c = await score(login='rustacean')
    assert 0 < c.risk_rating < default_config['risk_boundary_value']


async def test_triggered_rule_carries_rule_id(score):
    c = await score(location='Moscow, Russia')
    assert {r.rule_id for r in c.triggered_rules} == {'location.strong'}
    assert c.get_json()['triggered_rules'][0]['rule_id'] == 'location.strong'
