"""Repository metadata and releases, and the maintenance signals computed from them."""
import re

import aiohttp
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
