"""Autenticación por API key con roles.

Elección: API keys sobre JWT. Los consumidores son sistemas (CI, dashboards,
scrapers internos), no usuarios finales; no hay necesidad de claims ni de
expiración corta. Las keys viven en Secrets Manager y rotan por infraestructura.

Roles:
  reader -> sólo GET
  writer -> GET + POST/PATCH de eventos (lo usa el pipeline de CI/CD)
  admin  -> todo, incluye alta de servicios y trigger de recómputo
"""
from __future__ import annotations

import hashlib
import hmac
import logging
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import APIKeyHeader

from app.core.config import settings
from app.core.errors import ForbiddenError, UnauthorizedError

logger = logging.getLogger(__name__)

API_KEY_HEADER = "X-API-Key"
_header_scheme = APIKeyHeader(name=API_KEY_HEADER, auto_error=False)

ROLE_HIERARCHY = {"reader": 0, "writer": 1, "admin": 2}


@dataclass(frozen=True)
class Principal:
    key_id: str          # prefijo de la key, seguro para loguear
    role: str

    def has_role(self, required: str) -> bool:
        return ROLE_HIERARCHY.get(self.role, -1) >= ROLE_HIERARCHY[required]


def _lookup(candidate: str) -> str | None:
    """Comparación en tiempo constante contra todas las keys configuradas.

    hmac.compare_digest evita timing attacks; iteramos todas las keys sin cortar
    en el primer match para no filtrar información por el tiempo de respuesta.
    """
    matched: str | None = None
    for key, role in settings.api_keys.items():
        if hmac.compare_digest(candidate, key):
            matched = role
    return matched


async def get_principal(
    request: Request,
    api_key: Annotated[str | None, Depends(_header_scheme)] = None,
) -> Principal:
    if not settings.auth_enabled:
        return Principal(key_id="anonymous", role="admin")

    if not api_key:
        raise UnauthorizedError(
            f"Falta el header {API_KEY_HEADER}."
        )

    role = _lookup(api_key)
    if role is None:
        logger.warning(
            "auth_failed",
            extra={
                "path": request.url.path,
                "key_fingerprint": hashlib.sha256(api_key.encode()).hexdigest()[:12],
            },
        )
        raise UnauthorizedError("La API key es inválida.")

    principal = Principal(key_id=api_key[:8], role=role)
    request.state.principal = principal
    return principal


def require_role(required: str):
    async def _dep(
        principal: Annotated[Principal, Depends(get_principal)],
    ) -> Principal:
        if not principal.has_role(required):
            raise ForbiddenError(
                f"Esta operación requiere el rol '{required}'; "
                f"la credencial tiene '{principal.role}'."
            )
        return principal

    return _dep


RequireReader = Annotated[Principal, Depends(require_role("reader"))]
RequireWriter = Annotated[Principal, Depends(require_role("writer"))]
RequireAdmin = Annotated[Principal, Depends(require_role("admin"))]
