"""Where a contributor's own domains are hosted: MX and NS hosts, and the ASN country of their IPs.

A neutral domain can keep its mail at Yandex or its DNS at a Russian registrar; whoever
runs that infrastructure can read the mail or take over the domain, and with it
account recovery for the maintainer. This is reported as a separate category, not as
evidence about the person.

Lookups go to the system DNS resolver; the ASN of an IP is taken from Team Cymru's
DNS service (origin.asn.cymru.com). Needs the optional dependency dnspython
(pip install 'repometascore[infra]'). Off unless asked for.
"""
import asyncio
import ipaddress
from typing import Dict, List, Optional, Tuple

from .domains import normalize_domain

# mailbox providers used by everyone: their MX says nothing about the person
PUBLIC_MAIL_DOMAINS = frozenset((
    'gmail.com', 'googlemail.com', 'outlook.com', 'hotmail.com', 'live.com', 'msn.com', 'yahoo.com',
    'icloud.com', 'me.com', 'mac.com', 'proton.me', 'protonmail.com', 'pm.me', 'gmx.com', 'gmx.de',
    'gmx.net', 'web.de', 'fastmail.com', 'zoho.com', 'aol.com', 'mail.com', 'users.noreply.github.com',
    'github.com', 'localhost',
))
MAX_DOMAINS_PER_CONTRIBUTOR = 5
TIMEOUT_SECONDS = 3.0


class DnsResolver:
    """Thin async wrapper over dnspython; returns [] on any lookup failure."""

    def __init__(self):
        import dns.asyncresolver  # optional dependency, imported only when lookups are on
        self._resolver = dns.asyncresolver.Resolver()
        self._resolver.lifetime = TIMEOUT_SECONDS

    async def query(self, name: str, rdtype: str) -> List[str]:
        import dns.exception
        try:
            answer = await self._resolver.resolve(name, rdtype)
        except dns.exception.DNSException:
            return []
        if rdtype == 'MX':
            return [str(r.exchange).rstrip('.') for r in answer]
        if rdtype == 'NS':
            return [str(r.target).rstrip('.') for r in answer]
        if rdtype == 'TXT':
            return [b''.join(r.strings).decode('utf-8', 'replace') for r in answer]
        return [r.to_text() for r in answer]


class Infrastructure:
    """MX/NS hosts and ASN countries of domains; every lookup once per run."""

    def __init__(self, resolver=None):
        self._resolver = resolver or DnsResolver()
        self._cache: Dict[Tuple[str, str], asyncio.Future] = {}

    async def _query(self, name: str, rdtype: str) -> List[str]:
        key = (name, rdtype)
        if key not in self._cache:
            self._cache[key] = asyncio.ensure_future(self._resolver.query(name, rdtype))
        return await self._cache[key]

    # 'AS13238 RU' for an IPv4 address, from "13238 | 77.88.0.0/18 | RU | ripencc | 2004-01-01"
    async def asn(self, ip: str) -> Optional[Tuple[str, str]]:
        try:
            address = ipaddress.ip_address(ip)
        except ValueError:
            return None
        if address.version != 4 or not address.is_global:
            return None
        reversed_ip = '.'.join(reversed(ip.split('.')))
        for record in await self._query(f'{reversed_ip}.origin.asn.cymru.com', 'TXT'):
            parts = [part.strip() for part in record.split('|')]
            if len(parts) >= 3 and parts[0].split()[0].isdigit():
                return f'AS{parts[0].split()[0]}', parts[2].upper()
        return None

    # -> {'mx': [...], 'ns': [...], 'asn': [('AS13238', 'RU', 'mx.yandex.net'), ...]}
    async def describe(self, domain: str) -> Dict:
        domain = normalize_domain(domain)
        mx, ns = await asyncio.gather(self._query(domain, 'MX'), self._query(domain, 'NS'))
        hosts = [host for host in mx if host] or [domain]
        asn = []
        for host in hosts[:3]:
            for ip in (await self._query(host, 'A'))[:2]:
                found = await self.asn(ip)
                if found and (found[0], found[1], host) not in asn:
                    asn.append((found[0], found[1], host))
        return {'mx': mx, 'ns': ns, 'asn': asn}


def own_domains(email_domains, blog_host: str) -> List[str]:
    """Domains of a contributor worth looking at: emails and blog, minus public mail providers."""
    seen = []
    for domain in list(email_domains) + [blog_host]:
        domain = normalize_domain(domain)
        if domain and '.' in domain and domain not in PUBLIC_MAIL_DOMAINS \
                and not domain.endswith('.users.noreply.github.com') and domain not in seen:
            seen.append(domain)
    return seen[:MAX_DOMAINS_PER_CONTRIBUTOR]
