"""Configuración de la aplicación.

Toda la config viene de variables de entorno. Nada hardcodeado.
En producción, DATABASE_URL y API_KEYS se inyectan desde AWS Secrets Manager
vía la task definition de ECS (secrets, no environment).
"""
from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # --- App ---
    app_name: str = "infra-metrics-api"
    environment: Literal["local", "dev", "staging", "production"] = "local"
    log_level: str = "INFO"
    api_v1_prefix: str = "/api/v1"

    # --- Database ---
    # postgresql+asyncpg://user:pass@host:5432/db
    database_url: str = Field(
        default="postgresql+asyncpg://infra:infra@localhost:5432/infra_metrics"
    )
    # Ver docs/CAPACITY.md: pool x workers x tasks debe quedar por debajo
    # del 80% de max_connections de RDS incluso con el autoscaling al máximo.
    database_pool_size: int = 5
    database_max_overflow: int = 10
    database_pool_timeout: int = 30
    # Réplica de lectura. Si está vacío, se usa el primary para todo.
    database_read_url: str | None = None

    # --- Cache ---
    redis_url: str | None = "redis://localhost:6379/0"
    cache_ttl_closed_window: int = 86400   # ventanas cerradas: 24h
    cache_ttl_open_window: int = 30        # ventana en curso: 30s
    cache_ttl_catalog: int = 300           # services: 5 min

    # --- Auth ---
    # Formato: "key1:role1,key2:role2"  (role in {reader, writer, admin})
    # En prod viene de Secrets Manager.
    api_keys_raw: str = Field(default="", alias="API_KEYS")
    auth_enabled: bool = True

    # --- Limits ---
    max_range_days: int = 366
    max_datapoints: int = 1000
    default_page_size: int = 50
    max_page_size: int = 200

    # --- Rate limiting ---
    rate_limit_enabled: bool = True
    rate_limit_read_per_minute: int = 6000
    rate_limit_write_per_minute: int = 120

    # --- Observabilidad ---
    # Fracción de requests exitosas que se loguean. Errores y requests lentas
    # se loguean siempre. Ver docs/COST.md para la justificación del 10%.
    access_log_sample_rate: float = 0.1

    otel_enabled: bool = False
    otel_exporter_otlp_endpoint: str | None = None
    metrics_enabled: bool = True

    @field_validator("database_url")
    @classmethod
    def _validate_async_driver(cls, v: str) -> str:
        if v.startswith("postgresql://"):
            v = v.replace("postgresql://", "postgresql+asyncpg://", 1)
        return v

    @property
    def api_keys(self) -> dict[str, str]:
        """Parsea API_KEYS a {key: role}."""
        out: dict[str, str] = {}
        for pair in filter(None, (p.strip() for p in self.api_keys_raw.split(","))):
            if ":" in pair:
                key, role = pair.split(":", 1)
                out[key.strip()] = role.strip()
        return out

    @property
    def read_url(self) -> str:
        return self.database_read_url or self.database_url

    @property
    def is_production(self) -> bool:
        return self.environment == "production"


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
