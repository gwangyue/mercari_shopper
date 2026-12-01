"""T2: FileCache with TTL (NFR-08)."""

from __future__ import annotations

from mercari_shopper.sources.cache import FileCache, cache_key


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_roundtrip_within_ttl(tmp_path):
    clock = Clock()
    cache = FileCache(tmp_path / "c", ttl_s=60, clock=clock)
    assert cache.get("k") is None
    cache.set("k", {"a": "プロコン", "n": 1})
    clock.now += 59
    assert cache.get("k") == {"a": "プロコン", "n": 1}


def test_expired_entry_is_a_miss(tmp_path):
    clock = Clock()
    cache = FileCache(tmp_path, ttl_s=60, clock=clock)
    cache.set("k", {"a": 1})
    clock.now += 61
    assert cache.get("k") is None


def test_corrupt_file_is_a_miss(tmp_path):
    cache = FileCache(tmp_path, ttl_s=60, clock=Clock())
    cache.set("k", {"a": 1})
    for f in tmp_path.iterdir():
        f.write_text("{not json", "utf-8")
    assert cache.get("k") is None


def test_cache_key_is_stable_and_distinguishes_inputs():
    k1 = cache_key("POST", "https://x/search", {"b": 2, "a": 1})
    assert k1 == cache_key("POST", "https://x/search", {"a": 1, "b": 2})
    assert k1 != cache_key("POST", "https://x/search", {"a": 1, "b": 3})
    assert k1 != cache_key("GET", "https://x/search", {"a": 1, "b": 2})
    assert len(k1) == 64
