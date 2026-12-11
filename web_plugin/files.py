"""Files fetch_file downloaded, kept for ai-serve to hand on (GET /files/<id>): ai-serve's tool hub passes only text
into a model's context, so the tool's answer names the file and the bytes wait here. In memory, each for TTL_S, all
together at most MAX_BYTES (the oldest go first). Ids are long random tokens. Tests: tests/test_files.py."""
from __future__ import annotations

import secrets
import threading
import time
from collections import OrderedDict
from typing import Optional, Tuple

from web_plugin.fetch import Download

TTL_S = 3600
MAX_BYTES = 200 * 1024 * 1024


class FileStore:
    def __init__(self, max_bytes: int = MAX_BYTES, ttl_s: float = TTL_S):
        self.max_bytes, self.ttl_s = max_bytes, ttl_s
        self._files: "OrderedDict[str, Tuple[float, Download]]" = OrderedDict()
        self._lock = threading.Lock()

    def _expire(self) -> None:
        now = time.monotonic()
        for fid in [k for k, (t, _) in self._files.items() if now - t >= self.ttl_s]:
            del self._files[fid]
        while self._files and sum(len(d.data) for _, d in self._files.values()) > self.max_bytes:
            self._files.popitem(last=False)

    def put(self, download: Download) -> str:
        fid = secrets.token_urlsafe(24)
        with self._lock:
            self._files[fid] = (time.monotonic(), download)
            self._expire()
        return fid

    def get(self, fid: str) -> Optional[Download]:
        with self._lock:
            self._expire()
            hit = self._files.get(fid)
        return hit[1] if hit else None
