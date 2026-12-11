"""Resolving dependencies to GitHub repositories through their registries (mocked)."""
import re

import aiohttp
import pytest
from aioresponses import aioresponses

from repometascore.manifests import Dependency
from repometascore.registries import Registries, github_repository, go_repository


@pytest.mark.parametrize('url, repository', [
    ('https://github.com/psf/requests', 'psf/requests'),
    ('git+https://github.com/expressjs/express.git', 'expressjs/express'),
    ('git@github.com:serde-rs/serde.git', 'serde-rs/serde'),
    ('https://github.com/pallets/click/tree/main/docs', 'pallets/click'),
    ('https://github.com/sponsors/someone', None),
    ('git+ssh://git@github.com/acme/widget.git', 'acme/widget'),
    ('https://example.org/github.com/acme/widget', None),
    ('https://notgithub.com/acme/widget', None),
    ('https://github.com.example.org/acme/widget', None),
    ('https://gitlab.com/acme/widget', None),
    (None, None),
])
def test_github_urls(url, repository):
    assert github_repository(url) == repository


@pytest.mark.parametrize('module, repository', [
    ('github.com/spf13/cobra', 'spf13/cobra'),
    ('github.com/aws/aws-sdk-go-v2/service/s3', 'aws/aws-sdk-go-v2'),
    ('golang.org/x/sync', 'golang/sync'),
    ('gopkg.in/yaml.v3', 'go-yaml/yaml'),
    ('gopkg.in/natefinch/lumberjack.v2', 'natefinch/lumberjack'),
    ('go.uber.org/zap', None),
])
def test_go_modules(module, repository):
    assert go_repository(module) == repository


def dep(ecosystem, name, line=1):
    return Dependency(ecosystem, name, 'manifest', line)


async def resolve(deps):
    async with aiohttp.ClientSession() as session:
        return await Registries(session).resolve_all(deps)


async def test_registries_give_the_source_repository():
    with aioresponses() as m:
        m.get('https://pypi.org/pypi/requests/json', payload={'info': {
            'project_urls': {'Documentation': 'https://requests.readthedocs.io',
                             'Source': 'https://github.com/psf/requests'}}})
        m.get('https://registry.npmjs.org/@scope/pkg/latest', payload={'repository': 'github:acme/pkg'})
        m.get('https://crates.io/api/v1/crates/serde', payload={'crate': {'repository': 'https://github.com/serde-rs/serde'}})
        result = await resolve([dep('pypi', 'requests'), dep('npm', '@scope/pkg'), dep('cargo', 'serde'),
                                dep('go', 'github.com/spf13/cobra')])
        requests_made = [str(url) for _, url in m.requests]
    assert [r.repository for r in result] == ['psf/requests', 'acme/pkg', 'serde-rs/serde', 'spf13/cobra']
    assert not any('cobra' in url for url in requests_made)         # Go modules need no lookup


async def test_unresolved_dependencies_say_why():
    with aioresponses() as m:
        m.get('https://pypi.org/pypi/internal-tool/json', status=404)
        m.get('https://registry.npmjs.org/left-pad/latest', payload={'repository': {'url': 'https://gitlab.com/x/y'}})
        m.get('https://crates.io/api/v1/crates/flaky', status=500)
        m.get('https://pypi.org/pypi/proxied/json', body='<html>Access denied</html>')
        m.get('https://pypi.org/pypi/docs-only/json', payload={'info': {'project_urls': {
            'Documentation': 'https://github.com/other/docs-site'}}})
        result = await resolve([dep('pypi', 'internal-tool'), dep('npm', 'left-pad'), dep('cargo', 'flaky'),
                                dep('go', 'go.uber.org/zap'), dep('pypi', 'proxied'), dep('pypi', 'docs-only')])
    assert [(r.repository, r.reason, r.failed) for r in result] == [
        (None, 'not found in the registry', False),
        (None, 'the registry lists no GitHub repository', False),
        (None, 'registry lookup failed: ClientResponseError', True),
        (None, 'module is not hosted on GitHub', False),
        (None, 'registry lookup failed: JSONDecodeError', True),
        (None, 'the registry lists no GitHub repository', False),
    ]


async def test_each_package_is_looked_up_once():
    with aioresponses() as m:
        m.get(re.compile(r'https://pypi\.org/pypi/rich/json'), payload={'info': {'home_page': 'https://github.com/Textualize/rich'}})
        result = await resolve([dep('pypi', 'rich', 2), dep('pypi', 'Rich', 7)])
        assert len(m.requests) == 1
    assert [(r.dependency.line, r.repository) for r in result] == [(2, 'Textualize/rich'), (7, 'Textualize/rich')]


async def test_linked_repositories_and_other_ecosystems_need_no_lookup():
    with aioresponses() as m:
        result = await resolve([Dependency('npm', '@scope/pkg', 'bom.json', 6, 'acme/pkg'),
                                Dependency('generic', 'zlib', 'bom.json', 8)])
        assert not m.requests
    assert [(r.repository, r.reason) for r in result] == [
        ('acme/pkg', ''), (None, 'generic packages are not looked up')]


import json  # noqa: E402
import sys  # noqa: E402

from repometascore import __main__ as cli  # noqa: E402
from tests.test_scan import mock_repo  # noqa: E402


async def test_cli_scans_a_manifest_and_points_sarif_at_its_lines(monkeypatch, capsys, tmp_path, config_file,
                                                                   default_config):
    manifest = tmp_path / 'requirements.txt'
    manifest.write_text('# app\nwidget==1.0\ninternal-tool\nWidget>=1  # listed twice\n')
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('GITHUB_TOKEN', 'test')
    monkeypatch.setattr(sys, 'argv', ['repometascore', '--manifest', 'requirements.txt', '--config',
                                      config_file(default_config), '--outputType', 'sarif'])
    with aioresponses() as m:
        m.get('https://pypi.org/pypi/widget/json', payload={'info': {'project_urls': {
            'Source': 'https://github.com/acme/widget'}}}, repeat=True)
        m.get('https://pypi.org/pypi/internal-tool/json', status=404)
        mock_repo(m, {'alice': {'location': 'Berlin'}, 'bob': {'location': 'Moscow, Russia'}})
        assert await cli.main() == 0
    out, err = capsys.readouterr()
    results = json.loads(out)['runs'][0]['results']
    locations = [(r['ruleId'], r['locations'][0]['physicalLocation']['region']['startLine']) for r in results]
    # widget is listed twice but scanned once, at its first line
    assert [loc for loc in locations if loc[0] == 'risky-repository'] == [('risky-repository', 2)]
    assert ('dependency-not-resolved', 3) in locations
    assert 'requirements.txt:3: internal-tool (pypi) not scanned: not found in the registry' in err


async def test_cli_fails_when_a_registry_cannot_be_asked(monkeypatch, capsys, tmp_path):
    (tmp_path / 'requirements.txt').write_text('widget\n')
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('GITHUB_TOKEN', 'test')
    monkeypatch.setattr(sys, 'argv', ['repometascore', '--manifest', 'requirements.txt', '--fail-on', 'high'])
    with aioresponses() as m:
        m.get('https://pypi.org/pypi/widget/json', status=503)
        m.get('https://api.github.com/rate_limit', payload={'rate': {'remaining': 5000, 'reset': 0}}, repeat=True)
        assert await cli.main() == 1
    assert 'registry lookup failed' in capsys.readouterr().err


async def test_cli_reports_a_broken_manifest(monkeypatch, capsys, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, 'argv', ['repometascore', '--manifest', 'Gemfile'])
    assert await cli.main() == 1
    assert 'Cannot read the manifest: Gemfile: not a supported manifest' in capsys.readouterr().err
