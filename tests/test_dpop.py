"""T2: DPoP proof generation (design §7, docs/03_recon.md §4)."""

from __future__ import annotations

import base64
import json

from cryptography.hazmat.primitives import hashes  # SHA-256 for verifying ES256
from cryptography.hazmat.primitives.asymmetric import ec  # rebuild the P-256 public key
from cryptography.hazmat.primitives.asymmetric.utils import (  # raw r||s -> DER for verify
    encode_dss_signature,
)

from mercari_shopper.sources.dpop import DPoP


def _b64decode(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def _split(token: str) -> tuple[dict, dict, bytes, bytes]:
    h, p, s = token.split(".")
    return json.loads(_b64decode(h)), json.loads(_b64decode(p)), _b64decode(s), f"{h}.{p}".encode()


def test_signature_verifies_with_jwk_from_header():
    token = DPoP().proof("POST", "https://api.mercari.jp/v2/entities:search")
    header, _, sig, signing_input = _split(token)
    assert header["typ"] == "dpop+jwt" and header["alg"] == "ES256"
    jwk = header["jwk"]
    assert jwk["kty"] == "EC" and jwk["crv"] == "P-256"

    pub = ec.EllipticCurvePublicNumbers(
        int.from_bytes(_b64decode(jwk["x"]), "big"),
        int.from_bytes(_b64decode(jwk["y"]), "big"),
        ec.SECP256R1(),
    ).public_key()
    assert len(sig) == 64  # raw r||s, not DER
    der = encode_dss_signature(int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big"))
    pub.verify(der, signing_input, ec.ECDSA(hashes.SHA256()))  # raises if invalid


def test_payload_fields_and_htu_without_query():
    dpop = DPoP(clock=lambda: 1_700_000_000.7)
    _, payload, _, _ = _split(dpop.proof("GET", "https://api.mercari.jp/items/get?id=m123"))
    assert payload["htu"] == "https://api.mercari.jp/items/get"
    assert payload["htm"] == "GET"
    assert payload["iat"] == 1_700_000_000
    assert payload["uuid"] == dpop.device_uuid
    assert payload["jti"]


def test_jti_unique_and_key_stable_per_instance():
    dpop = DPoP()
    a = _split(dpop.proof("GET", "https://api.mercari.jp/items/get"))
    b = _split(dpop.proof("GET", "https://api.mercari.jp/items/get"))
    assert a[1]["jti"] != b[1]["jti"]
    assert a[0]["jwk"] == b[0]["jwk"]
    assert DPoP().jwk != dpop.jwk  # fresh key per instance
