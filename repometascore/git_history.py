"""Author emails and UTC offsets of every commit, from a blobless bare clone.

`git clone --bare --filter=blob:none` downloads commits and trees but no file
contents, so even large repositories clone quickly. The clone lives in a temporary
directory and is deleted after reading the log.
"""
import asyncio
import datetime
import os
import re
import shutil
import tempfile
from typing import Dict, List, Tuple

CLONE_TIMEOUT_SECONDS = 300
_OFFSET = re.compile(r'^([+-])(\d{2})(\d{2})$')

# (unix time, UTC offset in minutes) of every commit, per lowercase author email
History = Dict[str, List[Tuple[int, int]]]


class CloneFailed(Exception):
    pass


async def _run(*args: str, timeout: float) -> bytes:
    process = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        env={**os.environ, 'GIT_TERMINAL_PROMPT': '0'},
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout)
    except asyncio.TimeoutError as error:
        process.kill()
        await process.wait()
        raise CloneFailed(f"{args[1]} timed out after {timeout:.0f} s") from error
    if process.returncode != 0:
        message = stderr.decode('utf-8', 'replace').strip().splitlines()
        raise CloneFailed(f"git {args[1]} failed: {message[-1] if message else process.returncode}")
    return stdout


def parse_log(output: str) -> History:
    """Lines of 'email<TAB>unix-time offset' (git log --format='%aE%x09%ad' --date=raw)."""
    history: History = {}
    for line in output.splitlines():
        email, _, date = line.partition('\t')
        parts = date.split()
        if not email or len(parts) != 2 or not parts[0].isdigit():
            continue
        match = _OFFSET.match(parts[1])
        if not match:
            continue
        sign, hours, minutes = match.groups()
        offset = (int(hours) * 60 + int(minutes)) * (1 if sign == '+' else -1)
        history.setdefault(email.strip().lower(), []).append((int(parts[0]), offset))
    return history


async def load_history(repo_author: str, repo_name: str, timeout: float = CLONE_TIMEOUT_SECONDS) -> History:
    if not shutil.which('git'):
        raise CloneFailed("git is not installed")
    directory = tempfile.mkdtemp(prefix='repometascore-')
    try:
        await _run('git', 'clone', '--bare', '--filter=blob:none', '--quiet', '--',
                   f'https://github.com/{repo_author}/{repo_name}.git', os.path.join(directory, 'repo.git'),
                   timeout=timeout)
        output = await _run('git', '--git-dir', os.path.join(directory, 'repo.git'), 'log',
                            '--format=%ae%x09%ad', '--date=raw', timeout=timeout)
    finally:
        shutil.rmtree(directory, ignore_errors=True)
    return parse_log(output.decode('utf-8', 'replace'))


WINTER_MONTHS = (12, 1, 2)
MIN_WINTER_COMMITS = 5
MIN_SHARE = 0.8


def constant_utc_plus_3(commits: List[Tuple[int, int]]) -> bool:
    """Most winter commits at +03:00.

    Moscow keeps +03:00 all year; Ukraine, Finland and the Baltics are at +02:00 and
    central Europe at +01:00 in winter, so only December to February commits are
    counted. Turkey, Belarus, the Gulf and East Africa are at +03:00 too: a weak hint.
    """
    at_plus_3, winter = winter_offsets(commits)
    return winter >= MIN_WINTER_COMMITS and at_plus_3 / winter >= MIN_SHARE


def winter_offsets(commits: List[Tuple[int, int]]) -> Tuple[int, int]:
    """(winter commits at +03:00, all winter commits)."""
    winter = [offset for when, offset in commits
              if datetime.datetime.fromtimestamp(when, datetime.timezone.utc).month in WINTER_MONTHS]
    return sum(o == 180 for o in winter), len(winter)
