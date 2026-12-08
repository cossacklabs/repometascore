"""Optional on-disk cache of GitHub responses, revalidated with ETags.

A cached response is never used without asking GitHub: the request carries
If-None-Match, and GitHub answers 304 Not Modified when the data has not
changed. A 304 does not count against the rate limit, so a repeated scan
costs few requests while the data stays current.
"""
import json
import os
import sqlite3
from typing import Dict, Optional, Tuple
from urllib.parse import urlencode


class CachedResponse:
    """Stands in for an aiohttp response when GitHub answered 304."""

    def __init__(self, body: bytes, headers: Dict = None):
        self.status = 200
        self.headers = headers or {}
        self._body = body

    async def read(self) -> bytes:
        return self._body

    async def text(self) -> str:
        return self._body.decode('utf-8')

    async def json(self):
        return json.loads(self._body)


class HttpCache:
    def __init__(self, path: str):
        # profiles in the cache are personal data: the file is readable by its owner only
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600))
        # an existing file keeps its mode on open: narrow it too
        os.chmod(path, 0o600)
        self._db = sqlite3.connect(path)
        self._db.execute('CREATE TABLE IF NOT EXISTS responses (key TEXT PRIMARY KEY, etag TEXT, body BLOB)')

    @staticmethod
    def key(method: str, url: str, params: Optional[Dict]) -> str:
        query = urlencode(sorted((params or {}).items()))
        return f"{method} {url}?{query}"

    def get(self, key: str) -> Optional[Tuple[str, bytes]]:
        row = self._db.execute('SELECT etag, body FROM responses WHERE key = ?', (key,)).fetchone()
        return (row[0], row[1]) if row else None

    def put(self, key: str, etag: str, body: bytes):
        self._db.execute('INSERT OR REPLACE INTO responses VALUES (?, ?, ?)', (key, etag, body))
        self._db.commit()

    def close(self):
        self._db.close()
