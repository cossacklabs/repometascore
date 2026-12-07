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
