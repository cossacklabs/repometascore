"""Signals about how a repository is maintained, reported apart from the risk score: few
people keep it going (bus factor), nobody commits to it any more, or it is archived."""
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


def summarize(info: Dict, releases: List[Dict], recent_commits: Optional[Dict[str, float]],
              last_commit_time: Optional[float], now: float) -> Dict:
    """Maintenance summary of a repository.

    `recent_commits` are the commits of the last year per author login, from the contributor
    statistics; None when GitHub had no statistics, then the bus factor is unknown.
    """
    published = sorted((r.get('published_at') for r in releases if r.get('published_at')), reverse=True)
    result = {
        'archived': bool(info.get('archived')),
        'bus_factor': None if recent_commits is None else bus_factor(recent_commits),
        'active_contributors': None if recent_commits is None else sum(1 for c in recent_commits.values() if c > 0),
        'last_commit': _date(last_commit_time),
        'last_release': _date(published[0]) if published else None,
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
    return result
