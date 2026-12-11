"""The ignore file: accepted findings with a reason and an optional end date."""
import datetime

import pytest

from repometascore.ignore import IgnoreFileError, IgnoreList

TODAY = datetime.date(2026, 12, 11)

TEXT = """
# accepted dependencies
acme/widget                                    # internal fork, reviewed 2026-11
https://github.com/Foo/Bar maintenance-single_maintainer until=2027-06-01  # small but stable
old/lib risky-repository until=2026-01-01     # was replaced, entry left behind
"""


def test_entries_match_by_repository_and_rule():
    ignore = IgnoreList.parse(TEXT, today=TODAY)
    assert ignore.match('Acme/Widget', 'risky-repository').reason == 'internal fork, reviewed 2026-11'
    assert ignore.match('acme/widget', 'maintenance-inactive') is not None          # '*' by default
    assert ignore.match('foo/bar', 'maintenance-single_maintainer').until == datetime.date(2027, 6, 1)
    assert ignore.match('foo/bar', 'risky-repository') is None
    assert ignore.match('other/repo', 'risky-repository') is None


def test_expired_entries_no_longer_apply_and_are_listed():
    ignore = IgnoreList.parse(TEXT, today=TODAY)
    assert ignore.match('old/lib', 'risky-repository') is None
    assert [(e.repository, e.line) for e in ignore.expired()] == [('old/lib', 5)]
    assert IgnoreList.parse(TEXT, today=datetime.date(2025, 1, 1)).match('old/lib', 'risky-repository')


@pytest.mark.parametrize('line, message', [
    ('acme/widget', "give the reason after '#'"),
    ('acme/widget   #   ', "give the reason after '#'"),
    ('not-a-repo # why', 'Not a GitHub repository URL'),
    ('acme/widget until=next-year # why', 'until must be YYYY-MM-DD'),
    ('acme/widget risky-repository extra # why', "unexpected 'extra'"),
])
def test_bad_lines_name_the_file_and_line(line, message):
    with pytest.raises(IgnoreFileError) as error:
        IgnoreList.parse(f'\n{line}\n', path='deps.ignore')
    assert str(error.value).startswith('deps.ignore:2: ') and message in str(error.value)
