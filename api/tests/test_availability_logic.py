"""Tests de la lógica de cálculo de disponibilidad.

Sin base de datos: es lógica pura y es donde está el riesgo de error real.
"""
from datetime import datetime, timedelta, timezone

import pytest

from app.core.errors import InvalidTimeRangeError
from app.models.domain import Incident, IncidentSeverity
from app.schemas.availability import Granularity
from app.services.availability import (
    compute_downtime,
    resolve_granularity,
    validate_range,
    _slo_status,
    _uptime_pct,
)

UTC = timezone.utc


def make_incident(severity, started, resolved=None):
    inc = Incident()
    inc.severity = severity
    inc.started_at = started
    inc.resolved_at = resolved
    return inc


class TestComputeDowntime:
    def test_sev1_cuenta_el_100_por_ciento(self):
        start = datetime(2026, 6, 1, tzinfo=UTC)
        end = start + timedelta(days=1)
        inc = make_incident(
            IncidentSeverity.SEV1, start + timedelta(hours=2),
            start + timedelta(hours=3),
        )
        downtime, count = compute_downtime([inc], start, end, now=end)
        assert downtime == 3600
        assert count == 1

    def test_sev2_cuenta_la_mitad(self):
        start = datetime(2026, 6, 1, tzinfo=UTC)
        end = start + timedelta(days=1)
        inc = make_incident(
            IncidentSeverity.SEV2, start + timedelta(hours=2),
            start + timedelta(hours=4),
        )
        downtime, _ = compute_downtime([inc], start, end, now=end)
        assert downtime == 3600  # 2 horas * factor 0.5

    def test_sev3_y_sev4_no_descuentan(self):
        start = datetime(2026, 6, 1, tzinfo=UTC)
        end = start + timedelta(days=1)
        incidents = [
            make_incident(IncidentSeverity.SEV3, start, start + timedelta(hours=5)),
            make_incident(IncidentSeverity.SEV4, start, start + timedelta(hours=5)),
        ]
        downtime, count = compute_downtime(incidents, start, end, now=end)
        assert downtime == 0
        assert count == 0

    def test_incidente_que_cruza_el_borde_de_la_ventana(self):
        """Sólo debe contarse la porción que cae dentro de la ventana."""
        start = datetime(2026, 6, 2, tzinfo=UTC)
        end = start + timedelta(days=1)
        inc = make_incident(
            IncidentSeverity.SEV1,
            start - timedelta(hours=3),      # empezó el día anterior
            start + timedelta(hours=1),      # terminó dentro de esta ventana
        )
        downtime, _ = compute_downtime([inc], start, end, now=end)
        assert downtime == 3600

    def test_incidente_abierto_no_inventa_downtime_futuro(self):
        """Un incidente sin resolver cuenta hasta 'now', no hasta el fin de la ventana."""
        start = datetime(2026, 6, 1, tzinfo=UTC)
        end = start + timedelta(days=1)
        now = start + timedelta(hours=6)
        inc = make_incident(IncidentSeverity.SEV1, start + timedelta(hours=4), None)
        downtime, _ = compute_downtime([inc], start, end, now=now)
        assert downtime == 7200  # 2 horas, no 20

    def test_downtime_nunca_supera_la_ventana(self):
        start = datetime(2026, 6, 1, tzinfo=UTC)
        end = start + timedelta(days=1)
        incidents = [
            make_incident(IncidentSeverity.SEV1, start, end) for _ in range(5)
        ]
        downtime, _ = compute_downtime(incidents, start, end, now=end)
        assert downtime == 86400

    def test_sin_incidentes_no_hay_downtime(self):
        start = datetime(2026, 6, 1, tzinfo=UTC)
        downtime, count = compute_downtime([], start, start + timedelta(days=1),
                                           now=start + timedelta(days=1))
        assert downtime == 0
        assert count == 0


class TestGranularity:
    def test_no_degrada_si_el_rango_es_chico(self):
        start = datetime(2026, 6, 1, tzinfo=UTC)
        end = start + timedelta(days=30)
        gran, adjusted = resolve_granularity(start, end, Granularity.DAY)
        assert gran == Granularity.DAY
        assert adjusted is False

    def test_degrada_cuando_hay_demasiados_puntos(self):
        """5 años en granularidad diaria son ~1825 puntos: debe degradar."""
        start = datetime(2021, 1, 1, tzinfo=UTC)
        end = datetime(2026, 1, 1, tzinfo=UTC)
        gran, adjusted = resolve_granularity(start, end, Granularity.DAY)
        assert gran in (Granularity.WEEK, Granularity.MONTH)
        assert adjusted is True

    def test_hora_degrada_a_dia_en_rango_largo(self):
        start = datetime(2026, 1, 1, tzinfo=UTC)
        end = start + timedelta(days=90)
        gran, adjusted = resolve_granularity(start, end, Granularity.HOUR)
        assert gran != Granularity.HOUR
        assert adjusted is True


class TestValidateRange:
    def test_rechaza_from_posterior_a_to(self):
        start = datetime(2026, 6, 10, tzinfo=UTC)
        with pytest.raises(InvalidTimeRangeError):
            validate_range(start, start - timedelta(days=1))

    def test_rechaza_rango_mayor_al_maximo(self):
        start = datetime(2020, 1, 1, tzinfo=UTC)
        end = datetime(2026, 1, 1, tzinfo=UTC)
        with pytest.raises(InvalidTimeRangeError) as exc:
            validate_range(start, end)
        assert "excede el máximo" in exc.value.detail

    def test_acepta_un_anio(self):
        start = datetime(2025, 8, 1, tzinfo=UTC)
        validate_range(start, start + timedelta(days=300))


class TestSLO:
    def test_uptime_perfecto_cumple_el_slo(self):
        status, budget = _slo_status(100.0, 99.9)
        assert status == "meeting"
        assert budget == 100.0

    def test_uptime_por_debajo_del_target_incumple(self):
        status, _ = _slo_status(99.5, 99.9)
        assert status == "breaching"

    def test_budget_casi_consumido_marca_riesgo(self):
        # target 99.9 -> budget 0.1. uptime 99.92 consume el 80%.
        status, budget = _slo_status(99.92, 99.9)
        assert status == "at_risk"
        assert budget < 25

    def test_uptime_pct_redondea(self):
        assert _uptime_pct(0, 86400) == 100.0
        assert _uptime_pct(86400, 86400) == 0.0
        assert _uptime_pct(864, 86400) == 99.0


class TestBucketBounds:
    """Regresión de un bug real encontrado en pruebas manuales.

    El bug: cuando el cliente pide un rango sin 'to', el default es 'now', y el
    último bucket se truncaba exactamente en 'now'. La comparación 'b_end > now'
    daba False, así que el día en curso se reportaba como cerrado y
    meta.is_partial venía en false. El consumidor no tenía forma de saber que
    ese número todavía iba a cambiar.

    El arreglo: comparar contra el cierre NATURAL del bucket (medianoche), no
    contra el fin truncado.
    """

    def test_el_dia_en_curso_se_marca_parcial(self):
        from app.services.availability import _bucket_bounds

        now = datetime.now(UTC)
        start = now - timedelta(days=3)
        buckets = _bucket_bounds(start, now, Granularity.DAY)

        _, last_end, last_natural = buckets[-1]
        assert last_end <= now, "el fin efectivo no debe pasar de 'now'"
        assert last_natural > now, "el cierre natural de hoy es futuro"
        assert any(natural > now for _, _, natural in buckets)

    def test_un_rango_historico_no_tiene_buckets_parciales(self):
        from app.services.availability import _bucket_bounds

        now = datetime.now(UTC)
        start = now - timedelta(days=40)
        end = now - timedelta(days=10)
        buckets = _bucket_bounds(start, end, Granularity.DAY)

        assert not any(natural > now for _, _, natural in buckets)

    def test_los_buckets_cubren_el_rango_sin_huecos(self):
        from app.services.availability import _bucket_bounds

        start = datetime(2026, 6, 1, tzinfo=UTC)
        end = datetime(2026, 6, 10, tzinfo=UTC)
        buckets = _bucket_bounds(start, end, Granularity.DAY)

        assert buckets[0][0] == start
        assert buckets[-1][1] == end
        for i in range(len(buckets) - 1):
            assert buckets[i][2] == buckets[i + 1][0], "hay un hueco entre buckets"
