"""Passkeys (WebAuthn) for the Owner: registration and sign-in, ES256 only.

A small, dependency-light implementation of the server side of WebAuthn Level 2 for
"none" attestation, which is what platform passkeys (Touch ID, iCloud Keychain, Android,
Windows Hello) send by default. Verified:
  - clientDataJSON: type, challenge (single use, server-issued), origin
  - authenticatorData: RP ID hash, user-present flag, signature counter
  - the ECDSA P-256 signature over authenticatorData || SHA-256(clientDataJSON)
"""
from __future__ import annotations

import base64
import hashlib
import json
import struct
from dataclasses import dataclass

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

ES256 = -7


class WebAuthnError(ValueError):
    pass


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


# ------------------------------------------------------------------ minimal CBOR decoder
def cbor_decode(data: bytes):
    val, i = _cbor(data, 0)
    return val, i


def _cbor(d: bytes, i: int):
    ib = d[i]; i += 1
    major, info = ib >> 5, ib & 0x1F
    if info < 24:
        n = info
    elif info == 24:
        n = d[i]; i += 1
    elif info == 25:
        n = struct.unpack(">H", d[i:i + 2])[0]; i += 2
    elif info == 26:
        n = struct.unpack(">I", d[i:i + 4])[0]; i += 4
    elif info == 27:
        n = struct.unpack(">Q", d[i:i + 8])[0]; i += 8
    else:
        raise WebAuthnError("indefinite-length CBOR is not supported")
    if major == 0:
        return n, i
    if major == 1:
        return -1 - n, i
    if major == 2:
        return d[i:i + n], i + n
    if major == 3:
        return d[i:i + n].decode(), i + n
    if major == 4:
        out = []
        for _ in range(n):
            v, i = _cbor(d, i); out.append(v)
        return out, i
    if major == 5:
        out = {}
        for _ in range(n):
            k, i = _cbor(d, i); v, i = _cbor(d, i); out[k] = v
        return out, i
    if major == 7 and info in (20, 21, 22):
        return {20: False, 21: True, 22: None}[info], i
    raise WebAuthnError(f"unsupported CBOR item (major {major})")


# ------------------------------------------------------------------ parsing
@dataclass
class AuthData:
    rp_id_hash: bytes
    flags: int
    sign_count: int
    credential_id: bytes | None = None
    public_key: dict | None = None

    @property
    def user_present(self) -> bool:
        return bool(self.flags & 0x01)

    @property
    def user_verified(self) -> bool:
        return bool(self.flags & 0x04)


def parse_auth_data(ad: bytes) -> AuthData:
    if len(ad) < 37:
        raise WebAuthnError("authenticator data too short")
    out = AuthData(ad[:32], ad[32], struct.unpack(">I", ad[33:37])[0])
    if out.flags & 0x40:                       # attested credential data present
        cid_len = struct.unpack(">H", ad[53:55])[0]
        out.credential_id = ad[55:55 + cid_len]
        out.public_key, _ = cbor_decode(ad[55 + cid_len:])
    return out


def cose_to_pem(cose: dict) -> str:
    if cose.get(1) != 2 or cose.get(3) != ES256 or cose.get(-1) != 1:
        raise WebAuthnError("only ES256 (P-256) passkeys are supported")
    x, y = cose[-2], cose[-3]
    pub = ec.EllipticCurvePublicNumbers(int.from_bytes(x, "big"), int.from_bytes(y, "big"),
                                        ec.SECP256R1()).public_key()
    return pub.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()


def _client_data(raw: bytes, typ: str, challenge: str, origin: str) -> None:
    try:
        cd = json.loads(raw)
    except ValueError as e:
        raise WebAuthnError("clientDataJSON is not JSON") from e
    if cd.get("type") != typ:
        raise WebAuthnError(f"wrong ceremony type {cd.get('type')!r}")
    if cd.get("challenge") != challenge:
        raise WebAuthnError("challenge mismatch (replayed or forged response)")
    if cd.get("origin") != origin:
        raise WebAuthnError(f"origin {cd.get('origin')!r} is not {origin!r}")


# ------------------------------------------------------------------ ceremonies
def registration_options(rp_id: str, rp_name: str, user_id: bytes, user_name: str, challenge: str,
                         exclude: list[str] = ()) -> dict:
    return {"challenge": challenge, "rp": {"id": rp_id, "name": rp_name},
            "user": {"id": b64u(user_id), "name": user_name, "displayName": user_name},
            "pubKeyCredParams": [{"type": "public-key", "alg": ES256}],
            "authenticatorSelection": {"residentKey": "preferred", "userVerification": "preferred"},
            "attestation": "none", "timeout": 60000,
            "excludeCredentials": [{"type": "public-key", "id": c} for c in exclude]}


def verify_registration(resp: dict, challenge: str, origin: str, rp_id: str) -> dict:
    cdj = unb64u(resp["clientDataJSON"])
    _client_data(cdj, "webauthn.create", challenge, origin)
    att, _ = cbor_decode(unb64u(resp["attestationObject"]))
    if att.get("fmt") not in ("none", "packed", "apple"):
        raise WebAuthnError(f"unsupported attestation format {att.get('fmt')!r}")
    ad = parse_auth_data(att["authData"])
    if ad.rp_id_hash != hashlib.sha256(rp_id.encode()).digest():
        raise WebAuthnError("RP ID hash mismatch")
    if not ad.user_present:
        raise WebAuthnError("user was not present")
    if not ad.credential_id or not ad.public_key:
        raise WebAuthnError("no credential in the response")
    return {"credential_id": b64u(ad.credential_id), "public_key_pem": cose_to_pem(ad.public_key),
            "sign_count": ad.sign_count}


def authentication_options(rp_id: str, challenge: str, allow: list[str]) -> dict:
    return {"challenge": challenge, "rpId": rp_id, "timeout": 60000, "userVerification": "preferred",
            "allowCredentials": [{"type": "public-key", "id": c} for c in allow]}


def verify_authentication(resp: dict, challenge: str, origin: str, rp_id: str,
                          public_key_pem: str, stored_count: int) -> int:
    cdj = unb64u(resp["clientDataJSON"])
    _client_data(cdj, "webauthn.get", challenge, origin)
    ad_raw = unb64u(resp["authenticatorData"])
    ad = parse_auth_data(ad_raw)
    if ad.rp_id_hash != hashlib.sha256(rp_id.encode()).digest():
        raise WebAuthnError("RP ID hash mismatch")
    if not ad.user_present:
        raise WebAuthnError("user was not present")
    pub = serialization.load_pem_public_key(public_key_pem.encode())
    try:
        pub.verify(unb64u(resp["signature"]), ad_raw + hashlib.sha256(cdj).digest(), ec.ECDSA(hashes.SHA256()))
    except InvalidSignature as e:
        raise WebAuthnError("bad signature") from e
    if ad.sign_count and stored_count and ad.sign_count <= stored_count:
        raise WebAuthnError("signature counter went backwards: possible cloned authenticator")
    return ad.sign_count
