"""Find the GitHub repository of each dependency read from a manifest: the source link its
package registry lists (PyPI, npm, crates.io), or the module path for Go. Only package names
are sent, to the registry of their ecosystem; nothing for Go modules."""
import asyncio
import re
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional
from urllib.parse import quote

import aiohttp

from .manifests import Dependency

USER_AGENT = 'repometascore (https://github.com/cossacklabs/repometascore)'
MAX_CONCURRENT = 8
# github.com must be the host: 'https://github.com/o/r', 'git+ssh://git@github.com/o/r.git',
# 'git@github.com:o/r.git' or 'github.com/o/r', not 'https://example.org/github.com/o/r'
_GITHUB = re.compile(r'^\s*(?:git\+)?(?:(?:https?|ssh|git)://(?:[^@/\s]+@)?|git@)?(?:www\.)?github\.com[:/]+'
                     r'([A-Za-z0-9-]+)/([A-Za-z0-9._-]+)', re.IGNORECASE)
# github.com paths that are not repositories
_NOT_OWNERS = {'sponsors', 'orgs', 'users', 'apps', 'marketplace', 'topics', 'features', 'about'}
# keys of PyPI project_urls that name the source, most specific first
_SOURCE_KEYS = ('source', 'source code', 'repository', 'code', 'github', 'homepage', 'home')


@dataclass(frozen=True)
class Resolution:
    dependency: Dependency
    repository: Optional[str]       # owner/name on GitHub
    reason: str = ''                # why there is none
    failed: bool = False            # the registry could not be asked: the dependency was not checked


def github_repository(url) -> Optional[str]:
    """owner/name of a GitHub URL in any common spelling, None when it is not one."""
    if not isinstance(url, str):
        return None
    match = _GITHUB.match(url)
    if not match or match.group(1).lower() in _NOT_OWNERS:
        return None
    name = re.sub(r'\.git$', '', match.group(2))
    return f"{match.group(1)}/{name}" if name not in ('', '.', '..') else None


def go_repository(module: str) -> Optional[str]:
    parts = module.split('/')
    if parts[0] == 'github.com' and len(parts) >= 3:
        return f"{parts[1]}/{parts[2]}"
    if parts[0] == 'golang.org' and len(parts) >= 3 and parts[1] == 'x':
        return f"golang/{parts[2]}"
    if parts[0] == 'gopkg.in':
        # gopkg.in/user/pkg.v3 -> github.com/user/pkg; gopkg.in/pkg.v3 -> github.com/go-pkg/pkg
        package = re.sub(r'\.v\d+$', '', parts[-1])
        return f"{parts[1]}/{package}" if len(parts) == 3 else f"go-{package}/{package}"
    return None


class Registries:
    def __init__(self, session: aiohttp.ClientSession):
        self.session = session
        self.slots = asyncio.Semaphore(MAX_CONCURRENT)

    async def _json(self, url: str) -> Optional[dict]:
        async with self.slots, self.session.get(url, headers={'User-Agent': USER_AGENT, 'Accept': 'application/json'},
                                                timeout=aiohttp.ClientTimeout(total=30)) as response:
            if response.status == 404:
                return None
            response.raise_for_status()
            body = await response.json(content_type=None)
            return body if isinstance(body, dict) else None

    async def _pypi(self, name: str) -> List[str]:
        data = await self._json(f"https://pypi.org/pypi/{quote(name)}/json")
        if data is None:
            return None
        info = data.get('info') or {}
        urls = {str(k).lower(): v for k, v in (info.get('project_urls') or {}).items()}
        # only links that name the source; a docs or funding link may point at another repository
        return [urls[k] for k in _SOURCE_KEYS if k in urls] + [info.get('home_page')]

    async def _npm(self, name: str) -> List[str]:
        data = await self._json(f"https://registry.npmjs.org/{quote(name, safe='@/')}/latest")
        if data is None:
            return None
        repository = data.get('repository')
        url = repository.get('url') if isinstance(repository, dict) else repository
        if isinstance(url, str) and re.match(r'^(github:)?[\w-]+/[\w.-]+$', url):
            url = 'https://github.com/' + url.split(':', 1)[-1]    # 'owner/repo' shorthand
        return [url, data.get('homepage')]

    async def _cargo(self, name: str) -> List[str]:
        data = await self._json(f"https://crates.io/api/v1/crates/{quote(name)}")
        if data is None:
            return None
        crate = data.get('crate') or {}
        return [crate.get('repository'), crate.get('homepage')]

    async def resolve(self, dependency: Dependency) -> Resolution:
        if dependency.repository:
            return Resolution(dependency, dependency.repository)
        if dependency.private:
            # its name may be internal, and the public package of that name may be someone else's
            return Resolution(dependency, None, 'from a private registry, not looked up')
        if dependency.ecosystem == 'go':
            repository = go_repository(dependency.name)
            return Resolution(dependency, repository, '' if repository else 'module is not hosted on GitHub')
        lookup = {'pypi': self._pypi, 'npm': self._npm, 'cargo': self._cargo}.get(dependency.ecosystem)
        if lookup is None:
            return Resolution(dependency, None, f"{dependency.ecosystem} packages are not looked up")
        try:
            urls = await lookup(dependency.name)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as error:
            # ValueError: an answer that is not JSON, such as a proxy's error page
            return Resolution(dependency, None, f"registry lookup failed: {type(error).__name__}", failed=True)
        if urls is None:
            return Resolution(dependency, None, 'not found in the registry')
        for url in urls:
            repository = github_repository(url)
            if repository:
                return Resolution(dependency, repository)
        return Resolution(dependency, None, 'the registry lists no GitHub repository')

    async def resolve_all(self, dependencies: Iterable[Dependency]) -> List[Resolution]:
        dependencies = list(dependencies)
        # one lookup per package, however many manifests list it
        # a lock file that says a package comes from a private registry wins over a manifest
        # that only names it: such a name is never sent to the public registry
        private = {(dep.ecosystem, dep.name.lower()) for dep in dependencies if dep.private}
        unique: Dict[tuple, asyncio.Future] = {}
        for dep in dependencies:
            key = (dep.ecosystem, dep.name.lower())
            if key not in unique and (dep.private or key not in private):
                unique[key] = asyncio.ensure_future(self.resolve(dep))
        await asyncio.gather(*unique.values(), return_exceptions=True)
        results = []
        for dep in dependencies:
            future = unique[(dep.ecosystem, dep.name.lower())]
            if future.exception():
                error = future.exception()
                found = Resolution(dep, None, f"registry lookup failed: {type(error).__name__}", failed=True)
            else:
                found = future.result()
            results.append(Resolution(dep, found.repository, found.reason, found.failed))
        return results
