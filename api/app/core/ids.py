"""Generación de IDs legibles.

ULID-like: prefijo + timestamp + aleatorio. Ordenables por tiempo (bueno para
índices B-tree) y auto-descriptivos en logs, a diferencia de un UUID4 crudo.
"""
from __future__ import annotations

import secrets
import time

_ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"  # Crockford base32, sin i/l/o/u


def _encode(value: int, length: int) -> str:
    out = []
    for _ in range(length):
        out.append(_ALPHABET[value & 31])
        value >>= 5
    return "".join(reversed(out))


def generate_id(prefix: str) -> str:
    timestamp = int(time.time() * 1000)
    return f"{prefix}_{_encode(timestamp, 10)}{_encode(secrets.randbits(40), 8)}"


def deployment_id() -> str:
    return generate_id("dep")


def incident_id() -> str:
    return generate_id("inc")
