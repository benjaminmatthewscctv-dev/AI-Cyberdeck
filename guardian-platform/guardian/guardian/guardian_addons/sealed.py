"""Sealed envelopes for capture submissions.

The box encrypts each submission to the *analysis environment's* public key before it leaves the
house. The ingest server holds only the public key, so what it stores is a sealed blob it cannot
open. Write-only becomes a property of the maths, not a policy.

Construction (ECIES-style, all from `cryptography`, which the core already depends on):
    ephemeral X25519 key  ->  shared = X25519(eph_priv, recipient_pub)
    key = HKDF-SHA256(shared, info="guardian-sealed-v1" || eph_pub || recipient_pub)
    ct  = ChaCha20-Poly1305(key, nonce=random 12, aad=header)
    blob = b"GS1" || eph_pub(32) || nonce(12) || ct

Each envelope uses a fresh ephemeral key, so opening one never helps open another, and the
recipient's private key never has to exist on any machine that talks to the internet.

    priv, pub = generate_keypair()             # run ONCE on the analysis machine (analysis/keygen.py)
    blob = seal(pub, b"...")                   # on the box / phone
    data = open_sealed(priv, blob)             # on the analysis machine only
"""
from __future__ import annotations

import base64
import hashlib
import os

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

MAGIC = b"GS1"
INFO = b"guardian-sealed-v1"
MAX_PLAINTEXT = 4 * 1024 * 1024


class SealError(ValueError):
    pass


def _b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _b64d(s: str) -> bytes:
    s = s.strip()
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def generate_keypair() -> tuple[str, str]:
    """Returns (private_b64, public_b64). Keep the private half off every internet-facing machine."""
    priv = X25519PrivateKey.generate()
    raw_priv = priv.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                  serialization.NoEncryption())
    raw_pub = priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return _b64e(raw_priv), _b64e(raw_pub)


def fingerprint(public_b64: str) -> str:
    return hashlib.sha256(_b64d(public_b64)).hexdigest()[:16]


def _derive(shared: bytes, eph_pub: bytes, rcpt_pub: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=INFO + eph_pub + rcpt_pub).derive(shared)


def seal(public_b64: str, plaintext: bytes) -> bytes:
    if len(plaintext) > MAX_PLAINTEXT:
        raise SealError("plaintext too large")
    rcpt_raw = _b64d(public_b64)
    if len(rcpt_raw) != 32:
        raise SealError("bad recipient key")
    rcpt = X25519PublicKey.from_public_bytes(rcpt_raw)
    eph = X25519PrivateKey.generate()
    eph_pub = eph.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    key = _derive(eph.exchange(rcpt), eph_pub, rcpt_raw)
    nonce = os.urandom(12)
    header = MAGIC + eph_pub + nonce
    ct = ChaCha20Poly1305(key).encrypt(nonce, plaintext, header)
    return header + ct


def open_sealed(private_b64: str, blob: bytes) -> bytes:
    if len(blob) < 3 + 32 + 12 + 16 or blob[:3] != MAGIC:
        raise SealError("not a sealed envelope")
    eph_pub, nonce, ct = blob[3:35], blob[35:47], blob[47:]
    priv_raw = _b64d(private_b64)
    priv = X25519PrivateKey.from_private_bytes(priv_raw)
    rcpt_raw = priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    key = _derive(priv.exchange(X25519PublicKey.from_public_bytes(eph_pub)), eph_pub, rcpt_raw)
    try:
        return ChaCha20Poly1305(key).decrypt(nonce, ct, blob[:47])
    except Exception as exc:   # InvalidTag
        raise SealError("envelope does not open with this key") from exc


def is_envelope(blob: bytes) -> bool:
    return len(blob) >= 63 and blob[:3] == MAGIC
