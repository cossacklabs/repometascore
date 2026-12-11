"""The ignore file: accepted findings with a reason and an optional end date."""
import datetime
import re

import pytest

from repometascore.ignore import IgnoreFileError, IgnoreList

TODAY = datetime.date(2026, 12, 11)

TEXT = """
# accepted dependencies
acme/widget                                    # internal fork, reviewed 2026-11
https://github.com/Foo/Bar maintenance-single_maintainer until=2027-06-01  # small but stable
old/lib risky-repository until=2026-01-01     # was replaced, entry left behind
"""


def test_entries_match_by_repository_and_rule():
    ignore = IgnoreList.parse(TEXT, today=TODAY)
    assert ignore.match('Acme/Widget', 'risky-repository').reason == 'internal fork, reviewed 2026-11'
    assert ignore.match('acme/widget', 'maintenance-inactive') is not None          # '*' by default
    assert ignore.match('foo/bar', 'maintenance-single_maintainer').until == datetime.date(2027, 6, 1)
    assert ignore.match('foo/bar', 'risky-repository') is None
    assert ignore.match('other/repo', 'risky-repository') is None


def test_expired_entries_no_longer_apply_and_are_listed():
    ignore = IgnoreList.parse(TEXT, today=TODAY)
    assert ignore.match('old/lib', 'risky-repository') is None
    assert [(e.repository, e.line) for e in ignore.expired()] == [('old/lib', 5)]
    assert IgnoreList.parse(TEXT, today=datetime.date(2025, 1, 1)).match('old/lib', 'risky-repository')


@pytest.mark.parametrize('line, message', [
    ('acme/widget', "give the reason after '#'"),
    ('acme/widget   #   ', "give the reason after '#'"),
    ('not-a-repo # why', 'Not a GitHub repository URL'),
    ('acme/widget until=next-year # why', 'until must be YYYY-MM-DD'),
    ('acme/widget risky-repository extra # why', "unexpected 'extra'"),
    ('acme/widget risky-repo # why', "unknown rule 'risky-repo'"),
    ('https://github.com/acme/widget#readme risky-repository # why', "no '#' in the repository"),
    ('acme/widget#why', "give the reason after '#'"),
])
def test_bad_lines_name_the_file_and_line(line, message):
    with pytest.raises(IgnoreFileError) as error:
        IgnoreList.parse(f'\n{line}\n', path='deps.ignore')
    assert str(error.value).startswith('deps.ignore:2: ') and message in str(error.value)


import json  # noqa: E402
import sys  # noqa: E402

from aioresponses import aioresponses  # noqa: E402

from repometascore import __main__ as cli  # noqa: E402
from tests.test_scan import mock_repo  # noqa: E402

USERS = {'alice': {'location': 'Berlin'}, 'bob': {'location': 'Moscow, Russia'}}   # 50%, medium


async def run(monkeypatch, tmp_path, config_file, default_config, ignore_text, *argv):
    (tmp_path / '.repometascoreignore').write_text(ignore_text)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('GITHUB_TOKEN', 'test')
    monkeypatch.setattr(sys, 'argv', ['repometascore', '--url', 'https://github.com/acme/widget',
                                      '--config', config_file(default_config), *argv])
    with aioresponses() as m:
        mock_repo(m, USERS)
        return await cli.main()


async def test_accepted_risk_does_not_fail_and_is_reported(monkeypatch, capsys, tmp_path, config_file, default_config):
    code = await run(monkeypatch, tmp_path, config_file, default_config,
                     'acme/widget risky-repository  # reviewed, contributors left in 2023\n',
                     '--fail-on', 'medium', '--outputType', 'json')
    assert code == 0
    [report] = json.loads(capsys.readouterr().out)
    assert report['ignored'] == [{'rule': 'risky-repository', 'reason': 'reviewed, contributors left in 2023',
                                  'until': None}]


async def test_accepted_findings_are_suppressed_in_sarif(monkeypatch, capsys, tmp_path, config_file, default_config):
    await run(monkeypatch, tmp_path, config_file, default_config, 'acme/widget # internal fork\n',
              '--outputType', 'sarif')
    results = json.loads(capsys.readouterr().out)['runs'][0]['results']
    assert results and all(r['suppressions'] == [{'kind': 'external', 'status': 'accepted',
                                                  'justification': 'internal fork'}] for r in results)


async def test_other_rules_and_expired_entries_still_count(monkeypatch, capsys, tmp_path, config_file, default_config):
    code = await run(monkeypatch, tmp_path, config_file, default_config,
                     'acme/widget maintenance-inactive  # old but fine\n'
                     'acme/widget risky-repository until=2020-01-01  # was accepted once\n',
                     '--fail-on', 'medium')
    out, err = capsys.readouterr()
    assert code == 3
    assert '.repometascoreignore:2: expired on 2020-01-01, no longer applied' in err
    assert 'Accepted in the ignore file: maintenance-inactive (old but fine)' in out


async def test_broken_ignore_file_stops_the_run(monkeypatch, capsys, tmp_path, config_file, default_config):
    assert await run(monkeypatch, tmp_path, config_file, default_config, 'acme/widget\n') == 1
    assert "Cannot use the ignore file: .repometascoreignore:1: give the reason" in capsys.readouterr().err


async def test_an_accepted_scan_failure_does_not_fail_the_run(monkeypatch, capsys, tmp_path, config_file,
                                                             default_config):
    (tmp_path / '.repometascoreignore').write_text('acme/missing scan-failed  # moved, tracked elsewhere\n')
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('GITHUB_TOKEN', 'test')
    for argv, expected in (([], 0), (['--fail-on', 'medium'], 3)):
        monkeypatch.setattr(sys, 'argv', ['repometascore', '--url', 'https://github.com/acme/widget',
                                          'https://github.com/acme/missing', '--config',
                                          config_file(default_config), *argv])
        with aioresponses() as m:
            m.get(re.compile(r'https://api\.github\.com/repos/acme/missing\b.*'), status=404,
                  payload={'message': 'Not Found'}, repeat=True)
            mock_repo(m, USERS)
            assert await cli.main() == expected
