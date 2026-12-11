import json
import statistics
import time
from typing import List, Dict, Tuple

from .contributor import Contributor
from .github_api import ContributorListTooLarge, StatsUnavailable
from .maintenance import YEAR_SECONDS
from .version import tool_version
from .request_manager import RequestManager

# from this share of commits by contributors with no trace, the short report warns
UNKNOWN_WARNING_SHARE = 0.5


class Repo:
    # Repo main info
    repo_author: str
    repo_name: str

    # details about commits in repo
    commits: int
    additions: int
    deletions: int
    delta: int
    contributors_count: int

    # risky ones
    risky_commits: int
    risky_additions: int
    risky_deletions: int
    risky_delta: int
    risky_contributors_count: int

    # contributors list
    contributors_list: List[Contributor]
    # Risky contributors list
    risky_contributors_list: List[Contributor]
    risky_author: Contributor

    # Boundary value that helps us
    # to determine if contributor
    # Is risky or not
    risk_boundary_value: float

    # problems with repository-level data, "source: error"
    errors: List[str]
    # GitHub did not return commit statistics: additions/deletions are unknown,
    # so the score uses only commit and contributor counts
    stats_unavailable: bool
    # logins of bot accounts (dependabot[bot], ...): not scanned and not counted
    excluded_bots: List[str]
    # with a half-life, commits and delta lose half their weight every that many weeks,
    # so who works on the code now matters more than who wrote it years ago; 0 turns it off
    recency_half_life_weeks: float
    # profile of the owner checked by the rules when the owner is not a contributor
    # (always the case for organizations); None otherwise
    owner_profile: Contributor
    # a risky owner controls what is merged and released, however little code it wrote:
    # the score is at least this much then (0.8 is "High"); 0 turns the floor off
    risky_owner_min_score: float

    # Provide
    def __init__(self, repo_author, repo_name, config: Dict = None):
        self.repo_author = repo_author
        self.repo_name = repo_name
        self.commits = int()
        self.additions = int()
        self.deletions = int()
        self.delta = int()
        self.contributors_count = int()
        self.risky_commits = int()
        self.risky_additions = int()
        self.risky_deletions = int()
        self.risky_delta = int()
        self.risky_contributors_count = int()
        # commits and contributors with nothing that places them (Contributor.has_no_trace)
        self.unknown_commits = int()
        self.unknown_contributors_count = int()
        self.contributors_list = []
        self.risky_contributors_list = []
        self.risky_author = None
        self.risk_boundary_value = float()
        self.errors = []
        self.stats_unavailable = False
        self.excluded_bots = []
        self.owner_profile = None
        # task loading the commit history from a clone, with clone_history
        self.history = None
        # commits of the last year per author login and the newest week with commits, from the
        # contributor statistics; recent_commits stays None when GitHub had no statistics
        self.recent_commits = None
        self.last_commit_time = None
        # login (lower case) -> time of the first week with commits, from the same statistics
        self.first_commit_time = None
        # see maintenance.summarize; reported apart from the score
        self.maintenance = None
        # findings accepted in the ignore file: {'rule', 'reason', 'until'}
        self.ignored = []
        if not config:
            config = {}
        self.risk_boundary_value = config.get('risk_boundary_value', 0.95)
        # which rules scored this repository: results of different rule versions do not compare
        self.rules_version = config.get('rules_version')
        self.recency_half_life_weeks = config.get('recency_half_life_weeks', 0)
        self.risky_owner_min_score = config.get('risky_owner_min_score', 0.8)
        return

    SECONDS_PER_WEEK = 7 * 24 * 3600

    # weight of a week of commit statistics; `week_start` is GitHub's weeks[].w (unix time)
    def week_weight(self, week_start: int, now: float = None) -> float:
        if not self.recency_half_life_weeks:
            return 1
        now = time.time() if now is None else now
        age_weeks = max(now - week_start, 0) / self.SECONDS_PER_WEEK
        return 0.5 ** (age_weeks / self.recency_half_life_weeks)

    def add_contributor(self, contributor: Contributor):
        if not isinstance(contributor, Contributor):
            return
        self.commits += contributor.commits
        self.additions += contributor.additions
        self.deletions += contributor.deletions
        self.delta += contributor.delta
        self.contributors_count += 1
        self.contributors_list.append(contributor)
        return

    def add_contributors(self, contributors_list: List[Contributor]):
        for contributor in contributors_list:
            self.add_contributor(contributor)

    # Bots have no location or employer; counted as contributors they only dilute the ratios.
    @staticmethod
    def is_bot(account: Dict) -> bool:
        return account.get('type') == 'Bot' or str(account.get('login', '')).lower().endswith('[bot]')

    def __exclude_bot(self, account: Dict) -> bool:
        if not self.is_bot(account):
            return False
        if account['login'] not in self.excluded_bots:
            self.excluded_bots.append(account['login'])
        return True

    async def get_contributors_list(self, request_manager: RequestManager) -> List[Contributor]:
        contributors_info = []
        contributors_per_login = {}

        # get list of all contributors:
        # anonymous contributors are currently turned off
        try:
            contributors_json = await request_manager.github_api.get_repo_contributors(
                self.repo_author, self.repo_name
            )
        except ContributorListTooLarge as exception:
            # GitHub does not list contributors of very large repositories,
            # the statistics below still cover the commit authors
            self.add_error('contributors', exception)
            contributors_json = []
        for contributor in contributors_json:
            if self.__exclude_bot(contributor):
                continue
            contributor_obj = Contributor(contributor)
            contributors_info.append(contributor_obj)
            if contributor['type'] != "Anonymous":
                contributors_per_login[contributor_obj.login] = contributor_obj

        # get contributors with stats: every commit author linked to a GitHub account,
        # which can be more people than the contributor list above
        try:
            contributors_json = await request_manager.github_api.get_repo_contributors_stats(
                self.repo_author, self.repo_name
            )
            self.recent_commits = {}
            self.first_commit_time = {}
        except StatsUnavailable as exception:
            self.stats_unavailable = True
            self.add_error('stats', exception)
            contributors_json = []
        for contributor in contributors_json:
            # activity counts every commit, also those of bots and of emails not linked to an account
            for week in contributor.get('weeks') or []:
                if week.get('c'):
                    self.last_commit_time = max(self.last_commit_time or 0, week.get('w', 0))
            # commits whose email is not linked to a GitHub account have no author
            if not contributor.get('author') or self.__exclude_bot(contributor['author']):
                continue
            if contributors_per_login.get(contributor['author']['login']):
                contributor_obj = contributors_per_login.get(contributor['author']['login'])
                contributor_obj.add_value(contributor['author'])
                contributor_obj.commits = 0
            else:
                contributor_obj = Contributor(contributor['author'])
                contributors_per_login[contributor_obj.login] = contributor_obj
                contributors_info.append(contributor_obj)
            now = time.time()
            for week in contributor['weeks']:
                if week.get('c'):
                    if week.get('w', 0) >= now - YEAR_SECONDS:
                        login = contributor_obj.login
                        self.recent_commits[login] = self.recent_commits.get(login, 0) + week['c']
                    key = contributor_obj.login.lower()
                    self.first_commit_time[key] = min(self.first_commit_time.get(key, week.get('w', 0)),
                                                      week.get('w', 0))
                weight = self.week_weight(week.get('w', 0), now)
                contributor_obj.commits += week['c'] * weight
                contributor_obj.additions += week['a'] * weight
                contributor_obj.deletions += week['d'] * weight
            contributor_obj.delta = contributor_obj.additions + contributor_obj.deletions

        self.add_contributors(contributors_info)

        return self.contributors_list

    def update_risky_list(self):
        self.risky_commits = 0
        self.risky_additions = 0
        self.risky_deletions = 0
        self.risky_delta = 0
        self.risky_contributors_count = 0
        self.risky_contributors_list.clear()
        self.risky_author = None
        self.unknown_commits = 0
        self.unknown_contributors_count = 0

        for contributor in self.contributors_list:
            if contributor.has_no_trace():
                self.unknown_commits += contributor.commits
                self.unknown_contributors_count += 1
            if contributor.risk_rating < self.risk_boundary_value:
                continue
            self.risky_commits += contributor.commits
            self.risky_additions += contributor.additions
            self.risky_deletions += contributor.deletions
            self.risky_delta += contributor.delta
            self.risky_contributors_count += 1
            self.risky_contributors_list.append(contributor)
            # GitHub logins are case-insensitive, the URL may be typed in any case
            if contributor.login.lower() == self.repo_author.lower():
                self.risky_author = contributor
        if self.owner_profile and self.owner_profile.risk_rating >= self.risk_boundary_value:
            self.risky_author = self.owner_profile
        return

    # owner check result for the JSON output; without personal data when include_pii is off
    def get_owner_json(self, include_pii: bool = True) -> Dict:
        if not self.owner_profile:
            return None
        owner = self.owner_profile.get_json(include_pii=include_pii)
        return {key: owner[key] for key in owner
                if key not in ('commits', 'additions', 'deletions', 'delta', 'errors')}

    # include_pii=False leaves out names, emails, locations, bios and the matched values,
    # e.g. for a report that is shared further
    def get_verbose_output(self, verbose_level: int = 0, output_type: str = "human", include_pii: bool = True):
        if not(isinstance(verbose_level, int) and isinstance(output_type, str)):
            raise Exception("Wrong parameter types!")
        if output_type.lower() == "json":
            if verbose_level == 0:
                return self.__get_very_short_json()
            elif verbose_level == 1:
                return self.__get_short_json(include_pii)
            elif verbose_level == 2:
                return self.__get_risky_json(include_pii)
            elif verbose_level >= 3:
                return self.get_json(include_pii)
        elif output_type.lower() == "human":
            if verbose_level == 0:
                return self.__get_very_short_report()
            elif verbose_level == 1:
                return self.__get_short_report()
            elif verbose_level >= 2:
                return self.__get_full_report(include_pii)

    def add_error(self, source: str, exception: Exception):
        message = str(exception).strip().splitlines()[0] if str(exception).strip() else ''
        self.errors.append(f"{source}: {type(exception).__name__}: {message}".rstrip(': '))

    # "repository: source: error" for repository-level problems and
    # "login: source: error" for every contributor whose data could not be fully collected
    def get_errors(self) -> List[str]:
        return [f"repository: {error}" for error in self.errors] + \
            [f"{c.login}: {error}" for c in self.contributors_list for error in c.errors]

    def __get_incomplete_warning(self) -> List[str]:
        result = [f"Warning: {error}" for error in self.errors]
        incomplete = sum(1 for c in self.contributors_list if c.errors)
        if incomplete:
            result.append(f"Warning: data for {incomplete} contributor(s) is incomplete, the score may be too low.")
        return result

    def __get_commits_ratio(self) -> float:
        if self.commits <= 0:
            return 0
        return self.risky_commits / self.commits

    def __get_delta_ratio(self) -> float:
        if self.delta <= 0:
            return 0
        return self.risky_delta / self.delta

    def __unknown_ratio(self) -> float:
        return self.unknown_commits / self.commits if self.commits > 0 else 0

    def unknown_share(self) -> float:
        """Share of commits by contributors with nothing that places them, 0..1."""
        return round(self.__unknown_ratio(), 2)

    def __get_unknown_line(self, detailed: bool) -> List[str]:
        result = []
        share = self.__unknown_ratio()
        if detailed and self.unknown_contributors_count:
            result.append(f"Unknown (not in the score): {self.unknown_contributors_count}/{self.contributors_count} "
                          f"contributors, {share:.0%} of commits, have nothing that places them (no location, "
                          f"company, blog, bio or own email domain)")
        if share >= UNKNOWN_WARNING_SHARE:
            result.append(f"Warning: {share:.0%} of commits are by contributors with nothing that places them, "
                          f"so the score says little about this repository.")
        return result

    def __get_contributors_ratio(self) -> float:
        if self.contributors_count <= 0:
            return 0
        return self.risky_contributors_count / self.contributors_count

    # How the score was computed: the ratios that went into the mean, the owner multiplier,
    # and for every rule id how many risky contributors it fired for.
    def get_score_breakdown(self) -> Dict:
        components = {}
        if self.commits > 0:
            components['commits_ratio'] = round(self.__get_commits_ratio(), 4)
        if self.delta > 0:
            components['delta_ratio'] = round(self.__get_delta_ratio(), 4)
        if self.contributors_count > 0:
            components['contributors_ratio'] = round(self.__get_contributors_ratio(), 4)
        return {
            'components': components,
            'mean': round(statistics.mean(components.values()), 4) if components else 0,
            'owner_multiplier': 1.5 if self.risky_author else 1.0,
            'owner_min_score': self.risky_owner_min_score if self.risky_author else 0,
        }

    # Hits of a category reported apart from the risk score ('social', 'infra'): how many
    # contributors have one, and for every rule id how many contributors it fired for.
    def get_category_summary(self, category: str) -> Dict:
        rules = {}
        exposed = 0
        for contributor in self.contributors_list:
            rule_ids = {str(r.rule_id) for r in contributor.triggered_rules if r.category == category}
            exposed += bool(rule_ids)
            for rule_id in rule_ids:
                rules[rule_id] = rules.get(rule_id, 0) + 1
        return {'contributors': exposed, 'rules': dict(sorted(rules.items(), key=lambda i: (-i[1], i[0])))}

    def get_social_summary(self) -> Dict:
        return self.get_category_summary('social')

    def get_rules_summary(self) -> Dict[str, int]:
        summary = {}
        for contributor in self.risky_contributors_list:
            risk_rules = {str(rule.rule_id) for rule in contributor.triggered_rules if rule.category == 'risk'}
            for rule_id in sorted(risk_rules):
                summary[rule_id] = summary.get(rule_id, 0) + 1
        return dict(sorted(summary.items(), key=lambda item: (-item[1], item[0])))

    def __get_score(self) -> Tuple[float, str]:
        risky_score: float
        verbal_score: str
        arithmetic_mean_from = []
        if self.commits > 0:
            arithmetic_mean_from.append(self.__get_commits_ratio())
        if self.delta > 0:
            arithmetic_mean_from.append(self.__get_delta_ratio())
        if self.contributors_count > 0:
            arithmetic_mean_from.append(self.__get_contributors_ratio())

        if arithmetic_mean_from:
            risky_score = statistics.mean(arithmetic_mean_from)
        else:
            risky_score = 0

        # This operation can bring us to 100+ percentage
        # Thus we need to get minimum of our score and 100 percents
        if self.risky_author:
            risky_score = max(risky_score * 1.5, self.risky_owner_min_score)

        risky_score *= 100
        risky_score = round(risky_score, 2)
        risky_score = min(risky_score, 100.0)

        if risky_score >= 90:
            verbal_score = "Ultra high"
        elif risky_score >= 80:
            verbal_score = "High"
        elif risky_score >= 40:
            verbal_score = "Medium"
        else:
            verbal_score = "Low"
        return risky_score, verbal_score

    FLAG_TITLES = {
        'archived': 'archived',
        'inactive': 'no commits in the last year',
        'single_maintainer': 'one person made most commits of the last year',
        'transferred': 'handed over to another owner',
        'release_by_newcomer': 'the latest release was published by a newcomer',
    }

    def maintenance_flags(self) -> List[str]:
        return list(self.maintenance['flags']) if self.maintenance else []

    # one line about maintenance, apart from the score; None without a summary
    def __get_maintenance_line(self, detailed: bool) -> str:
        if not self.maintenance:
            return None
        flags = ', '.join(self.FLAG_TITLES.get(flag, flag) for flag in self.maintenance['flags'])
        if not detailed:
            return f"Maintenance (not in the score): {flags}" if flags else None
        m = self.maintenance
        parts = []
        if m['bus_factor'] is not None:
            parts.append(f"bus factor {m['bus_factor']} ({m['active_contributors']} contributor(s) "
                         f"committed in the last year)")
        # statistics count commits per week: the date is the Sunday the week starts on
        parts.append(f"last commit in the week of {m['last_commit']}" if m['last_commit'] else "last commit unknown")
        parts.append(f"last release {m['last_release'] or 'none'}")
        release = m.get('latest_release') or {}
        if release.get('by_newcomer'):
            first = (f"in the week of {release['author_first_commit']}" if release['author_first_commit']
                     else 'none in the repository')
            parts.append(f"release {release['tag']} published by {release['author']} "
                         f"(first commit {first}; earlier releases by {', '.join(release['earlier_release_authors'])})")
        transfer = m.get('transfer') or {}
        if transfer.get('moved_from'):
            parts.append(f"moved from {transfer['moved_from']} to {transfer['current']}")
        if transfer.get('owner_newer_than_repository'):
            parts.append(f"owner account created {transfer['owner_created']}, "
                         f"after the repository ({transfer['repository_created']})")
        line = "Maintenance (not in the score): " + ', '.join(parts)
        return line + (f". Warning: {flags}" if flags else '')

    def __get_ignored_lines(self) -> List[str]:
        return [f"Accepted in the ignore file: {entry['rule']} ({entry['reason']}"
                + (f", until {entry['until']})" if entry['until'] else ')') for entry in self.ignored]

    # Print short human-readable report
    def __get_very_short_report(self) -> str:
        risky_score, verbal_score = self.__get_score()
        result = [
            f"Results of scanning https://github.com/{self.repo_author}/{self.repo_name}:",
            f"Risky score: {risky_score}%",
            f"{verbal_score} risk factor."
        ]
        maintenance = self.__get_maintenance_line(detailed=False)
        if maintenance:
            result.append(maintenance)
        result += self.__get_unknown_line(detailed=False)
        result += self.__get_ignored_lines()
        result += self.__get_incomplete_warning()
        return "\n".join(result)

    # Print short human-readable report
    def __get_short_report(self) -> str:
        risky_score, verbal_score = self.__get_score()

        commits_ratio = self.__get_commits_ratio()
        delta_ratio = self.__get_delta_ratio()

        result = [
            f"Results of scanning https://github.com/{self.repo_author}/{self.repo_name}:",
            f"Risky commits count: {self.risky_commits} \t Risky delta count: {self.risky_delta}",
            f"Total commits count: {self.commits} \t Total delta count: {self.delta}",
            f"Risky commits ratio: {commits_ratio} \t"
            f"Risky delta ratio: {delta_ratio}"
        ]
        if self.risky_author:
            result.append("Warning author of repo suspicious!")
        result.append(f"{self.risky_contributors_count}/{self.contributors_count} contributors are risky")
        breakdown = self.get_score_breakdown()
        parts = ', '.join(f"{name} {value}" for name, value in breakdown['components'].items())
        formula = f"Score = mean({parts}) x owner {breakdown['owner_multiplier']}"
        if breakdown['owner_min_score']:
            formula = f"Score = max(mean({parts}) x owner {breakdown['owner_multiplier']}, " \
                      f"risky owner minimum {breakdown['owner_min_score']})"
        result.append(formula)
        rules = self.get_rules_summary()
        if rules:
            result.append("Rules behind risky contributors: " +
                          ', '.join(f"{rule_id} ({count})" for rule_id, count in rules.items()))
        for category, title in (('social', 'Accounts on Russian platforms'),
                                ('infra', 'Domains on Russian infrastructure'),
                                ('sanctions', 'Domains of sanctioned organizations')):
            summary = self.get_category_summary(category)
            if summary['contributors']:
                result.append(f"{title} (not in the score): {summary['contributors']} contributor(s): " +
                              ', '.join(f"{rule_id} ({count})" for rule_id, count in summary['rules'].items()))
        maintenance = self.__get_maintenance_line(detailed=True)
        if maintenance:
            result.append(maintenance)
        result.extend(self.__get_unknown_line(detailed=True))
        result.append(f"Rules version {self.rules_version or 'not set (custom configuration)'}, "
                      f"repometascore {tool_version()}")
        result.append(f"Risky score: {risky_score}%")
        result.append(f"{verbal_score} risk factor.")
        result.extend(self.__get_ignored_lines())
        result.extend(self.__get_incomplete_warning())
        return "\n".join(result)

    # Print Full Human-Readable report
    def __get_full_report(self, include_pii: bool = True) -> str:
        separator = '=' * 40
        result = [f"Results of scanning https://github.com/{self.repo_author}/{self.repo_name}:"]
        for contributor in self.risky_contributors_list:
            result.append("That contributor triggered rules:")
            for triggeredRule in contributor.triggered_rules:
                result.append(triggeredRule.get_print(include_pii=include_pii))
            risky_dict = contributor.get_json(include_pii=include_pii)
            risky_dict.pop('triggered_rules', None)
            result.append(json.dumps(risky_dict, indent=4))
            result.append(separator)
        result.append(self.__get_short_report())
        return "\n".join(result)

    def __get_very_short_json(self) -> Dict:
        risky_score, verbal_score = self.__get_score()
        result = {
            'repository': f"https://github.com/{self.repo_author}/{self.repo_name}",
            'risky_score': risky_score,
            'verbal_score': verbal_score,
            'stats_unavailable': self.stats_unavailable,
            'maintenance_flags': self.maintenance_flags(),
            'unknown_share': self.unknown_share(),
            'rules_version': self.rules_version,
            'tool_version': tool_version(),
            'ignored': self.ignored,
            'errors': self.get_errors(),
        }
        return result

    def __get_short_json(self, include_pii: bool = True) -> Dict:
        risky_score, verbal_score = self.__get_score()
        result = self.__dict__.copy()
        result['repository'] = f"https://github.com/{self.repo_author}/{self.repo_name}"
        result['risky_score'] = risky_score
        result['verbal_score'] = verbal_score
        result['errors'] = self.get_errors()
        result['score_breakdown'] = self.get_score_breakdown()
        result['rules_summary'] = self.get_rules_summary()
        result['social_exposure'] = self.get_social_summary()
        result['infrastructure'] = self.get_category_summary('infra')
        result['sanctions'] = self.get_category_summary('sanctions')
        result['unknown_share'] = self.unknown_share()
        result.pop('unknown_commits', None)   # weighted when recency weights are on; the share is what counts
        result.pop('risky_contributors_list', None)
        result.pop('contributors_list', None)
        result.pop('risky_author', None)
        result.pop('history', None)
        result.pop('recent_commits', None)
        result.pop('last_commit_time', None)
        result.pop('first_commit_time', None)
        # profile data appears from -vv up (README, Data handling): -v reports the owner's rules only
        result['owner_profile'] = self.get_owner_json(include_pii=False)

        return result

    def __get_risky_json(self, include_pii: bool = True) -> Dict:
        risky_score, verbal_score = self.__get_score()
        result = self.__dict__.copy()
        result['repository'] = f"https://github.com/{self.repo_author}/{self.repo_name}"
        result['risky_score'] = risky_score
        result['verbal_score'] = verbal_score
        result['errors'] = self.get_errors()
        result['score_breakdown'] = self.get_score_breakdown()
        result['rules_summary'] = self.get_rules_summary()
        result['social_exposure'] = self.get_social_summary()
        result['infrastructure'] = self.get_category_summary('infra')
        result['sanctions'] = self.get_category_summary('sanctions')
        result['unknown_share'] = self.unknown_share()
        result.pop('unknown_commits', None)   # weighted when recency weights are on; the share is what counts
        result.pop('contributors_list', None)
        result.pop('risky_author', None)
        result.pop('history', None)
        result.pop('recent_commits', None)
        result.pop('last_commit_time', None)
        result.pop('first_commit_time', None)
        result['owner_profile'] = self.get_owner_json(include_pii)

        risky_contributors_list = []
        for contributor in self.risky_contributors_list:
            risky_contributors_list.append(contributor.get_json(include_pii=include_pii))
        result['risky_contributors_list'] = risky_contributors_list

        return result

    def get_json(self, include_pii: bool = True) -> Dict:
        risky_score, verbal_score = self.__get_score()
        result = self.__dict__.copy()
        result['repository'] = f"https://github.com/{self.repo_author}/{self.repo_name}"
        result['risky_score'] = risky_score
        result['verbal_score'] = verbal_score
        result['errors'] = self.get_errors()
        result['score_breakdown'] = self.get_score_breakdown()
        result['rules_summary'] = self.get_rules_summary()
        result['social_exposure'] = self.get_social_summary()
        result['infrastructure'] = self.get_category_summary('infra')
        result['sanctions'] = self.get_category_summary('sanctions')
        result['unknown_share'] = self.unknown_share()
        result.pop('unknown_commits', None)   # weighted when recency weights are on; the share is what counts
        result.pop('risky_contributors_list', None)
        result.pop('risky_author', None)
        result.pop('history', None)
        result.pop('recent_commits', None)
        result.pop('last_commit_time', None)
        result.pop('first_commit_time', None)
        result['owner_profile'] = self.get_owner_json(include_pii)

        contributors_list = []
        for contributor in self.contributors_list:
            contributors_list.append(contributor.get_json(include_pii=include_pii))
        result['contributors_list'] = contributors_list

        return result
