"""MX/NS hosts and ASN countries of contributors' own domains, reported apart from the score."""
import pytest
from aioresponses import aioresponses

from repometascore.infrastructure import Infrastructure, own_domains
from tests.test_scan import API, REPO, mock_repo

DNS = {
    ('bobmail.org', 'MX'): ['mx.yandex.net'],
    ('bobmail.org', 'NS'): ['ns1.reg.ru', 'ns2.reg.ru'],
    ('mx.yandex.net', 'A'): ['77.88.21.249'],
    ('249.21.88.77.origin.asn.cymru.com', 'TXT'): ['13238 | 77.88.0.0/18 | RU | ripencc | 2004-01-01'],
    ('clean.dev', 'MX'): ['aspmx.l.google.com'],
    ('clean.dev', 'NS'): ['ns1.example.net'],
    ('aspmx.l.google.com', 'A'): ['142.250.1.26'],
    ('26.1.250.142.origin.asn.cymru.com', 'TXT'): ['15169 | 142.250.0.0/15 | US | arin | 2012-05-24'],
}


class FakeResolver:
    def __init__(self):
        self.queries = []

    async def query(self, name, rdtype):
        self.queries.append((name, rdtype))
        return DNS.get((name, rdtype), [])


def test_public_mail_domains_are_skipped():
    assert own_domains({'gmail.com', 'example.org', '1+bob.users.noreply.github.com'}, 'blog.example.org') == \
        ['example.org', 'blog.example.org']


async def test_describe_finds_mx_ns_and_asn():
    infra = Infrastructure(FakeResolver())
    assert await infra.describe('bobmail.org') == {
        'mx': ['mx.yandex.net'], 'ns': ['ns1.reg.ru', 'ns2.reg.ru'], 'asn': [('AS13238', 'RU', 'mx.yandex.net')]}


@pytest.mark.parametrize('ip', ['10.0.0.1', '127.0.0.1', '::1', 'not-an-ip'])
async def test_private_and_bad_addresses_are_not_looked_up(ip):
    resolver = FakeResolver()
    assert await Infrastructure(resolver).asn(ip) is None and resolver.queries == []


async def scan(config_file, default_config, monkeypatch, users, lookups=True):
    from repometascore import request_manager
    from repometascore.repo_meta_score import RepoMetaScore
    resolver = FakeResolver()
    monkeypatch.setattr(request_manager, 'Infrastructure', lambda: Infrastructure(resolver))
    rms = RepoMetaScore(config=config_file({**default_config, 'git_tokens': ['t'], 'infra_lookups': lookups}))
    try:
        with aioresponses() as m:
            mock_repo(m, users)
            [(ok, repo)] = await rms.scan_repos([f'https://github.com/{REPO}'])
    finally:
        await rms.close()
    return repo, resolver


async def test_infrastructure_is_a_separate_category(config_file, default_config, monkeypatch):
    repo, _ = await scan(config_file, default_config, monkeypatch, {
        'bob': {'location': 'Berlin', 'email': 'bob@bobmail.org'},
        'alice': {'location': 'Berlin', 'email': 'alice@clean.dev'},
    })
    alice, bob = sorted(repo.contributors_list, key=lambda c: c.login)
    hits = sorted((r.rule_id, r.trigger, r.value) for r in bob.triggered_rules if r.category == 'infra')
    assert hits == [
        ('infrastructure.asn_country', 'RU', 'AS13238 RU (mx.yandex.net, bobmail.org)'),
        ('infrastructure.provider', 'reg.ru', 'ns1.reg.ru (NS of bobmail.org)'),
        ('infrastructure.provider', 'reg.ru', 'ns2.reg.ru (NS of bobmail.org)'),
        ('infrastructure.provider', 'yandex.net', 'mx.yandex.net (MX of bobmail.org)'),
    ]
    assert bob.infrastructure_exposure == 1.0 and bob.risk_rating == 0 and repo.risky_contributors_list == []
    assert alice.infrastructure_exposure == 0
    out = repo.get_verbose_output(verbose_level=1, output_type='json')
    assert out['infrastructure'] == {'contributors': 1,
                                     'rules': {'infrastructure.asn_country': 1, 'infrastructure.provider': 1}}
    assert 'infrastructure' not in bob.get_json(include_pii=False)


async def test_no_lookups_by_default(config_file, default_config, monkeypatch):
    repo, resolver = await scan(config_file, default_config, monkeypatch,
                                {'bob': {'location': 'Berlin', 'email': 'bob@bobmail.org'}}, lookups=False)
    assert resolver.queries == [] and repo.contributors_list[0].infrastructure == {}
