"""DPoP proofs for api.mercari.jp (docs/03_recon.md §4, ADR-002).

The server accepts a proof signed by any P-256 key, so each instance generates
a throwaway key pair; no login is involved.
"""

from __future__ import annotations

import base64
import json
import time
import uuid
from collections.abc import Callable
from urllib.parse import urlsplit, urlunsplit

from cryptography.hazmat.primitives import hashes  # SHA-256 for the ES256 signature
from cryptography.hazmat.primitives.asymmetric import ec  # P-256 key pair
from cryptography.hazmat.primitives.asymmetric.utils import (  # DER -> (r, s)
    decode_dss_signature,
)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _json_b64(obj: dict) -> str:
    return _b64url(json.dumps(obj, separators=(",", ":")).encode("utf-8"))


def _strip_query(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


class DPoP:
    """One key pair per instance, one signed ES256 proof per request."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._key = ec.generate_private_key(ec.SECP256R1())
        nums = self._key.public_key().public_numbers()
        self.jwk = {
            "crv": "P-256",
            "kty": "EC",
            "x": _b64url(nums.x.to_bytes(32, "big")),
            "y": _b64url(nums.y.to_bytes(32, "big")),
        }
        self.device_uuid = str(uuid.uuid4())
        self._clock = clock

    def proof(self, method: str, url: str) -> str:
        header = {"typ": "dpop+jwt", "alg": "ES256", "jwk": self.jwk}
        payload = {
            "iat": int(self._clock()),
            "jti": str(uuid.uuid4()),
            "htu": _strip_query(url),
            "htm": method.upper(),
            "uuid": self.device_uuid,
        }
        signing_input = f"{_json_b64(header)}.{_json_b64(payload)}"
        der = self._key.sign(signing_input.encode("ascii"), ec.ECDSA(hashes.SHA256()))
        r, s = decode_dss_signature(der)
        signature = r.to_bytes(32, "big") + s.to_bytes(32, "big")  # JWS needs raw r||s
        return f"{signing_input}.{_b64url(signature)}"
