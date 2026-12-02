"""Shared test setup: the default run must never touch the network (NFR-09).

Every test not marked `live` runs with socket connections refused, so an offline
`pytest -q` is enforced rather than assumed (P8).
"""

from __future__ import annotations

import socket

import pytest


class NetworkBlocked(RuntimeError):
    """A non-live test tried to open a network connection."""


@pytest.fixture(autouse=True)
def _no_network(request, monkeypatch):
    if request.node.get_closest_marker("live"):
        return

    def refuse(self, address, *args, **kwargs):
        raise NetworkBlocked(f"network access in an offline test: {address!r}")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: refuse(None, a))
