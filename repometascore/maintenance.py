"""Signals about how a repository is maintained, reported apart from the risk score: few
people keep it going (bus factor), nobody commits to it any more, it is archived, or it
was handed over to another owner."""
import datetime
from typing import Dict, List, Optional

YEAR_SECONDS = 365 * 24 * 3600


def bus_factor(commits_by_login: Dict[str, float]) -> int:
    """The fewest people who made at least half of the commits: 1 means one person keeps the
    project going. 0 when there are no commits."""
    total = sum(commits_by_login.values())
    if total <= 0:
        return 0
    done, people = 0.0, 0
    for commits in sorted(commits_by_login.values(), reverse=True):
        done += commits
        people += 1
        if done * 2 >= total:
            break
    return people


def _date(value) -> Optional[str]:
    """'2024-05-01' from a unix time or a GitHub timestamp, None when there is none."""
    if isinstance(value, (int, float)) and value > 0:
        return datetime.datetime.fromtimestamp(value, datetime.timezone.utc).strftime('%Y-%m-%d')
    if isinstance(value, str) and len(value) >= 10:
        return value[:10]
    return None


def transfer(requested: str, info: Dict, owner_created_at: Optional[str]) -> Optional[Dict]:
    """How the repository changed hands, None when nothing shows it.

    'moved_from': the owner/name that was asked for, when GitHub redirected to another owner
    (a rename under the same owner is not a transfer). 'owner_newer_than_repository': the
    current owner's account was created after the repository, so the repository came to it
    from someone else, whatever URL was scanned.
    """
    current = info.get('full_name')
    result = {}
    if isinstance(current, str) and '/' in current and \
            current.split('/')[0].lower() != requested.split('/')[0].lower():
        result['moved_from'] = requested
        result['current'] = current
    created = info.get('created_at')
    if isinstance(created, str) and isinstance(owner_created_at, str) and owner_created_at[:10] > created[:10]:
        result['owner_newer_than_repository'] = True
        result['repository_created'] = created[:10]
        result['owner_created'] = owner_created_at[:10]
    return result or None


NEWCOMER_SECONDS = 2 * YEAR_SECONDS


def _time(value: str) -> Optional[float]:
    try:
        return datetime.datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()
    except (AttributeError, ValueError):
        return None


def latest_release(releases: List[Dict], first_commit_time: Optional[Dict[str, float]]) -> Optional[Dict]:
    """Who published the newest release, and whether that is a newcomer: someone who published
    none of the earlier releases listed and whose first commit in the repository is less than
    two years older than the release, or who has no commits in it at all: the handover the xz
    backdoor came through. Releases published by bots and without an author are left out.

    `first_commit_time`: login (lower case) -> time of the first commit, from the contributor
    statistics; None when there were none, then only 'no earlier releases by them' is known.
    """
    def author(release):
        user = release.get('author') if isinstance(release.get('author'), dict) else {}
        login = user.get('login') or ''
        is_bot = user.get('type') == 'Bot' or login.lower().endswith('[bot]')
        return '' if is_bot else login

    published = [(r['published_at'], author(r), r) for r in releases
                 if isinstance(r.get('published_at'), str) and author(r)]
    if not published:
        return None
    published.sort(key=lambda item: item[0], reverse=True)
    when, login, release = published[0]
    earlier = sorted({a for _, a, _ in published[1:]}, key=str.lower)
    first = (first_commit_time or {}).get(login.lower())
    result = {
        'tag': release.get('tag_name'),
        'published': when[:10],
        'author': login,
        'author_first_commit': _date(first),
        'earlier_release_authors': earlier,
        'by_newcomer': False,
    }
    released = _time(when)
    if earlier and login.lower() not in {a.lower() for a in earlier} and first_commit_time is not None:
        result['by_newcomer'] = first is None or (released is not None and released - first < NEWCOMER_SECONDS)
    return result


def summarize(info: Dict, releases: List[Dict], recent_commits: Optional[Dict[str, float]],
              last_commit_time: Optional[float], now: float,
              requested: str = '', owner_created_at: Optional[str] = None,
              first_commit_time: Optional[Dict[str, float]] = None) -> Dict:
    """Maintenance summary of a repository.

    `recent_commits` are the commits of the last year per author login, from the contributor
    statistics; None when GitHub had no statistics, then the bus factor is unknown.
    `requested` is the owner/name that was scanned, `owner_created_at` the current owner's
    account creation time; see transfer(). `first_commit_time`: see latest_release().
    """
    published = sorted((r.get('published_at') for r in releases if r.get('published_at')), reverse=True)
    result = {
        'archived': bool(info.get('archived')),
        'bus_factor': None if recent_commits is None else bus_factor(recent_commits),
        'active_contributors': None if recent_commits is None else sum(1 for c in recent_commits.values() if c > 0),
        'last_commit': _date(last_commit_time),
        'last_release': _date(published[0]) if published else None,
        'transfer': transfer(requested, info, owner_created_at),
        'latest_release': latest_release(releases, first_commit_time),
        'flags': [],
    }
    if result['archived']:
        result['flags'].append('archived')
    if recent_commits is not None:
        # inactive by the last commit of anyone; the bus factor counts people with an account only
        if last_commit_time is None or last_commit_time < now - YEAR_SECONDS:
            result['flags'].append('inactive')
        elif result['bus_factor'] == 1:
            result['flags'].append('single_maintainer')
    if result['transfer']:
        result['flags'].append('transferred')
    if result['latest_release'] and result['latest_release']['by_newcomer']:
        result['flags'].append('release_by_newcomer')
    return result
