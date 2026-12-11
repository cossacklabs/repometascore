"""SARIF output for GitHub code scanning."""
import json
import sys

from aioresponses import aioresponses

from repometascore import __main__ as cli
from repometascore.repo_meta_score import FailedScan
from repometascore.risky_repo import Repo
from repometascore.sarif import RULES, to_sarif
from tests.test_scan import mock_repo

URL = 'https://github.com/acme/widget'


def repo_with(score_parts, flags=()):
    repo = Repo('acme', 'widget', {})
    repo.commits, repo.risky_commits = score_parts
    repo.contributors_count, repo.risky_contributors_count = 4, 3
    repo.maintenance = {'flags': list(flags)}
    return repo


def results(*items):
    return to_sarif(items, '1.0')['runs'][0]['results']


def test_risky_repository_is_an_error_with_counts_only():
    [result] = results((repo_with((100, 90)), ('deps.txt', 3)))
    assert result['ruleId'] == 'risky-repository' and result['level'] == 'error'
    assert result['message']['text'].startswith('acme/widget: risky score 82.5% (High). 3 of 4 contributors')
    assert result['locations'][0]['physicalLocation'] == {
        'artifactLocation': {'uri': 'deps.txt'}, 'region': {'startLine': 3}}


def test_levels_by_score_and_flag():
    assert [r['level'] for r in results((repo_with((100, 40)), None))] == ['warning']   # medium
    assert results((repo_with((100, 0)), None)) == []                                     # 37.5%, low
    flagged = results((repo_with((100, 0), ['single_maintainer', 'release_by_newcomer']), None))
    assert [(r['ruleId'], r['level']) for r in flagged] == [
        ('maintenance-single_maintainer', 'note'), ('maintenance-release_by_newcomer', 'warning')]
    assert flagged[0]['locations'][0]['physicalLocation'] == {'artifactLocation': {'uri': URL}}


def test_low_clean_repository_gives_no_results():
    repo = repo_with((100, 0))
    repo.contributors_count, repo.risky_contributors_count = 4, 0
    assert results((repo, None)) == []


def test_failed_scan_and_stable_fingerprints():
    [failed] = results((FailedScan('https://github.com/acme/gone', ValueError('Not found')), None))
    assert failed['ruleId'] == 'scan-failed' and 'acme/gone: ValueError: Not found' in failed['message']['text']
    a = results((repo_with((100, 90)), ('deps.txt', 3)))[0]['partialFingerprints']
    b = results((repo_with((100, 90)), ('deps.txt', 9)))[0]['partialFingerprints']
    assert a == b


def test_document_shape():
    sarif = to_sarif([], '1.0')
    assert sarif['version'] == '2.1.0'
    driver = sarif['runs'][0]['tool']['driver']
    assert driver['name'] == 'repometascore' and {r['id'] for r in driver['rules']} == set(RULES)


async def test_cli_writes_sarif_pointing_at_url_file_lines(monkeypatch, capsys, config_file, default_config, tmp_path):
    urls = tmp_path / 'deps.txt'
    urls.write_text(f'\n{URL}\n')
    monkeypatch.setenv('GITHUB_TOKEN', 'test')
    monkeypatch.setattr(sys, 'argv', ['repometascore', '--urlfile', str(urls), '--config',
                                      config_file(default_config), '--outputType', 'sarif'])
    with aioresponses() as m:
        mock_repo(m, {'alice': {'location': 'Berlin'}, 'bob': {'location': 'Moscow, Russia'}})
        assert await cli.main() == 0
    sarif = json.loads(capsys.readouterr().out)
    [result] = [r for r in sarif['runs'][0]['results'] if r['ruleId'] == 'risky-repository']
    assert result['locations'][0]['physicalLocation']['region'] == {'startLine': 2}
    assert 'Moscow' not in json.dumps(sarif) and 'bob' not in json.dumps(sarif)


def test_rules_version_is_kept_in_the_run():
    assert to_sarif([], '1.0', '2026.12.1')['runs'][0]['properties'] == {'rules_version': '2026.12.1'}
