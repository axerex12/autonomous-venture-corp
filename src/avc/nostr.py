"""Nostr, an open network where an account is only a key pair: nobody has to sign up anywhere. Signing follows BIP-340."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any, Dict, List, Optional, Tuple

Point = Optional[Tuple[int, int]]
_P = 2**256 - 2**32 - 977
_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
_G: Point = (0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798, 0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8)
RELAYS = ("wss://relay.damus.io", "wss://nos.lol", "wss://relay.primal.net")


def _add(a: Point, b: Point) -> Point:
    if a is None or b is None:
        return a or b
    if a[0] == b[0] and (a[1] + b[1]) % _P == 0:
        return None
    m = (3 * a[0] * a[0] * pow(2 * a[1], -1, _P) if a == b else (b[1] - a[1]) * pow(b[0] - a[0], -1, _P)) % _P
    x = (m * m - a[0] - b[0]) % _P
    return x, (m * (a[0] - x) - a[1]) % _P


def _times(point: Point, k: int) -> Point:
    out: Point = None
    while k:
        if k & 1:
            out = _add(out, point)
        point, k = _add(point, point), k >> 1
    return out


def _hash(tag: str, data: bytes) -> bytes:
    t = hashlib.sha256(tag.encode()).digest()
    return hashlib.sha256(t + t + data).digest()


def _keys(secret: bytes) -> Tuple[int, bytes]:
    d = int.from_bytes(secret, "big")
    if not 0 < d < _N:
        raise ValueError("not a usable key")
    point = _times(_G, d)
    assert point is not None
    return d if point[1] % 2 == 0 else _N - d, point[0].to_bytes(32, "big")


def public_key(secret: bytes) -> str:
    return _keys(secret)[1].hex()


def sign(secret: bytes, message: bytes, aux: bytes = bytes(32)) -> bytes:
    # shortcut: not constant-time, fine for a few posts a day on a private machine; a library when others share the CPU
    d, public = _keys(secret)
    t = bytes(a ^ b for a, b in zip(d.to_bytes(32, "big"), _hash("BIP0340/aux", aux)))
    k = int.from_bytes(_hash("BIP0340/nonce", t + public + message), "big") % _N
    r = _times(_G, k)
    assert r is not None
    k = k if r[1] % 2 == 0 else _N - k
    e = int.from_bytes(_hash("BIP0340/challenge", r[0].to_bytes(32, "big") + public + message), "big") % _N
    return r[0].to_bytes(32, "big") + ((k + e * d) % _N).to_bytes(32, "big")


def event(secret: bytes, kind: int, content: str, tags: List[List[str]], at: Optional[int] = None) -> Dict[str, Any]:
    public, at = public_key(secret), int(time.time()) if at is None else at
    ident = hashlib.sha256(json.dumps([0, public, at, kind, tags, content], separators=(",", ":"), ensure_ascii=False).encode()).digest()
    return {"id": ident.hex(), "pubkey": public, "created_at": at, "kind": kind, "tags": tags, "content": content, "sig": sign(secret, ident).hex()}


def key_from(secret: str) -> str:
    """The studio's Nostr key, always the same for the same AVC_ARTIFACT_KEY, so that nothing new has to be stored."""
    return hmac.new(secret.encode(), b"avc nostr account 1", hashlib.sha256).hexdigest() if secret.strip() else ""


if __name__ == "__main__":  # the workflow asks for the key in a step of its own; the sprint never sees AVC_ARTIFACT_KEY
    import os

    print(key_from(os.environ.get("AVC_ARTIFACT_KEY", "")))
