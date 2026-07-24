"""Tests de normalización de datetimes.

Regresión de un bug real: comparar un datetime que venía de la base (naive)
con uno que venía de Pydantic (aware) lanzaba

    TypeError: can't compare offset-naive and offset-aware datetimes

Apareció en cuatro tests de integración, pero el mismo patrón existía en cinco
lugares del código, incluidos caminos que corren en producción.
"""
from datetime import datetime, timedelta, timezone

from app.core.datetimes import ensure_utc, utcnow

UTC = timezone.utc


class TestEnsureUtc:
    def test_naive_se_interpreta_como_utc(self):
        result = ensure_utc(datetime(2026, 7, 23, 12, 0))
        assert result.tzinfo == UTC
        assert result.hour == 12, "no debe desplazar la hora, solo etiquetarla"

    def test_aware_utc_no_cambia(self):
        original = datetime(2026, 7, 23, 12, 0, tzinfo=UTC)
        assert ensure_utc(original) == original

    def test_otro_offset_se_convierte_a_utc(self):
        buenos_aires = timezone(timedelta(hours=-3))
        result = ensure_utc(datetime(2026, 7, 23, 9, 0, tzinfo=buenos_aires))
        assert result.hour == 12
        assert result.tzinfo == UTC

    def test_none_pasa_sin_cambios(self):
        assert ensure_utc(None) is None

    def test_permite_comparar_naive_con_aware(self):
        """El caso exacto que rompía en producción."""
        de_la_base = datetime(2026, 7, 21, 20, 37)          # naive
        del_payload = datetime(2026, 7, 22, 0, 37, tzinfo=UTC)  # aware

        import pytest

        with pytest.raises(TypeError):
            _ = del_payload < de_la_base

        assert ensure_utc(del_payload) > ensure_utc(de_la_base)

    def test_permite_restar_naive_con_aware(self):
        started = datetime(2026, 7, 21, 20, 0)               # naive
        resolved = datetime(2026, 7, 22, 0, 0, tzinfo=UTC)   # aware
        delta = ensure_utc(resolved) - ensure_utc(started)
        assert int(delta.total_seconds()) == 14_400  # 4 horas


class TestUtcnow:
    def test_siempre_devuelve_aware(self):
        assert utcnow().tzinfo == UTC
