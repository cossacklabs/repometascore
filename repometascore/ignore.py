"""Accepted findings, from an ignore file (.repometascoreignore). One entry per line:

    owner/repo [rule] [until=YYYY-MM-DD]  # why this is accepted

`rule` is a SARIF rule id ('risky-repository', 'maintenance-single_maintainer', ...) or
'*' (the default) for all of them. The reason is required: an accepted risk needs one.
After `until` the entry no longer applies and is reported as expired, so accepted risks get
looked at again. Lines starting with '#' and blank lines are skipped."""
import datetime
import re
from dataclasses import dataclass
from typing import List, Optional

from .repo_meta_score import parse_repo_url

DEFAULT_PATH = '.repometascoreignore'
_RULE = re.compile(r'^(\*|[a-z]+(-[a-z_]+)*)$')


@dataclass(frozen=True)
class IgnoreEntry:
    repository: str            # owner/name, lower case
    rule: str                  # rule id or '*'
    reason: str
    until: Optional[datetime.date]
    line: int

    def applies_to(self, repository: str, rule: str) -> bool:
        return self.repository == repository.lower() and self.rule in ('*', rule)

    def expired(self, today: datetime.date) -> bool:
        return self.until is not None and self.until < today

    def as_json(self) -> dict:
        return {'rule': self.rule, 'reason': self.reason,
                'until': self.until.isoformat() if self.until else None}


class IgnoreFileError(ValueError):
    pass


class IgnoreList:
    def __init__(self, entries: List[IgnoreEntry] = (), today: datetime.date = None):
        self.entries = list(entries)
        self.today = today or datetime.date.today()

    @classmethod
    def parse(cls, text: str, path: str = DEFAULT_PATH, today: datetime.date = None) -> 'IgnoreList':
        from .sarif import RULES
        entries = []
        for number, raw in enumerate(text.splitlines(), start=1):
            line = raw.strip()
            if not line or line.startswith('#'):
                continue
            # the reason starts at a '#' after a space, so a '#' in a URL is not taken for it
            body, reason = (re.split(r'\s#', line, maxsplit=1) + [''])[:2]
            reason = reason.strip()
            words = body.split()
            if not reason:
                raise IgnoreFileError(f"{path}:{number}: give the reason after '#'")
            if '#' in body:
                raise IgnoreFileError(f"{path}:{number}: put a space before the '#' of the reason, "
                                      f"and no '#' in the repository")
            try:
                owner, name = parse_repo_url(words[0])
            except ValueError as error:
                raise IgnoreFileError(f"{path}:{number}: {error}") from None
            rule, until = '*', None
            for word in words[1:]:
                if word.startswith('until='):
                    try:
                        until = datetime.date.fromisoformat(word[len('until='):])
                    except ValueError:
                        raise IgnoreFileError(f"{path}:{number}: until must be YYYY-MM-DD") from None
                elif _RULE.match(word) and rule == '*':
                    if word != '*' and word not in RULES:
                        raise IgnoreFileError(f"{path}:{number}: unknown rule '{word}'; "
                                              f"one of {', '.join(sorted(RULES))}")
                    rule = word
                else:
                    raise IgnoreFileError(f"{path}:{number}: unexpected '{word}'")
            entries.append(IgnoreEntry(f"{owner}/{name}".lower(), rule, reason, until, number))
        return cls(entries, today)

    @classmethod
    def load(cls, path: str, today: datetime.date = None) -> 'IgnoreList':
        with open(path, encoding='utf-8') as file:
            return cls.parse(file.read(), path, today)

    def match(self, repository: str, rule: str) -> Optional[IgnoreEntry]:
        """The entry that accepts this finding; expired entries do not."""
        for entry in self.entries:
            if entry.applies_to(repository, rule) and not entry.expired(self.today):
                return entry
        return None

    def expired(self) -> List[IgnoreEntry]:
        return [entry for entry in self.entries if entry.expired(self.today)]


def accepted_findings(repo, ignore: 'IgnoreList') -> List[dict]:
    """The findings of a scanned Repo or FailedScan that the ignore list accepts."""
    from .sarif import repository_name, repository_results
    name = repository_name(repo)
    accepted = []
    for result in repository_results(repo):
        entry = ignore.match(name, result['ruleId'])
        if entry:
            accepted.append({**entry.as_json(), 'rule': result['ruleId']})
    return accepted
