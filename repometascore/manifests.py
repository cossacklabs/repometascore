"""Dependencies listed in manifests: the packages a project uses, with the line that lists
each, to resolve to repositories (see registries.py). Only names are read; packages given as
a URL, a path or a git reference are not looked up anywhere.

    requirements*.txt, pyproject.toml   Python (PyPI)
    package.json                        npm
    go.mod                              Go modules
    Cargo.toml                          Rust (crates.io)
    *.json SBOMs                        CycloneDX or SPDX: package URLs (purl) and VCS links
    lock files                          every installed package, see lockfiles.py

TOML files need Python 3.11 or newer (tomllib)."""
import json
import os
import re
from dataclasses import dataclass
from typing import List, Optional


@dataclass(frozen=True)
class Dependency:
    ecosystem: str      # 'pypi', 'npm', 'go', 'cargo'
    name: str
    path: str           # manifest it was read from
    line: int           # line that lists it, 1 when it cannot be told
    repository: Optional[str] = None    # owner/name when the manifest names it
    private: bool = False               # from a registry other than the public one: never looked up


class ManifestError(ValueError):
    pass


def _toml(text: str, path: str) -> dict:
    try:
        import tomllib
    except ImportError:
        raise ManifestError(f"{path}: reading TOML needs Python 3.11 or newer") from None
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ManifestError(f"{path}: {error}") from None


def _line_of(lines: List[str], name: str) -> int:
    """First line that has the name as a whole token (quoted or not)."""
    pattern = re.compile(rf'(?<![\w.@/-]){re.escape(name)}(?![\w.-])', re.IGNORECASE)
    for number, line in enumerate(lines, start=1):
        if pattern.search(line):
            return number
    return 1


_PEP508_NAME = re.compile(r'^\s*([A-Za-z0-9][A-Za-z0-9._-]*)')


def _python_name(requirement: str) -> Optional[str]:
    """Package name of a PEP 508 requirement; None for options, paths and URLs, including
    'name @ https://...' direct references, which are not looked up on PyPI."""
    requirement = requirement.split(' #', 1)[0].strip()
    if not requirement or requirement.startswith(('-', '.', '/', '#')) or '://' in requirement:
        return None
    match = _PEP508_NAME.match(requirement)
    return match.group(1) if match else None


def read_requirements(text: str, path: str) -> List[Dependency]:
    deps = []
    for number, line in enumerate(text.splitlines(), start=1):
        name = _python_name(line)
        if name:
            deps.append(Dependency('pypi', name, path, number))
    return deps


def read_pyproject(text: str, path: str) -> List[Dependency]:
    data = _toml(text, path)
    project = data.get('project') or {}
    requirements = list(project.get('dependencies') or [])
    for group in (project.get('optional-dependencies') or {}).values():
        requirements += list(group)
    for group in (data.get('dependency-groups') or {}).values():
        requirements += [r for r in group if isinstance(r, str)]
    poetry = (data.get('tool') or {}).get('poetry') or {}
    names = [_python_name(r) for r in requirements if isinstance(r, str)]
    for table in [poetry.get('dependencies') or {}, poetry.get('dev-dependencies') or {}] + \
            [g.get('dependencies') or {} for g in (poetry.get('group') or {}).values()]:
        for name, spec in table.items():
            if name.lower() != 'python' and not (isinstance(spec, dict) and ({'git', 'path', 'url'} & set(spec))):
                names.append(name)
    lines = text.splitlines()
    return [Dependency('pypi', name, path, _line_of(lines, name)) for name in dict.fromkeys(n for n in names if n)]


def read_package_json(text: str, path: str) -> List[Dependency]:
    try:
        data = json.loads(text)
    except ValueError as error:
        raise ManifestError(f"{path}: {error}") from None
    from .registries import github_repository
    lines = text.splitlines()
    deps = {}
    for key in ('dependencies', 'devDependencies', 'optionalDependencies', 'peerDependencies'):
        for name, spec in (data.get(key) or {}).items():
            if name in deps:
                continue
            line = _line_of(lines, f'"{name}"')
            spec = spec if isinstance(spec, str) else ''
            if spec.startswith('npm:'):
                # an alias: "lodash4": "npm:lodash@^4" installs lodash
                real = spec[len('npm:'):]
                deps[name] = Dependency('npm', real[:real.rindex('@')] if real.rfind('@') > 0 else real, path, line)
            elif re.match(r'^(github:)?[\w.-]+/[\w.-]+(#.*)?$', spec) or spec.startswith(('git', 'https://github.com/')):
                # a GitHub repository: "owner/repo#ref", "github:owner/repo", a git URL
                repository = github_repository('https://github.com/' + spec.split(':', 1)[-1]
                                               if re.match(r'^(github:)?[\w.-]+/', spec) else spec)
                if repository:
                    deps[name] = Dependency('npm', name, path, line, repository)
            elif not re.match(r'^(file:|link:|workspace:|https?:|\.|/|~)', spec):
                # local and tarball dependencies are not in the registry
                deps[name] = Dependency('npm', name, path, line)
    return list(deps.values())


_GO_REQUIRE = re.compile(r'^\s*(?:require\s+)?([a-z0-9][\w.~-]*(?:/[\w.~-]+)+)\s+v\S+')


def read_go_mod(text: str, path: str) -> List[Dependency]:
    deps, block = [], False
    for number, line in enumerate(text.splitlines(), start=1):
        code = line.split('//', 1)[0]
        stripped = code.strip()
        if stripped.startswith('require ('):
            block = True
            continue
        if block and stripped == ')':
            block = False
            continue
        if block or stripped.startswith('require '):
            match = _GO_REQUIRE.match(code)
            if match:
                deps.append(Dependency('go', match.group(1), path, number))
    return deps


def read_cargo_toml(text: str, path: str) -> List[Dependency]:
    data = _toml(text, path)
    tables = [data.get(key) or {} for key in ('dependencies', 'dev-dependencies', 'build-dependencies')]
    for target in (data.get('target') or {}).values():
        tables += [target.get(key) or {} for key in ('dependencies', 'dev-dependencies', 'build-dependencies')]
    tables.append((data.get('workspace') or {}).get('dependencies') or {})
    names = []
    for table in tables:
        for key, spec in table.items():
            if isinstance(spec, dict):
                if {'git', 'path'} & set(spec) or spec.get('workspace'):
                    continue
                key = spec.get('package', key)       # renamed dependency
            names.append(key)
    lines = text.splitlines()
    return [Dependency('cargo', name, path, _line_of(lines, name)) for name in dict.fromkeys(names)]


# purl type -> ecosystem; other types are kept only when the SBOM links a GitHub repository
_PURL_TYPES = {'pypi': 'pypi', 'npm': 'npm', 'golang': 'go', 'cargo': 'cargo', 'github': 'github'}


def _purl(purl: str) -> Optional[tuple]:
    """(ecosystem, name) of a package URL such as pkg:npm/%40scope/pkg@1.0."""
    from urllib.parse import unquote
    match = re.match(r'^pkg:([a-z0-9.+-]+)/([^@?#]+)', purl or '')
    if not match:
        return None
    kind, name = match.group(1), unquote(match.group(2)).strip('/')
    return (_PURL_TYPES.get(kind, kind), name)


def read_sbom(text: str, path: str) -> List[Dependency]:
    """Components of a CycloneDX or SPDX SBOM in JSON (e.g. GitHub's dependency graph export)."""
    from .registries import github_repository
    try:
        data = json.loads(text)
    except ValueError as error:
        raise ManifestError(f"{path}: {error}") from None
    entries = []        # (purl, links)
    if data.get('bomFormat') == 'CycloneDX':
        def walk(components):
            for component in components or []:
                links = [ref.get('url') for ref in component.get('externalReferences') or []
                         if ref.get('type') == 'vcs']
                entries.append((component.get('purl'), links))
                walk(component.get('components'))
        walk(data.get('components'))
    elif 'spdxVersion' in data:
        for package in data.get('packages') or []:
            purls = [ref.get('referenceLocator') for ref in package.get('externalRefs') or []
                     if ref.get('referenceType') == 'purl']
            entries.append((purls[0] if purls else None, [package.get('downloadLocation')]))
    else:
        raise ManifestError(f"{path}: not a CycloneDX or SPDX SBOM")
    lines = text.splitlines()
    deps = {}
    for purl, links in entries:
        parsed = _purl(purl)
        linked = next((r for r in map(github_repository, links) if r), None)
        if parsed and parsed[0] == 'github':
            linked = linked or github_repository('https://github.com/' + parsed[1])
        if not parsed and not linked:
            continue
        ecosystem, name = parsed or ('github', linked)
        line = next((n for n, text_line in enumerate(lines, start=1) if purl and purl in text_line), 1)
        deps.setdefault((ecosystem, name.lower()), Dependency(ecosystem, name, path, line, linked))
    return list(deps.values())


def read_manifest(path: str) -> List[Dependency]:
    """Dependencies of a manifest file, by its name."""
    base = os.path.basename(path).lower()
    readers = {'pyproject.toml': read_pyproject, 'package.json': read_package_json,
               'go.mod': read_go_mod, 'cargo.toml': read_cargo_toml}
    from .lockfiles import READERS as LOCKFILE_READERS
    reader = readers.get(base) or LOCKFILE_READERS.get(base)
    if reader is None and base.startswith('requirements') and base.endswith(('.txt', '.in')):
        reader = read_requirements
    if reader is None and base.endswith('.json'):
        reader = read_sbom
    if reader is None:
        raise ManifestError(f"{path}: not a supported manifest (requirements*.txt, pyproject.toml, "
                            f"package.json, go.mod, Cargo.toml, a lock file, a CycloneDX or SPDX SBOM in JSON)")
    try:
        with open(path, encoding='utf-8') as file:
            text = file.read()
    except OSError as error:
        raise ManifestError(f"{path}: {error.strerror}") from None
    return reader(text, path)
