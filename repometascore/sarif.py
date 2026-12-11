"""SARIF 2.1.0 output, for GitHub code scanning and other tools that read static analysis
results. A result is a risky repository, a maintenance warning or a failed scan; a clean
repository gives none. Results carry counts and rule ids only, no personal data, since code
scanning alerts are shown to everyone who can see the repository's security tab."""
import hashlib
from typing import Dict, Iterable, Optional, Tuple

from .repo_meta_score import parse_repo_url

SCHEMA = 'https://json.schemastore.org/sarif-2.1.0.json'
INFORMATION_URI = 'https://github.com/cossacklabs/repometascore'

RULES = {
    'risky-repository': ('Repository with contributors linked to Russia',
                         'A large share of the commits, code or contributors comes from people whose profiles, '
                         'emails, language or history point to Russia, or the owner does.'),
    'maintenance-single_maintainer': ('One person keeps the project going',
                                      'One person made at least half of the last year\'s commits (bus factor 1).'),
    'maintenance-inactive': ('Inactive project', 'No commits in the last year.'),
    'maintenance-archived': ('Archived project', 'The owner archived the repository.'),
    'maintenance-transferred': ('Project handed over to another owner',
                                'GitHub redirects to another owner, or the owner account is younger than the '
                                'repository.'),
    'maintenance-release_by_newcomer': ('Latest release published by a newcomer',
                                        'The newest release was published by someone who published none of the '
                                        'earlier releases and joined the project less than two years before.'),
    'scan-failed': ('Repository could not be scanned', 'The repository could not be scanned, see the message.'),
    'dependency-not-resolved': ('Dependency without a known repository',
                                'No GitHub repository was found for this dependency, so it was not scanned.'),
}
# warnings that need a look before updating; the others describe the state of the project
MAINTENANCE_LEVELS = {'release_by_newcomer': 'warning', 'transferred': 'warning'}


def _level(score: float) -> Optional[str]:
    if score >= 80:
        return 'error'
    if score >= 40:
        return 'warning'
    return None


def _result(rule_id: str, level: str, text: str, repository: str, location: Optional[Tuple[str, int]]) -> Dict:
    if location:
        path, line = location
        physical = {'artifactLocation': {'uri': path}, 'region': {'startLine': line}}
    else:
        physical = {'artifactLocation': {'uri': repository}}
    fingerprint = hashlib.sha256(f'{rule_id}|{repository.lower()}'.encode()).hexdigest()
    return {
        'ruleId': rule_id,
        'level': level,
        'message': {'text': text},
        'locations': [{'physicalLocation': physical}],
        # stable across runs and line moves: one alert per repository and rule
        'partialFingerprints': {'repometascore/v1': fingerprint},
    }


def repository_name(repo) -> str:
    """owner/name of a Repo or a FailedScan; '' when the URL is not a repository."""
    if hasattr(repo, 'error'):
        try:
            return '/'.join(parse_repo_url(repo.repo_url))
        except ValueError:
            return ''
    return f"{repo.repo_author}/{repo.repo_name}"


def repository_results(repo, location: Optional[Tuple[str, int]] = None, ignore=None) -> Iterable[Dict]:
    """SARIF results for one scanned Repo (or FailedScan); findings the ignore list accepts
    are marked as suppressed with the reason."""
    for result in _repository_results(repo, location):
        entry = ignore.match(repository_name(repo), result['ruleId']) if ignore else None
        if entry:
            result['suppressions'] = [{'kind': 'external', 'status': 'accepted',
                                       'justification': entry.reason}]
        yield result


def _repository_results(repo, location: Optional[Tuple[str, int]] = None) -> Iterable[Dict]:
    if hasattr(repo, 'error'):
        yield _result('scan-failed', 'warning', f"{repo.repo_url}: {repo.error}", repo.repo_url, location)
        return
    summary = repo.get_verbose_output(verbose_level=0, output_type='json')
    name = f"{repo.repo_author}/{repo.repo_name}"
    url = summary['repository']
    level = _level(summary['risky_score'])
    if level:
        rules = ', '.join(f"{rule_id} ({count})" for rule_id, count in repo.get_rules_summary().items())
        text = (f"{name}: risky score {summary['risky_score']}% ({summary['verbal_score']}). "
                f"{repo.risky_contributors_count} of {repo.contributors_count} contributors are risky"
                + (f"; rules: {rules}" if rules else '') + '.')
        if repo.risky_author:
            text += ' The owner is risky.'
        yield _result('risky-repository', level, text, url, location)
    for flag in summary.get('maintenance_flags', []):
        rule_id = f'maintenance-{flag}'
        if rule_id in RULES:
            yield _result(rule_id, MAINTENANCE_LEVELS.get(flag, 'note'),
                          f"{name}: {RULES[rule_id][1]}", url, location)


def unresolved_results(unresolved) -> Iterable[Dict]:
    """Notes for dependencies from manifests that could not be scanned (registries.Resolution)."""
    for resolution in unresolved:
        dep = resolution.dependency
        key = f"{dep.ecosystem}:{dep.name}"
        yield _result('dependency-not-resolved', 'note', f"{dep.name} ({dep.ecosystem}): {resolution.reason}",
                      key, (dep.path, dep.line))


def to_sarif(results: Iterable[Tuple[object, Optional[Tuple[str, int]]]], version: str,
             rules_version: Optional[str] = None, ignore=None, unresolved=()) -> Dict:
    """`results`: (Repo or FailedScan, (file, line) where the URL was listed, or None).
    `rules_version`: rules_version of the configuration used, kept in the run's properties."""
    sarif_results = [r for repo, location in results for r in repository_results(repo, location, ignore)]
    sarif_results += unresolved_results(unresolved)
    return {
        '$schema': SCHEMA,
        'version': '2.1.0',
        'runs': [{
            'tool': {'driver': {
                'name': 'repometascore',
                'version': version,
                'informationUri': INFORMATION_URI,
                'rules': [{'id': rule_id, 'name': rule_id, 'shortDescription': {'text': short},
                           'fullDescription': {'text': full}, 'helpUri': INFORMATION_URI}
                          for rule_id, (short, full) in RULES.items()],
            }},
            'results': sarif_results,
            'properties': {'rules_version': rules_version},
        }],
    }
