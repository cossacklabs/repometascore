"""Token, config and output handling of the command line entry point."""
import asyncio
import json
import os
import stat
import sys

import pytest
from aioresponses import aioresponses

import repometascore.__main__ as cli
from tests.test_scan import mock_repo


@pytest.fixture
def captured(monkeypatch):
    """Run main() up to RepoMetaScore construction and capture its arguments."""
    seen = {}

    class Stop(Exception):
        pass

    class FakeRMS:
        def __init__(self, config, git_tokens=None, verbose=0, **options):
            seen.update(config=config, git_tokens=git_tokens, **options)
            raise Stop

    monkeypatch.setattr(cli, 'RepoMetaScore', FakeRMS)
    monkeypatch.delenv('GITHUB_TOKEN', raising=False)

    async def run(*argv):
        monkeypatch.setattr(sys, 'argv', ['repometascore', '--url', 'https://github.com/a/b', *argv])
        with pytest.raises(Stop):
            await cli.main()
        return seen
    return run


@pytest.fixture
def token_file(tmp_path):
    path = tmp_path / 'tokens'
    path.write_text('file-token\n\n')
    return str(path)


async def test_config_and_tokenfile_together(captured, token_file, tmp_path):
    seen = await captured('--config', str(tmp_path / 'c.json'), '--tokenfile', token_file)
    assert seen['config'].endswith('c.json')
    assert seen['git_tokens'] == ['file-token']


async def test_no_tokens_keeps_config_tokens(captured):
    seen = await captured()
    assert seen['git_tokens'] is None


async def test_env_token_used_without_tokenfile(captured, monkeypatch):
    monkeypatch.setenv('GITHUB_TOKEN', 'env-token')
    seen = await captured()
    assert seen['git_tokens'] == ['env-token']


async def test_tokenfile_wins_over_env(captured, token_file, monkeypatch):
    monkeypatch.setenv('GITHUB_TOKEN', 'env-token')
    seen = await captured('--tokenfile', token_file)
    assert seen['git_tokens'] == ['file-token']


async def test_twitter_flag(captured):
    assert (await captured())['twitter_enabled'] is None
    assert (await captured('--twitter'))['twitter_enabled'] is True


def test_config_tokens_survive_when_no_tokens_passed(config_file):
    from repometascore.repo_meta_score import RepoMetaScore
    import asyncio

    async def build():
        rms = RepoMetaScore(config=config_file({'git_tokens': ['from-config'], 'fields': []}), git_tokens=None)
        await rms.close()
        return rms.config['git_tokens']
    assert asyncio.run(build()) == ['from-config']


async def test_session_closed_when_scan_raises(monkeypatch, config_file):
    from repometascore.repo_meta_score import RepoMetaScore
    closed = []

    async def boom(self, urls):
        raise RuntimeError('scan failed')

    async def close(self):
        closed.append(True)
    monkeypatch.setattr(RepoMetaScore, 'scan_repos', boom)
    monkeypatch.setattr(RepoMetaScore, 'close', close)
    monkeypatch.setattr(sys, 'argv', ['repometascore', '--url', 'https://github.com/a/b',
                                      '--config', config_file({'fields': []})])
    with pytest.raises(RuntimeError):
        await cli.main()
    assert closed == [True]


async def test_verbose_json_output_keeps_stdout_valid_json(monkeypatch, capsys, config_file, default_config):
    monkeypatch.setenv('GITHUB_TOKEN', 'test')
    monkeypatch.setattr(sys, 'argv', ['repometascore', '--url', 'https://github.com/acme/widget',
                                      '--config', config_file(default_config), '--outputType', 'json', '-v'])
    with aioresponses() as m:
        mock_repo(m, {'alice': {'location': 'Berlin'}})
        assert await cli.main() == 0
    out, err = capsys.readouterr()
    assert json.loads(out)[0]['repository'] == 'https://github.com/acme/widget'
    assert 'Processing output' in err


def test_new_output_file_is_owner_only(tmp_path):
    path = tmp_path / 'report.json'
    cli.write_private(str(path), 'x')
    assert path.read_text() == 'x'
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


async def test_cache_flag(captured):
    assert (await captured('--cache', 'c.sqlite'))['http_cache_path'] == 'c.sqlite'
    assert (await captured())['http_cache_path'] is None


async def test_social_lookups_flag(captured):
    assert (await captured('--social-lookups'))['social_lookups'] is True
    assert (await captured())['social_lookups'] is None


async def test_infra_lookups_flag(captured):
    assert (await captured('--infra-lookups'))['infra_lookups'] is True


async def _run(monkeypatch, config_file, default_config, *argv, users=None):
    monkeypatch.setenv('GITHUB_TOKEN', 'test')
    monkeypatch.setattr(sys, 'argv', ['repometascore', '--url', 'https://github.com/acme/widget',
                                      '--config', config_file(default_config), *argv])
    with aioresponses() as m:
        mock_repo(m, users or {'alice': {'location': 'Berlin'}, 'bob': {'location': 'Moscow, Russia'}})
        return await cli.main()


async def test_fail_on_exits_3_at_or_above_the_level(monkeypatch, capsys, config_file, default_config):
    # one of two contributors is risky: 50%, medium; 2 is left to argparse for wrong arguments
    assert await _run(monkeypatch, config_file, default_config, '--fail-on', 'medium') == 3
    assert await _run(monkeypatch, config_file, default_config, '--fail-on', 'HIGH') == 0
    assert await _run(monkeypatch, config_file, default_config) == 0
    assert await _run(monkeypatch, config_file, default_config, '--fail-on', 'medium',
                      users={'alice': {'location': 'Berlin'}}) == 0


def test_fail_on_rejects_unknown_levels(monkeypatch):
    monkeypatch.setattr(sys, 'argv', ['repometascore', '--url', 'x', '--fail-on', 'severe'])
    with pytest.raises(SystemExit):
        asyncio.run(cli.main())
