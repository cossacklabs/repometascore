"""Profiles fetched in a GraphQL batch give the same result as over REST."""
import json

from aioresponses import aioresponses

from tests.test_scan import API, REPO, mock_repo, scanner  # noqa: F401 (fixture)

USERS = {
    'alice': {'location': 'Berlin', 'name': 'Alice', 'company': None, 'blog': '', 'bio': None},
    'bob': {'location': 'Moscow, Russia', 'email': 'bob@yandex.ru', 'bio': 'Пишу на Go'},
}


def graphql_answer(users, orgs=None, missing=()):
    data, errors = {}, []
    for i, (login, profile) in enumerate(users.items()):
        if login in missing:
            data[f'u{i}'] = None
            errors.append({'type': 'NOT_FOUND', 'path': [f'u{i}']})
            continue
        nodes = [{'location': loc} for loc in (orgs or {}).get(login, [])]
        data[f'u{i}'] = {
            'login': login, 'name': profile.get('name'), 'location': profile.get('location'),
            'email': profile.get('email', ''), 'company': profile.get('company'),
            'websiteUrl': profile.get('blog') or None, 'bio': profile.get('bio'),
            'twitterUsername': None, 'organizations': {'totalCount': len(nodes), 'nodes': nodes},
            'socialAccounts': {'totalCount': 0, 'nodes': []},
        }
    return {'data': data, **({'errors': errors} if errors else {})}


def token_with_scopes(m, scopes='read:user'):
    # registered before mock_repo, so this rate_limit answer wins
    m.get(f'{API}/rate_limit', payload={'rate': {'remaining': 5000, 'reset': 0}},
          headers={'X-OAuth-Scopes': scopes}, repeat=True)


def rules(repo):
    return {c.login: sorted((r.rule_id, r.trigger) for r in c.triggered_rules) for c in repo.contributors_list}


def rest_calls(m, suffix=''):
    return sum(len(v) for k, v in m.requests.items()
               if k[0] == 'GET' and any(str(k[1]).startswith(f'{API}/users/{u}{suffix}') for u in USERS))


async def test_graphql_batch_matches_rest(scanner, config_file, default_config):
    from repometascore.repo_meta_score import RepoMetaScore
    rest = RepoMetaScore(config=config_file({**default_config, 'git_tokens': ['t'], 'graphql_batch': False}))
    try:
        with aioresponses() as m:
            mock_repo(m, USERS)
            [(_, rest_repo)] = await rest.scan_repos([f'https://github.com/{REPO}'])
    finally:
        await rest.close()

    with aioresponses() as m:
        token_with_scopes(m)
        m.post(f'{API}/graphql', payload=graphql_answer(USERS))
        mock_repo(m, USERS)
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
        assert rest_calls(m) == 0
        sent = json.loads(next(v for k, v in m.requests.items() if k[0] == 'POST')[0].kwargs['data'])
    assert ok is True and rules(repo) == rules(rest_repo)
    assert 'emails.provider' in dict(rules(repo)['bob'])
    assert sent['variables'] == {'l0': 'alice', 'l1': 'bob'}


async def test_organization_locations_come_from_the_batch(scanner):
    with aioresponses() as m:
        m.post(f'{API}/graphql', payload=graphql_answer({'alice': {'location': 'Berlin'}}, {'alice': ['Kazan']}))
        mock_repo(m, {'alice': {'location': 'Berlin'}})
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    [alice] = repo.contributors_list
    assert ('location.strong', 'kazan') in rules(repo)['alice'] and alice.risk_rating >= 1


async def test_users_missing_from_the_batch_use_rest(scanner):
    users = {'alice': {'location': 'Berlin'}, 'bob': {'location': 'Moscow, Russia'}}
    answer = graphql_answer(users)
    answer['data']['u1'] = None
    answer['errors'] = [{'type': 'RATE_LIMITED', 'path': ['u1']}]
    with aioresponses() as m:
        token_with_scopes(m)
        m.post(f'{API}/graphql', payload=answer)
        mock_repo(m, users)
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
        bob_rest = sum(len(v) for k, v in m.requests.items() if str(k[1]) == f'{API}/users/bob')
    assert bob_rest == 1 and [c.login for c in repo.risky_contributors_list] == ['bob']


async def test_graphql_failure_falls_back_to_rest(scanner):
    with aioresponses() as m:
        m.post(f'{API}/graphql', status=502, repeat=True)
        mock_repo(m, {'bob': {'location': 'Moscow, Russia'}})
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    assert ok is True and [c.login for c in repo.risky_contributors_list] == ['bob']


async def test_token_without_email_scope_gets_profiles_over_rest(scanner):
    with aioresponses() as m:
        token_with_scopes(m, 'repo, read:org')
        m.post(f'{API}/graphql', payload=graphql_answer(USERS, {'alice': ['Kazan']}))
        mock_repo(m, USERS)
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
        sent = json.loads(next(v for k, v in m.requests.items() if k[0] == 'POST')[0].kwargs['data'])
        assert rest_calls(m) == 2 and rest_calls(m, '/orgs') == 0
    assert 'email' not in sent['query']
    assert ('location.strong', 'kazan') in rules(repo)['alice']
    assert 'emails.provider' in dict(rules(repo)['bob'])


async def test_social_accounts_come_from_the_batch(scanner):
    answer = graphql_answer({'bob': {'location': 'Berlin'}})
    answer['data']['u0']['socialAccounts'] = {'totalCount': 1, 'nodes': [{'url': 'https://vk.com/bob'}]}
    with aioresponses() as m:
        m.post(f'{API}/graphql', payload=answer)
        mock_repo(m, {'bob': {'location': 'Berlin'}})
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
        social_rest = sum(len(v) for k, v in m.requests.items() if '/social_accounts' in str(k[1]))
    [bob] = repo.contributors_list
    assert social_rest == 0 and bob.social_exposure == 0.15
