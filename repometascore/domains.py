"""Domain helpers for rule matching: normalization and exact, label-wise comparison."""
import re
from typing import List
from urllib.parse import urlparse

# a link in free text: optional scheme, two or more labels, a letter or punycode TLD, optional path.
# It starts only where a word starts, so a long run like 'a.a.a...' is scanned once, not once per
# letter; a match followed by '@' is the local part of an email address, not a link.
_LINK = re.compile(r'(?<![\w.@/-])(?:https?://)?(?:[\w-]+\.)+(?:xn--[a-z0-9-]+|[^\W\d_]{2,})(?![\w@-])'
                   r'(?:/[^\s<>"\')]*)?', re.UNICODE)


def _label_to_unicode(label: str) -> str:
    if label.startswith('xn--'):
        try:
            return label.encode('ascii').decode('idna')
        except UnicodeError:
            return label
    return label


def normalize_domain(domain) -> str:
    """Lowercase, no surrounding dots, punycode labels decoded: 'XN--P1AI.' -> 'рф'.

    Rules and values are both normalized, so 'пример.рф' and 'xn--e1afmkfd.xn--p1ai' are equal.
    """
    domain = str(domain or '').strip().strip('.').lower()
    return '.'.join(_label_to_unicode(label) for label in domain.split('.')) if domain else ''


def email_domain(email) -> str:
    """Domain part of an email address, normalized; '' if there is none."""
    email = str(email or '').strip()
    if '@' not in email:
        return ''
    return normalize_domain(email.rsplit('@', 1)[1])


def url_host(url) -> str:
    """Host of a URL (with or without a scheme), normalized and without 'www.'."""
    url = str(url or '').strip()
    if '://' not in url:
        url = '//' + url
    try:
        host = urlparse(url).hostname or ''
    except ValueError:
        return ''
    host = normalize_domain(host)
    return host[len('www.'):] if host.startswith('www.') else host


def domain_matches(host: str, domain: str) -> bool:
    """True if `host` is `domain` or one of its subdomains; compares whole labels.

    domain_matches('mail.yandex.ru', 'ru') -> True; domain_matches('foo.rus.example.com', 'rus') -> False.
    """
    host, domain = normalize_domain(host), normalize_domain(domain)
    return bool(host and domain) and (host == domain or host.endswith('.' + domain))


def find_links(text) -> List[str]:
    """Link-like tokens in free text: 'vk.com/foo', 'https://ok.ru/x'. Emails are skipped."""
    text = str(text or '')
    return [match.group(0).rstrip('.,;:!?') for match in _LINK.finditer(text)
            if match.start() == 0 or text[match.start() - 1] != '@']
