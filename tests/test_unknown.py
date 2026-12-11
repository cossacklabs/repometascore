"""Contributors with nothing that places them: reported apart, not counted as clean."""
from aioresponses import aioresponses

from repometascore.contributor import Contributor
from tests.test_scan import REPO, mock_repo, scanner  # noqa: F401 (fixture)


def contributor(**fields):
    c = Contributor({'login': 'x', 'url': 'https://api.github.com/users/x'})
    c.add_value(fields)
    return c


def test_no_trace_needs_an_empty_profile_and_public_emails_only():
    assert contributor().has_no_trace()
    assert contributor(email='x@gmail.com').has_no_trace()
    assert contributor(email='1+x@users.noreply.github.com').has_no_trace()
    assert not contributor(email='x@acme.io').has_no_trace()
    assert not contributor(location='Lisbon').has_no_trace()
    assert not contributor(company='Acme').has_no_trace()
    assert not contributor(bio='I write compilers').has_no_trace()


async def test_scan_reports_the_share_of_commits_by_unknown_contributors(scanner):
    with aioresponses() as m:
        mock_repo(m, {'alice': {'location': 'Berlin'}, 'bob': {}, 'carol': {}})
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    # every user has 10 commits; bob and carol have only example.org emails from commits
    assert ok is True
    assert repo.unknown_contributors_count == 0          # example.org is an own domain
    assert repo.get_verbose_output(verbose_level=0, output_type='json')['unknown_share'] == 0


async def test_mostly_unknown_repository_gets_a_warning(scanner):
    import re
    with aioresponses() as m:
        for login in ('bob', 'carol'):
            m.get(re.compile(rf'(?i)https://api\.github\.com/repos/{REPO}/commits\?.*author={login}\b.*'),
                  payload=[{'commit': {'author': {'name': login, 'email': f'{login}@users.noreply.github.com'}}}],
                  repeat=True)
        mock_repo(m, {'alice': {'location': 'Berlin'}, 'bob': {}, 'carol': {}})
        [(ok, repo)] = await scanner.scan_repos([f'https://github.com/{REPO}'])
    assert repo.unknown_contributors_count == 2
    assert repo.get_verbose_output(verbose_level=0, output_type='json')['unknown_share'] == 0.67
    assert ('Warning: 67% of commits are by contributors with nothing that places them'
            in repo.get_verbose_output(verbose_level=0))
    assert ('Unknown (not in the score): 2/3 contributors, 67% of commits, have nothing that places them'
            in repo.get_verbose_output(verbose_level=1))


def test_organization_location_and_fetch_errors_do_not_decide():
    c = contributor()
    c.location.add('San Francisco')
    c.add_source('San Francisco', 'organization')
    assert c.has_no_trace()
    failed = contributor()
    failed.add_error('profile', Exception('403 rate limit'))
    assert not failed.has_no_trace()


def test_warning_uses_the_exact_share():
    from repometascore.risky_repo import Repo
    repo = Repo('o', 'r')
    repo.commits, repo.unknown_commits, repo.unknown_contributors_count, repo.contributors_count = 400, 199, 1, 2
    assert repo.unknown_share() == 0.5
    assert 'Warning' not in repo.get_verbose_output(verbose_level=0)
    repo.unknown_commits = 200
    assert 'Warning: 50% of commits' in repo.get_verbose_output(verbose_level=0)
    assert 'Warning: 50% of commits' in repo.get_verbose_output(verbose_level=1)
