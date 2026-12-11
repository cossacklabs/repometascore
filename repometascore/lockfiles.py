"""Lock files: every package a project installs, transitive ones included, not only those
its manifest lists. Packages from the public registry are resolved like manifest dependencies
(see registries.py); packages pinned to a GitHub repository are scanned as that repository.
Packages from any other registry are reported and never looked up: their names may be
internal, and a public package of the same name may be someone else's. Local, workspace and
other non-registry packages are skipped.

    poetry.lock, uv.lock, Pipfile.lock           Python
    package-lock.json, yarn.lock, pnpm-lock.yaml npm
    go.sum                                       Go modules
    Cargo.lock                                   Rust

TOML lock files (poetry.lock, uv.lock, Cargo.lock) need Python 3.11 or newer."""
import json
import re
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from .manifests import Dependency, ManifestError, _toml

PUBLIC_PYPI_HOSTS = ('pypi.org', 'pypi.python.org', 'files.pythonhosted.org')
PUBLIC_NPM_HOSTS = ('registry.npmjs.org', 'registry.yarnpkg.com', 'registry.npmjs.com')
PUBLIC_CRATES_SOURCES = ('registry+https://github.com/rust-lang/crates.io-index', 'sparse+https://index.crates.io/')


def _github(url) -> Optional[str]:
    from .registries import github_repository
    if not isinstance(url, str):
        return None
    # codeload.github.com/<owner>/<repo>/tar.gz/<ref>: a tarball of a GitHub repository
    return github_repository(re.sub(r'^(https?://)codeload\.github\.com/', r'\1github.com/', url))


def _host(url) -> str:
    try:
        return (urlsplit(url).hostname or '').lower() if isinstance(url, str) else ''
    except ValueError:
        return ''


class _Collector:
    """Dependencies of one lock file, first entry per package, with the line that names it."""

    def __init__(self, text: str, path: str, ecosystem: str):
        self.lines = text.splitlines()
        self.path, self.ecosystem = path, ecosystem
        self.deps: Dict[str, Dependency] = {}

    def line(self, pattern: str) -> int:
        """First line matching the regular expression, 1 when none does."""
        compiled = re.compile(pattern)
        for number, line in enumerate(self.lines, start=1):
            if compiled.search(line):
                return number
        return 1

    def add(self, name: str, line: int, repository: Optional[str] = None, private: bool = False):
        if name and name.lower() not in self.deps:
            self.deps[name.lower()] = Dependency(self.ecosystem, name, self.path, line, repository, private)

    def result(self) -> List[Dependency]:
        return list(self.deps.values())


# what a lock file says about where a package comes from
REGISTRY, PRIVATE, SKIP = 'registry', 'private', None


def _toml_packages(text: str, path: str, ecosystem: str, source_of) -> List[Dependency]:
    """[[package]] tables of poetry.lock, uv.lock and Cargo.lock. `source_of(package)` gives
    (REGISTRY, None), (PRIVATE, None), ('github', 'owner/name') or (SKIP, None)."""
    collector = _Collector(text, path, ecosystem)
    for package in _toml(text, path).get('package') or []:
        name = package.get('name')
        if not isinstance(name, str):
            continue
        kind, repository = source_of(package)
        if kind:
            # the table's own `name = "x"` line, not a `{ name = "x" }` in another package's list
            line = collector.line(rf'^name\s*=\s*"{re.escape(name)}"\s*$')
            collector.add(name, line, repository, private=kind == PRIVATE)
    return collector.result()


def _git_source(url) -> Tuple[Optional[str], Optional[str]]:
    repository = _github(url)
    return ('github', repository) if repository else (SKIP, None)


def _pypi_index(url) -> str:
    return REGISTRY if _host(url) in PUBLIC_PYPI_HOSTS else PRIVATE


def read_poetry_lock(text: str, path: str) -> List[Dependency]:
    def source_of(package):
        source = package.get('source') or {}
        if not source:
            return REGISTRY, None
        if source.get('type') == 'legacy':                      # an index named in pyproject.toml
            return _pypi_index(source.get('url')), None
        if source.get('type') == 'git':
            return _git_source(source.get('url'))
        return SKIP, None                                       # directory, file, url
    return _toml_packages(text, path, 'pypi', source_of)


def read_uv_lock(text: str, path: str) -> List[Dependency]:
    def source_of(package):
        source = package.get('source') or {}
        if 'registry' in source:
            return _pypi_index(source['registry']), None
        if 'git' in source:
            return _git_source(source['git'])
        return SKIP, None                                       # editable, virtual, directory, path, url
    return _toml_packages(text, path, 'pypi', source_of)


def read_cargo_lock(text: str, path: str) -> List[Dependency]:
    def source_of(package):
        source = package.get('source')
        if not source:
            return SKIP, None                                   # a member of the workspace
        if source in PUBLIC_CRATES_SOURCES:
            return REGISTRY, None
        if source.startswith(('registry+', 'sparse+')):
            return PRIVATE, None
        if source.startswith('git+'):
            return _git_source(source[len('git+'):])
        return SKIP, None
    return _toml_packages(text, path, 'cargo', source_of)


def _json(text: str, path: str) -> dict:
    try:
        data = json.loads(text)
    except ValueError as error:
        raise ManifestError(f"{path}: {error}") from None
    if not isinstance(data, dict):
        raise ManifestError(f"{path}: not a lock file")
    return data


def read_pipfile_lock(text: str, path: str) -> List[Dependency]:
    collector = _Collector(text, path, 'pypi')
    data = _json(text, path)
    sources = [s for s in ((data.get('_meta') or {}).get('sources') or []) if isinstance(s, dict)]
    index_urls = {s.get('name'): s.get('url') for s in sources}
    default_index = sources[0].get('name') if sources else None
    for section in ('default', 'develop'):
        for name, entry in (data.get(section) or {}).items():
            entry = entry if isinstance(entry, dict) else {}
            line = collector.line(rf'"{re.escape(name)}"\s*:\s*\{{')
            if 'git' in entry:
                repository = _github(entry['git'])
                if repository:
                    collector.add(name, line, repository)
            elif not ({'path', 'file', 'editable'} & set(entry)):
                index = entry.get('index', default_index)
                private = index is not None and _pypi_index(index_urls.get(index)) == PRIVATE
                collector.add(name, line, private=private)
    return collector.result()


# a git URL, 'github:owner/repo', a GitHub tarball or the 'owner/repo[#ref]' shorthand
_GITHUB_SPEC = re.compile(r'^(git[+:]|github:|https?://(codeload\.)?github\.com/|[\w.-]+/[\w.-]+(#.*)?$)')
# a package on disk or in the workspace: never in a registry
_LOCAL_SPEC = re.compile(r'^(file:|link:|workspace:|portal:|exec:|\.{0,2}/|~/)')


def _npm_spec(collector: _Collector, name: str, line: int, version, resolved=None):
    """Adds an npm package unless it is local; a git or GitHub source names its repository,
    a tarball from a registry other than npm's marks it private."""
    if any(isinstance(spec, str) and _LOCAL_SPEC.match(spec) for spec in (version, resolved)):
        return
    for source in (resolved, version):
        if isinstance(source, str) and _GITHUB_SPEC.match(source):
            repository = _github(source if '://' in source or source.startswith('git@')
                                 else 'https://github.com/' + source.split(':', 1)[-1])
            if repository:
                collector.add(name, line, repository)
            return
    private = isinstance(resolved, str) and resolved.startswith(('http://', 'https://')) \
        and _host(resolved) not in PUBLIC_NPM_HOSTS
    collector.add(name, line, private=private)


def _alias(name: str, version) -> str:
    """The real package of an npm alias ('npm:real@1.0'), else the name itself."""
    if isinstance(version, str) and version.startswith('npm:'):
        return _split_npm_descriptor(version[len('npm:'):])[0] or name
    return name


def read_package_lock(text: str, path: str) -> List[Dependency]:
    collector = _Collector(text, path, 'npm')
    data = _json(text, path)
    packages = data.get('packages')
    if isinstance(packages, dict):                              # lockfileVersion 2 and 3
        for key, entry in packages.items():
            if 'node_modules/' not in key or not isinstance(entry, dict) or entry.get('link'):
                continue                                        # the project itself, workspaces, links
            name = entry.get('name') or key.rsplit('node_modules/', 1)[1]
            _npm_spec(collector, name, collector.line(re.escape(f'"{key}"')),
                      entry.get('version'), entry.get('resolved'))
        return collector.result()

    def walk(dependencies):                                     # lockfileVersion 1
        for name, entry in (dependencies or {}).items():
            if not isinstance(entry, dict):
                continue
            line = collector.line(rf'"{re.escape(name)}"\s*:\s*\{{')
            version = entry.get('version')
            _npm_spec(collector, _alias(name, version), line, version, entry.get('resolved'))
            walk(entry.get('dependencies'))
    walk(data.get('dependencies'))
    return collector.result()


def _split_npm_descriptor(descriptor: str) -> Tuple[str, str]:
    """'@scope/pkg@^1.0' -> ('@scope/pkg', '^1.0'); 'pkg@npm:^1' -> ('pkg', 'npm:^1')."""
    at = descriptor.find('@', 1)
    return (descriptor, '') if at < 0 else (descriptor[:at], descriptor[at + 1:])


def _block_value(lines: List[str], start: int, key: str) -> Optional[str]:
    """Value of `key` in the block under line `start` (1-based), quotes removed: the lines
    indented deeper than it, up to the next entry."""
    own_indent = len(lines[start - 1]) - len(lines[start - 1].lstrip())
    for line in lines[start:]:
        if not line.strip():
            continue
        if len(line) - len(line.lstrip()) <= own_indent:
            break
        match = re.search(rf'(?:^|[\s{{,]){key}:?\s+"?([^"\s,}}]+)', line)
        if match:
            return match.group(1)
    return None


def read_yarn_lock(text: str, path: str) -> List[Dependency]:
    """Classic (v1) and Berry yarn.lock: entries start at column 0 with their descriptors."""
    collector = _Collector(text, path, 'npm')
    for number, line in enumerate(collector.lines, start=1):
        if not line or line[0] in ' #' or not line.rstrip().endswith(':') or line.startswith('__metadata'):
            continue
        descriptor = line.rstrip()[:-1].split(',')[0].strip().strip('"')
        name, spec = _split_npm_descriptor(descriptor)
        if spec.startswith('npm:') and '@' in spec[len('npm:') + 1:]:
            name = _split_npm_descriptor(spec[len('npm:'):])[0]          # an alias: a@npm:b@1
        elif spec.startswith('patch:'):
            name = _split_npm_descriptor(spec[len('patch:'):])[0]
        resolved = _block_value(collector.lines, number, 'resolved')    # classic only
        _npm_spec(collector, name, number, spec, resolved)
    return collector.result()


_PNPM_KEY = re.compile(r"""^  ['"]?(.+?)['"]?:\s*$""")


def _pnpm_key(key: str) -> Tuple[Optional[str], str]:
    """(name, version or source) of a key under `packages:`:
    v5 '/name/1.0.0_peer@2', v6 '/name@1.0.0(peer@2)', v9 'name@1.0.0(peer@2)' or 'name@git+https://...'."""
    key = key[1:] if key.startswith('/') else key
    if key.startswith('github.com/'):                           # v5 git dependency: github.com/owner/repo/sha
        return key.split('/')[2], 'https://' + key
    name, spec = _split_npm_descriptor(key)
    valid = name.count('/') == 1 if name.startswith('@') else '/' not in name
    if spec and valid:
        if not spec.startswith(('git', 'http', 'file:', 'link:')):
            spec = spec.split('(', 1)[0]
        return name, spec
    parts = key.split('/')                                      # v5
    if key.startswith('@') and len(parts) >= 3:
        return '/'.join(parts[:2]), parts[2].split('_', 1)[0]
    if len(parts) >= 2:
        return parts[0], parts[1].split('_', 1)[0]
    return None, ''


def read_pnpm_lock(text: str, path: str) -> List[Dependency]:
    """pnpm-lock.yaml (v5 to v9), read without a YAML parser: the keys of `packages:`."""
    collector = _Collector(text, path, 'npm')
    in_packages = False
    for number, line in enumerate(collector.lines, start=1):
        if line and not line[0].isspace():
            in_packages = line.startswith('packages:')
            continue
        match = _PNPM_KEY.match(line) if in_packages and not line.startswith('   ') else None
        if not match:
            continue
        name, spec = _pnpm_key(match.group(1))
        if name:
            _npm_spec(collector, name, number, spec, _block_value(collector.lines, number, r'tarball'))
    return collector.result()


def read_go_sum(text: str, path: str) -> List[Dependency]:
    """Modules whose code is in the build: a line without the '/go.mod' suffix. Modules with
    only a go.mod hash were read for the dependency graph and are not compiled in."""
    collector = _Collector(text, path, 'go')
    for number, line in enumerate(collector.lines, start=1):
        parts = line.split()
        if len(parts) == 3 and parts[1].startswith('v') and not parts[1].endswith('/go.mod'):
            collector.add(parts[0], number)
    return collector.result()


READERS = {'poetry.lock': read_poetry_lock, 'uv.lock': read_uv_lock, 'pipfile.lock': read_pipfile_lock,
           'package-lock.json': read_package_lock, 'npm-shrinkwrap.json': read_package_lock,
           'yarn.lock': read_yarn_lock, 'pnpm-lock.yaml': read_pnpm_lock,
           'go.sum': read_go_sum, 'cargo.lock': read_cargo_lock}
