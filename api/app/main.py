"""Punto de entrada de la aplicación."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api import deployments, health, incidents
from app.api import services as services_router
from app.core.cache import cache
from app.core.config import settings
from app.core.database import dispose_engines
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging
from app.core.observability import ObservabilityMiddleware, render_metrics
from app.core.ratelimit import enforce_rate_limit

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging()
    logger.info(
        "application_starting",
        extra={"environment": settings.environment, "auth_enabled": settings.auth_enabled},
    )
    await cache.connect()
    if settings.is_production and not settings.api_keys:
        # Fallar al arrancar es preferible a exponer la API sin auth.
        raise RuntimeError("API_KEYS es obligatorio en producción.")
    yield
    logger.info("application_stopping")
    await cache.close()
    await dispose_engines()


DESCRIPTION = """
API de métricas de infraestructura.

Expone el estado, historial de deploys, incidentes y disponibilidad de los
servicios de la organización.

### Modelo
* **Service** — unidad de dominio, con tier y objetivo de SLO.
* **Deployment** — evento append-only, escrito por el pipeline de CI/CD.
* **Incident** — evento con ciclo de vida acotado, escrito por el alerting.
* **AvailabilityWindow** — proyección precomputada, derivable y reconstruible.

### Perfil de carga
El tráfico es abrumadoramente de lectura (~99%): la escritura son decenas de
deploys por día e incidentes esporádicos. El diseño optimiza lecturas con cache
por naturaleza del dato y réplica de lectura, y manda las escrituras directo al
primary sin necesidad de una cola intermedia.

### Autenticación
Header `X-API-Key`. Roles: `reader` (GET), `writer` (eventos), `admin` (todo).
"""

app = FastAPI(
    title="Infra Metrics API",
    description=DESCRIPTION,
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
)

register_exception_handlers(app)

# Orden importa: el middleware se ejecuta en orden inverso al de registro,
# por lo que ObservabilityMiddleware queda más externo y captura todo.
app.add_middleware(GZipMiddleware, minimum_size=1000)
app.add_middleware(ObservabilityMiddleware)

if settings.is_production:
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["*.amazonaws.com", "*"])

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"] if not settings.is_production else [],
    allow_methods=["GET", "POST", "PATCH"],
    allow_headers=["*"],
    max_age=600,
)

app.include_router(health.router)

app.include_router(
    services_router.router,
    prefix=settings.api_v1_prefix,
    dependencies=[Depends(enforce_rate_limit)],
)
app.include_router(
    deployments.router,
    prefix=settings.api_v1_prefix,
    dependencies=[Depends(enforce_rate_limit)],
)
app.include_router(
    incidents.router,
    prefix=settings.api_v1_prefix,
    dependencies=[Depends(enforce_rate_limit)],
)


@app.get("/metrics", include_in_schema=False)
async def metrics():
    """Exposición Prometheus de la telemetría del propio servicio.

    Distinto de los endpoints de dominio: acá exponemos *nuestra* salud, no
    datos de negocio.
    """
    return render_metrics()


@app.get("/demo", include_in_schema=False)
async def demo_page():
    """Pagina de demostracion del dominio.

    Es una sola pagina estatica sin build ni dependencias, servida por la
    propia API para no agregar un servicio mas al stack. Existe para hacer
    visible el modelo —sobre todo el campo meta.source y la correlacion
    deploy/incidente— sin tener que leer JSON crudo.

    NO forma parte del producto: un consumidor real usa la API directamente.
    """
    demo_file = Path(__file__).parent / "static" / "demo.html"
    if not demo_file.exists():
        return JSONResponse(
            status_code=404,
            content={"detail": "La pagina de demo no esta disponible."},
        )
    return FileResponse(demo_file, media_type="text/html")


@app.get("/", include_in_schema=False)
async def root(request: Request):
    return {
        "service": settings.app_name,
        "version": app.version,
        "environment": settings.environment,
        "docs": "/docs",
        "demo": "/demo",
        "health": "/health/ready",
        "trace_id": getattr(request.state, "trace_id", None),
    }
