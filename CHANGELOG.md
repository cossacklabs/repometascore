# Changelog

The tool and its rules have separate versions. A report names both (`tool_version`,
`rules_version`); scores are comparable only between reports made with the same rules.

## Unreleased

### Tool
- Needs aiohttp 3.14.4 or newer: no published advisory affects it, while the 3.11.14 in the
  lock file was yanked and is affected by 50 advisories, 13 of them rated high.
- Maintenance signals, apart from the score: bus factor, inactive and archived projects,
  a repository handed over to another owner, the latest release published by a newcomer.
- `--outputType sarif`, `--fail-on LEVEL` and a GitHub Action for code scanning.
- Reports name the rules version and the tool version.
- `.repometascoreignore` (`--ignore-file`) for accepted findings, with a reason and an
  optional end date.
- `--manifest` scans the dependencies of requirements*.txt, pyproject.toml, package.json,
  go.mod, Cargo.toml or a CycloneDX/SPDX SBOM; the action takes a `manifest` input.

## Rules 2026.12.1

First versioned rules. Compared with the rules of 0.3.1:
- a value hit by several rules of one field counts once; strong hits are capped per field,
  medium hits count once per field, weak hits together at most 0.5;
- emails and blogs are matched by whole domain labels;
- ambiguous names (towns that share a name with places elsewhere, words that are also
  common English or company names) are medium instead of strong;
- Russian-language text (commit messages, bio) is a medium signal; Ukrainian, Belarusian, Bulgarian, Serbian and Turkic languages are told apart;
- larger lists of Russian companies, mail providers and domains;
- the owner's profile is always checked, a risky owner sets a minimum score of 0.8;
- bots are left out.
