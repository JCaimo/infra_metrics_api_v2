"""Tests de endpoints: contratos, errores y reglas de negocio."""
from datetime import datetime, timedelta, timezone

import pytest

UTC = timezone.utc

SERVICE = {
    "id": "svc_test",
    "name": "test-service",
    "team": "platform",
    "tier": "critical",
    "slo_target": 99.9,
    "dependencies": [],
}


@pytest.fixture
async def service(client):
    resp = await client.post("/api/v1/services", json=SERVICE)
    assert resp.status_code == 201
    return resp.json()["data"]


class TestHealth:
    async def test_liveness_no_depende_de_la_base(self, client):
        """Liveness debe responder 200 aunque la DB esté caída."""
        resp = await client.get("/health/live")
        assert resp.status_code == 200
        assert resp.json()["status"] == "alive"

    async def test_readiness_reporta_dependencias(self, client):
        resp = await client.get("/health/ready")
        assert resp.status_code in (200, 503)
        assert "checks" in resp.json()

    async def test_metrics_expone_formato_prometheus(self, client):
        resp = await client.get("/metrics")
        assert resp.status_code == 200
        assert "http_requests_total" in resp.text


class TestServices:
    async def test_crear_y_listar(self, client, service):
        resp = await client.get("/api/v1/services")
        assert resp.status_code == 200
        body = resp.json()
        assert body["pagination"]["total"] == 1
        assert body["data"][0]["id"] == "svc_test"

    async def test_id_invalido_es_rechazado(self, client):
        bad = {**SERVICE, "id": "no-tiene-prefijo"}
        resp = await client.post("/api/v1/services", json=bad)
        assert resp.status_code == 422

    async def test_duplicado_devuelve_409(self, client, service):
        resp = await client.post("/api/v1/services", json=SERVICE)
        assert resp.status_code == 409
        assert resp.json()["type"].endswith("/conflict")

    async def test_servicio_inexistente_devuelve_problem_json(self, client):
        resp = await client.get("/api/v1/services/svc_no_existe")
        assert resp.status_code == 404
        body = resp.json()
        assert body["status"] == 404
        assert "trace_id" in body
        assert body["instance"] == "/api/v1/services/svc_no_existe"

    async def test_filtro_por_equipo(self, client, service):
        assert (await client.get("/api/v1/services?team=platform")).json()[
            "pagination"]["total"] == 1
        assert (await client.get("/api/v1/services?team=otro")).json()[
            "pagination"]["total"] == 0


class TestDeployments:
    async def test_crear_deployment(self, client, service):
        resp = await client.post("/api/v1/deployments", json={
            "service_id": "svc_test",
            "version": "v1.0.0",
            "status": "success",
            "initiated_by": "ci-pipeline",
            "commit_sha": "abc123",
        })
        assert resp.status_code == 201
        assert resp.headers["Location"].endswith(resp.json()["data"]["id"])

    async def test_idempotencia_no_duplica(self, client, service):
        payload = {
            "service_id": "svc_test",
            "version": "v1.0.0",
            "status": "success",
            "initiated_by": "ci-pipeline",
            "commit_sha": "abc123",
        }
        headers = {"Idempotency-Key": "pipeline-run-42"}

        first = await client.post("/api/v1/deployments", json=payload, headers=headers)
        second = await client.post("/api/v1/deployments", json=payload, headers=headers)

        assert first.status_code == 201
        assert second.status_code == 200
        assert second.headers.get("X-Idempotent-Replay") == "true"
        assert first.json()["data"]["id"] == second.json()["data"]["id"]

        listing = await client.get("/api/v1/deployments?service_id=svc_test")
        assert len(listing.json()["data"]) == 1

    async def test_deployment_de_servicio_inexistente(self, client):
        resp = await client.post("/api/v1/deployments", json={
            "service_id": "svc_fantasma",
            "version": "v1",
            "status": "success",
            "initiated_by": "ci",
        })
        assert resp.status_code == 404

    async def test_paginacion_por_cursor(self, client, service):
        for i in range(5):
            await client.post("/api/v1/deployments", json={
                "service_id": "svc_test",
                "version": f"v1.0.{i}",
                "status": "success",
                "initiated_by": "ci",
                "commit_sha": f"sha{i}",
            })

        first = await client.get("/api/v1/deployments?page_size=2")
        body = first.json()
        assert len(body["data"]) == 2
        assert body["pagination"]["has_more"] is True

        cursor = body["pagination"]["next_cursor"]
        second = await client.get(f"/api/v1/deployments?page_size=2&cursor={cursor}")
        assert len(second.json()["data"]) == 2
        # Sin solapamiento entre páginas
        ids_first = {d["id"] for d in body["data"]}
        ids_second = {d["id"] for d in second.json()["data"]}
        assert not (ids_first & ids_second)

    async def test_cursor_corrupto_devuelve_400(self, client, service):
        resp = await client.get("/api/v1/deployments?cursor=basura!!!")
        assert resp.status_code == 400


class TestIncidents:
    async def test_ciclo_de_vida_completo(self, client, service):
        created = await client.post("/api/v1/incidents", json={
            "service_id": "svc_test",
            "title": "Errores 5xx elevados",
            "severity": "sev1",
            "source": "alertmanager",
        })
        assert created.status_code == 201
        incident_id = created.json()["data"]["id"]
        assert created.json()["data"]["status"] == "open"

        mitigated = await client.patch(
            f"/api/v1/incidents/{incident_id}", json={"status": "mitigated"}
        )
        assert mitigated.json()["data"]["status"] == "mitigated"
        assert mitigated.json()["data"]["mitigated_at"] is not None

        resolved = await client.patch(
            f"/api/v1/incidents/{incident_id}", json={"status": "resolved"}
        )
        assert resolved.json()["data"]["status"] == "resolved"
        assert resolved.json()["data"]["duration_seconds"] is not None

    async def test_no_se_puede_reabrir_un_incidente_resuelto(self, client, service):
        created = await client.post("/api/v1/incidents", json={
            "service_id": "svc_test", "title": "X", "severity": "sev2",
        })
        incident_id = created.json()["data"]["id"]
        await client.patch(f"/api/v1/incidents/{incident_id}", json={"status": "resolved"})

        resp = await client.patch(
            f"/api/v1/incidents/{incident_id}", json={"status": "open"}
        )
        assert resp.status_code == 409
        body = resp.json()
        assert body["type"].endswith("/invalid-state-transition")
        assert "allowed_transitions" in body

    async def test_sev1_marca_el_servicio_como_down(self, client, service):
        await client.post("/api/v1/incidents", json={
            "service_id": "svc_test", "title": "Caída total", "severity": "sev1",
        })
        detail = await client.get("/api/v1/services/svc_test")
        assert detail.json()["data"]["current_status"] == "down"

    async def test_resolver_devuelve_el_servicio_a_healthy(self, client, service):
        created = await client.post("/api/v1/incidents", json={
            "service_id": "svc_test", "title": "Caída", "severity": "sev1",
        })
        await client.patch(
            f"/api/v1/incidents/{created.json()['data']['id']}",
            json={"status": "resolved"},
        )
        detail = await client.get("/api/v1/services/svc_test")
        assert detail.json()["data"]["current_status"] == "healthy"

    async def test_body_vacio_es_rechazado(self, client, service):
        created = await client.post("/api/v1/incidents", json={
            "service_id": "svc_test", "title": "X", "severity": "sev3",
        })
        resp = await client.patch(
            f"/api/v1/incidents/{created.json()['data']['id']}", json={}
        )
        assert resp.status_code == 422


class TestAvailability:
    async def test_servicio_sin_incidentes_tiene_100_por_ciento(self, client, service):
        resp = await client.get("/api/v1/services/svc_test/availability")
        assert resp.status_code == 200
        body = resp.json()
        assert body["data"]["uptime_percentage"] == 100.0
        assert body["data"]["slo_status"] == "meeting"

    async def test_meta_declara_la_fuente_del_dato(self, client, service):
        resp = await client.get("/api/v1/services/svc_test/availability")
        meta = resp.json()["meta"]
        assert meta["source"] in ("precomputed", "realtime", "mixed")
        assert "is_partial" in meta

    async def test_rango_excesivo_devuelve_400_con_detalle(self, client, service):
        resp = await client.get(
            "/api/v1/services/svc_test/availability?from=2015-01-01&to=2026-01-01"
        )
        assert resp.status_code == 400
        body = resp.json()
        assert body["type"].endswith("/invalid-time-range")
        assert body["max_range_days"] == 366

    async def test_from_posterior_a_to_es_rechazado(self, client, service):
        resp = await client.get(
            "/api/v1/services/svc_test/availability?from=2026-06-30&to=2026-06-01"
        )
        assert resp.status_code == 400

    async def test_incidente_reduce_el_uptime(self, client, service):
        now = datetime.now(UTC)
        started = now - timedelta(days=2)
        created = await client.post("/api/v1/incidents", json={
            "service_id": "svc_test",
            "title": "Caída",
            "severity": "sev1",
            "started_at": started.isoformat(),
        })
        await client.patch(
            f"/api/v1/incidents/{created.json()['data']['id']}",
            json={
                "status": "resolved",
                "resolved_at": (started + timedelta(hours=4)).isoformat(),
            },
        )
        resp = await client.get("/api/v1/services/svc_test/availability")
        assert resp.json()["data"]["uptime_percentage"] < 100.0
        assert resp.json()["data"]["slo_status"] == "breaching"


class TestTimeline:
    async def test_correlaciona_incidente_con_deploy_previo(self, client, service):
        now = datetime.now(UTC)
        deploy_time = now - timedelta(days=1)

        deploy = await client.post("/api/v1/deployments", json={
            "service_id": "svc_test",
            "version": "v2.0.0",
            "status": "success",
            "initiated_by": "ci-pipeline",
            "commit_sha": "deadbeef",
            "deployed_at": deploy_time.isoformat(),
        })
        deploy_id = deploy.json()["data"]["id"]

        await client.post("/api/v1/incidents", json={
            "service_id": "svc_test",
            "title": "Errores tras el deploy",
            "severity": "sev2",
            "started_at": (deploy_time + timedelta(minutes=10)).isoformat(),
        })

        resp = await client.get("/api/v1/services/svc_test/timeline")
        events = resp.json()["data"]["events"]
        assert len(events) >= 2

        incident_events = [e for e in events if e["type"] == "incident_started"]
        assert incident_events[0]["correlated_with"] == deploy_id

    async def test_eventos_vienen_ordenados_cronologicamente(self, client, service):
        now = datetime.now(UTC)
        for i in range(3):
            await client.post("/api/v1/deployments", json={
                "service_id": "svc_test",
                "version": f"v1.{i}.0",
                "status": "success",
                "initiated_by": "ci",
                "commit_sha": f"sha{i}",
                "deployed_at": (now - timedelta(days=i + 1)).isoformat(),
            })
        resp = await client.get("/api/v1/services/svc_test/timeline")
        timestamps = [e["timestamp"] for e in resp.json()["data"]["events"]]
        assert timestamps == sorted(timestamps)


class TestErrorContract:
    async def test_todos_los_errores_usan_problem_json(self, client):
        resp = await client.get("/api/v1/services/svc_inexistente")
        assert resp.headers["content-type"].startswith("application/problem+json")
        for field in ("type", "title", "status", "detail", "instance", "trace_id"):
            assert field in resp.json()

    async def test_toda_respuesta_lleva_trace_id(self, client):
        resp = await client.get("/health/live")
        assert "X-Trace-Id" in resp.headers

    async def test_respeta_el_trace_id_entrante(self, client):
        resp = await client.get("/health/live", headers={"X-Request-Id": "mi-trace-123"})
        assert resp.headers["X-Trace-Id"] == "mi-trace-123"


class TestDemoPage:
    """La pagina de demo es un extra para mostrar el dominio, no parte del
    producto. Se testea que exista y que no interfiera con la API."""

    async def test_la_pagina_se_sirve(self, client):
        resp = await client.get("/demo")
        assert resp.status_code == 200
        assert "text/html" in resp.headers["content-type"]

    async def test_no_aparece_en_el_openapi(self, client):
        """No debe ensuciar el contrato publico de la API."""
        schema = (await client.get("/openapi.json")).json()
        assert "/demo" not in schema["paths"]

    async def test_no_requiere_autenticacion(self, client):
        """La pagina en si es publica; las llamadas que hace desde el browser
        si llevan la API key."""
        resp = await client.get("/demo")
        assert resp.status_code == 200
