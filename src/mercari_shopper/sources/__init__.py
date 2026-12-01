"""Search sources (design §6–7). `make_source` picks the implementation by name."""

from __future__ import annotations

from mercari_shopper.config import Settings
from mercari_shopper.sources.base import SearchSource
from mercari_shopper.sources.cache import FileCache
from mercari_shopper.sources.mercari import MercariSource


def make_source(settings: Settings) -> SearchSource:
    if settings.source == "mercari":
        cache = (
            FileCache(settings.cache_dir / "mercari", settings.cache_ttl_s)
            if settings.use_cache
            else None
        )
        return MercariSource(settings, cache=cache)
    raise ValueError(f"unknown source {settings.source!r}; available: mercari")
