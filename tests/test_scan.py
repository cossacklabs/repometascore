"""End-to-end scan of a repository against a mocked GitHub API (no network)."""
import json
import re

import pytest
from aioresponses import aioresponses

from repometascore.repo_meta_score import RepoMetaScore
from tests.conftest import DEFAULT_CONFIG

API = 'https://api.github.com'
REPO = 'acme/widget'


def user(login, **profile):
    return {'login': login, 'url': f'{API}/users/{login}', 'type': 'User', **profile}


def mock_repo(m, users, failing=()):
    """Register GitHub responses for REPO with the given {login: profile} users.

    URLs in `failing` always answer 500; they are registered first so they take precedence.
    """
    for url in failing:
        m.get(url, status=500, repeat=True)
    m.get(re.compile(rf'(?i){API}/repos/{REPO}$'), payload={'full_name': REPO, 'archived': False}, repeat=True)
    m.get(re.compile(rf'(?i){API}/repos/{REPO}/releases\?.*'), payload=[], repeat=True)
    m.get(f'{API}/rate_limit', payload={'rate': {'remaining': 5000, 'reset': 0}}, repeat=True)
    # (?i): GitHub paths are case-insensitive, the scanned URL may use another case
    m.get(re.compile(rf'(?i){API}/repos/{REPO}/contributors\b.*'),
          payload=[{**user(login), 'contributions': 10} for login in users], repeat=True)
    m.get(re.compile(rf'(?i){API}/repos/{REPO}/stats/contributors$'), payload=[
        {'author': user(login), 'weeks': [{'w': 0, 'a': 100, 'd': 10, 'c': 10}]} for login in users
    ], repeat=True)
    for login, profile in users.items():
        m.get(f'{API}/users/{login}', payload=user(login, **profile), repeat=True)
        m.get(re.compile(rf'{API}/users/{login}/orgs\b.*'), payload=[], repeat=True)
        m.get(re.compile(rf'{API}/users/{login}/social_accounts\b.*'), payload=[], repeat=True)
        m.get(re.compile(rf'(?i){API}/repos/{REPO}/commits\?.*author={login}\b.*'),
              payload=[{'commit': {'author': {'name': login, 'email': f'{login}@example.org'}}}], repeat=True)
    # the owner is looked up when it is not a contributor; a clean organization by default
    owner = REPO.split('/')[0]
    m.get(f'{API}/users/{owner}', payload={**user(owner), 'type': 'Organization'}, repeat=True)


@pytest.fixture
async def scanner(config_file, default_config):
    rms = RepoMetaScore(config=config_file({**default_config, 'git_tokens': ['test']}))
    yield rms
    await rms.close()


async def test_scan_flags_only_risky_contributor(scanner):
    with aioresponses() as m:
        mock_repo(m, {'alice': {'location': 'Berlin'}, 'bob': {'location': 'Moscow, Russia'}})
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    assert ok is True
    assert repo.contributors_count == 2
    assert [c.login for c in repo.risky_contributors_list] == ['bob']
    assert repo.risky_commits == 10 and repo.commits == 20
    assert repo.get_errors() == []
    json_out = repo.get_verbose_output(verbose_level=0, output_type='json')
    assert json_out['risky_score'] == 50.0


async def test_scan_with_only_clean_contributors_scores_zero(scanner):
    with aioresponses() as m:
        mock_repo(m, {'alice': {'location': 'Berlin'}})
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    assert repo.get_verbose_output(verbose_level=0, output_type='json')['risky_score'] == 0


async def test_failing_source_keeps_other_data(scanner):
    with aioresponses() as m:
        mock_repo(m, {'bob': {'location': 'Moscow, Russia'}}, failing=[re.compile(rf'{API}/users/bob/orgs\b.*')])
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    [bob] = repo.contributors_list
    assert bob in repo.risky_contributors_list  # profile data was still scored
    assert len(bob.errors) == 1 and bob.errors[0].startswith('organizations: RetriesExhausted')


async def test_unexpected_contributor_error_does_not_fail_repo(scanner, monkeypatch):
    from repometascore.contributor import Contributor

    async def boom(self, *args, **kwargs):
        if self.login == 'alice':
            raise KeyError('unexpected payload')
        return self
    monkeypatch.setattr(Contributor, 'fill_with_info', boom)
    with aioresponses() as m:
        mock_repo(m, {'alice': {}, 'bob': {}})
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    assert ok is True and repo.contributors_count == 2
    out = repo.get_verbose_output(verbose_level=0, output_type='json')
    assert out['errors'] == ["alice: contributor: KeyError: 'unexpected payload'"]
    assert 'data for 1 contributor(s) is incomplete' in repo.get_verbose_output(verbose_level=0, output_type='human')


async def test_failed_repo_is_reported_in_input_order(scanner):
    with aioresponses() as m:
        m.get(re.compile(rf'{API}/repos/acme/missing/contributors\b.*'), status=404, payload={'message': 'Not Found'})
        mock_repo(m, {'alice': {}})
        results = await scanner.scan_repos(['https://github.com/acme/missing', f'https://github.com/{REPO}'])
    (ok_missing, failed), (ok_widget, repo) = results
    assert ok_missing is False and ok_widget is True
    assert failed.get_verbose_output(output_type='json') == {
        'repository': 'https://github.com/acme/missing', 'error': 'PageNotFound: Error, 404 status!'}
    assert repo.repo_name == 'widget'


async def test_cli_exits_non_zero_when_a_repo_fails(config_file, default_config, monkeypatch, capsys):
    import sys
    import repometascore.__main__ as cli
    config = config_file({**default_config, 'git_tokens': ['test']})
    monkeypatch.setattr(sys, 'argv', ['repometascore', '--config', config, '--outputType', 'json',
                                      '--url', 'https://github.com/acme/missing', f'https://github.com/{REPO}'])
    with aioresponses() as m:
        m.get(re.compile(rf'{API}/repos/acme/missing/contributors\b.*'), status=404, payload={'message': 'Not Found'})
        mock_repo(m, {'alice': {}})
        assert await cli.main() == 1
    import json
    out = json.loads(capsys.readouterr().out)
    assert [r['repository'] for r in out] == ['https://github.com/acme/missing', f'https://github.com/{REPO}']


async def test_user_orgs_are_paginated_and_missing_orgs_skipped(scanner):
    orgs = [{'url': f'{API}/orgs/o{i}'} for i in range(101)]
    with aioresponses() as m:
        m.get(re.compile(rf'{API}/users/bob/orgs\?.*page=1\b.*'), payload=orgs[:100])
        m.get(re.compile(rf'{API}/users/bob/orgs\?.*page=2\b.*'), payload=orgs[100:])
        m.get(f'{API}/orgs/o0', status=404, payload={'message': 'Not Found'})
        m.get(f'{API}/orgs/o100', payload={'location': 'Moscow, Russia'})
        m.get(re.compile(rf'{API}/orgs/o\d+'), payload={}, repeat=True)
        mock_repo(m, {'bob': {}})
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    [bob] = repo.contributors_list
    assert bob.errors == []
    assert 'Moscow, Russia' in bob.location  # location of the org on page 2


def stats_entry(login):
    return {'author': user(login), 'weeks': [{'w': 0, 'a': 100, 'd': 10, 'c': 10}]}


async def test_empty_repository_scans_to_zero(scanner):
    with aioresponses() as m:
        m.get(f'{API}/rate_limit', payload={'rate': {'remaining': 5000, 'reset': 0}}, repeat=True)
        m.get(re.compile(rf'{API}/repos/{REPO}/contributors\b.*'), status=204, repeat=True)
        m.get(f'{API}/repos/{REPO}/stats/contributors', status=204, repeat=True)
        m.get(f'{API}/repos/{REPO}', payload={'full_name': REPO, 'archived': False, 'size': 0}, repeat=True)
        m.get(re.compile(rf'{API}/repos/{REPO}/releases\?.*'), payload=[], repeat=True)
        m.get(f'{API}/users/acme', payload=user('acme'), repeat=True)
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    assert ok is True
    assert repo.contributors_count == 0 and repo.get_errors() == []
    assert repo.maintenance['bus_factor'] == 0 and repo.maintenance['flags'] == ['inactive']


async def test_stats_entries_without_author_are_skipped(scanner):
    with aioresponses() as m:
        m.get(f'{API}/repos/{REPO}/stats/contributors',
              payload=[stats_entry('alice'), {'author': None, 'weeks': [{'w': 0, 'a': 5, 'd': 5, 'c': 1}]}])
        mock_repo(m, {'alice': {'location': 'Berlin'}})
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    assert ok is True
    assert [c.login for c in repo.contributors_list] == ['alice']


async def test_stats_still_computing_is_reported(scanner):
    with aioresponses() as m:
        m.get(f'{API}/repos/{REPO}/stats/contributors', status=202, payload={}, repeat=True)
        mock_repo(m, {'alice': {'location': 'Berlin'}, 'bob': {'location': 'Moscow, Russia'}})
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    assert ok is True
    assert repo.stats_unavailable is True
    assert repo.get_errors()[0].startswith('repository: stats: StatsUnavailable')
    # commits come from the contributors list, delta is unknown and left out of the score
    assert repo.commits == 20 and repo.delta == 0
    json_out = repo.get_verbose_output(verbose_level=1, output_type='json')
    assert json_out['stats_unavailable'] is True and json_out['risky_score'] == 50.0
    assert repo.get_verbose_output(verbose_level=0, output_type='json')['stats_unavailable'] is True


async def test_contributor_list_too_large_falls_back_to_stats(scanner):
    with aioresponses() as m:
        m.get(re.compile(rf'{API}/repos/{REPO}/contributors\b.*'), status=403, repeat=True, payload={
            'message': 'The history or contributor list is too large to list contributors for this repository '
                       'via the API.'})
        mock_repo(m, {'alice': {'location': 'Berlin'}})
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    assert ok is True
    assert [c.login for c in repo.contributors_list] == ['alice']
    assert repo.get_errors()[0].startswith('repository: contributors: ContributorListTooLarge')


async def test_repository_blocked_for_legal_reasons_fails_scan(scanner):
    with aioresponses() as m:
        m.get(f'{API}/rate_limit', payload={'rate': {'remaining': 5000, 'reset': 0}}, repeat=True)
        m.get(re.compile(rf'{API}/repos/{REPO}/contributors\b.*'), status=451, payload={}, repeat=True)
        [(ok, result)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    assert ok is False
    assert result.error.startswith('PageNotFound: Unavailable for legal reasons')


async def test_risky_owner_is_found_whatever_the_url_case(scanner):
    with aioresponses() as m:
        mock_repo(m, {'acme': {'location': 'Moscow, Russia'}, 'alice': {'location': 'Berlin'}})
        [(ok, repo)] = await scanner.scan_repos(['https://github.com/ACME/widget'])
    assert ok is True
    assert repo.risky_author is not None and repo.risky_author.login == 'acme'


async def test_commit_messages_are_collected_but_not_output(scanner):
    with aioresponses() as m:
        m.get(re.compile(rf'(?i){API}/repos/{REPO}/commits\?.*author=alice\b.*'),
              payload=[{'commit': {'author': {'name': 'alice'}, 'message': 'fix parser'}}], repeat=True)
        mock_repo(m, {'alice': {'location': 'Berlin'}})
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    [alice] = repo.contributors_list
    assert alice.commit_messages == ['fix parser']
    assert 'commit_messages' not in alice.get_json()


async def test_triggered_rules_name_their_sources(scanner):
    with aioresponses() as m:
        m.get(re.compile(rf'(?i){API}/users/bob/orgs\b.*'), payload=[{'url': f'{API}/orgs/o1'}])
        m.get(f'{API}/orgs/o1', payload={'location': 'Kazan'})
        m.get(re.compile(rf'(?i){API}/repos/{REPO}/commits\?.*author=bob\b.*'),
              payload=[{'commit': {'author': {'name': 'bob', 'email': 'bob@yandex.ru'}, 'message': 'x'}}], repeat=True)
        mock_repo(m, {'bob': {'location': 'Moscow, Russia'}})
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    [bob] = repo.contributors_list
    sources = {(r.rule_id, r.trigger): r.sources for r in bob.triggered_rules}
    assert sources[('location.strong', 'moscow')] == ['profile']
    assert sources[('location.strong', 'kazan')] == ['organization']
    assert sources[('emails.provider', 'yandex.ru')] == ['commits']
    assert bob.get_json()['triggered_rules'][0]['sources']
    assert 'value_sources' not in bob.get_json()


async def test_output_explains_the_score(scanner):
    with aioresponses() as m:
        mock_repo(m, {'alice': {'location': 'Berlin'}, 'bob': {'location': 'Moscow, Russia'}})
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    out = repo.get_verbose_output(verbose_level=1, output_type='json')
    assert out['score_breakdown'] == {
        'components': {'commits_ratio': 0.5, 'delta_ratio': 0.5, 'contributors_ratio': 0.5},
        'mean': 0.5, 'owner_multiplier': 1.0, 'owner_min_score': 0,
    }
    assert out['rules_summary'] == {'location.strong': 1}
    human = repo.get_verbose_output(verbose_level=1, output_type='human')
    assert 'Score = mean(commits_ratio 0.5, delta_ratio 0.5, contributors_ratio 0.5) x owner 1.0' in human
    assert 'location.strong (1)' in human


async def test_output_can_leave_out_personal_data(scanner):
    with aioresponses() as m:
        mock_repo(m, {'alice': {'location': 'Berlin'}, 'bob': {'location': 'Moscow, Russia', 'bio': 'hello'}})
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    full = json.dumps(repo.get_verbose_output(verbose_level=3, output_type='json'))
    assert 'Moscow, Russia' in full and 'Berlin' in full and 'hello' in full
    assert 'Moscow' in repo.get_verbose_output(verbose_level=2, output_type='human')

    for level in (2, 3):
        dumped = json.dumps(repo.get_verbose_output(verbose_level=level, output_type='json', include_pii=False))
        assert 'Moscow' not in dumped and 'Berlin' not in dumped and 'hello' not in dumped
        assert 'location.strong' in dumped and 'bob' in dumped
    human = repo.get_verbose_output(verbose_level=2, output_type='human', include_pii=False)
    assert 'Moscow' not in human and "Rule: 'moscow'." in human


async def test_bots_are_not_scanned_or_counted(scanner):
    with aioresponses() as m:
        mock_repo(m, {'bob': {'location': 'Moscow, Russia'}, 'dependabot[bot]': {}})
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    assert ok is True
    assert [c.login for c in repo.contributors_list] == ['bob']
    assert repo.contributors_count == 1 and repo.commits == 10
    assert repo.excluded_bots == ['dependabot[bot]']
    assert repo.get_verbose_output(verbose_level=0, output_type='json')['risky_score'] == 100.0


def test_bot_detection():
    from repometascore.risky_repo import Repo
    assert Repo.is_bot({'login': 'ci-helper', 'type': 'Bot'})
    assert Repo.is_bot({'login': 'Renovate[bot]', 'type': 'User'})
    assert not Repo.is_bot({'login': 'robot', 'type': 'User'})


def test_recency_weight_halves_every_half_life():
    from repometascore.risky_repo import Repo
    week = Repo.SECONDS_PER_WEEK
    repo = Repo('a', 'b', {'recency_half_life_weeks': 52})
    assert repo.week_weight(1000 * week, now=1000 * week) == 1
    assert repo.week_weight(1000 * week - 52 * week, now=1000 * week) == 0.5
    assert repo.week_weight(1000 * week - 104 * week, now=1000 * week) == 0.25
    assert Repo('a', 'b', {}).week_weight(0, now=1000 * week) == 1


async def test_recency_moves_score_to_recent_contributors(config_file, default_config):
    import time
    now = int(time.time())
    old, recent = now - 260 * 7 * 24 * 3600, now - 7 * 24 * 3600
    rms = RepoMetaScore(config=config_file({**default_config, 'git_tokens': ['test'], 'recency_half_life_weeks': 52}))
    try:
        with aioresponses() as m:
            # bob (risky) wrote everything five years ago, alice works on it now
            m.get(re.compile(rf'(?i){API}/repos/{REPO}/stats/contributors$'), payload=[
                {'author': user('alice'), 'weeks': [{'w': recent, 'a': 10, 'd': 0, 'c': 1}]},
                {'author': user('bob'), 'weeks': [{'w': old, 'a': 100, 'd': 0, 'c': 10}]},
            ])
            mock_repo(m, {'alice': {'location': 'Berlin'}, 'bob': {'location': 'Moscow, Russia'}})
            [(ok, repo)] = await rms.scan_repos([f'https://github.com/{REPO}'])
    finally:
        await rms.close()
    alice, bob = sorted(repo.contributors_list, key=lambda c: c.login)
    assert bob.commits < alice.commits
    assert repo.get_score_breakdown()['components']['commits_ratio'] < 0.5


async def test_owner_organization_is_checked_by_the_rules(scanner):
    with aioresponses() as m:
        m.get(f'{API}/users/acme', payload={**user('acme'), 'type': 'Organization', 'location': 'Moscow'})
        mock_repo(m, {'alice': {'location': 'Berlin'}})
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    assert ok is True and repo.get_errors() == []
    assert repo.owner_profile.login == 'acme' and repo.risky_author is repo.owner_profile
    owner = repo.get_verbose_output(verbose_level=1, output_type='json')['owner_profile']
    assert owner['login'] == 'acme' and owner['triggered_rules'][0]['rule_id'] == 'location.strong'
    assert 'location' not in owner  # profile data is reported from -vv up
    assert repo.get_verbose_output(verbose_level=2, output_type='json')['owner_profile']['location'] == ['Moscow']
    hidden = repo.get_verbose_output(verbose_level=1, output_type='json', include_pii=False)['owner_profile']
    assert 'location' not in hidden and hidden['triggered_rules'][0]['rule_id'] == 'location.strong'
    assert 'Warning author of repo suspicious!' in repo.get_verbose_output(verbose_level=1, output_type='human')


async def test_owner_that_is_a_contributor_is_not_fetched_twice(scanner):
    with aioresponses() as m:
        mock_repo(m, {'acme': {'location': 'Berlin'}})
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    assert repo.owner_profile is None


async def test_risky_owner_sets_a_minimum_score(scanner):
    with aioresponses() as m:
        m.get(f'{API}/users/acme', payload={**user('acme'), 'type': 'Organization', 'location': 'Moscow'})
        mock_repo(m, {'alice': {'location': 'Berlin'}})
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    out = repo.get_verbose_output(verbose_level=1, output_type='json')
    assert out['risky_score'] == 80.0 and out['verbal_score'] == 'High'
    assert out['score_breakdown']['owner_min_score'] == 0.8
    assert 'risky owner minimum 0.8' in repo.get_verbose_output(verbose_level=1, output_type='human')


async def test_owner_organization_name_is_matched_as_a_company(scanner):
    with aioresponses() as m:
        m.get(f'{API}/users/acme', payload={**user('acme'), 'login': 'avito-tech', 'type': 'Organization', 'name': 'Avito'})
        mock_repo(m, {'alice': {'location': 'Berlin'}})
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    found = [(r.rule_id, r.trigger) for r in repo.owner_profile.triggered_rules if r.rule_id == 'company.strong']
    assert found == [('company.strong', 'avito')]  # login 'avito-tech' and name 'Avito': reported once
    assert repo.risky_author is repo.owner_profile


async def test_owner_organization_without_company_name_stays_clean(scanner):
    # 'start' is no longer a trigger, and 'acme' holds none
    with aioresponses() as m:
        m.get(f'{API}/users/acme', payload={**user('acme'), 'type': 'Organization', 'name': 'Startups United'})
        mock_repo(m, {'alice': {'location': 'Berlin'}})
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    assert repo.owner_profile.triggered_rules == [] and repo.risky_author is None


async def test_owner_profile_data_is_left_out_at_verbose_1(scanner):
    with aioresponses() as m:
        mock_repo(m, {'alice': {'location': 'Berlin'}})
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    from repometascore.contributor import Contributor
    repo.owner_profile = Contributor({'login': 'acme', 'url': 'https://api.github.com/users/acme',
                                      'location': 'Moscow', 'email': 'boss@acme.example', 'bio': 'CEO'})
    owner = repo.get_verbose_output(verbose_level=1, output_type='json')['owner_profile']
    assert owner['login'] == 'acme'
    assert not {'location', 'emails', 'bio', 'names'} & set(owner)


async def test_reports_name_the_rules_and_tool_version(scanner, default_config):
    with aioresponses() as m:
        mock_repo(m, {'alice': {'location': 'Berlin'}})
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    short = repo.get_verbose_output(verbose_level=0, output_type='json')
    assert short['rules_version'] == default_config['rules_version'] and short['tool_version']
    assert f"Rules version {default_config['rules_version']}, repometascore " in repo.get_verbose_output(1)
