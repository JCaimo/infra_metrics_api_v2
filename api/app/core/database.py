"""Engines async de SQLAlchemy. Primary para escritura, réplica para lectura."""
from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.core.config import settings


class Base(DeclarativeBase):
    pass


def _engine_kwargs(url: str) -> dict:
    """Argumentos de create_async_engine según el dialecto.

    SQLite (que usamos en los tests) monta StaticPool y rechaza los parámetros
    de pooling de QueuePool. Pasárselos hace fallar el arranque con un
    TypeError, así que se filtran acá en vez de duplicar la construcción del
    engine en el código de test.
    """
    common = {"echo": False}

    if url.startswith("sqlite"):
        return common

    return {
        **common,
        "pool_size": settings.database_pool_size,
        "max_overflow": settings.database_max_overflow,
        "pool_timeout": settings.database_pool_timeout,
        # Detecta conexiones muertas tras un failover de RDS.
        "pool_pre_ping": True,
        "pool_recycle": 1800,
    }


write_engine = create_async_engine(
    settings.database_url, **_engine_kwargs(settings.database_url)
)

# Si no hay réplica configurada, reutilizamos el primary. La app no cambia.
read_engine = (
    create_async_engine(settings.read_url, **_engine_kwargs(settings.read_url))
    if settings.database_read_url
    else write_engine
)

WriteSession = async_sessionmaker(write_engine, expire_on_commit=False, class_=AsyncSession)
ReadSession = async_sessionmaker(read_engine, expire_on_commit=False, class_=AsyncSession)


async def get_write_session() -> AsyncGenerator[AsyncSession, None]:
    async with WriteSession() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def get_read_session() -> AsyncGenerator[AsyncSession, None]:
    async with ReadSession() as session:
        yield session


async def dispose_engines() -> None:
    await write_engine.dispose()
    if read_engine is not write_engine:
        await read_engine.dispose()
