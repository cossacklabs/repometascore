"""Sanctioned organizations matched by domain, from an offline snapshot."""
import datetime
import json
from pathlib import Path

from aioresponses import aioresponses

from repometascore.sanctions import Sanctions
from tests.test_scan import REPO, mock_repo

EXAMPLE = Path(__file__).resolve().parent.parent / 'examples' / 'sanctions.example.json'

ENTITY = {'name': 'ExampleCorp', 'domains': ['example.ru'], 'basis': 'Decree No. 1/2025',
          'reference': 'https://example.gov/1', 'from': '2025-01-01', 'until': '2030-01-01'}


def snapshot(tmp_path, *entities):
    path = tmp_path / 'sanctions.json'
    path.write_text(json.dumps({'retrieved': '2026-01-01', 'entities': list(entities)}))
    return str(path)


def test_only_entries_in_force_are_used(tmp_path):
    expired = {**ENTITY, 'name': 'Old', 'until': '2020-01-01'}
    future = {**ENTITY, 'name': 'Later', 'from': '2031-01-01', 'until': None}
    open_ended = {**ENTITY, 'name': 'Open', 'until': None}
    s = Sanctions(snapshot(tmp_path, ENTITY, expired, future, open_ended), today=datetime.date(2026, 12, 7))
    assert [e['name'] for e in s.match('mail.example.ru')] == ['ExampleCorp', 'Open']
    assert s.match('notexample.ru') == [] and s.match('example.ru.evil.com') == []


def test_example_snapshot_entries_have_basis_and_dates():
    with open(EXAMPLE) as file:
        entities = json.load(file)['entities']
    for entity in entities:
        assert entity['domains'] and entity['basis'] and entity['reference'].startswith('https://')
        datetime.date.fromisoformat(entity['from'])


async def test_sanctioned_domain_is_reported_apart(config_file, default_config, tmp_path):
    from repometascore.repo_meta_score import RepoMetaScore
    rms = RepoMetaScore(config=config_file({**default_config, 'git_tokens': ['t'],
                                            'sanctions_snapshot': snapshot(tmp_path, ENTITY)}))
    try:
        with aioresponses() as m:
            mock_repo(m, {'bob': {'location': 'Berlin', 'email': 'bob@mail.example.ru'}})
            [(ok, repo)] = await rms.scan_repos([f'https://github.com/{REPO}'])
    finally:
        await rms.close()
    [bob] = repo.contributors_list
    [hit] = [r for r in bob.triggered_rules if r.category == 'sanctions']
    assert hit.trigger == 'ExampleCorp' and 'Decree No. 1/2025' in hit.value and 'until 2030-01-01' in hit.value
    out = repo.get_verbose_output(verbose_level=1, output_type='json')
    assert out['sanctions'] == {'contributors': 1, 'rules': {'sanctions.ua_nsdc': 1}}
    assert 'Domains of sanctioned organizations' in repo.get_verbose_output(verbose_level=1, output_type='human')


async def test_empty_setting_turns_the_check_off(config_file, default_config):
    from repometascore.repo_meta_score import RepoMetaScore
    rms = RepoMetaScore(config=config_file({**default_config, 'git_tokens': ['t'], 'sanctions_snapshot': ''}))
    assert rms.sanctions is None
    await rms.close()


async def test_check_is_off_without_a_snapshot(config_file, default_config):
    from repometascore.repo_meta_score import RepoMetaScore
    rms = RepoMetaScore(config=config_file({**default_config, 'git_tokens': ['t']}))
    assert rms.sanctions is None
    await rms.close()


def test_no_snapshot_is_bundled():
    import repometascore
    assert not (Path(repometascore.__file__).parent / 'data' / 'sanctions.json').exists()
