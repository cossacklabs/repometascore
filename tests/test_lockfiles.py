"""Every installed package from lock files, transitive ones included."""
import sys

import pytest

from repometascore.lockfiles import (read_cargo_lock, read_go_sum, read_package_lock, read_pipfile_lock,
                                     read_pnpm_lock, read_poetry_lock, read_uv_lock, read_yarn_lock)
from repometascore.manifests import read_manifest

needs_tomllib = pytest.mark.skipif(sys.version_info < (3, 11), reason='TOML needs Python 3.11')


def found(deps):
    return [(d.name, d.line, d.repository) for d in deps]


@needs_tomllib
def test_poetry_lock_keeps_registry_and_github_packages():
    text = '''[[package]]
name = "requests"
version = "2.32.0"

[[package]]
name = "idna"
version = "3.7"

[[package]]
name = "forked"
version = "1.0"
[package.source]
type = "git"
url = "https://github.com/acme/forked.git"
reference = "main"

[[package]]
name = "local"
version = "0.1"
[package.source]
type = "directory"
url = "../local"
'''
    assert found(read_poetry_lock(text, 'poetry.lock')) == [
        ('requests', 2, None), ('idna', 6, None), ('forked', 10, 'acme/forked')]


@needs_tomllib
def test_uv_lock_skips_the_project_itself():
    text = '''version = 1

[[package]]
name = "app"
version = "0.1.0"
source = { editable = "." }

[[package]]
name = "httpx"
version = "0.27.0"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "patched"
version = "1.0"
source = { git = "https://github.com/acme/patched?rev=v1#abc" }
'''
    assert found(read_uv_lock(text, 'uv.lock')) == [('httpx', 9, None), ('patched', 14, 'acme/patched')]


def test_pipfile_lock_sections():
    text = '''{
  "_meta": {},
  "default": {"flask": {"version": "==3.0.0"}, "mine": {"path": ".", "editable": true}},
  "develop": {"pytest": {"version": "==8.0.0"}, "tool": {"git": "https://github.com/acme/tool.git", "ref": "x"}}
}'''
    assert found(read_pipfile_lock(text, 'Pipfile.lock')) == [
        ('flask', 3, None), ('pytest', 4, None), ('tool', 4, 'acme/tool')]


def test_package_lock_v3_lists_nested_and_scoped_packages():
    text = '''{
  "lockfileVersion": 3,
  "packages": {
    "": {"name": "app"},
    "node_modules/express": {"version": "4.19.2"},
    "node_modules/@babel/core": {"version": "7.24.0"},
    "node_modules/express/node_modules/debug": {"version": "2.6.9"},
    "node_modules/fork": {"version": "1.0.0", "resolved": "git+ssh://git@github.com/acme/fork.git#abc"},
    "node_modules/mylib": {"resolved": "packages/mylib", "link": true},
    "packages/mylib": {"version": "0.0.1"}
  }
}'''
    assert found(read_package_lock(text, 'package-lock.json')) == [
        ('express', 5, None), ('@babel/core', 6, None), ('debug', 7, None), ('fork', 8, 'acme/fork')]


def test_package_lock_v1_walks_nested_dependencies():
    text = '''{
  "lockfileVersion": 1,
  "dependencies": {
    "a": {"version": "1.0.0", "dependencies": {"b": {"version": "2.0.0"}}},
    "c": {"version": "github:acme/c#v1"}
  }
}'''
    assert found(read_package_lock(text, 'package-lock.json')) == [
        ('a', 4, None), ('b', 4, None), ('c', 5, 'acme/c')]


def test_yarn_lock_classic_and_berry():
    classic = '''# yarn lockfile v1

"@babel/code-frame@^7.0.0", "@babel/code-frame@^7.22.13":
  version "7.24.2"

lodash@^4.17.21:
  version "4.17.21"

fork@acme/fork#v1:
  version "1.0.0"
'''
    assert found(read_yarn_lock(classic, 'yarn.lock')) == [
        ('@babel/code-frame', 3, None), ('lodash', 6, None), ('fork', 9, 'acme/fork')]
    berry = '''__metadata:
  version: 8

"app@workspace:.":
  version: 0.0.0-use.local

"lodash@npm:^4.17.21":
  version: 4.17.21

"old@npm:lodash@^3":
  version: 3.10.1
'''
    assert found(read_yarn_lock(berry, 'yarn.lock')) == [('lodash', 7, None)]


def test_pnpm_lock_versions():
    v6 = '''lockfileVersion: '6.0'

dependencies:
  express:
    specifier: ^4.19.0

packages:

  /express@4.19.2:
    resolution: {integrity: sha512-x}

  /@types/node@20.0.0:
    resolution: {integrity: sha512-y}
'''
    assert found(read_pnpm_lock(v6, 'pnpm-lock.yaml')) == [('express', 9, None), ('@types/node', 12, None)]
    v9 = """lockfileVersion: '9.0'

packages:

  '@scope/pkg@1.0.0':
    resolution: {integrity: sha512-z}

  debug@4.3.4(supports-color@8.0.0):
    resolution: {integrity: sha512-w}
"""
    assert found(read_pnpm_lock(v9, 'pnpm-lock.yaml')) == [('@scope/pkg', 5, None), ('debug', 8, None)]


def test_go_sum_lists_built_modules_once():
    text = '''github.com/spf13/cobra v1.8.0 h1:abc=
github.com/spf13/cobra v1.8.0/go.mod h1:def=
golang.org/x/sync v0.7.0/go.mod h1:ghi=
github.com/old/mod v2.0.0+incompatible h1:jkl=
'''
    # golang.org/x/sync has only a go.mod hash: read for the graph, not built
    assert found(read_go_sum(text, 'go.sum')) == [('github.com/spf13/cobra', 1, None), ('github.com/old/mod', 4, None)]


@needs_tomllib
def test_cargo_lock_skips_workspace_members():
    text = '''version = 3

[[package]]
name = "app"
version = "0.1.0"

[[package]]
name = "serde"
version = "1.0.200"
source = "registry+https://github.com/rust-lang/crates.io-index"

[[package]]
name = "forked"
version = "0.1.0"
source = "git+https://github.com/acme/forked?branch=main#abc"
'''
    assert found(read_cargo_lock(text, 'Cargo.lock')) == [('serde', 8, None), ('forked', 13, 'acme/forked')]


def test_lock_files_are_chosen_by_name(tmp_path):
    (tmp_path / 'go.sum').write_text('github.com/a/b v1.0.0 h1:x=\n')
    (tmp_path / 'package-lock.json').write_text('{"packages": {"node_modules/x": {"version": "1"}}}')
    assert [d.name for d in read_manifest(str(tmp_path / 'go.sum'))] == ['github.com/a/b']
    assert [d.name for d in read_manifest(str(tmp_path / 'package-lock.json'))] == ['x']


async def test_direct_dependencies_point_at_the_manifest_line(tmp_path):
    from aioresponses import aioresponses

    from repometascore.__main__ import dependencies_to_scan
    (tmp_path / 'package.json').write_text('{\n  "dependencies": {\n    "express": "^4"\n  }\n}\n')
    (tmp_path / 'package-lock.json').write_text(
        '{"packages": {\n"node_modules/express": {"version": "4"},\n"node_modules/debug": {"version": "2"}}}')
    with aioresponses() as m:
        m.get('https://registry.npmjs.org/express/latest', payload={'repository': 'expressjs/express'})
        m.get('https://registry.npmjs.org/debug/latest', payload={'repository': 'debug-js/debug'})
        urls, locations, unresolved = await dependencies_to_scan(
            [str(tmp_path / 'package-lock.json'), str(tmp_path / 'package.json')])
    assert urls == ['https://github.com/expressjs/express', 'https://github.com/debug-js/debug']
    assert [(path.rsplit('/', 1)[1], line) for path, line in locations] == [
        ('package.json', 3), ('package-lock.json', 3)]
    assert unresolved == []


def private(deps):
    return [(d.name, d.private) for d in deps]


@needs_tomllib
def test_packages_from_private_registries_are_marked():
    poetry = '''[[package]]
name = "acme-internal"
version = "1.0"
[package.source]
type = "legacy"
url = "https://pypi.acme.internal/simple"
reference = "acme"

[[package]]
name = "mirrored"
version = "1.0"
[package.source]
type = "legacy"
url = "https://pypi.org/simple"
reference = "pypi"
'''
    assert private(read_poetry_lock(poetry, 'poetry.lock')) == [('acme-internal', True), ('mirrored', False)]
    uv = '''[[package]]
name = "acme-internal"
source = { registry = "https://pypi.acme.internal/simple" }

[[package]]
name = "httpx"
source = { registry = "https://pypi.org/simple" }
'''
    assert private(read_uv_lock(uv, 'uv.lock')) == [('acme-internal', True), ('httpx', False)]
    cargo = '''[[package]]
name = "internal"
source = "sparse+https://cargo.acme.internal/index/"

[[package]]
name = "serde"
source = "sparse+https://index.crates.io/"
'''
    assert private(read_cargo_lock(cargo, 'Cargo.lock')) == [('internal', True), ('serde', False)]
    pipfile = '''{"_meta": {"sources": [{"name": "pypi", "url": "https://pypi.org/simple"},
                                {"name": "acme", "url": "https://pypi.acme.internal/simple"}]},
 "default": {"flask": {"version": "==3"}, "acme-lib": {"version": "==1", "index": "acme"}}}'''
    assert private(read_pipfile_lock(pipfile, 'Pipfile.lock')) == [('flask', False), ('acme-lib', True)]
    npm = '''{"packages": {
"node_modules/@acme/internal": {"version": "1.0.0", "resolved": "https://npm.pkg.github.com/download/@acme/internal/1.0.0/x"},
"node_modules/express": {"version": "4.0.0", "resolved": "https://registry.npmjs.org/express/-/express-4.0.0.tgz"}}}'''
    assert private(read_package_lock(npm, 'package-lock.json')) == [('@acme/internal', True), ('express', False)]
    yarn = '''internal@^1.0.0:
  version "1.0.0"
  resolved "https://npm.acme.internal/internal/-/internal-1.0.0.tgz"

lodash@^4.17.21:
  version "4.17.21"
  resolved "https://registry.yarnpkg.com/lodash/-/lodash-4.17.21.tgz"
'''
    assert private(read_yarn_lock(yarn, 'yarn.lock')) == [('internal', True), ('lodash', False)]


async def test_private_packages_are_never_sent_to_the_public_registry():
    from aioresponses import aioresponses

    from repometascore.manifests import Dependency
    from repometascore.registries import Registries
    import aiohttp
    deps = [Dependency('npm', '@acme/internal', 'package.json', 3),
            Dependency('npm', '@acme/internal', 'package-lock.json', 9, private=True)]
    with aioresponses() as m:                                   # any request would fail the test
        async with aiohttp.ClientSession() as session:
            results = await Registries(session).resolve_all(deps)
        assert not m.requests
    assert [r.reason for r in results] == ['from a private registry, not looked up'] * 2


def test_pnpm_lock_v5_and_git_keys():
    v5 = '''lockfileVersion: 5.4

packages:

  /express/4.18.2:
    resolution: {integrity: sha512-x}

  /@types/node/18.0.0:
    resolution: {integrity: sha512-y}

  /react-dom/18.2.0_react@18.2.0:
    resolution: {integrity: sha512-z}

  github.com/acme/fork/abc123:
    resolution: {tarball: https://codeload.github.com/acme/fork/tar.gz/abc123}

  /internal/1.0.0:
    resolution: {integrity: sha512-w, tarball: https://npm.acme.internal/internal/-/internal-1.0.0.tgz}
'''
    assert [(d.name, d.line, d.repository, d.private) for d in read_pnpm_lock(v5, 'pnpm-lock.yaml')] == [
        ('express', 5, None, False), ('@types/node', 8, None, False), ('react-dom', 11, None, False),
        ('fork', 14, 'acme/fork', False), ('internal', 17, None, True)]
    v9 = """lockfileVersion: '9.0'

packages:

  bar@git+https://github.com/acme/bar.git#abc:
    resolution: {commit: abc, repo: https://github.com/acme/bar.git, type: git}

  foo@https://codeload.github.com/acme/foo/tar.gz/abc123:
    resolution: {tarball: https://codeload.github.com/acme/foo/tar.gz/abc123}
"""
    assert found(read_pnpm_lock(v9, 'pnpm-lock.yaml')) == [('bar', 5, 'acme/bar'), ('foo', 8, 'acme/foo')]


def test_npm_aliases_and_local_packages():
    v1 = '''{"lockfileVersion": 1, "dependencies": {
  "app": {"version": "1.0.0", "requires": {"zed": "^1"}},
  "string-width-cjs": {"version": "npm:string-width@4.2.3"},
  "zed": {"version": "1.0.0"}
}}'''
    assert found(read_package_lock(v1, 'package-lock.json')) == [
        ('app', 2, None), ('string-width', 3, None), ('zed', 4, None)]
    v3 = '{"packages": {"node_modules/foo": {"version": "1.0.0", "resolved": "file:vendor/foo-1.0.0.tgz"}}}'
    assert read_package_lock(v3, 'package-lock.json') == []
    yarn = '''"bar@./local/bar":
  version "1.0.0"

"baz@file:../baz":
  version "1.0.0"
'''
    assert read_yarn_lock(yarn, 'yarn.lock') == []


@needs_tomllib
def test_uv_lock_line_is_the_package_table_not_a_dependency_list():
    text = '''[[package]]
name = "anyio"
source = { registry = "https://pypi.org/simple" }
dependencies = [
    { name = "idna" },
]

[[package]]
name = "idna"
source = { registry = "https://pypi.org/simple" }
'''
    assert found(read_uv_lock(text, 'uv.lock')) == [('anyio', 2, None), ('idna', 9, None)]
