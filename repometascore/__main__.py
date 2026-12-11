import argparse
import asyncio
import json
import os
import sys
import time
from typing import List, Tuple

import aiohttp

from repometascore.repo_meta_score import RepoMetaScore
from repometascore.risky_repo import Repo
from repometascore.ignore import DEFAULT_PATH as IGNORE_DEFAULT_PATH, IgnoreFileError, IgnoreList, \
    accepted_findings
from repometascore.lockfiles import READERS as LOCKFILE_READERS
from repometascore.manifests import ManifestError, read_manifest
from repometascore.registries import Registries
from repometascore.sarif import to_sarif
from repometascore.version import tool_version


# lowest score of each level, as in the report
FAIL_LEVELS = {'medium': 40, 'high': 80, 'ultra-high': 90}
# exit codes: 1 a repository could not be scanned, 2 wrong arguments (argparse), 3 --fail-on
FAIL_ON_EXIT_CODE = 3
# above this many repositories from manifests, the run warns about the API requests it needs
MANY_REPOSITORIES = 100


# The report names contributors and, unless --hide-pii is given, their personal data:
# a new file is readable by the owner only. An existing file keeps its mode.
async def dependencies_to_scan(paths: List[str]):
    """(repository URLs, (file, line) of the first manifest line listing each, unresolved).
    Manifests come before lock files, so a direct dependency points at the manifest line."""
    paths = sorted(paths, key=lambda path: os.path.basename(path).lower() in LOCKFILE_READERS)
    dependencies = [dep for path in paths for dep in read_manifest(path)]
    async with aiohttp.ClientSession() as session:
        resolutions = await Registries(session).resolve_all(dependencies)
    urls, locations, seen = [], [], set()
    for resolution in resolutions:
        if resolution.repository and resolution.repository.lower() not in seen:
            seen.add(resolution.repository.lower())
            urls.append(f"https://github.com/{resolution.repository}")
            locations.append((resolution.dependency.path, resolution.dependency.line))
    if len(urls) > MANY_REPOSITORIES:
        packages = len({(dep.ecosystem, dep.name.lower()) for dep in dependencies})
        print(f"{packages} packages resolve to {len(urls)} repositories; scanning them takes many GitHub "
              f"API requests, keep --cache between runs", file=sys.stderr)
    return urls, locations, [r for r in resolutions if not r.repository]


def write_private(path: str, text: str):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out_file:
        out_file.write(text)


async def main():
    parser = argparse.ArgumentParser(
        description='Processing GitHub repositories and showing risky contributors.\n'
                    'Our GitHub repo: https://github.com/cossacklabs/risky-code-hunter'
    )
    group_repos = parser.add_mutually_exclusive_group(required=True)
    group_output = parser.add_argument_group()
    group_repos.add_argument('--url', metavar='URL', type=str, nargs='*',
                             help='an url or list of urls to repos that needs to be checked')
    group_repos.add_argument('--urlfile', metavar='URL_FILE', type=str, action='store',
                             help='file with list of urls to repos that needs to be checked')
    group_repos.add_argument('--manifest', metavar='MANIFEST', type=str, nargs='+',
                             help='scan the dependencies listed in these files: requirements*.txt, '
                                  'pyproject.toml, package.json, go.mod, Cargo.toml, a lock file '
                                  '(poetry.lock, uv.lock, Pipfile.lock, package-lock.json, yarn.lock, '
                                  'pnpm-lock.yaml, go.sum, Cargo.lock) or a CycloneDX/SPDX SBOM in JSON; '
                                  'package names are sent to PyPI, npm or crates.io to find their repositories')
    parser.add_argument('--config', metavar='CONFIG_PATH', type=str, action='store',
                        default=os.path.join(os.path.dirname(__file__), 'data/config.json'),
                        help='path to configuration file')
    parser.add_argument('--tokenfile', metavar='GIT_TOKEN_FILE', type=str, action='store',
                        help='file with your github token in it; overrides git_tokens from the config')
    group_output.add_argument('--outputType', metavar='OUTPUT_TYPE', type=str, action='store',
                              choices=['human', 'json', 'sarif'], default='human',
                              help="'human' (default), 'json', or 'sarif' for GitHub code scanning; "
                                   "SARIF results point at the lines of --urlfile or --manifest")
    group_output.add_argument('--outputfile', metavar='OUTPUT_FILE', type=str, action='store',
                              help='path to output file')
    group_output.add_argument('-v', '--verbose', action='count', default=0)
    parser.add_argument('--ignore-file', metavar='IGNORE_FILE', type=str, action='store',
                        help=f'accepted findings, one per line: owner/repo [rule] [until=YYYY-MM-DD] # reason; '
                             f'default {IGNORE_DEFAULT_PATH} when it exists')
    group_output.add_argument('--fail-on', metavar='LEVEL', choices=sorted(FAIL_LEVELS), type=str.lower,
                              help='exit with code 3 when a repository scores at this level or above: '
                                   'medium, high or ultra-high (for CI); failed scans exit with 1')
    group_output.add_argument('--hide-pii', action='store_true',
                              help='leave names, emails, locations, bios and matched values of contributors '
                                   'out of the report; it then has logins, rule ids and scores only')
    parser.add_argument('--cache', metavar='CACHE_FILE', type=str, action='store',
                        help='keep GitHub responses in this file and revalidate them on the next run; '
                             'unchanged data then costs no rate limit. The file holds profile data')
    parser.add_argument('--social-lookups', action='store_true',
                        help='also read public profiles contributors link to on Bluesky, DEV.to, Hacker News '
                             'and Stack Overflow; sends their handles to those services. Off by default')
    parser.add_argument('--infra-lookups', action='store_true',
                        help="look up MX, NS and the ASN country of contributors' own email and blog domains "
                             "(system DNS resolver and Team Cymru's DNS service); needs repometascore[infra]. "
                             "Off by default")
    parser.add_argument('--clone-history', action='store_true',
                        help='clone the repository without file contents (git needed) to read the time zones '
                             'of all commits; off by default')
    parser.add_argument('--twitter', action='store_true',
                        help='also look up Twitter profiles (unofficial API, may not work); off by default')
    args = parser.parse_args()

    git_tokens = []
    if args.tokenfile:
        try:
            with open(args.tokenfile) as token_file:
                for line in token_file:
                    line = line.strip()
                    if line:
                        git_tokens.append(line.strip())
        except FileNotFoundError:
            raise Exception("Wrong token file has been provided!")
    elif os.environ.get('GITHUB_TOKEN'):
        git_tokens.append(os.environ['GITHUB_TOKEN'].strip())

    ignore = IgnoreList()
    ignore_path = args.ignore_file or (IGNORE_DEFAULT_PATH if os.path.exists(IGNORE_DEFAULT_PATH) else None)
    if ignore_path:
        try:
            ignore = IgnoreList.load(ignore_path)
        except (OSError, IgnoreFileError) as error:
            print(f"Cannot use the ignore file: {error}", file=sys.stderr)
            return 1
        for entry in ignore.expired():
            print(f"{ignore_path}:{entry.line}: expired on {entry.until}, no longer applied: "
                  f"{entry.repository} {entry.rule} ({entry.reason})", file=sys.stderr)

    # where each URL was listed, for SARIF locations
    url_locations = []
    if args.urlfile:
        try:
            args.url = []
            with open(args.urlfile) as url_file:
                for number, line in enumerate(url_file, start=1):
                    line = line.strip()
                    if line:
                        args.url.append(line.strip())
                        url_locations.append((args.urlfile, number))
        except FileNotFoundError:
            raise Exception("Wrong file with urls has been provided!")
    unresolved = []
    if args.manifest:
        try:
            args.url, url_locations, unresolved = await dependencies_to_scan(args.manifest)
        except ManifestError as error:
            print(f"Cannot read the manifest: {error}", file=sys.stderr)
            return 1
        for resolution in unresolved:
            dep = resolution.dependency
            print(f"{dep.path}:{dep.line}: {dep.name} ({dep.ecosystem}) not scanned: {resolution.reason}",
                  file=sys.stderr)
        if not args.url:
            print("No dependency resolved to a GitHub repository.", file=sys.stderr)

    # pass tokens only when given via --tokenfile or GITHUB_TOKEN, so git_tokens from the config are not wiped
    risky_code_hunter = RepoMetaScore(config=args.config, git_tokens=git_tokens or None, verbose=args.verbose,
                                      twitter_enabled=True if args.twitter else None, http_cache_path=args.cache,
                                      social_lookups=True if args.social_lookups else None,
                                      infra_lookups=True if args.infra_lookups else None,
                                      clone_history=True if args.clone_history else None)
    # always close the HTTP session, also when scanning or writing output fails
    try:
        repos_result_list: List[Tuple[bool, Repo]]

        start_time = time.time()
        if args.url:
            repos_result_list = await risky_code_hunter.scan_repos(args.url)
        elif args.manifest:
            repos_result_list = []
        else:
            raise Exception("No URLs were provided!")
        end_time = time.time()

        json_output = []
        str_result = []
        separator = '=' * 40
        if args.verbose:
            # progress goes to stderr, so `--outputType json` output stays valid JSON
            print("Got result from the program. Processing output!", file=sys.stderr)
            print(separator, file=sys.stderr)
        for _, repo in repos_result_list:
            repo.ignored = accepted_findings(repo, ignore)
        # failed repositories are reported in the output instead of being dropped; a failure
        # accepted in the ignore file (scan-failed) does not fail the run
        exit_code = int(any(not is_success and not any(entry['rule'] == 'scan-failed' for entry in repo.ignored)
                            for is_success, repo in repos_result_list)
                        # a dependency whose registry could not be asked was not checked either
                        or any(resolution.failed for resolution in unresolved))
        # a score at --fail-on wins over a failed scan: it is what CI gates on, and failed
        # scans are listed in the output either way
        if args.fail_on and any(
                repo.get_verbose_output(verbose_level=0, output_type='json')['risky_score'] >= FAIL_LEVELS[args.fail_on]
                for is_success, repo in repos_result_list
                if is_success and not any(entry['rule'] == 'risky-repository' for entry in repo.ignored)):
            exit_code = FAIL_ON_EXIT_CODE
        if args.outputType == 'sarif':
            locations = url_locations or [None] * len(repos_result_list)
            sarif = to_sarif([(repo, location) for (_, repo), location in zip(repos_result_list, locations)],
                             tool_version(), risky_code_hunter.config.get('rules_version'), ignore,
                             unresolved=unresolved)
            if args.outputfile:
                str_result.append(json.dumps(sarif, indent=2))
            else:
                print(json.dumps(sarif, indent=2))
            repos_result_list = []
        for is_success, repoResult in repos_result_list:
            repo_output = repoResult.get_verbose_output(verbose_level=args.verbose, output_type=args.outputType,
                                                       include_pii=not args.hide_pii)
            if args.outputType == 'human':
                if args.outputfile:
                    str_result.append(repo_output)
                    str_result.extend(separator for _ in range(1 + args.verbose))
                else:
                    print(repo_output)
                    print("\n".join([separator for _ in range(1 + args.verbose)]))
            elif args.outputType == 'json':
                json_output.append(repo_output)

        if args.outputType == 'json':
            if args.outputfile:
                str_result.append(json.dumps(json_output, indent=4))
            else:
                print(json.dumps(json_output, indent=4))

        if args.outputfile:
            try:
                write_private(args.outputfile, "\n".join(str_result))
            except Exception as err:
                print("\n".join(str_result))
                print(f"Could not write {args.outputfile}: {err}", file=sys.stderr)
        if args.verbose:
            print(f"--- {end_time - start_time} seconds ---", file=sys.stderr)
    finally:
        await risky_code_hunter.close()
    return exit_code


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
