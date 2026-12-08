"""Commit time zones from a blobless clone; +03:00 in winter is a weak hint."""
import datetime

from aioresponses import aioresponses

from repometascore import git_history
from repometascore.git_history import CloneFailed, constant_utc_plus_3, parse_log
from tests.test_scan import REPO, mock_repo, scanner  # noqa: F401 (fixture)


def at(year, month, offset_minutes):
    return int(datetime.datetime(year, month, 15, 12, tzinfo=datetime.timezone.utc).timestamp()), offset_minutes


def year_of(winter_offset, summer_offset):
    return [at(y, m, winter_offset) for y in (2023, 2024) for m in (12, 1, 2)] + \
        [at(y, m, summer_offset) for y in (2023, 2024) for m in (6, 7, 8)]


def test_parse_log():
    out = 'Bob@Example.org\t1700000000 +0300\nalice@x.org\t1700000100 -0530\nbroken line\nx@y\tabc +0100\n'
    assert parse_log(out) == {'bob@example.org': [(1700000000, 180)], 'alice@x.org': [(1700000100, -330)]}


def test_moscow_all_year_matches():
    assert constant_utc_plus_3(year_of(180, 180))


def test_ukraine_and_europe_do_not_match():
    assert not constant_utc_plus_3(year_of(120, 180))   # Kyiv: +02 winter, +03 summer
    assert not constant_utc_plus_3(year_of(60, 120))    # Berlin
    assert not constant_utc_plus_3([at(2024, 7, 180)] * 20)   # summer only says nothing


def test_too_few_winter_commits_do_not_match():
    assert not constant_utc_plus_3([at(2024, 1, 180)] * 4)


async def scan(config_file, default_config, monkeypatch, history):
    from repometascore import repo_meta_score
    from repometascore.repo_meta_score import RepoMetaScore
    calls = []

    async def fake_load(author, name):
        calls.append((author, name))
        if isinstance(history, Exception):
            raise history
        return history
    monkeypatch.setattr(repo_meta_score, 'load_history', fake_load)
    rms = RepoMetaScore(config=config_file({**default_config, 'git_tokens': ['t'], 'clone_history': True}))
    try:
        with aioresponses() as m:
            mock_repo(m, {'bob': {'location': 'Berlin'}, 'alice': {'location': 'Berlin'}})
            [(ok, repo)] = await rms.scan_repos([f'https://github.com/{REPO}'])
    finally:
        await rms.close()
    return repo, calls


async def test_history_is_matched_by_email(config_file, default_config, monkeypatch):
    repo, calls = await scan(config_file, default_config, monkeypatch, {
        'bob@example.org': year_of(180, 180), 'alice@example.org': year_of(120, 180)})
    alice, bob = sorted(repo.contributors_list, key=lambda c: c.login)
    assert calls == [('acme', 'widget')]
    assert [(r.rule_id, r.sources) for r in bob.triggered_rules] == [('timezone.weak', ['history'])]
    assert bob.risk_rating == 0.1 and alice.triggered_rules == []
    assert 'commit_offsets' not in bob.get_json()
    repo.get_verbose_output(verbose_level=1, output_type='json')  # the clone task is not in the output


async def test_case_variants_of_an_email_count_commits_once(config_file, default_config):
    import asyncio
    from repometascore.contributor import Contributor
    from repometascore.repo_meta_score import RepoMetaScore

    class Scan:
        errors = []
        history = asyncio.get_running_loop().create_future()
    Scan.history.set_result({'bob@example.org': [at(2024, 1, 180)] * 3})
    rms = RepoMetaScore(config=config_file({**default_config, 'git_tokens': ['t']}))
    bob = Contributor({'login': 'bob', 'url': 'https://api.github.com/users/bob'})
    bob.emails = {'bob@example.org', 'Bob@Example.org'}
    await rms._RepoMetaScore__attach_history(Scan, bob)
    await rms.close()
    assert len(bob.commit_offsets) == 3


def test_log_uses_raw_author_emails(monkeypatch):
    import asyncio
    seen = []

    async def fake_run(*args, timeout):
        seen.append(args)
        return b''
    monkeypatch.setattr(git_history, '_run', fake_run)
    monkeypatch.setattr(git_history.shutil, 'which', lambda name: '/usr/bin/git')
    asyncio.run(git_history.load_history('acme', 'widget'))
    assert any('--format=%ae%x09%ad' in args for args in seen)


async def test_failed_clone_is_one_repository_error(config_file, default_config, monkeypatch):
    repo, _ = await scan(config_file, default_config, monkeypatch, CloneFailed('git clone failed: denied'))
    assert repo.get_errors() == ['repository: history: CloneFailed: git clone failed: denied']


async def test_no_clone_by_default(scanner, monkeypatch):
    from repometascore import repo_meta_score
    monkeypatch.setattr(repo_meta_score, 'load_history', None)  # would fail if called
    with aioresponses() as m:
        mock_repo(m, {'bob': {'location': 'Berlin'}})
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    assert ok and repo.get_errors() == []


def test_clone_failure_without_git(monkeypatch):
    import asyncio
    import pytest
    monkeypatch.setattr(git_history.shutil, 'which', lambda name: None)
    with pytest.raises(CloneFailed, match='git is not installed'):
        asyncio.run(git_history.load_history('a', 'b'))
