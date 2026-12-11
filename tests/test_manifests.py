"""Reading dependency names from manifests."""
import sys

import pytest

from repometascore.manifests import (ManifestError, read_go_mod, read_manifest, read_package_json,
                                     read_pyproject, read_requirements, read_cargo_toml, read_sbom)

needs_tomllib = pytest.mark.skipif(sys.version_info < (3, 11), reason='TOML needs Python 3.11')


def names(deps):
    return [(d.name, d.line) for d in deps]


def test_requirements_skip_options_paths_and_urls():
    text = """# pinned
requests==2.32.0
aiohttp[speedups]>=3.9 ; python_version >= "3.10"
-r other.txt
-e ./local
git+https://github.com/acme/widget.git#egg=widget
widget @ https://example.org/widget.zip
./vendored
Django~=5.0  # web
"""
    assert names(read_requirements(text, 'requirements.txt')) == [('requests', 2), ('aiohttp', 3), ('Django', 9)]


@needs_tomllib
def test_pyproject_reads_pep621_groups_and_poetry():
    text = """[project]
dependencies = ["httpx>=0.27", "rich"]
[project.optional-dependencies]
cli = ["typer"]
[dependency-groups]
dev = ["pytest>=8"]
[tool.poetry.dependencies]
python = "^3.11"
pendulum = "^3.0"
local = { path = "../local" }
"""
    assert names(read_pyproject(text, 'pyproject.toml')) == [
        ('httpx', 2), ('rich', 2), ('typer', 4), ('pytest', 6), ('pendulum', 9)]


def test_package_json_skips_local_specs_and_follows_aliases_and_github_specs():
    text = """{
  "dependencies": {"express": "^4.19.0", "@scope/pkg": "1.0.0", "local": "file:../local"},
  "devDependencies": {"jest": "^29", "fork": "github:acme/fork", "mylib": "someone/mylib#v1"},
  "optionalDependencies": {"lodash4": "npm:lodash@^4", "scoped": "npm:@scope/real@1",
                           "elsewhere": "git+https://gitlab.com/x/y.git", "tarball": "https://example.org/a.tgz"}
}"""
    deps = read_package_json(text, 'package.json')
    assert [(d.name, d.line, d.repository) for d in deps] == [
        ('express', 2, None), ('@scope/pkg', 2, None), ('jest', 3, None), ('fork', 3, 'acme/fork'),
        ('mylib', 3, 'someone/mylib'), ('lodash', 4, None), ('@scope/real', 4, None)]


def test_go_mod_reads_single_and_block_requires():
    text = """module example.com/app

go 1.22

require github.com/spf13/cobra v1.8.0

require (
\tgolang.org/x/sync v0.7.0 // indirect
\tgopkg.in/yaml.v3 v3.0.1
)
replace example.com/x => ../x
"""
    assert names(read_go_mod(text, 'go.mod')) == [
        ('github.com/spf13/cobra', 5), ('golang.org/x/sync', 8), ('gopkg.in/yaml.v3', 9)]


@needs_tomllib
def test_cargo_toml_follows_renames_and_skips_git_and_path():
    text = """[package]
name = "app"
[dependencies]
serde = { version = "1", features = ["derive"] }
json = { package = "serde_json", version = "1" }
local = { path = "../local" }
forked = { git = "https://github.com/acme/forked" }
[dev-dependencies]
insta = "1"
"""
    assert names(read_cargo_toml(text, 'Cargo.toml')) == [('serde', 4), ('serde_json', 5), ('insta', 9)]


def test_manifest_is_chosen_by_file_name(tmp_path):
    (tmp_path / 'requirements-dev.txt').write_text('pytest\n')
    assert names(read_manifest(str(tmp_path / 'requirements-dev.txt'))) == [('pytest', 1)]
    with pytest.raises(ManifestError, match='not a supported manifest'):
        read_manifest(str(tmp_path / 'Gemfile'))
    with pytest.raises(ManifestError, match='No such file'):
        read_manifest(str(tmp_path / 'go.mod'))


CYCLONEDX = """{
  "bomFormat": "CycloneDX",
  "specVersion": "1.5",
  "components": [
    {"name": "requests", "purl": "pkg:pypi/requests@2.32.0"},
    {"name": "pkg", "purl": "pkg:npm/%40scope/pkg@1.0.0",
     "externalReferences": [{"type": "vcs", "url": "git+https://github.com/acme/pkg.git"}]},
    {"name": "zlib", "purl": "pkg:generic/zlib@1.3",
     "components": [{"name": "cobra", "purl": "pkg:golang/github.com/spf13/cobra@v1.8.0"}]},
    {"name": "nothing", "purl": "pkg:generic/nothing@1"}
  ]
}"""

SPDX = """{
  "spdxVersion": "SPDX-2.3",
  "packages": [
    {"name": "serde", "downloadLocation": "NOASSERTION",
     "externalRefs": [{"referenceType": "purl", "referenceLocator": "pkg:cargo/serde@1.0.200"}]},
    {"name": "actions/checkout", "downloadLocation": "git+https://github.com/actions/checkout",
     "externalRefs": [{"referenceType": "purl", "referenceLocator": "pkg:githubactions/actions/checkout@4"}]}
  ]
}"""


def test_cyclonedx_components_with_purls_and_vcs_links():
    deps = read_sbom(CYCLONEDX, 'bom.json')
    assert [(d.ecosystem, d.name, d.line, d.repository) for d in deps] == [
        ('pypi', 'requests', 5, None),
        ('npm', '@scope/pkg', 6, 'acme/pkg'),
        ('generic', 'zlib', 8, None),
        ('go', 'github.com/spf13/cobra', 9, None),
        ('generic', 'nothing', 10, None),
    ]


def test_spdx_packages_and_unknown_documents(tmp_path):
    deps = read_sbom(SPDX, 'sbom.spdx.json')
    assert [(d.ecosystem, d.name, d.repository) for d in deps] == [
        ('cargo', 'serde', None), ('githubactions', 'actions/checkout', 'actions/checkout')]
    (tmp_path / 'deps.spdx.json').write_text(SPDX)
    assert len(read_manifest(str(tmp_path / 'deps.spdx.json'))) == 2
    with pytest.raises(ManifestError, match='not a CycloneDX or SPDX SBOM'):
        read_sbom('{"name": "x"}', 'x.json')
