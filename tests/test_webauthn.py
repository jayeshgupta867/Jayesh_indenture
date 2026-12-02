"""Passkey verification against a software authenticator built from the spec."""
import hashlib
import json
import struct

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from indenture.auth import webauthn as wa

RP, ORIGIN = "localhost", "http://localhost:8000"


def cbor(v) -> bytes:
    def head(major, n):
        if n < 24: return bytes([major << 5 | n])
        if n < 256: return bytes([major << 5 | 24, n])
        if n < 65536: return bytes([major << 5 | 25]) + struct.pack(">H", n)
        return bytes([major << 5 | 26]) + struct.pack(">I", n)
    if isinstance(v, bool): return bytes([0xF5 if v else 0xF4])
    if isinstance(v, int): return head(0, v) if v >= 0 else head(1, -1 - v)
    if isinstance(v, bytes): return head(2, len(v)) + v
    if isinstance(v, str): b = v.encode(); return head(3, len(b)) + b
    if isinstance(v, list): return head(4, len(v)) + b"".join(cbor(x) for x in v)
    if isinstance(v, dict): return head(5, len(v)) + b"".join(cbor(k) + cbor(x) for k, x in v.items())
    raise TypeError(v)


class SoftKey:
    def __init__(self):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.cid = b"cred-" + bytes(range(11))
        self.count = 0

    def cose(self):
        n = self.key.public_key().public_numbers()
        return {1: 2, 3: -7, -1: 1, -2: n.x.to_bytes(32, "big"), -3: n.y.to_bytes(32, "big")}

    def register(self, challenge, origin=ORIGIN, rp=RP):
        cd = json.dumps({"type": "webauthn.create", "challenge": challenge, "origin": origin}).encode()
        ad = (hashlib.sha256(rp.encode()).digest() + bytes([0x45]) + struct.pack(">I", 0) + bytes(16)
              + struct.pack(">H", len(self.cid)) + self.cid + cbor(self.cose()))
        att = cbor({"fmt": "none", "attStmt": {}, "authData": ad})
        return {"clientDataJSON": wa.b64u(cd), "attestationObject": wa.b64u(att)}

    def sign_in(self, challenge, origin=ORIGIN, rp=RP, count=None):
        self.count = self.count + 1 if count is None else count
        cd = json.dumps({"type": "webauthn.get", "challenge": challenge, "origin": origin}).encode()
        ad = hashlib.sha256(rp.encode()).digest() + bytes([0x05]) + struct.pack(">I", self.count)
        sig = self.key.sign(ad + hashlib.sha256(cd).digest(), ec.ECDSA(hashes.SHA256()))
        return {"clientDataJSON": wa.b64u(cd), "authenticatorData": wa.b64u(ad), "signature": wa.b64u(sig)}


def test_register_then_sign_in():
    k = SoftKey()
    cred = wa.verify_registration(k.register("c1"), "c1", ORIGIN, RP)
    assert cred["credential_id"] == wa.b64u(k.cid)
    n = wa.verify_authentication(k.sign_in("c2"), "c2", ORIGIN, RP, cred["public_key_pem"], 0)
    assert n == 1


@pytest.mark.parametrize("tamper", ["challenge", "origin", "rp", "key", "counter"])
def test_forgeries_are_refused(tamper):
    k = SoftKey()
    cred = wa.verify_registration(k.register("c1"), "c1", ORIGIN, RP)
    if tamper == "challenge":
        resp, args = k.sign_in("old"), ("new", ORIGIN, RP, cred["public_key_pem"], 0)
    elif tamper == "origin":
        resp, args = k.sign_in("c", origin="https://evil.example"), ("c", ORIGIN, RP, cred["public_key_pem"], 0)
    elif tamper == "rp":
        resp, args = k.sign_in("c", rp="evil.example"), ("c", ORIGIN, RP, cred["public_key_pem"], 0)
    elif tamper == "key":
        other = SoftKey()
        resp, args = other.sign_in("c"), ("c", ORIGIN, RP, cred["public_key_pem"], 0)
    else:
        resp, args = k.sign_in("c", count=3), ("c", ORIGIN, RP, cred["public_key_pem"], 5)
    with pytest.raises(wa.WebAuthnError):
        wa.verify_authentication(resp, *args)


def test_registration_checks_origin():
    k = SoftKey()
    with pytest.raises(wa.WebAuthnError):
        wa.verify_registration(k.register("c1", origin="https://evil.example"), "c1", ORIGIN, RP)
