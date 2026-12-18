import asyncio
import json
import sys
import time
from typing import List, Dict, Tuple, Iterable, Optional, Union
from urllib.parse import urlparse

from .constants import RULES_CHECK_MODE
from .contributor import Contributor
from .domains import domain_matches, email_domain, find_links, normalize_domain, url_host
from .git_history import constant_utc_plus_3, load_history, winter_offsets
from .infrastructure import own_domains
from . import maintenance
from .sanctions import Sanctions
from .language import is_russian, russian_share
from .text import normalize_text, word_phrase
from .request_manager import RequestManager
from .risky_repo import Repo
from .triggered_rule import TriggeredRule


GITHUB_HOSTS = ('github.com', 'www.github.com')


# Accepted forms (an optional ".git", trailing slash or extra path such as /tree/main is ignored):
#   https://github.com/owner/name   http://www.github.com/owner/name   github.com/owner/name
#   git@github.com:owner/name.git   ssh://git@github.com/owner/name.git   owner/name
def parse_repo_url(repo_url: str) -> Tuple[str, str]:
    url = str(repo_url).strip()
    if url.startswith('git@'):
        # scp-like ssh syntax: git@github.com:owner/name.git
        url = 'ssh://' + url.replace(':', '/', 1)
    elif '://' not in url:
        # "github.com/owner/name" or the short "owner/name"
        url = 'https://' + url if '.' in url.split('/')[0] else 'https://github.com/' + url
    parsed = urlparse(url)
    parts = [part for part in parsed.path.split('/') if part]
    if (parsed.hostname or '') not in GITHUB_HOSTS or len(parts) < 2:
        raise ValueError(f"Not a GitHub repository URL: {repo_url}")
    owner, name = parts[0], parts[1]
    if name.endswith('.git'):
        name = name[:-len('.git')]
    return owner, name


def get_repo_name(repo_url) -> str:
    return parse_repo_url(repo_url)[1]


def get_repo_author(repo_url) -> str:
    return parse_repo_url(repo_url)[0]


class FailedScan:
    """Result for a repository that could not be scanned; output-compatible with Repo."""

    def __init__(self, repo_url: str, exception: Exception):
        self.repo_url = repo_url
        message = str(exception).strip().splitlines()[0] if str(exception).strip() else ''
        self.error = f"{type(exception).__name__}: {message}".rstrip(': ')

    def get_verbose_output(self, verbose_level: int = 0, output_type: str = "human", include_pii: bool = True):
        if output_type.lower() == "json":
            return {'repository': self.repo_url, 'error': self.error}
        return f"Failed to scan {self.repo_url}: {self.error}"


def _spans(needle: str, haystack: str) -> List[Tuple[int, int]]:
    """All (start, end) positions of needle in haystack, overlapping ones included."""
    spans = []
    start = haystack.find(needle)
    while start != -1:
        spans.append((start, start + len(needle)))
        start = haystack.find(needle, start + 1)
    return spans


def _drop_overlapped(matches: List[Tuple[Dict, str, List[Tuple[int, int]]]]) -> List[Tuple[Dict, str]]:
    """Keep the longest match per span: 'petersburg' is dropped when every place it matched
    is inside a match of 'saint petersburg'. matches: (rule, trigger, spans) in one string."""
    result = []
    for rule, trigger, spans in matches:
        covered = all(
            any(o_start <= start and end <= o_end and (o_end - o_start) > (end - start)
                for _, _, other_spans in matches for o_start, o_end in other_spans)
            for start, end in spans
        )
        if not covered:
            result.append((rule, trigger))
    return result


def drop_task(task: Optional[asyncio.Future]):
    """Cancel a task nobody will await, or retrieve its exception, so asyncio does not log
    'Task exception was never retrieved' and no requests run after the scan ends."""
    if task is None:
        return
    if not task.done():
        task.cancel()
    elif not task.cancelled():
        task.exception()


class RepoMetaScore:
    repo_list: List[Repo]
    request_manager: RequestManager
    verbose: int
    config: Dict

    def __init__(self, config, git_tokens=None, verbose: int = 0, twitter_enabled: bool = None,
                 http_cache_path: str = None, social_lookups: bool = None, infra_lookups: bool = None,
                 clone_history: bool = None):
        self.__load_config(config)
        if isinstance(git_tokens, List):
            self.config['git_tokens'] = git_tokens
        if twitter_enabled is not None:
            self.config['twitter_enabled'] = twitter_enabled
        if http_cache_path:
            self.config['http_cache_path'] = http_cache_path
        if social_lookups is not None:
            self.config['social_lookups'] = social_lookups
        if infra_lookups is not None:
            self.config['infra_lookups'] = infra_lookups
        if clone_history is not None:
            self.config['clone_history'] = clone_history
        self.request_manager = RequestManager(self.config, verbose=verbose)
        # offline snapshot given by the user; no snapshot is bundled, so the check is off without one
        snapshot = self.config.get('sanctions_snapshot')
        self.sanctions = Sanctions(snapshot) if snapshot else None
        self.repo_list = []
        self.verbose = verbose
        return

    # load config via config file
    # if file not found or was not provided
    # raise an Exception
    def __load_config(self, config_file):
        if not config_file:
            raise Exception("No config file has been provided!")
        try:
            with open(config_file) as file:
                self.config = json.load(file)
        except FileNotFoundError as error:
            raise Exception("Wrong config file has been provided!") from error

    async def scan_repo(self, repo_url) -> Tuple[bool, Repo]:
        if not await self.request_manager.initialize_tokens():
            return False, None
        if not repo_url:
            raise Exception("No repository URL has been provided!")
        repo_author, repo_name = parse_repo_url(repo_url)
        repo_scan = Repo(repo_author, repo_name, self.config)
        self.repo_list.append(repo_scan)

        self.print(f"Starting to scan '{repo_scan.repo_author}/{repo_scan.repo_name}' repository")
        if self.config.get('clone_history'):
            # runs while the contributors are fetched
            repo_scan.history = asyncio.ensure_future(load_history(repo_author, repo_name))
        maintenance_requests = asyncio.ensure_future(self.__read_maintenance(repo_author, repo_name))
        try:
            await repo_scan.get_contributors_list(self.request_manager)
        except BaseException:
            # the scan fails: stop the requests started for it
            drop_task(maintenance_requests)
            raise
        self.__summarize_maintenance(repo_scan, await maintenance_requests)
        await self.__check_and_fill_repo_contributor_wrap(repo_scan)
        await self.__check_owner(repo_scan)
        repo_scan.update_risky_list()
        self.print(f"End of scanning '{repo_scan.repo_author}/{repo_scan.repo_name}' repository")
        return True, repo_scan

    # Returns one (True, Repo) or (False, FailedScan) per URL, in input order.
    async def scan_repos(self, repo_url_list: Iterable[str]) -> List[Tuple[bool, Union[Repo, FailedScan]]]:
        if not await self.request_manager.initialize_tokens():
            return []

        repo_url_list = list(repo_url_list)
        tasks = []
        for repo_url in repo_url_list:
            tasks.append(asyncio.ensure_future(self.scan_repo(repo_url)))
        results = list(await asyncio.gather(*tasks, return_exceptions=True))
        output = []
        for repo_url, result in zip(repo_url_list, results):
            if isinstance(result, Exception):
                self.print(f"Error while scanning {repo_url}: {result}", verbose_level=4)
                output.append((False, FailedScan(repo_url, result)))
            else:
                output.append(result)
        return output

    async def __check_and_fill_repo_contributor_wrap(self, repo_scan: Repo) -> List[Contributor]:
        tasks = []
        user_contributors = []
        for contributor in repo_scan.contributors_list:
            if contributor.url and isinstance(contributor.url, str):
                user_contributors.append(contributor)
        if self.config.get('graphql_batch', True) and user_contributors:
            try:
                await self.request_manager.github_api.prefetch_profiles([c.login for c in user_contributors])
            except Exception as exception:
                # not fatal: every profile is then fetched over REST
                self.print(f"GraphQL prefetch failed, using REST: {exception}", verbose_level=4)
        for contributor in user_contributors:
            tasks.append(asyncio.ensure_future(self.__check_and_fill_contributor(repo_scan, contributor)))
        contributors = list(await asyncio.gather(*tasks))
        return contributors

    # The owner (a user or an organization) decides what gets merged and released, but
    # an organization never shows up as a contributor. When the owner is not among the
    # contributors, its profile alone is run through the same rules.
    async def __check_owner(self, repo_scan: Repo):
        owner = repo_scan.repo_author
        if any(c.login.lower() == owner.lower() for c in repo_scan.contributors_list):
            return
        profile = Contributor({'login': owner, 'url': f"https://api.github.com/users/{owner}"})
        try:
            info = await self.request_manager.github_api.get_user_profile_info(profile.url)
        except Exception as exception:
            repo_scan.add_error('owner', exception)
            return
        profile.add_value(info)
        if isinstance(info, dict) and info.get('type') == 'Organization':
            # an organization's login and name are the company itself ('avito-tech', '2GIS'),
            # matched by whole words like a company named in a bio
            for field in self.config['fields']:
                if field['name'].lower() == 'company':
                    seen = set()
                    for value in sorted({profile.login, *profile.names} - {''}):
                        for rule in await self.__check_company_rules(value, field, RULES_CHECK_MODE.FULL_PHRASE):
                            # the login and the name often hold the same company: report it once
                            if (rule.rule_id, rule.trigger) not in seen:
                                seen.add((rule.rule_id, rule.trigger))
                                profile.add_triggered_rule(rule)
        repo_scan.owner_profile = await self.__check_contributor(profile)

    # Offsets of all the contributor's commits, matched by the emails seen in the API data.
    async def __attach_history(self, repo_scan: Repo, contributor: Contributor):
        if not repo_scan.history:
            return
        try:
            history = await asyncio.shield(repo_scan.history)
        except Exception as exception:
            if not any(error.startswith('history:') for error in repo_scan.errors):
                repo_scan.add_error('history', exception)
            return
        # 'Ivan@Example.com' and 'ivan@example.com' are one history key: add its commits once
        for email in sorted({email.strip().lower() for email in contributor.emails}):
            contributor.commit_offsets.extend(history.get(email, []))

    # Bus factor, activity and archive state, from the contributor statistics already read
    # and the repository info and releases; a failed request leaves the summary out.
    async def __read_maintenance(self, repo_author, repo_name):
        github_api = self.request_manager.github_api
        try:
            info, releases = await asyncio.gather(
                github_api.get_repo_info(repo_author, repo_name),
                github_api.get_repo_releases(repo_author, repo_name),
            )
            owner = info.get('owner') if isinstance(info.get('owner'), dict) else {}
            owner_created_at = None
            if owner.get('login'):
                # cached for the run: the owner check reads the same profile
                profile = await github_api.get_user_profile_info(github_api.user_api_url(owner['login']))
                owner_created_at = profile.get('created_at') if isinstance(profile, dict) else None
            return info, releases, f"{repo_author}/{repo_name}", owner_created_at
        except Exception as exception:
            # returned, not raised: the task may finish after a scan that failed for another reason
            return exception

    @staticmethod
    def __summarize_maintenance(repo_scan: Repo, result):
        if isinstance(result, Exception):
            repo_scan.add_error('maintenance', result)
            return
        info, releases, requested, owner_created_at = result
        repo_scan.maintenance = maintenance.summarize(
            info, releases, repo_scan.recent_commits, repo_scan.last_commit_time, time.time(),
            requested=requested, owner_created_at=owner_created_at,
            first_commit_time=repo_scan.first_commit_time,
        )

    async def __check_and_fill_contributor(self, repo_scan: Repo, contributor: Contributor):
        try:
            contributor = await contributor.fill_with_info(
                repo_scan.repo_author, repo_scan.repo_name, self.request_manager
            )
        except Exception as exception:
            # keep scanning the other contributors; rules still run on the partial data
            contributor.add_error('contributor', exception)
        await self.__attach_history(repo_scan, contributor)
        contributor = await self.__check_contributor(contributor)
        return contributor

    # Links to platforms listed in a 'social' field are collected from the blog and bio.
    # A blog that is such a link is a social account, not the person's own site, so the
    # blog rules (e.g. zone 'ru' for ok.ru) do not see it.
    def __collect_social_links(self, contributor: Contributor):
        domains = [trigger for field in self.config['fields'] if field['name'].lower() == 'social'
                   for rule in field['rules'] for trigger in rule['triggers']]
        if not domains:
            return
        if any(domain_matches(url_host(contributor.blog), domain) for domain in domains):
            contributor.add_social_link(contributor.blog, 'profile')
            contributor.blog = ""
        for bio in contributor.bio:
            for link in find_links(bio):
                if any(domain_matches(url_host(link), domain) for domain in domains):
                    contributor.add_social_link(link, 'profile')

    async def __collect_infrastructure(self, contributor: Contributor):
        infrastructure = self.request_manager.infrastructure
        if not infrastructure:
            return
        domains = own_domains({email_domain(email) for email in contributor.emails}, url_host(contributor.blog))
        try:
            results = await asyncio.gather(*(infrastructure.describe(domain) for domain in domains))
        except Exception as exception:
            contributor.add_error('infrastructure', exception)
            return
        contributor.infrastructure = dict(zip(domains, results))

    # 'msk' names the pattern: most winter commits at +03:00 (see git_history)
    @staticmethod
    def __check_timezone(contributor: Contributor, field: Dict) -> List[TriggeredRule]:
        if not constant_utc_plus_3(contributor.commit_offsets):
            return []
        at_plus_3, winter = winter_offsets(contributor.commit_offsets)
        triggered = []
        for rule in field['rules']:
            if 'msk' in rule['triggers']:
                rule_hit = TriggeredRule(field_name=field['name'], type_verbal=rule['type'], trigger='msk',
                                         value=f"+03:00 in winter ({at_plus_3} of {winter} winter commits)",
                                         risk_value=rule['risk_value'], rule_id=rule.get('id'))
                rule_hit.sources = ['history']
                triggered.append(rule_hit)
        return triggered

    # MX and NS hosts are matched as domains, ASN countries as country codes.
    # One row per domain, rule and trigger: a domain with two MX and four NS hosts at the
    # same provider is one finding, its value lists the hosts.
    @staticmethod
    def __check_infrastructure(contributor: Contributor, field: Dict) -> List[TriggeredRule]:
        triggered = []
        for domain, info in sorted(contributor.infrastructure.items()):
            found = {}  # (rule index, trigger) -> list of "MX host" / "AS123 (host)"
            for record in ('mx', 'ns'):
                for host in info.get(record, []):
                    for index, rule in enumerate(field['rules']):
                        if rule.get('match') != 'domain':
                            continue
                        for trigger in rule['triggers']:
                            if domain_matches(host, trigger):
                                found.setdefault((index, trigger), []).append(f"{record.upper()} {host}")
            for asn, country, host in info.get('asn', []):
                for index, rule in enumerate(field['rules']):
                    if rule.get('match') == 'country' and country.upper() in {t.upper() for t in rule['triggers']}:
                        found.setdefault((index, country.upper()), []).append(f"{asn} {country} ({host})")
            for (index, trigger), hosts in found.items():
                rule = field['rules'][index]
                triggered.append(TriggeredRule(
                    field_name=field['name'], type_verbal=rule['type'], trigger=trigger,
                    value=f"{domain}: {', '.join(dict.fromkeys(hosts))}", risk_value=rule['risk_value'],
                    rule_id=rule.get('id')))
        for rule in triggered:
            rule.category = field.get('category', 'infra')
            rule.sources = ['infrastructure']
        return triggered

    # Domains the contributor uses (email, blog, social links, MX/NS hosts) that belong to a
    # sanctioned organization in force; reported apart, with the legal basis and dates.
    def __check_sanctions(self, contributor: Contributor) -> List[TriggeredRule]:
        if not self.sanctions:
            return []
        hosts = {email_domain(email): 'email' for email in contributor.emails}
        hosts.update({url_host(link): 'social link' for link in contributor.social_links})
        if contributor.blog:
            hosts[url_host(contributor.blog)] = 'blog'
        for domain, info in contributor.infrastructure.items():
            for record in ('mx', 'ns'):
                hosts.update({host: f"{record.upper()} of {domain}" for host in info.get(record, [])})
        triggered = []
        for host, where in sorted(hosts.items()):
            for entity in self.sanctions.match(host):
                rule = TriggeredRule(field_name='sanctions', type_verbal='Sanctions', trigger=entity['name'],
                                     value=f"{host} ({where}) -> {Sanctions.describe(entity)}", risk_value=0,
                                     rule_id='sanctions.ua_nsdc')
                rule.category = 'sanctions'
                rule.sources = ['sanctions snapshot']
                triggered.append(rule)
        return triggered

    async def __check_contributor(self, contributor):
        self.__collect_social_links(contributor)
        await self.__collect_infrastructure(contributor)
        contributor.add_triggered_rules(self.__check_sanctions(contributor))
        for field in self.config['fields']:
            if field['name'].lower() == 'login':
                await self.__check_contributor_login(contributor, field, RULES_CHECK_MODE.SUB_STR)
            elif field['name'].lower() == 'location':
                await self.__check_contributor_location(contributor, field, RULES_CHECK_MODE.FULL_PHRASE)
            elif field['name'].lower() == 'emails':
                await self.__check_contributor_emails(contributor, field, RULES_CHECK_MODE.SUB_STR)
            elif field['name'].lower() == 'twitter_username':
                await self.__check_contributor_twitter_username(contributor, field, RULES_CHECK_MODE.SUB_STR)
            elif field['name'].lower() == 'names':
                await self.__check_contributor_names(contributor, field, RULES_CHECK_MODE.SUB_STR)
            elif field['name'].lower() == 'company':
                await self.__check_contributor_company(contributor, field, RULES_CHECK_MODE.SUB_STR)
                # sometimes, people leave their company names in bio field
                # we need to check it as full phrase, in order to avoid false positives
                # because some companies have names similar as english words
                # company: ast <=> word: enthusiast
                await self.__check_contributor_bio(contributor, field, RULES_CHECK_MODE.FULL_PHRASE)
            elif field['name'].lower() == 'blog':
                await self.__check_contributor_blog(contributor, field, RULES_CHECK_MODE.SUB_STR)
            elif field['name'].lower() == 'bio':
                await self.__check_contributor_bio(contributor, field, RULES_CHECK_MODE.SUB_STR)
            elif field['name'].lower() == 'russian_text':
                contributor.add_triggered_rules(self.__check_russian_text(contributor, field))
            elif field['name'].lower() == 'timezone':
                contributor.add_triggered_rules(self.__check_timezone(contributor, field))
            elif field['name'].lower() == 'infrastructure':
                contributor.add_triggered_rules(self.__check_infrastructure(contributor, field))
            elif field['name'].lower() == 'social':
                rules = []
                for link in sorted(contributor.social_links):
                    rules.extend(self.__check_field_rules_domain(url_host(link), link, field))
                for rule in rules:
                    rule.category = field.get('category', 'social')
                contributor.add_triggered_rules(rules)
        for triggered_rule in contributor.triggered_rules:
            if not triggered_rule.sources:
                triggered_rule.sources = contributor.sources_of(triggered_rule.value)
        # score once, with the caps from the config
        contributor.update_risk_rating(
            weak_cap=self.config.get('weak_risk_cap', 0.5),
            field_cap=self.config.get('field_risk_cap', 1.0),
        )
        return contributor

    async def __check_contributor_login(
            self, contributor: Contributor, field: Dict, mode: RULES_CHECK_MODE = RULES_CHECK_MODE.SUB_STR
    ):
        trig_rule_list: List[TriggeredRule] = []
        login = contributor.login
        trig_rule_list.extend(await self.__check_login_rules(login, field, mode))
        contributor.add_triggered_rules(trig_rule_list)

    async def __check_contributor_location(
            self, contributor: Contributor, field: Dict, mode: RULES_CHECK_MODE = RULES_CHECK_MODE.FULL_PHRASE
    ):
        trig_rule_list: List[TriggeredRule] = []
        locations = contributor.location
        trig_rule_list.extend(await self.__check_location_rules(locations, field, mode))
        contributor.add_triggered_rules(trig_rule_list)

    async def __check_contributor_emails(
            self, contributor: Contributor, field: Dict, mode: RULES_CHECK_MODE = RULES_CHECK_MODE.SUB_STR
    ):
        trig_rule_list: List[TriggeredRule] = []
        emails = contributor.emails
        trig_rule_list.extend(await self.__check_emails_rules(emails, field, mode))
        contributor.add_triggered_rules(trig_rule_list)

    async def __check_contributor_twitter_username(
            self, contributor: Contributor, field: Dict, mode: RULES_CHECK_MODE = RULES_CHECK_MODE.SUB_STR
    ):
        trig_rule_list: List[TriggeredRule] = []
        twitter_username = contributor.twitter_username
        trig_rule_list.extend(await self.__check_twitter_username_rules(twitter_username, field, mode))
        contributor.add_triggered_rules(trig_rule_list)

    async def __check_contributor_names(
            self, contributor: Contributor, field: Dict, mode: RULES_CHECK_MODE = RULES_CHECK_MODE.SUB_STR
    ):
        trig_rule_list: List[TriggeredRule] = []
        names = contributor.names
        trig_rule_list.extend(await self.__check_names_rules(names, field, mode))
        contributor.add_triggered_rules(trig_rule_list)

    async def __check_contributor_company(
            self, contributor: Contributor, field: Dict, mode: RULES_CHECK_MODE = RULES_CHECK_MODE.SUB_STR
    ):
        trig_rule_list: List[TriggeredRule] = []
        company = contributor.company
        trig_rule_list.extend(await self.__check_company_rules(company, field, mode))
        contributor.add_triggered_rules(trig_rule_list)

    async def __check_contributor_blog(
            self, contributor: Contributor, field: Dict, mode: RULES_CHECK_MODE = RULES_CHECK_MODE.SUB_STR
    ):
        trig_rule_list: List[TriggeredRule] = []
        blog = contributor.blog
        trig_rule_list.extend(await self.__check_blog_rules(blog, field, mode))
        contributor.add_triggered_rules(trig_rule_list)

    async def __check_contributor_bio(
            self, contributor: Contributor, field: Dict, mode: RULES_CHECK_MODE = RULES_CHECK_MODE.SUB_STR
    ):
        trig_rule_list: List[TriggeredRule] = []
        bio = contributor.bio
        trig_rule_list.extend(await self.__check_bio_rules(bio, field, mode))
        contributor.add_triggered_rules(trig_rule_list)

    # Use default substring search
    async def __check_login_rules(self, login, login_rules, mode: RULES_CHECK_MODE) -> List[TriggeredRule]:
        if mode == mode.SUB_STR:
            handler = self.__check_field_rules_substr
        elif mode == mode.FULL_PHRASE:
            handler = self.__check_field_rules_full_phrase
        else:
            raise Exception("No rules check mode was provided!")
        return await handler(login.lower(), login_rules)

    # Only will trigger on same location name
    # Location names are being checked with extra spaces
    async def __check_location_rules(self, locations, location_rules, mode: RULES_CHECK_MODE) -> List[TriggeredRule]:
        trig_rule_list: List[TriggeredRule] = []
        if mode == mode.SUB_STR:
            handler = self.__check_field_rules_substr
        elif mode == mode.FULL_PHRASE:
            handler = self.__check_field_rules_full_phrase
        else:
            raise Exception("No rules check mode was provided!")
        for location in locations:
            trig_rule_list.extend(await handler(location.lower(), location_rules))
        return trig_rule_list

    # Use default substring search
    async def __check_emails_rules(self, emails, email_rules, mode: RULES_CHECK_MODE) -> List[TriggeredRule]:
        triggered_rules: List[TriggeredRule] = []
        if mode == mode.SUB_STR:
            handler = self.__check_field_rules_substr
        elif mode == mode.FULL_PHRASE:
            handler = self.__check_field_rules_full_phrase
        else:
            raise Exception("No rules check mode was provided!")
        for email in emails:
            # rules look at the domain only: the local part is a person's name or nickname,
            # 'alice.ross@gmail.com' must not match '.ros'
            domain = email_domain(email)
            if domain:
                triggered_rules.extend(await handler(domain, email_rules))
                triggered_rules.extend(self.__check_field_rules_domain(domain, email, email_rules))
        return triggered_rules

    # Use default substring search
    async def __check_twitter_username_rules(
            self, twitter_usernames, twitter_username_rules, mode: RULES_CHECK_MODE
    ) -> List[TriggeredRule]:
        triggered_rules: List[TriggeredRule] = []
        if mode == mode.SUB_STR:
            handler = self.__check_field_rules_substr
        elif mode == mode.FULL_PHRASE:
            handler = self.__check_field_rules_full_phrase
        else:
            raise Exception("No rules check mode was provided!")
        for twitter_username in twitter_usernames:
            triggered_rules.extend(await handler(twitter_username.lower(), twitter_username_rules))
        return triggered_rules

    # Use default substring search
    async def __check_names_rules(self, names, names_rules, mode: RULES_CHECK_MODE) -> List[TriggeredRule]:
        triggered_rules: List[TriggeredRule] = []
        if mode == mode.SUB_STR:
            handler = self.__check_field_rules_substr
        elif mode == mode.FULL_PHRASE:
            handler = self.__check_field_rules_full_phrase
        else:
            raise Exception("No rules check mode was provided!")
        for name in names:
            triggered_rules.extend(await handler(name.lower(), names_rules))
        return triggered_rules

    # Use default substring search
    async def __check_company_rules(self, company, company_rules, mode: RULES_CHECK_MODE) -> List[TriggeredRule]:
        if mode == mode.SUB_STR:
            handler = self.__check_field_rules_substr
        elif mode == mode.FULL_PHRASE:
            handler = self.__check_field_rules_full_phrase
        else:
            raise Exception("No rules check mode was provided!")
        return await handler(company.lower(), company_rules)

    # Use default substring search
    async def __check_blog_rules(self, blog, blog_rules, mode: RULES_CHECK_MODE) -> List[TriggeredRule]:
        if mode == mode.SUB_STR:
            handler = self.__check_field_rules_substr
        elif mode == mode.FULL_PHRASE:
            handler = self.__check_field_rules_full_phrase
        else:
            raise Exception("No rules check mode was provided!")
        triggered_rules = await handler(blog.lower(), blog_rules)
        triggered_rules.extend(self.__check_field_rules_domain(url_host(blog), blog, blog_rules))
        return triggered_rules

    # Use default substring search
    async def __check_bio_rules(self, bio, bio_rules, mode: RULES_CHECK_MODE) -> List[TriggeredRule]:
        triggered_rules: List[TriggeredRule] = []
        if mode == mode.SUB_STR:
            handler = self.__check_field_rules_substr
        elif mode == mode.FULL_PHRASE:
            handler = self.__check_field_rules_full_phrase
        else:
            raise Exception("No rules check mode was provided!")
        for biography in bio:
            triggered_rules.extend(await handler(biography.lower(), bio_rules))
        return triggered_rules

    # Whole-word matching: the trigger's words must appear in the value as consecutive words.
    # Punctuation, hyphens and line breaks separate words ('Saint-Petersburg' matches
    # 'saint petersburg', 'Engineer\nMoscow' matches 'moscow'), and 'rus' does not match 'Rust'.
    # Triggers padded with spaces (' ru ') are word-boundary patterns for substring rules
    # and are skipped here.
    async def __check_field_rules_full_phrase(self, value, field) -> List[TriggeredRule]:
        value_phrase = word_phrase(value)
        matches = []
        if value_phrase:
            for rule in field['rules']:
                if rule.get('match') == 'domain':
                    continue
                for trigger in rule['triggers']:
                    if trigger != trigger.strip():
                        continue
                    trigger_phrase = word_phrase(trigger)
                    if trigger_phrase:
                        spans = _spans(trigger_phrase, value_phrase)
                        if spans:
                            matches.append((rule, trigger, spans))
        return [self.__triggered(field, rule, trigger, value) for rule, trigger in _drop_overlapped(matches)]

    # Substring matching; rules with "match": "word" are matched by whole words instead.
    async def __check_field_rules_substr(self, value, field) -> List[TriggeredRule]:
        value_normalized = normalize_text(value)
        value_phrase = word_phrase(value)
        # word and substring matches are positions in different strings: dedupe each on its own
        word_matches, text_matches = [], []
        for rule in field['rules']:
            if rule.get('match') == 'domain':
                continue
            by_word = rule.get('match') == 'word'
            for trigger in rule['triggers']:
                if by_word:
                    trigger_phrase = word_phrase(trigger)
                    spans = _spans(trigger_phrase, value_phrase) if trigger_phrase else []
                    if spans:
                        word_matches.append((rule, trigger, spans))
                else:
                    spans = _spans(normalize_text(trigger), value_normalized)
                    if spans:
                        text_matches.append((rule, trigger, spans))
        kept_text = _drop_overlapped(text_matches)
        # a whole-word trigger inside a longer substring match ('major' in 'major group') is
        # dropped too: compare them as words, where both have positions in the same string
        text_as_words = [(rule, trigger, _spans(word_phrase(trigger), value_phrase))
                         for rule, trigger in kept_text if word_phrase(trigger)]
        kept_words = [(rule, trigger) for rule, trigger in _drop_overlapped(word_matches + text_as_words)
                      if rule.get('match') == 'word']
        return [self.__triggered(field, rule, trigger, value) for rule, trigger in kept_text + kept_words]

    # Russian-language text. The triggers of a russian_text rule name the sources to look at:
    # 'commits' (commit messages) and 'bio'. Commits count when at least MIN_RUSSIAN_COMMITS
    # messages and MIN_RUSSIAN_SHARE of all messages are Russian, so a quoted message or a
    # pasted log does not trigger the rule. One language counts once: at most one hit per field.
    MIN_RUSSIAN_COMMITS = 2
    MIN_RUSSIAN_SHARE = 0.1

    def __check_russian_text(self, contributor, field) -> List[TriggeredRule]:
        for rule in field['rules']:
            for source in rule['triggers']:
                if source == 'commits':
                    russian, total = russian_share(contributor.commit_messages)
                    if russian >= self.MIN_RUSSIAN_COMMITS and russian >= self.MIN_RUSSIAN_SHARE * total:
                        triggered = self.__triggered(field, rule, source, f"{russian} of {total} commit messages")
                        triggered.sources = ['commits']
                        return [triggered]
                elif source == 'bio':
                    for bio in contributor.bio:
                        if is_russian(bio):
                            return [self.__triggered(field, rule, source, bio)]
        return []

    @staticmethod
    def __triggered(field, rule, trigger, value) -> TriggeredRule:
        return TriggeredRule(
            field_name=field['name'],
            type_verbal=rule['type'],
            trigger=trigger,
            value=value,
            risk_value=rule['risk_value'],
            rule_id=rule.get('id')
        )

    # Rules with "match": "domain" list domains and zones ('ru', 'yandex.ru', 'рф'); a trigger
    # matches the domain itself and its subdomains, whole labels only, punycode or not.
    # Used for email domains and blog hosts; other fields have no domain to compare.
    @staticmethod
    def __check_field_rules_domain(host, value, field) -> List[TriggeredRule]:
        trig_rule_list: List[TriggeredRule] = []
        if not host:
            return trig_rule_list
        for rule in field['rules']:
            if rule.get('match') != 'domain':
                continue
            for trigger in rule['triggers']:
                if domain_matches(host, trigger):
                    trig_rule_list.append(TriggeredRule(
                        field_name=field['name'],
                        type_verbal=rule['type'],
                        trigger=trigger,
                        value=value,
                        risk_value=rule['risk_value'],
                        rule_id=rule.get('id')
                    ))
        # keep the most specific match: 'yandex.ru' covers the zone 'ru'
        names = [normalize_domain(t.trigger) for t in trig_rule_list]
        return [t for t, name in zip(trig_rule_list, names)
                if not any(other != name and other.endswith('.' + name) for other in names)]

    def print(self, *args, verbose_level: int = 1, **kwargs):
        if self.verbose >= verbose_level:
            # diagnostics go to stderr, stdout is kept for the report
            print(*args, file=sys.stderr, **kwargs)

    async def close(self):
        await self.request_manager.close_session()
