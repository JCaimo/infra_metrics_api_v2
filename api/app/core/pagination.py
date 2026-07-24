"""Cursores opacos con base64.

Para series temporales usamos keyset pagination en vez de OFFSET: a página 5000
un OFFSET obliga a Postgres a escanear y descartar 250k filas. El cursor lleva
(timestamp, id) y la query filtra por esa tupla, usando el índice.
"""
from __future__ import annotations

import base64
import json
from datetime import datetime
from typing import Any

from app.core.errors import ValidationError


def encode_cursor(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, default=str, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> dict[str, Any]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        return json.loads(base64.urlsafe_b64decode(padded.encode()).decode())
    except Exception as exc:
        raise ValidationError("El cursor de paginación es inválido o está corrupto.") from exc


def build_cursor(timestamp: datetime, record_id: str) -> str:
    return encode_cursor({"ts": timestamp.isoformat(), "id": record_id})


def parse_cursor(cursor: str) -> tuple[datetime, str]:
    data = decode_cursor(cursor)
    if "ts" not in data or "id" not in data:
        raise ValidationError("El cursor no contiene los campos esperados.")
    try:
        return datetime.fromisoformat(data["ts"]), str(data["id"])
    except ValueError as exc:
        raise ValidationError("El timestamp del cursor es inválido.") from exc
