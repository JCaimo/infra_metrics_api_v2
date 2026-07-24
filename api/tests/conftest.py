"""Fixtures de test. Usamos SQLite in-memory: los tests corren sin Docker.

Trade-off consciente: SQLite no soporta JSONB ni ON CONFLICT de Postgres, así
que los tests de precómputo y algunas constraints se validan por separado.
La lógica de negocio pura (cálculo de downtime, SLO, granularidad, cursores)
se testea sin base de datos, que es donde está el riesgo real.
"""
from __future__ import annotations

import os

os.environ.setdefault("AUTH_ENABLED", "false")
os.environ.setdefault("RATE_LIMIT_ENABLED", "false")
os.environ.setdefault("REDIS_URL", "")
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.database import Base, get_read_session, get_write_session
from app.main import app


@pytest_asyncio.fixture
async def engine():
    eng = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield eng
    await eng.dispose()


@pytest_asyncio.fixture
async def session(engine):
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s


@pytest_asyncio.fixture
async def client(engine):
    maker = async_sessionmaker(engine, expire_on_commit=False)

    async def _override():
        async with maker() as s:
            yield s
            await s.commit()

    app.dependency_overrides[get_read_session] = _override
    app.dependency_overrides[get_write_session] = _override

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c

    app.dependency_overrides.clear()
