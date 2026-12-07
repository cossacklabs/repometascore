import pytest

from repometascore.domains import domain_matches, email_domain, normalize_domain, url_host


@pytest.mark.parametrize('value, expected', [
    ('Example.RU.', 'example.ru'),
    ('xn--e1afmkfd.xn--p1ai', 'пример.рф'),
    ('XN--P1AI', 'рф'),
    ('пример.РФ', 'пример.рф'),
    ('xn--invalid-', 'xn--invalid-'),
    ('', ''),
    (None, ''),
])
def test_normalize_domain(value, expected):
    assert normalize_domain(value) == expected


@pytest.mark.parametrize('email, domain', [
    ('alice.ross@Gmail.com', 'gmail.com'),
    ('x@xn--e1afmkfd.xn--p1ai', 'пример.рф'),
    ('weird"@"name@yandex.ru', 'yandex.ru'),
    ('no-at-sign', ''),
])
def test_email_domain(email, domain):
    assert email_domain(email) == domain


@pytest.mark.parametrize('url, host', [
    ('https://www.Example.ru/blog', 'example.ru'),
    ('someone.ru', 'someone.ru'),
    ('http://xn--e1afmkfd.xn--p1ai/', 'пример.рф'),
    ('http://www.example.com.:8080/x', 'example.com'),
    ('', ''),
    (None, ''),
])
def test_url_host(url, host):
    assert url_host(url) == host


@pytest.mark.parametrize('host, domain, expected', [
    ('yandex.ru', 'ru', True),
    ('mail.yandex.ru', 'yandex.ru', True),
    ('пример.рф', 'xn--p1ai', True),
    ('xn--e1afmkfd.xn--p1ai', 'рф', True),
    ('foo.rus.example.com', 'rus', False),
    ('notyandex.ru', 'yandex.ru', False),
    ('gmail.com', 'ru', False),
    ('', 'ru', False),
])
def test_domain_matches(host, domain, expected):
    assert domain_matches(host, domain) is expected
