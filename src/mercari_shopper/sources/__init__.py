"""Search sources (design §6–7). `make_source` picks the implementation and its store."""

from __future__ import annotations

import httpx  # client/transport wiring for live, record and replay modes

from mercari_shopper.config import Settings
from mercari_shopper.sources.base import RawStore, SearchSource
from mercari_shopper.sources.cache import FileCache
from mercari_shopper.sources.mercari import MercariSource
from mercari_shopper.sources.recording import CassetteStore, NoNetworkTransport


def _store_for(settings: Settings) -> RawStore | None:
    """live: TTL cache (unless --no-cache); record/replay: the cassette, never the cache."""
    if settings.http_mode == "live":
        if not settings.use_cache:
            return None
        return FileCache(settings.cache_dir / "mercari", settings.cache_ttl_s)
    assert settings.cassette_path is not None  # guaranteed by Settings validation
    return CassetteStore(settings.cassette_path, mode=settings.http_mode)


def make_source(
    settings: Settings, *, transport: httpx.BaseTransport | None = None
) -> SearchSource:
    """Build the configured source. `transport` lets tests stand in for the network;
    replay mode always uses NoNetworkTransport so it can never go online (AC-15-1)."""
    if settings.source != "mercari":
        raise ValueError(f"unknown source {settings.source!r}; available: mercari")
    if settings.http_mode == "replay":
        transport = NoNetworkTransport()
    client = httpx.Client(timeout=settings.timeout_s, transport=transport)
    return MercariSource(settings, client=client, store=_store_for(settings))
