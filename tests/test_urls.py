import pytest

from repometascore.repo_meta_score import parse_repo_url


@pytest.mark.parametrize('url', [
    'https://github.com/acme/widget',
    'https://github.com/acme/widget/',
    'https://github.com/acme/widget.git',
    'https://github.com/acme/widget/tree/main/src',
    'http://www.github.com/acme/widget',
    'github.com/acme/widget',
    '  https://GitHub.com/acme/widget  ',
    'git@github.com:acme/widget.git',
    'ssh://git@github.com/acme/widget.git',
    'acme/widget',
])
def test_parse_repo_url_forms(url):
    assert parse_repo_url(url) == ('acme', 'widget')


@pytest.mark.parametrize('url', [
    'https://gitlab.com/acme/widget',
    'https://github.com/acme',
    'https://github.com.evil.example/acme/widget',
    'gitlab.com/acme/widget',
    '',
])
def test_parse_repo_url_rejects(url):
    with pytest.raises(ValueError):
        parse_repo_url(url)


from repometascore.contributor import Contributor  # noqa: E402
from repometascore.domain_info import DomainInfo  # noqa: E402


@pytest.mark.parametrize('url, domain', [
    ('https://example.com/blog', 'example.com'),
    ('example.com/blog', 'example.com'),
    ('www.Example.COM', 'example.com'),
    ('http://www.example.com.:8080/x', 'example.com'),
    ('user@mail.example.org', 'mail.example.org'),
    ('', ''),
    (None, ''),
])
def test_get_domain(url, domain):
    assert DomainInfo.get_domain(url) == domain


@pytest.mark.parametrize('url, username', [
    ('https://twitter.com/someone', 'someone'),
    ('https://x.com/someone/', 'someone'),
    ('twitter.com/@someone', 'someone'),
    ('https://twitter.com/#!/someone', 'someone'),
    ('http://twitter.com/#!/#!/someone', 'someone'),
    ('https://x.com/', ''),
])
def test_twitter_username_from_url(url, username):
    assert Contributor.twitter_username_from_url(url) == username


class RecordingDomainInfo:
    get_domain = staticmethod(DomainInfo.get_domain)

    def __init__(self):
        self.looked_up = []

    async def get_domain_info(self, url):
        self.looked_up.append(url)
        return {'location': []}


@pytest.mark.parametrize('blog, looked_up', [
    ('https://linkedin.com/in/someone', False),
    ('https://ru.linkedin.com/in/someone', False),
    ('someone.github.io', False),
    ('https://notlinkedin.com', True),
    ('https://linkedin.com.example.org', True),
])
async def test_ignored_blog_domains_match_whole_labels(blog, looked_up):
    contributor = Contributor({'blog': blog})
    domain_info = RecordingDomainInfo()
    await contributor.fill_with_blog_url_info(domain_info)
    assert bool(domain_info.looked_up) is looked_up
