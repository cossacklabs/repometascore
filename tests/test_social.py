"""Accounts on Russian platforms are reported apart from the risk score."""
import re

from aioresponses import aioresponses

from repometascore.domains import find_links
from tests.test_scan import API, REPO, mock_repo, scanner  # noqa: F401 (fixture)


def social_rules(contributor):
    return sorted((r.rule_id, r.trigger, r.sources and r.sources[0]) for r in contributor.triggered_rules
                  if r.category == 'social')


def test_find_links_in_free_text():
    assert find_links('Go dev. vk.com/foo, https://ok.ru/profile/1 and me@mail.ru') == \
        ['vk.com/foo', 'https://ok.ru/profile/1']
    assert find_links('nothing here') == []


async def test_social_links_from_all_sources(scanner):
    with aioresponses() as m:
        m.get(re.compile(rf'{API}/users/bob/social_accounts\b.*'),
              payload=[{'provider': 'generic', 'url': 'https://vk.com/bob'}])
        mock_repo(m, {'bob': {'location': 'Berlin', 'blog': 'https://ok.ru/bob', 'bio': 'videos: rutube.ru/c/bob'},
                      'alice': {'location': 'Berlin', 'blog': 'https://notvk.com'}})
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    alice, bob = sorted(repo.contributors_list, key=lambda c: c.login)
    assert social_rules(bob) == [('social.mailru_rutube', 'rutube.ru', 'profile'),
                                 ('social.vk_ok', 'ok.ru', 'profile'),
                                 ('social.vk_ok', 'vk.com', 'social_accounts')]
    assert bob.social_exposure == 0.4
    # the ok.ru blog is a social account: the blog rules (zone 'ru') do not see it;
    # the .ru link in the bio is a weak hit for the bio rules, as any .ru domain there
    assert bob.blog == '' and 'blog' not in {r.field_name for r in bob.triggered_rules}
    assert bob.risk_rating < 0.95 and repo.risky_contributors_list == []
    assert social_rules(alice) == [] and alice.blog == 'https://notvk.com'
    out = repo.get_verbose_output(verbose_level=1, output_type='json')
    assert out['social_exposure'] == {'contributors': 1, 'rules': {'social.mailru_rutube': 1, 'social.vk_ok': 1}}
    assert out['risky_score'] == 0
    assert 'Accounts on Russian platforms (not in the score): 1 contributor(s)' in \
        repo.get_verbose_output(verbose_level=1, output_type='human')


async def test_social_links_are_personal_data(scanner):
    with aioresponses() as m:
        m.get(re.compile(rf'{API}/users/bob/social_accounts\b.*'), payload=[{'url': 'https://vk.com/bob'}])
        mock_repo(m, {'bob': {'location': 'Moscow'}})
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    [bob] = repo.contributors_list
    assert bob.get_json()['social_links'] == ['https://vk.com/bob']
    hidden = bob.get_json(include_pii=False)
    assert 'social_links' not in hidden and 'vk.com/bob' not in str(hidden)
    # the social hit does not change the score of an already risky contributor
    assert bob.risk_rating == 1.0 and bob.social_exposure == 0.15


def test_find_links_keeps_punycode_and_skips_email_local_parts():
    assert find_links('see xn--e1afmkfd.xn--p1ai/about') == ['xn--e1afmkfd.xn--p1ai/about']
    assert find_links('mail ivan.petrov@yandex.ru') == []


def test_find_links_is_fast_on_long_dotted_text():
    import time
    start = time.monotonic()
    find_links('a.' * 100_000)
    assert time.monotonic() - start < 1
