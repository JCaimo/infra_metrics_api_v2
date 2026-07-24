"""Tests del sampling de logs de acceso.

La lógica importa porque un error acá significa perder los logs que se
necesitan para diagnosticar un incidente, o pagar de más por CloudWatch.
"""
import pytest

from app.core.observability import SLOW_REQUEST_THRESHOLD_SECONDS, _should_log


class TestLogSampling:
    def test_los_errores_siempre_se_loguean(self, monkeypatch):
        from app.core import observability

        monkeypatch.setattr(observability.settings, "access_log_sample_rate", 0.0)
        for status in (400, 401, 404, 409, 422, 429, 500, 503):
            assert _should_log(status, 0.01) is True

    def test_las_requests_lentas_siempre_se_loguean(self, monkeypatch):
        """Una request lenta que devolvió 200 es el caso más difícil de
        reproducir después. No se puede samplear."""
        from app.core import observability

        monkeypatch.setattr(observability.settings, "access_log_sample_rate", 0.0)
        assert _should_log(200, SLOW_REQUEST_THRESHOLD_SECONDS) is True
        assert _should_log(200, SLOW_REQUEST_THRESHOLD_SECONDS + 1) is True

    def test_rate_cero_descarta_exitos_rapidos(self, monkeypatch):
        from app.core import observability

        monkeypatch.setattr(observability.settings, "access_log_sample_rate", 0.0)
        assert _should_log(200, 0.01) is False

    def test_rate_uno_loguea_todo(self, monkeypatch):
        from app.core import observability

        monkeypatch.setattr(observability.settings, "access_log_sample_rate", 1.0)
        assert _should_log(200, 0.01) is True

    def test_la_tasa_de_muestreo_es_aproximadamente_correcta(self, monkeypatch):
        from app.core import observability

        monkeypatch.setattr(observability.settings, "access_log_sample_rate", 0.1)
        sampled = sum(_should_log(200, 0.01) for _ in range(20_000))
        ratio = sampled / 20_000
        assert 0.085 < ratio < 0.115, f"tasa medida {ratio}, esperada ~0.10"


class TestMetrics:
    async def test_las_metricas_usan_el_template_de_ruta(self, client):
        """Si las métricas usaran la URL concreta, cada service_id generaría
        una serie temporal nueva y la cardinalidad explotaría."""
        await client.post("/api/v1/services", json={
            "id": "svc_cardinality",
            "name": "test",
            "team": "platform",
            "tier": "standard",
        })
        for _ in range(3):
            await client.get("/api/v1/services/svc_cardinality")

        metrics = (await client.get("/metrics")).text
        assert "/api/v1/services/{service_id}" in metrics
        assert "svc_cardinality" not in metrics


class TestMultiprocessMetrics:
    """El modo multiproceso de Prometheus tiene requisitos que sólo fallan
    cuando la app corre con varios workers de gunicorn.

    Regresión de un bug encontrado en pruebas manuales: `/metrics` devolvía
    los contadores de UN worker al azar, no del servicio. Con 2 workers en
    local ya era confuso; en producción con 21 tasks x 2 workers = 42 procesos,
    cada scrape habría visto 1/42 de la actividad real.
    """

    def test_los_gauges_declaran_multiprocess_mode(self):
        """prometheus_client falla al arrancar si un Gauge no lo declara y
        PROMETHEUS_MULTIPROC_DIR está seteado."""
        from app.core import observability as obs

        for name in ("db_pool_in_use", "precompute_job_last_success_timestamp"):
            gauge = getattr(obs, name)
            mode = getattr(gauge, "_multiprocess_mode", None)
            assert mode, f"{name} no declara multiprocess_mode"
            assert mode in ("livesum", "max", "min", "sum", "mostrecent")

    def test_el_pool_usa_livesum(self):
        """Sumar los pools de todos los workers es lo que se compara contra
        max_connections de RDS. Ver docs/CAPACITY.md."""
        from app.core.observability import db_pool_in_use

        assert db_pool_in_use._multiprocess_mode == "livesum"

    def test_existe_el_hook_de_limpieza(self):
        """Sin él, gunicorn reciclando workers dejaría archivos huérfanos
        cuyos contadores seguirían sumando al total indefinidamente."""
        from app.core.observability import cleanup_worker_metrics

        assert callable(cleanup_worker_metrics)
        cleanup_worker_metrics(999999)  # no debe lanzar si el modo está off

    def test_render_metrics_funciona_en_ambos_modos(self):
        from app.core.observability import render_metrics

        response = render_metrics()
        assert response.status_code == 200
        assert b"http_requests_total" in response.body
