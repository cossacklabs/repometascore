import asyncio
from typing import List, Dict, Set, Tuple
from urllib.parse import urlparse

from .domain_info import DomainInfo
from .github_api import GithubAPI
from .request_manager import RequestManager
from .text import normalize_text
from .triggered_rule import TriggeredRule
from .twitter_api import TwitterAPI


class Contributor:
    # main contributor arguments
    login: str
    url: str

    # details about commits in repo
    commits: int
    additions: int
    deletions: int
    delta: int

    # detailed info from profile
    location: Set[str]
    emails: Set[str]
    twitter_username: Set[str]
    # messages of the contributor's commits in the scanned repository (not shown in the output)
    commit_messages: List[str]
    names: Set[str]
    company: str
    blog: str
    bio: Set[str]

    # risk rating
    # 0 - clear
    # n - risky
    risk_rating: float

    # List of instances TriggeredRule
    # Why rule has been triggered
    triggered_rules: List[TriggeredRule]

    # Data sources that failed for this contributor, as "source: error" strings.
    # Rules are still applied to the data that was collected.
    errors: List[str]

    # ignored domains for getting domain info method
    __ignored_domains: Tuple = (
        'about.me', 'linkedin.com', 'twitter.com', 'x.com', 'github.com', 'github.io', 'facebook.com'
    )
    TWITTER_HOSTS: Tuple = ('twitter.com', 'mobile.twitter.com', 'x.com')

    def __init__(self, input_dict=None):
        self.login = str()
        self.url = str()
        self.commits = int()
        self.additions = int()
        self.deletions = int()
        self.delta = int()
        self.location = set()
        self.emails = set()
        self.twitter_username = set()
        self.commit_messages = []
        self.names = set()
        self.company = str()
        self.blog = str()
        self.bio = set()
        self.risk_rating = float()
        self.triggered_rules = []
        self.errors = []
        if input_dict:
            self.add_value(input_dict)
        return

    # Get some dict with values
    # If found interesting values
    # We would add them and rewrite
    # Old object values
    def add_value(self, input_dict: Dict):
        # Check whether we have dict as input
        if not isinstance(input_dict, Dict):
            return

        commit_messages = input_dict.get('commit_messages')
        if isinstance(commit_messages, list):
            self.commit_messages.extend(m for m in commit_messages if isinstance(m, str))

        login = input_dict.get('login')
        if isinstance(login, str):
            self.login = login

        url = input_dict.get('url')
        if isinstance(url, str):
            self.url = url

        commits = input_dict.get('commits')
        if isinstance(commits, int):
            self.commits = commits

        commits = input_dict.get('contributions')
        if isinstance(commits, int):
            self.commits = commits

        additions = input_dict.get('additions')
        if isinstance(additions, int):
            self.additions = additions

        deletions = input_dict.get('deletions')
        if isinstance(deletions, int):
            self.deletions = deletions

        delta = input_dict.get('delta')
        if isinstance(delta, int):
            self.delta = delta

        location = input_dict.get('location')
        if isinstance(location, str):
            self.location.add(location)

        email = input_dict.get('email')
        if isinstance(email, str):
            self.emails.add(email)

        twitter_username = input_dict.get('twitter')
        if isinstance(twitter_username, str):
            self.twitter_username.add(twitter_username)

        twitter_username = input_dict.get('twitter_username')
        if isinstance(twitter_username, str):
            self.twitter_username.add(twitter_username)

        name = input_dict.get('name')
        if isinstance(name, str):
            self.names.add(name)

        company = input_dict.get('company')
        if isinstance(company, str):
            self.company = company

        blog = input_dict.get('blog')
        if isinstance(blog, str):
            self.blog = blog

        bio = input_dict.get('bio')
        if isinstance(bio, str):
            self.bio.add(bio)

        risk_rating = input_dict.get('risk_rating')
        if isinstance(risk_rating, float):
            self.risk_rating = risk_rating

        return

    # "https://x.com/user", "twitter.com/@user", old "https://twitter.com/#!/user" -> "user"
    @staticmethod
    def twitter_username_from_url(url: str) -> str:
        parsed = urlparse(url if '://' in url else '//' + url)
        # "#!" starts the URL fragment, so the username of old links is there
        parts = [part for part in (parsed.path + '/' + parsed.fragment).split('/') if part not in ('', '!', '#!')]
        return parts[0].lstrip('@') if parts else ''

    async def fill_with_info(self, repo_author, repo_name, request_manager: RequestManager):
        if not (isinstance(self.url, str) and self.url):
            return self

        try:
            await self.fill_with_profile_info(request_manager.github_api)
        except Exception as exception:
            self.add_error('profile', exception)
        blog_domain: str = request_manager.domain_info.get_domain(self.blog)
        # a Twitter profile given as the blog: take the username from it
        if blog_domain in self.TWITTER_HOSTS:
            twitter_username = self.twitter_username_from_url(self.blog)
            if twitter_username:
                self.twitter_username.add(twitter_username)
                self.blog = ""
        sources = {
            'commits': self.fill_with_commits_info(repo_author, repo_name, request_manager.github_api),
            'organizations': self.fill_with_companies_info(request_manager.github_api),
            'twitter': self.fill_with_twitter_info(request_manager.twitter_api),
            'blog': self.fill_with_blog_url_info(request_manager.domain_info),
        }
        # one failing source must not discard what the others collected
        results = await asyncio.gather(*sources.values(), return_exceptions=True)
        for source, result in zip(sources, results):
            if isinstance(result, Exception):
                self.add_error(source, result)
        return self

    def add_error(self, source: str, exception: Exception):
        # first line only: API errors carry the full response body after it
        message = str(exception).strip().splitlines()[0] if str(exception).strip() else ''
        self.errors.append(f"{source}: {type(exception).__name__}: {message}".rstrip(': '))

    async def fill_with_commits_info(self, repo_author, repo_name, github_api: GithubAPI):
        if not (isinstance(self.url, str) and self.url):
            return

        page: int = 1
        per_page: int = 100
        commits_info = await github_api.get_repo_commit_by_author(
            repo_author,
            repo_name,
            self.login,
            page,
            per_page
        )
        for commit_info in commits_info:
            self.add_value(commit_info['commit']['author'])
            self.add_commit_message(commit_info['commit'])

        # we are doing double-check here, because GitHub can store correct counter for commits
        # but can't store info about all commits
        if len(commits_info) == per_page and self.commits > per_page:
            commits_info = await github_api.get_repo_commit_by_author(
                repo_author,
                repo_name,
                self.login,
                (self.commits // per_page) + 1,
                per_page
            )
            for commit_info in commits_info:
                self.add_value(commit_info['commit']['author'])
                self.add_commit_message(commit_info['commit'])
        return

    def add_commit_message(self, commit: Dict):
        message = commit.get('message')
        if isinstance(message, str) and message.strip():
            self.commit_messages.append(message)

    async def fill_with_profile_info(self, github_api):
        if not (isinstance(self.url, str) and self.url):
            return
        contributor_info = await github_api.get_user_profile_info(self.url)
        self.add_value(contributor_info)
        return

    async def fill_with_companies_info(self, github_api):
        if not (isinstance(self.url, str) and self.url):
            return
        companies_info = await github_api.get_user_companies_info(self.url)
        for company_info in companies_info:
            location = company_info.get('location')
            if isinstance(location, str):
                self.location.add(location)
        return

    async def fill_with_twitter_info(self, twitter_api: TwitterAPI):
        if not isinstance(self.twitter_username, Set):
            return
        for twitter_username in self.twitter_username:
            twitter_info = await twitter_api.get_twitter_account_info(twitter_username)
            try:
                add_dict = {
                    'name': twitter_info['data']['user']['result']['legacy']['name'],
                    'location': twitter_info['data']['user']['result']['legacy']['location'],
                    'bio': twitter_info['data']['user']['result']['legacy']['description']
                }
            except KeyError:
                # Current twitter account does not exists
                # Example: https://twitter.com/1anisim
                # Response example:
                # { "data" : {} }
                continue
            self.add_value(add_dict)
        return

    async def fill_with_blog_url_info(self, domain_info: DomainInfo):
        if not (isinstance(self.blog, str) and self.blog):
            return
        blog_domain = domain_info.get_domain(self.blog)
        # "linkedin.com" matches "linkedin.com" and "many.sub.domains.linkedin.com",
        # but not "linkedin.com.fishingservice.com" or "notlinkedin.com"
        if blog_domain in self.__ignored_domains or \
                blog_domain.endswith(tuple('.' + domain for domain in self.__ignored_domains)):
            return
        blog_url_location_info = await domain_info.get_domain_info(self.blog)
        self.location.update(blog_url_location_info['location'])

    def get_json(self) -> Dict:
        result = self.__dict__.copy()

        result['names'] = list(self.names)
        result['emails'] = list(self.emails)
        result['location'] = list(self.location)
        result['bio'] = list(self.bio)
        result['twitter_username'] = list(self.twitter_username)
        result.pop('_Contributor__ignored_domains', None)
        # message texts are only an input for rules; they can be long and quote other people
        result.pop('commit_messages', None)

        triggered_rules = []
        for triggeredRule in self.triggered_rules:
            triggered_rules.append(triggeredRule.get_json())
        result['triggered_rules'] = triggered_rules

        return result

    def add_triggered_rule(self, triggered_rule: TriggeredRule):
        self.add_triggered_rules([triggered_rule])

    def add_triggered_rules(self, triggered_rules: List[TriggeredRule]):
        self.triggered_rules.extend(triggered_rules)
        self.update_risk_rating()

    # risk_rating from the triggered rules:
    # - the same trigger in the same field counts once, however many values or sources had it
    #   (e.g. 'Moscow' in the profile and in an organization's location);
    # - weak hits (risk_value below weak_cap) add up to at most weak_cap, so weak evidence
    #   alone never makes a contributor risky;
    # - other hits add up per field to at most field_cap, so one noisy field cannot outweigh
    #   evidence from several fields; a medium hit (between weak_cap and the risk boundary)
    #   needs evidence from another field. Negative risk values are always added.
    def update_risk_rating(self, weak_cap: float = 0.5, field_cap: float = 1.0):
        seen = set()
        weak = negative = 0.0
        per_field = {}
        for rule in self.triggered_rules:
            key = (rule.field_name, rule.rule_id, normalize_text(rule.trigger))
            if key in seen:
                continue
            seen.add(key)
            if rule.risk_value < 0:
                negative += rule.risk_value
            elif rule.risk_value < weak_cap:
                weak += rule.risk_value
            else:
                per_field[rule.field_name] = per_field.get(rule.field_name, 0.0) + rule.risk_value
        self.risk_rating = round(
            sum(min(total, field_cap) for total in per_field.values()) + min(weak, weak_cap) + negative, 6
        )
