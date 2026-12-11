# RepoMetaScore

Use RepoMetaScore (repository metadata scoring) to find risky projects in your dependency chain.

![rch-github-logo](/pics/repometascore-logo-github.png)

---

## The main idea

This package helps to prevent supply chain risks by analyzing _metadata_ about the repository and its contributors. 

Open-source maintainers weaponize their projects by introducing backdoors and vulnerabilities in the source code. Aside from being led by criminal and activist motivations, maintainers who live in regions with oppressive governments might be forced to introduce backdoors involuntarily. 

RepoMetaScore analyses the given repository, collects information about its maintainers and contributors, and outputs the "risk rating". All info about contributors is collected through the official GitHub API, and other public sources, and is solely based on the information users provide in their accounts.

## How it works

You install the package, provide a link to the repository-in-question and check the output. The output contains risk ratings and info about each contributor. You decide whether to use the repository in your product.

The default configuration looks for ties to Russia in contributors' public data. Use RepoMetaScore as a manual tool for a one-time check, or make it a part of your CI/CD pipeline.

⚠️ _The rules are still work in progress. A finding is a signal for a human reviewer, not a verdict about a person. Feel free to contribute!_

### What it checks

By default only the GitHub API is used. Everything that contacts another service is opt-in.

| Signal | Where it looks | Weight | How to turn on |
|---|---|---|---|
| Location | profile, organizations the person is in | strong; ambiguous names such as `Tula` or `Perm` are medium | always |
| Email domain | profile and commit emails: Russian zones (`.ru`, `.su`, `.рф`, ...) and mail providers (Yandex, Mail.ru, ...), compared by whole domain | strong | always |
| Company | profile company, company names in the bio, the name of an owning organization | strong; words shared with other companies or languages (`SNS`, `Major`, `Energia`) are medium | always |
| Bio, name, login, blog | flags, country names, Russian cities, blog hosts in Russian zones | strong to weak | always |
| Russian-language text | commit messages and bio; Ukrainian, Belarusian, Bulgarian, Serbian and Turkic languages are told apart | medium | always |
| Repository owner | the owner's own profile (user or organization) | sets a minimum repo score | always |
| Accounts on Russian platforms | VK, OK, MAX, Rutube, Dzen, My World links in the profile | reported apart, not in the score | always |
| Linked public profiles | Bluesky, DEV.to, Hacker News, Stack Overflow profiles the person links to | feeds the rules above | `--social-lookups` |
| X (Twitter) profile | the handle in the GitHub profile | feeds the rules above | `--twitter` |
| Commit time zones | most winter commits at `+03:00` (Moscow time all year) | weak | `--clone-history` |
| Mail and DNS hosting | MX/NS of the person's own domains, ASN country of their mail servers | reported apart, not in the score | `--infra-lookups` |
| Sanctions | domains of sanctioned organizations, from a snapshot you provide | reported apart, not in the score | `sanctions_snapshot` |
| Maintenance | bus factor (the fewest people behind half of the last year's commits), last commit and release, archived, handover to a new owner or a new release manager | reported apart, not in the score | always |

Bots (`dependabot[bot]` and others) are left out of the scan.

Maintenance is a different kind of risk: not who writes the code but who controls it and how many people keep it going. The report warns, apart from the score (JSON: `maintenance` from `-v` up, `maintenance_flags` always), about:

- `single_maintainer`: one person made at least half of the last year's commits (bus factor 1). The project depends on one account that can be lost, sold or handed over.
- `inactive`: no commits in the last year, so no fixes either. `archived`: the owner archived the repository.
- `transferred`: the repository changed owner. GitHub redirected the scanned URL to another owner, or the owner's account is younger than the repository. Users, stars and package names stay, the people who can push and release change.
- `release_by_newcomer`: the newest release was published by someone who published none of the earlier releases and made their first commit in the repository less than two years before, or none at all.

The last one is the pattern of the 2024 xz backdoor (CVE-2024-3094): a newcomer contributed for a while, new accounts pressed the long-time maintainer to hand the project over, and then the newcomer published the releases, two of which carried a backdoor for sshd hidden in test files and in the release tarball. A scan at the moment of such a handover reports, for example (made-up names and dates):

```
Maintenance (not in the score): bus factor 1 (2 contributor(s) committed in the last year), last commit in the week of 2023-03-12, last release 2023-03-18, release v2.4.0 published by newdev (first commit in the week of 2022-02-06; earlier releases by longtime). Warning: one person made most commits of the last year, the latest release was published by a newcomer
```

None of these flags means malice: projects change hands for good reasons all the time. They mark the moments worth a look before updating a dependency.

The bus factor and first commits come from the commit statistics the scan reads anyway; the repository info and the ten newest releases cost two more requests. When GitHub has no statistics yet, the bus factor is unknown and no release is flagged.

### How the score is computed

Every rule has a weight. For each contributor the hits are added up: strong hits (`1.0`) count in full, at most `1.0` per field; medium hits (`0.6`) count once per field, so they need evidence from another field; weak hits (below `0.5`) add up to at most `0.5`, so weak evidence alone never marks anyone. A contributor with a total of `0.95` or more is risky.

The repository score is the mean of three shares: commits by risky contributors, lines they changed, and risky contributors among all contributors. If the owner is risky, the mean is multiplied by `1.5` and is at least `0.8`, because the owner decides what is merged and released. The result is shown in percent: `90` and above is "Ultra high", `80` "High", `40` "Medium", below that "Low". `-v` output shows the parts that went into the score.


## Installation

Requirements: Linux or macOS, Python 3.10+. `git` is needed only for `--clone-history`.

Install RepoMetaScore via pip:

```
pip3 install git+https://github.com/cossacklabs/repometascore.git@release 
```

or alternatively as zip:
```
pip3 install https://github.com/cossacklabs/repometascore/archive/release.zip 
```

ℹ️ _In order to get latest stable, download product from `release` branch, to get latest working version, use `main` branch._


## Usage

1. [Follow GitHub guide](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/creating-a-personal-access-token) to create new personal access token. We recommend creating a new, clean, token without any permissions. A token with `read:user` lets the scan fetch up to 50 profiles per request, which is faster.

2. Put the token in the `GITHUB_TOKEN` environment variable, or copy it into a separate file, e.g. `token_file.txt`. If you want to extend the limitation of requests to GitHub API - you can create additional tokens from the **OTHER** GitHub account. And add it in the next line to `token_file.txt` 

3. Run RepoMetaScore with default config, point it to the repository-in-question and provide a path to your `token_file.txt`:

```
python3 -m repometascore --url https://github.com/yandex/yandex-tank --tokenfile token_file.txt
```

   `--url` takes one or more repositories in any of the forms `https://github.com/owner/name`, `github.com/owner/name`, `owner/name`, `git@github.com:owner/name.git`.

   Other options:

   | Option | What it does |
   |---|---|
   | `--urlfile FILE` | read repositories from a file, one per line |
   | `--config FILE` | use your own configuration (see below) |
   | `--outputType json` | JSON instead of human-readable output |
   | `--outputType sarif` | SARIF 2.1.0 for GitHub code scanning and other CI tools (see [In CI](#in-ci)) |
   | `--manifest FILE...` | scan the dependencies listed in `requirements*.txt`, `pyproject.toml`, `package.json`, `go.mod`, `Cargo.toml`, a lock file (transitive dependencies too) or a CycloneDX/SPDX SBOM in JSON, instead of URLs |
   | `--fail-on LEVEL` | exit with code `3` when a repository scores `medium`, `high` or `ultra-high` or above |
   | `--ignore-file FILE` | findings you have reviewed and accepted (see [Accepting findings](#accepting-findings)); default `.repometascoreignore` when it exists |
   | `--outputfile FILE` | write the report to a file (created with mode `0600`) |
   | `--hide-pii` | leave names, emails, locations, bios and matched values out of the report |
   | `--cache FILE` | keep GitHub responses in a file and revalidate them next time; a repeated scan uses almost no rate limit |
   | `--social-lookups` | also read the public profiles contributors link to (Bluesky, DEV.to, Hacker News, Stack Overflow) |
   | `--infra-lookups` | look up MX, NS and mail server ASN country of contributors' own domains; needs `pip install 'repometascore[infra]'` |
   | `--clone-history` | clone the repository without file contents to read commit time zones; needs `git` |
   | `--twitter` | also look up Twitter profiles (unofficial API, may not work) |

4. The output is controlled by verbose parameter. By default, the verbose level is 0, which means the shortest output. To control verbosity, use `-v` param:
   - nothing 	- verbose with level 0. Output only risk level and percentage.
   - `-v`   	- verbose with level 1. Additionally to the ‘zero’ level, output info about the program and commits, code delta, and contributors risk ratio.
   - `-vv`  	- verbose with level 2. Additionally to the previous level, output info about every risky contributor.
   - `-vvv` 	- verbose with level 3. Additionally outputs info about every contributor. Currently, it only works with `JSON`-type output.
   - `-vvvv` 	- verbose with level 4. Additionally shows different log outputs of this program.

   The report is written to stdout; progress and log messages go to stderr, so `--outputType json` output can be piped to other tools at any verbose level. Tokens are never shown in log messages.

Enjoy the output and make decision whether to use this repository for your project.

If a repository cannot be scanned (wrong URL, deleted repo, API errors), it is listed in the output with the error and the program exits with code `1`. If some data about a contributor could not be collected, the report warns that the score may be too low, and JSON output lists the details in `errors`.

In JSON output every triggered rule has `rule_id` and `sources`: where the matched value came from, `profile` (the GitHub profile), `commits` (commit author name and email, commit messages), `organization` (location of an organization the contributor is a member of) or `twitter`.

Repository-level problems are reported the same way, as `repository: ...` entries in `errors`. If GitHub has not computed commit statistics for the repository yet (it answers `202` for a while on repositories nobody has looked at recently), JSON output has `"stats_unavailable": true` and the score uses only commit and contributor counts; run the scan again later for the full score.

The `-v` output also explains the score: `score_breakdown` has the ratios averaged into it and the owner multiplier, `rules_summary` counts the risky contributors each rule fired for.

## In CI

The repository is also a GitHub Action. Point it at your manifests (or at an SBOM, or a file with one repository URL per line) and add a workflow:

```yaml
name: Dependency risk
on:
  pull_request:
    paths: [requirements.txt, package.json]
  schedule:
    - cron: '0 6 * * 1'   # weekly: dependencies change hands without a change on your side

permissions:
  contents: read
  security-events: write   # to upload the report to code scanning

jobs:
  repometascore:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          persist-credentials: false
      - uses: cossacklabs/repometascore@<commit sha>   # pin a commit, as for any action
        with:
          manifest: requirements.txt package.json
          fail-on: high
```

Findings appear in the repository's **Security → Code scanning** tab, each pointing at the manifest line that lists the dependency: a risky repository (warning from Medium, error from High), maintenance warnings (a transfer to a new owner or a release by a newcomer) and notes (single maintainer, inactive, archived), and repositories that could not be scanned. Dependencies for which no GitHub repository was found are notes too, so none is left out silently.

Packages are resolved to repositories by the source link their registry lists: PyPI, npm and crates.io; Go module paths on GitHub (and `golang.org/x`, `gopkg.in`) need no lookup, and an SBOM's own VCS links are used as they are. npm aliases (`npm:name@range`) are looked up by the real name, and dependencies given as a GitHub repository are scanned as that repository; other URLs, paths and git references are skipped. The source link is what the package's author wrote in the registry and is not verified, so a package can name a repository it does not come from. A registry that cannot be asked fails the run (exit code `1`), as a repository that cannot be scanned does. TOML manifests need Python 3.11 or newer.

Lock files add the transitive dependencies, which is where most of a project's code comes from: `poetry.lock`, `uv.lock`, `Pipfile.lock`, `package-lock.json`, `yarn.lock`, `pnpm-lock.yaml`, `go.sum` and `Cargo.lock`. Give them next to the manifests (`manifest: package.json package-lock.json`): a direct dependency then points at its manifest line, a transitive one at the lock file. Only packages from the public registries (pypi.org, registry.npmjs.org, crates.io) are looked up: a package that the lock file says comes from another registry is listed as not scanned, and its name is not sent anywhere, since it may be internal and the public package of that name may be someone else's. In `go.sum` only modules that are built are scanned, not those read only for the dependency graph. A lock file can name hundreds of repositories, each scan costs API requests, so keep `--cache` between runs and use a token with its own rate limit.

With `fail-on` the job also fails when a repository scores at that level or above, after the upload; a repository that cannot be scanned fails the job in any case. Other inputs: `upload: 'false'` to only write the report (`sarif-file`, default `repometascore.sarif`), `args` for more options such as `--clone-history`, and `token`. The job token is enough for public repositories; its rate limit is lower than a personal token's, so for many dependencies pass a token of a separate account.

The SARIF report has scores, counts and rule ids only, no names, emails or locations: code scanning alerts are visible to everyone who can see the repository's security tab. Outside GitHub, run `repometascore --manifest requirements.txt --outputType sarif --outputfile report.sarif --fail-on high` and hand the file to your CI's SARIF viewer. Exit codes: `0` clean, `1` a repository could not be scanned, `2` wrong arguments, `3` a repository scored at `--fail-on` or above (`3` also when another repository could not be scanned).

### Accepting findings

After a finding has been looked at and accepted, list it in `.repometascoreignore` (or the file given with `--ignore-file`, action input `ignore-file`), so it stops failing the job and code scanning shows it as closed:

```
# owner/repo   [rule]   [until=YYYY-MM-DD]   # reason (required)
acme/widget                                          # internal fork, reviewed 2026-11
foo/bar  maintenance-single_maintainer  until=2027-06-01   # small and stable, look again in June
```

The rule is one of `risky-repository`, `maintenance-single_maintainer`, `maintenance-inactive`, `maintenance-archived`, `maintenance-transferred`, `maintenance-release_by_newcomer` and `scan-failed`; without one, every finding of the repository is accepted. Accepted findings are still in the report, with the reason, and no longer count for `--fail-on`; an accepted `scan-failed` no longer fails the run. The reason starts at a `#` after a space. After `until` an entry stops applying and the run warns about it, so accepted risks are reviewed again. A mistake in the file stops the run with the file and line.

## Data handling

- **What is contacted.** Only the GitHub API (`api.github.com`), with your token. With `--twitter` (or `twitter_enabled`), also Twitter's web API: `api.twitter.com` for a guest token and `twitter.com` for the profile of each contributor who lists a Twitter handle (the handle is sent). With `--social-lookups` (or `social_lookups`), also the public APIs of Bluesky (`public.api.bsky.app`), DEV.to (`dev.to`), Hacker News (`hacker-news.firebaseio.com`) and Stack Overflow (`api.stackexchange.com`), for profiles the contributor links to; the handle from the link is sent to that service. With `--clone-history`, the repository is cloned from GitHub without file contents (`git clone --bare --filter=blob:none`, needs `git`) into a temporary directory that is deleted after reading the log. With `--infra-lookups`, the contributors' own email and blog domains (public mail providers such as gmail.com are skipped) are looked up in DNS through your system resolver, and the IPs of their mail servers in Team Cymru's DNS service (`origin.asn.cymru.com`). With `--manifest`, the names of the dependencies (nothing else) are sent to the registry of their ecosystem, `pypi.org`, `registry.npmjs.org` or `crates.io`, to find their repositories; names of private packages listed in a manifest are sent too, so leave internal manifests out or use a list of URLs. No whois lookups are made, and nothing is sent anywhere else.
- **What is collected.** Public data of the repository's contributors: profile fields (name, location, bio, company, blog, Twitter handle), social accounts listed in the profile, public organizations' locations, and the author names, emails and messages of their commits in the scanned repository. It is kept in memory for the scan only. With `--cache FILE` GitHub responses, profiles included, are also kept in that file (mode `0600`) until you delete it.
- **What is reported.** From `-vv` up the report has the collected profile data of risky contributors (with `-vvv`, of all contributors) and the value each rule matched. Add `--hide-pii` to leave names, emails, locations, bios, social links and matched values out, e.g. for a report that is shared further: it then has logins, profile URLs, commit counts, rule ids, triggers, weights and sources only. Commit messages are never output.
- **Output file.** A new `--outputfile` is created readable by its owner only (mode `0600`).
- **What a finding means.** A triggered rule is a signal for a reviewer, not a verdict about a person. Location, email domains and language are weak evidence of affiliation; check before acting on them.

## Customisation

You can create your own configuration with specific rules in it, and specific your GitHub security token in that configuration file.

1. Copy the default configuration file [config.json](https://github.com/cossacklabs/repometascore/blob/main/examples/config.json).

2. Put your GitHub token into the `git_tokens` list: `"git_tokens": ["ghp_KvDv..."]`, or leave it out and use `GITHUB_TOKEN`.

3. Run RepoMetaScore with your config:

```
python3 -m repometascore --url https://github.com/yandex/yandex-tank --config config.json
```

---

## Configuration file

Configuration file should be a valid JSON file that contains a JSON dictionary. Its format is described by the JSON schema [config.schema.json](repometascore/data/config.schema.json).

Variables that are used in the config file:

### Root
| Variable              | Type         | Description                                                                                                                                                                                                                             | 
|-----------------------|--------------|-----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `risk_boundary_value` | `float`      | Optional. Default `0.95`. Used in Repo. Sets boundary value that helps us define whether we should consider contributors as risky or not. It compares the `Contributor.riskRating` value with the boundary value.                       |
| `weak_risk_cap`       | `float`      | Optional. Default `0.5`. Weak hits (`risk_value` below this value) add up to at most this value, so weak evidence alone never makes a contributor risky. Hits between this value and `risk_boundary_value` are medium: one alone is not enough, together with evidence from another field it can be. |
| `field_risk_cap`      | `float`      | Optional. Default `1.0`. Strong hits in one field add up to at most this value. The same trigger in the same field is counted once. |
| `recency_half_life_weeks` | `float`  | Optional. Default `0` (off). Weighs commit statistics by age: a week of commits counts half as much every that many weeks, e.g. `104` makes a commit from two years ago count half. Recent maintainers then matter more than people who left long ago. Commit and delta counts in the output become weighted. |
| `risky_owner_min_score` | `float`  | Optional. Default `0.8`. When the repository owner (user or organization) is risky, the score is at least this value (`0.8` is "High"), even if the owner wrote little of the code: the owner decides what is merged and released. `0` turns this off, leaving only the `x1.5` owner multiplier. |
| `max_concurrent_requests` | `int`  | Optional. Default `10`. How many requests to GitHub are in flight at once. More is faster but makes GitHub's secondary rate limits likelier. |
| `http_cache_path` | `str` | Optional. Same as `--cache FILE`: keep GitHub responses in an SQLite file and revalidate them with ETags on the next run. GitHub answers `304 Not Modified` for unchanged data, which does not count against the rate limit. The file holds profile data and is created readable by its owner only. |
| `graphql_batch` | `bool` | Optional. Default `true`. Fetch profiles and organization locations of up to 50 contributors with one GraphQL query instead of several REST requests per contributor. Users the query does not return are fetched over REST. |
| `git_tokens`          | `List[str]`  | Your GitHub tokens as a list of strings. If you want to extend the limitation of requests to GitHub API - you can create additional tokens from the **OTHER** GitHub account. And add it as next `str` variable into `git_tokens` list. |
| `twitter_enabled`     | `bool`       | Optional. Default `false`. Also look up Twitter profiles of contributors. Uses an unofficial web API that may stop working; failures are ignored. Same as the `--twitter` CLI flag.                                                                                    |
| `social_lookups` | `bool` | Optional. Default `false`. Same as `--social-lookups`. |
| `infra_lookups` | `bool` | Optional. Default `false`. Same as `--infra-lookups`. |
| `clone_history` | `bool` | Optional. Default `false`. Same as `--clone-history`. |
| `sanctions_snapshot` | `str` | Optional. Path to a sanctions snapshot (format in `examples/sanctions.example.json`). Not set: the sanctions check is off. |
| `request_max_retries` | `int`        | Optional. Default `5`. It shows how often we should try to reconnect to some kinds of requests.                                                                                                                                         |
| `request_min_await`   | `float`      | Optional. Default `5.0`. First wait (in seconds) before retrying a failed request or a GitHub "statistics are being computed" response. The wait doubles with every retry. |
| `request_max_await`   | `float`      | Optional. Default `15.0`. Longest wait (in seconds) between retries. |
| `fields`              | `List[Dict]` | List of fields with rules. More details about this variable are in the next section.                                                                                                                                                    |

### Fields
| Variable | Type         | Description                                                                                                                                                                                          | 
|----------|--------------|------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `name`   | `str`        | Must be the same as the property name in the `Contributor` class. Otherwise, nothing would happen. In case of success, it pulls data from variables in the `Contributor` class and operates with it. |
| `rules`  | `List[Dict]` | List of rules that would append onto data gathered from the `name` variable from the `Contributor` class.                                                                                            |
### Rules
| Variable     | Type        | Description                                                                                                                                                                                           | 
|--------------|-------------|-------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `id`         | `str`       | Stable rule id, `<field>.<name>` (e.g. `location.strong`). Shown as `rule_id` for every triggered rule in JSON output. |
| `triggers`   | `List[str]` | Currently this is a list of strings. The program takes data (strings) from the contributor class. Modifies it to a lowercase string. And then checks if data from contributors matches every trigger. |
| `type`       | `str`       | Verbose string name that can help the user understand what type of rule has been detected (e.g. `Strong`, `Considerable`, `Weak`, etc.).                                                              |
| `risk_value` | `float`     | This value accumulates to `Contributor.riskRating` variable. Also can be a negative one for some extra cases.                                                                                         |
| `match`      | `str`       | Optional. `text` (default) looks for the trigger inside the value. `word` matches whole words only, so `rus` does not match `Rust`; hyphens, punctuation and line breaks separate words. Location rules are always matched by words. `domain` (for `emails` and `blog`) treats triggers as domains or zones (`ru`, `yandex.ru`, `рф`) and compares them by whole labels with the email domain or blog host: `ru` matches `mail.example.ru`, but not `foo.rus.example.com`. Punycode and Unicode forms are equal. |

The `russian_text` field is special: its triggers name the sources to check, `commits` (the contributor's commit messages in the repository) and `bio`. A source matches when it is written in Russian: Cyrillic text without the letters Russian lacks (Ukrainian `і ї є ґ`, Belarusian `ў`, Serbian `ј љ њ`, Kazakh, Kyrgyz, Tatar and Bashkir `ә ғ қ ң ө ү һ`, ...) and with `ы`, `э`, `ё` or a frequent Russian-only word. Commits need at least 2 Russian messages that make up at least 10% of the contributor's messages. The bundled rule has a medium weight (`0.6`): alone it does not make a contributor risky, together with evidence from another field it can.

The bundled `location.ambiguous` and `company.ambiguous` rules have the same medium weight. Their triggers are also common words or other companies' names (`Tula` in Mexico, `Perm` the hairstyle, `Major League Hacking`, `AWS SNS`, `RBC` the Canadian bank, `Energia` and `Sistema` in Spanish, Portuguese or Italian), so they count only together with evidence from another field: two of them in the same field are still one medium hit. Company triggers in these rules match whole words.

The `social` field (`"category": "social"`) lists platforms by domain (`vk.com`, `ok.ru`, `max.ru`, ...). It looks at links the contributor gave: the social accounts of the GitHub profile, a blog that points to such a platform, and links in the bio. A blog on such a platform is treated as a social account, not as the person's own site, so blog rules do not see it. Hits are not part of the risk rating: every contributor gets a `social_exposure` (the sum of the weights, at most `1`), and the repository output has `social_exposure` with the number of contributors and platforms. Accounts are never looked up by matching nicknames.

With `--social-lookups` the public profiles a contributor links to (in the GitHub social accounts, blog or bio) on Bluesky, DEV.to, Hacker News and Stack Overflow are read too: their name, bio and location go through the same rules, with the platform as the source, and links found there go to the `social` field. Only those four services are contacted, at fixed API addresses: a link only supplies a handle or numeric id that must match a strict pattern. Requests follow no redirects, time out after 10 s and stop at 256 KB, and links found in a fetched profile are not fetched.

With `--infra-lookups` (needs `pip install 'repometascore[infra]'`) the `infrastructure` field (`"category": "infra"`) checks where contributors' own email and blog domains are hosted: MX and NS hosts are matched as domains (`yandex.net`, `reg.ru`, `beget.com`, ...), and the registry country of the mail servers' IPs (`"match": "country"`, e.g. `ru`). A neutral domain with mail at Yandex or DNS at a Russian registrar depends on infrastructure the Russian state can reach, which matters for account recovery. Hits are reported apart, as `infrastructure` per repository and `infrastructure_exposure` per contributor, not as evidence about the person. A resolver that refuses some domains (some networks block Russian ones) leaves those domains without results.

Domains of sanctioned organizations can be checked against an offline snapshot that you provide in `sanctions_snapshot`. No snapshot is bundled, so the check is off by default: there is no public API to build one from automatically, and a list that is not kept up to date would report stale results. `examples/sanctions.example.json` shows the format: for every organization its domains, the legal basis, a reference and the dates it is in force (its entries have expired and match nothing). Only entries in force on the scan date are reported, apart from the score, as `sanctions`. The email domains, blog, social links and MX/NS hosts of every contributor are compared. Nothing is fetched. Check the entries against the State Register of Sanctions (https://drs.nsdc.gov.ua) before relying on them.

With `--clone-history` (or `clone_history`) the time zones of all of a contributor's commits are read from a clone, matched by the emails seen in the API data. The `timezone` field's `msk` trigger fires when at least 5 commits fall in December to February and at least 80% of them are at `+03:00`: Moscow keeps `+03:00` all year, while Ukraine, Finland and the Baltics are at `+02:00` and central Europe at `+01:00` in winter. Turkey, Belarus, the Gulf and East Africa are at `+03:00` too, so the bundled rule is weak (`0.1`). A failed clone is reported as a repository error; the rest of the scan goes on.

## Environmental Variables
| Variable               | Type  | Description                                                                                                                                                                                                |
|------------------------|-------|------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `GITHUB_TOKEN`         | `str` | Optional. GitHub token to use when `--tokenfile` is not given. Takes precedence over `git_tokens` from the config file. Convenient in CI, where the token comes from a secret.                                                                              |
| `HTTP_REQUEST_TIMEOUT` | `int` | Optional. Default `20`. Time (in seconds) of an HTTP connection timeouts.                                                                                                                                  |
| `ALLOWED_TIME_TO_WAIT` | `int` | Optional. Default `12000`. Time (in seconds) shows how long should we wait for GitHub API token reset. If token reset time is longer than `ALLOWED_TIME_TO_WAIT` exception `NoTokensLeft` would be thrown. |

---

# Next steps

1. Telling places with the same name apart (`Moscow, Idaho`) with a gazetteer.
2. Calibrated weights instead of fixed strong/medium/weak levels.
3. Keeping a sanctions snapshot up to date from the State Register of Sanctions.
4. Adding checks inspired by [What are Weak Links in the npm Supply Chain?](https://arxiv.org/abs/2112.10165) paper.

---

# License

"RepoMetaScore" is distributed under the terms of the Apache License (Version 2.0).

This software is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

---

# Contributing

Feel free to extend the configuration, rules, scoring and come back with PRs. Also, we are welcome contributions that aimed at automation: add to CICD, add to GitHub plugins, etc. 


To work on the code, install the dev dependencies and run the tests with [uv](https://docs.astral.sh/uv/):

```
uv sync
uv run pytest
```

When you change the rules in `config.json`, check how they do on the labelled profiles in `tests/fixtures/labelled_profiles.json` (synthetic, hand-labelled):

```
uv run python -m tests.precision_report
```

`tests/test_precision_baseline.py` lists the profiles the rules currently get wrong. Update it in the same change when a rule change fixes or breaks a case.
