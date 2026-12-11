"""Repository metadata and releases, and the maintenance signals computed from them."""
import re

import aiohttp
import pytest
from aioresponses import aioresponses

from repometascore.github_api import GithubAPI
from tests.test_scan import scanner  # noqa: F401 (fixture)

API = 'https://api.github.com'
BASE = f'{API}/repos/acme/widget'


async def call(method, *args, **kwargs):
    async with aiohttp.ClientSession() as session:
        api = GithubAPI(session=session, config={'git_tokens': ['test']})
        return await getattr(api, method)(*args, **kwargs)


async def test_repo_info_and_releases_are_read():
    with aioresponses() as m:
        m.get(BASE, payload={'full_name': 'acme/widget', 'archived': False})
        m.get(re.compile(rf'{BASE}/releases\?.*'), payload=[{'tag_name': 'v1', 'author': {'login': 'alice'}}])
        info = await call('get_repo_info', 'acme', 'widget')
        releases = await call('get_repo_releases', 'acme', 'widget')
    assert info['full_name'] == 'acme/widget'
    assert releases == [{'tag_name': 'v1', 'author': {'login': 'alice'}}]


async def test_repository_without_releases():
    with aioresponses() as m:
        m.get(re.compile(rf'{BASE}/releases\?.*'), payload=[])
        assert await call('get_repo_releases', 'acme', 'widget') == []


from repometascore.maintenance import YEAR_SECONDS, bus_factor, summarize  # noqa: E402

NOW = 1_800_000_000


def test_bus_factor_counts_people_behind_half_the_commits():
    assert bus_factor({'alice': 90, 'bob': 5, 'carol': 5}) == 1
    assert bus_factor({'alice': 40, 'bob': 30, 'carol': 30}) == 2
    assert bus_factor({'alice': 50, 'bob': 50}) == 1          # exactly half is enough
    assert bus_factor({'a': 1, 'b': 1, 'c': 1, 'd': 1}) == 2
    assert bus_factor({}) == 0 and bus_factor({'alice': 0}) == 0


def test_summary_of_a_single_maintainer_project():
    summary = summarize({'archived': False}, [{'published_at': '2026-01-02T10:00:00Z'},
                                              {'published_at': '2026-11-30T10:00:00Z'}, {}],
                        {'alice': 30, 'bob': 2}, NOW - 86400, NOW)
    assert summary == {'archived': False, 'bus_factor': 1, 'active_contributors': 2,
                       'last_commit': '2027-01-14', 'last_release': '2026-11-30', 'transfer': None,
                       'latest_release': None,
                       'flags': ['single_maintainer']}


def test_summary_of_an_archived_inactive_project():
    summary = summarize({'archived': True}, [], {}, NOW - 3 * YEAR_SECONDS, NOW)
    assert summary['flags'] == ['archived', 'inactive']
    assert summary['last_release'] is None and summary['bus_factor'] == 0


def test_bus_factor_unknown_without_statistics():
    summary = summarize({}, [], None, None, NOW)
    assert summary['bus_factor'] is None and summary['active_contributors'] is None
    assert summary['flags'] == [] and summary['last_commit'] is None


async def test_scan_counts_only_last_year_commits(scanner, monkeypatch):
    import time as time_module
    from tests.test_scan import REPO, mock_repo, user
    week = int(time_module.time()) - 7 * 86400
    with aioresponses() as m:
        m.get(re.compile(rf'(?i){API}/repos/{REPO}/stats/contributors$'), payload=[
            {'author': user('alice'), 'weeks': [{'w': week, 'a': 1, 'd': 1, 'c': 40}]},
            {'author': user('bob'), 'weeks': [{'w': week, 'a': 1, 'd': 1, 'c': 5},
                                              {'w': 0, 'a': 1, 'd': 1, 'c': 500}]},
        ], repeat=True)
        mock_repo(m, {'alice': {}, 'bob': {}})
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    assert repo.maintenance['bus_factor'] == 1 and repo.maintenance['active_contributors'] == 2
    assert repo.maintenance['flags'] == ['single_maintainer']
    json_out = repo.get_verbose_output(verbose_level=1, output_type='json')
    assert json_out['maintenance'] == repo.maintenance and 'recent_commits' not in json_out
    assert 'first_commit_time' not in json_out and repo.first_commit_time['bob'] == 0


async def test_commits_without_an_account_keep_a_project_active(scanner):
    import time as time_module
    from tests.test_scan import REPO, mock_repo, user
    week = int(time_module.time()) - 7 * 86400
    with aioresponses() as m:
        m.get(re.compile(rf'(?i){API}/repos/{REPO}/stats/contributors$'), payload=[
            {'author': user('alice'), 'weeks': [{'w': 0, 'a': 1, 'd': 1, 'c': 50}]},
            {'author': None, 'weeks': [{'w': week, 'a': 1, 'd': 1, 'c': 30}]},
            {'author': user('dependabot[bot]', type='Bot'), 'weeks': [{'w': week, 'a': 1, 'd': 1, 'c': 9}]},
        ], repeat=True)
        mock_repo(m, {'alice': {}})
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    assert repo.maintenance['bus_factor'] == 0 and repo.maintenance['last_commit'] is not None
    assert 'inactive' not in repo.maintenance['flags']


async def test_failed_maintenance_requests_are_one_repository_error(scanner):
    from tests.test_scan import REPO, mock_repo
    with aioresponses() as m:
        mock_repo(m, {'alice': {}}, failing=[re.compile(rf'(?i){API}/repos/{REPO}/releases\?.*')])
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    assert ok is True and repo.maintenance is None
    assert [e.split(':')[1].strip() for e in repo.get_errors()] == ['maintenance']


def _repo(summary):
    from repometascore.risky_repo import Repo
    repo = Repo('acme', 'widget', {})
    repo.maintenance = summary
    return repo


def test_reports_show_maintenance_apart_from_the_score():
    repo = _repo(summarize({'archived': False}, [{'published_at': '2026-11-30T10:00:00Z'}],
                           {'alice': 30}, NOW - 86400, NOW))
    short = repo.get_verbose_output(verbose_level=0)
    assert 'Maintenance (not in the score): one person made most commits of the last year' in short
    detailed = repo.get_verbose_output(verbose_level=1)
    assert ('Maintenance (not in the score): bus factor 1 (1 contributor(s) committed in the last year), '
            'last commit in the week of 2027-01-14, last release 2026-11-30. '
            'Warning: one person made most commits of the '
            'last year') in detailed
    assert repo.get_verbose_output(verbose_level=0, output_type='json')['maintenance_flags'] == ['single_maintainer']


def test_healthy_or_unknown_maintenance_adds_no_warning():
    healthy = _repo(summarize({}, [], {'alice': 3, 'bob': 3, 'carol': 3}, NOW, NOW))
    assert 'Maintenance' not in healthy.get_verbose_output(verbose_level=0)
    assert 'Warning' not in healthy.get_verbose_output(verbose_level=1)
    unknown = _repo(None)
    assert 'Maintenance' not in unknown.get_verbose_output(verbose_level=1)
    assert unknown.get_verbose_output(verbose_level=0, output_type='json')['maintenance_flags'] == []


from repometascore.maintenance import transfer  # noqa: E402


def test_moved_to_another_owner_is_a_transfer_but_a_rename_is_not():
    assert transfer('encode/starlette', {'full_name': 'Kludex/starlette'}, None) == {
        'moved_from': 'encode/starlette', 'current': 'Kludex/starlette'}
    assert transfer('acme/old-name', {'full_name': 'acme/new-name'}, None) is None
    assert transfer('Acme/widget', {'full_name': 'acme/widget'}, None) is None


def test_owner_younger_than_repository_is_a_transfer_whatever_url_was_scanned():
    info = {'full_name': 'neworg/widget', 'created_at': '2015-03-01T00:00:00Z'}
    assert transfer('neworg/widget', info, '2023-06-10T00:00:00Z') == {
        'owner_newer_than_repository': True, 'repository_created': '2015-03-01', 'owner_created': '2023-06-10'}
    assert transfer('neworg/widget', info, '2010-01-01T00:00:00Z') is None
    assert transfer('neworg/widget', info, None) is None


def test_transfer_is_flagged_and_explained():
    summary = summarize({'full_name': 'Kludex/starlette'}, [], {'a': 5, 'b': 5, 'c': 5}, NOW, NOW,
                        requested='encode/starlette')
    assert summary['flags'] == ['transferred']
    text = _repo(summary).get_verbose_output(verbose_level=1)
    assert 'moved from encode/starlette to Kludex/starlette. Warning: handed over to another owner' in text


async def test_scan_reads_owner_age(scanner):
    from tests.test_scan import REPO, mock_repo
    with aioresponses() as m:
        m.get(re.compile(rf'(?i){API}/repos/{REPO}$'), repeat=True, payload={
            'full_name': REPO, 'created_at': '2015-03-01T00:00:00Z', 'owner': {'login': 'acme'}})
        m.get(f'{API}/users/acme', repeat=True, payload={
            'login': 'acme', 'type': 'Organization', 'created_at': '2023-06-10T00:00:00Z'})
        mock_repo(m, {'alice': {}})
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    assert repo.maintenance['transfer']['owner_created'] == '2023-06-10'
    assert 'transferred' in repo.maintenance['flags'] and repo.get_errors() == []


from repometascore.maintenance import _time, latest_release  # noqa: E402

DAY = 86400


def rel(tag, date, login, kind='User'):
    return {'tag_name': tag, 'published_at': f'{date}T12:00:00Z', 'author': {'login': login, 'type': kind}}


# the moment of a handover (the xz pattern): the first release published by the new maintainer
HANDOVER = [rel('v2.4.0', '2023-03-18', 'newdev'), rel('v2.3.1', '2023-01-11', 'longtime'),
           rel('v2.3.0', '2022-12-13', 'longtime'), rel('v2.2.5', '2020-03-17', 'longtime')]


def test_latest_release_by_a_newcomer_is_flagged():
    first = {'newdev': _time('2022-02-07T00:00:00Z'), 'longtime': _time('2009-01-01T00:00:00Z')}
    release = latest_release(HANDOVER, first)
    assert release == {'tag': 'v2.4.0', 'published': '2023-03-18', 'author': 'newdev',
                       'author_first_commit': '2022-02-07', 'earlier_release_authors': ['longtime'],
                       'by_newcomer': True}
    summary = summarize({}, HANDOVER, {'newdev': 50, 'longtime': 40, 'other': 30}, NOW, NOW, first_commit_time=first)
    assert summary['flags'] == ['release_by_newcomer']
    text = _repo(summary).get_verbose_output(verbose_level=1)
    assert ('release v2.4.0 published by newdev '
            '(first commit in the week of 2022-02-07; earlier releases by longtime). '
            'Warning: the latest release was published by a newcomer') in text


async def test_scan_flags_a_release_by_a_newcomer(scanner):
    import time as time_module
    from tests.test_scan import REPO, mock_repo, user
    now = int(time_module.time())
    week = now - now % (7 * 86400)
    released = time_module.strftime('%Y-%m-%dT%H:%M:%SZ', time_module.gmtime(now - 86400))
    releases = [rel('v2.4.0', released[:10], 'newdev'), rel('v2.3.1', '2023-01-11', 'longtime'),
                rel('v2.3.0', '2022-12-13', 'longtime')]
    with aioresponses() as m:
        m.get(re.compile(rf'(?i){API}/repos/{REPO}/releases\?.*'), payload=releases, repeat=True)
        m.get(re.compile(rf'(?i){API}/repos/{REPO}/stats/contributors$'), payload=[
            {'author': user('longtime'), 'weeks': [{'w': 0, 'a': 1, 'd': 1, 'c': 50},
                                                   {'w': week, 'a': 1, 'd': 1, 'c': 5}]},
            {'author': user('newdev'), 'weeks': [{'w': week - 30 * 86400, 'a': 1, 'd': 1, 'c': 40}]},
        ], repeat=True)
        mock_repo(m, {'longtime': {}, 'newdev': {}})
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    assert ok is True and 'release_by_newcomer' in repo.maintenance['flags']
    assert repo.maintenance['latest_release']['author'] == 'newdev'


@pytest.mark.parametrize('first, newcomer', [
    ({'newdev': None}, True),                                               # no commits at all
    ({'newdev': _time('2015-01-01T00:00:00Z')}, False),                     # long-time contributor
    (None, False),                                                          # no statistics
])
def test_newcomer_needs_recent_first_commit(first, newcomer):
    first = first if first is None else {k: v for k, v in first.items() if v}
    assert latest_release(HANDOVER, first)['by_newcomer'] is newcomer


def test_same_release_manager_bots_and_single_release_are_not_flagged():
    same = [rel('v2', '2024-01-01', 'alice'), rel('v1', '2023-01-01', 'Alice')]
    assert latest_release(same, {})['by_newcomer'] is False
    bot = [rel('v2', '2024-01-01', 'github-actions[bot]', 'Bot'), rel('v1', '2023-01-01', 'alice')]
    assert latest_release(bot, {})['author'] == 'alice'
    assert latest_release([rel('v1', '2024-01-01', 'bob')], {})['by_newcomer'] is False
    assert latest_release([{'tag_name': 'v1', 'published_at': None}], {}) is None
