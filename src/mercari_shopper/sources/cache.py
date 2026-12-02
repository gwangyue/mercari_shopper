"""File cache for raw API JSON with a TTL (NFR-08)."""

from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any


def cache_key(method: str, url: str, body: Any = None) -> str:
    """sha256 of method + url + canonical JSON body."""
    canonical = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(f"{method.upper()} {url} {canonical}".encode()).hexdigest()


class FileCache:
    """One JSON file per key: {"saved_at": <epoch s>, "data": <response JSON>}.

    Unreadable or expired entries are treated as misses.
    """

    def __init__(
        self, directory: Path | str, ttl_s: float, clock: Callable[[], float] = time.time
    ) -> None:
        self.directory = Path(directory)
        self.ttl_s = ttl_s
        self._clock = clock

    def _path(self, key: str) -> Path:
        return self.directory / f"{key}.json"

    def get(self, key: str, meta: dict[str, Any] | None = None) -> Any | None:
        try:
            entry = json.loads(self._path(key).read_text("utf-8"))
            saved_at = float(entry["saved_at"])
            data = entry["data"]
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if self._clock() - saved_at > self.ttl_s:
            return None
        return data

    def set(self, key: str, data: Any, meta: dict[str, Any] | None = None) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self._path(key)
        # A unique temp name: parallel tool calls may write the same key at once.
        tmp = path.with_name(f"{path.stem}.{uuid.uuid4().hex}.tmp")
        entry = {"saved_at": self._clock(), "data": data}
        tmp.write_text(json.dumps(entry, ensure_ascii=False), "utf-8")
        os.replace(tmp, path)  # atomic: readers never see a half-written file
