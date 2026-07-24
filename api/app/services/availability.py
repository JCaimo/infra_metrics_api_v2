"""Cálculo de disponibilidad — estrategia híbrida.

Regla central:
  - Días CERRADOS  -> se leen de availability_windows (precomputado por el job).
                      Inmutables => cache largo.
  - Día EN CURSO   -> se calcula al vuelo desde incidents.
                      Cambia => cache corto (30s).

Esto evita recalcular meses de historia en cada request sin servir datos viejos
para el día de hoy. El campo meta.source expone al consumidor qué recibió.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.datetimes import ensure_utc
from app.core.errors import InvalidTimeRangeError, NotFoundError
from app.models.domain import (
    SEVERITY_IMPACT_FACTOR,
    AvailabilityWindow,
    Deployment,
    Incident,
    IncidentSeverity,
    Service,
)
from app.schemas.availability import (
    AvailabilityMeta,
    AvailabilityPoint,
    AvailabilityResponse,
    DataSource,
    Granularity,
)

logger = logging.getLogger(__name__)

SECONDS_PER_DAY = 86_400

_GRANULARITY_SECONDS = {
    Granularity.HOUR: 3_600,
    Granularity.DAY: SECONDS_PER_DAY,
    Granularity.WEEK: SECONDS_PER_DAY * 7,
    Granularity.MONTH: SECONDS_PER_DAY * 30,
}

_ESCALATION = [Granularity.HOUR, Granularity.DAY, Granularity.WEEK, Granularity.MONTH]


def resolve_granularity(
    start: datetime, end: datetime, requested: Granularity
) -> tuple[Granularity, bool]:
    """Degrada la granularidad si el rango generaría demasiados puntos.

    En vez de rechazar un rango razonable con 400, devolvemos menos resolución
    y lo declaramos en meta.granularity_adjusted. El cliente siempre recibe algo
    útil y sabe que no es lo que pidió.
    """
    span = (end - start).total_seconds()
    idx = _ESCALATION.index(requested)
    for candidate in _ESCALATION[idx:]:
        if span / _GRANULARITY_SECONDS[candidate] <= settings.max_datapoints:
            return candidate, candidate != requested
    return Granularity.MONTH, True


def validate_range(start: datetime, end: datetime) -> None:
    if start >= end:
        raise InvalidTimeRangeError("El parámetro 'from' debe ser anterior a 'to'.")
    days = (end - start).days
    if days > settings.max_range_days:
        raise InvalidTimeRangeError(
            f"El rango solicitado ({days} días) excede el máximo de "
            f"{settings.max_range_days} días.",
            extra={"max_range_days": settings.max_range_days, "requested_days": days},
        )
    if start > datetime.now(timezone.utc) + timedelta(days=1):
        raise InvalidTimeRangeError("El rango solicitado está enteramente en el futuro.")


def _overlap_seconds(
    incident_start: datetime,
    incident_end: datetime | None,
    window_start: datetime,
    window_end: datetime,
    now: datetime,
) -> float:
    """Segundos de solapamiento entre un incidente y una ventana temporal.

    Un incidente abierto se considera activo hasta 'now' (no hasta el fin de la
    ventana): no inventamos downtime futuro.

    Los datetimes del incidente vienen de la base y pueden ser naive; los de la
    ventana se construyen en código y son aware. Se normalizan antes de operar.
    """
    incident_start = ensure_utc(incident_start)
    incident_end = ensure_utc(incident_end)
    effective_end = incident_end or min(now, window_end)
    lo = max(incident_start, window_start)
    hi = min(effective_end, window_end)
    return max(0.0, (hi - lo).total_seconds())


def compute_downtime(
    incidents: list[Incident],
    window_start: datetime,
    window_end: datetime,
    now: datetime | None = None,
) -> tuple[float, int]:
    """Downtime ponderado por severidad dentro de una ventana.

    SEV1 cuenta 100% del tiempo, SEV2 el 50% (degradación parcial).
    SEV3/SEV4 no descuentan disponibilidad: son ruido operativo.

    Nota: incidentes simultáneos suman por separado. Es una simplificación
    consciente — la alternativa (unión de intervalos) es más correcta pero
    requiere merge de rangos; está documentada como trade-off en el README.
    """
    now = now or datetime.now(timezone.utc)
    total = 0.0
    counted = 0
    for inc in incidents:
        factor = SEVERITY_IMPACT_FACTOR.get(inc.severity)
        if factor is None:
            continue
        seconds = _overlap_seconds(
            inc.started_at, inc.resolved_at, window_start, window_end, now
        )
        if seconds > 0:
            total += seconds * factor
            counted += 1
    span = (min(window_end, now) - window_start).total_seconds()
    return min(total, max(span, 0.0)), counted


def _uptime_pct(downtime: float, span: float) -> float:
    if span <= 0:
        return 100.0
    return round(max(0.0, (1 - downtime / span)) * 100, 4)


def _slo_status(uptime: float, target: float) -> tuple[str, float]:
    """Estado del SLO y error budget restante.

    error_budget_remaining = cuánto del presupuesto de error queda sin consumir.
    Si el target es 99.9%, el budget es 0.1%. Si el uptime real es 99.95%,
    consumiste la mitad => queda 50%.
    """
    budget = 100.0 - target
    if budget <= 0:
        return ("meeting" if uptime >= 100 else "breaching"), 0.0
    consumed = (100.0 - uptime) / budget
    remaining = round(max(0.0, (1 - consumed)) * 100, 2)
    if uptime < target:
        return "breaching", remaining
    if remaining < 25:
        return "at_risk", remaining
    return "meeting", remaining


def _bucket_bounds(
    start: datetime, end: datetime, granularity: Granularity
) -> list[tuple[datetime, datetime, datetime]]:
    """Divide el rango en buckets.

    Devuelve (inicio, fin_efectivo, fin_natural) por bucket:
      - fin_efectivo: truncado al 'end' pedido; es el que se usa para calcular.
      - fin_natural:  cuando el período REALMENTE cierra (medianoche, fin de
                      semana, etc.), sin truncar.

    Los dos hacen falta porque determinar si un bucket es parcial requiere
    compararlo contra su cierre natural, no contra el rango pedido. Si el
    cliente pide "hasta ahora", el fin efectivo del último bucket es 'now'
    exactamente, y compararlo contra 'now' daría siempre "cerrado" aunque el
    día esté a la mitad.
    """
    buckets: list[tuple[datetime, datetime, datetime]] = []
    cursor = start
    while cursor < end:
        if granularity == Granularity.HOUR:
            natural_end = (cursor + timedelta(hours=1)).replace(
                minute=0, second=0, microsecond=0
            )
        elif granularity == Granularity.DAY:
            natural_end = datetime.combine(
                cursor.date() + timedelta(days=1), time.min, tzinfo=timezone.utc
            )
        elif granularity == Granularity.WEEK:
            natural_end = cursor + timedelta(days=7)
        else:
            natural_end = cursor + timedelta(days=30)
        buckets.append((cursor, min(natural_end, end), natural_end))
        cursor = natural_end
    return buckets


class AvailabilityService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def _get_service(self, service_id: str) -> Service:
        svc = await self.session.get(Service, service_id)
        if svc is None:
            raise NotFoundError(f"El servicio '{service_id}' no existe.")
        return svc

    async def get_availability(
        self,
        service_id: str,
        start: datetime,
        end: datetime,
        granularity: Granularity,
    ) -> tuple[AvailabilityResponse, AvailabilityMeta]:
        validate_range(start, end)
        service = await self._get_service(service_id)

        effective_gran, adjusted = resolve_granularity(start, end, granularity)
        now = datetime.now(timezone.utc)
        today = now.date()

        # Frontera: todo lo anterior a hoy está cerrado y es precomputable.
        closed_cutoff = datetime.combine(today, time.min, tzinfo=timezone.utc)

        precomputed: dict[date, AvailabilityWindow] = {}
        if effective_gran != Granularity.HOUR and start < closed_cutoff:
            rows = await self.session.execute(
                select(AvailabilityWindow).where(
                    AvailabilityWindow.service_id == service_id,
                    AvailabilityWindow.window_date >= start.date(),
                    AvailabilityWindow.window_date < today,
                )
            )
            precomputed = {w.window_date: w for w in rows.scalars()}

        # Incidentes que solapan el rango (incluye los abiertos que empezaron antes).
        inc_rows = await self.session.execute(
            select(Incident).where(
                Incident.service_id == service_id,
                Incident.started_at < end,
                (Incident.resolved_at.is_(None)) | (Incident.resolved_at > start),
                Incident.severity.in_(list(SEVERITY_IMPACT_FACTOR.keys())),
            )
        )
        incidents = list(inc_rows.scalars())

        dep_rows = await self.session.execute(
            select(Deployment.deployed_at).where(
                Deployment.service_id == service_id,
                Deployment.deployed_at >= start,
                Deployment.deployed_at < end,
            )
        )
        deploy_times = list(dep_rows.scalars())

        points: list[AvailabilityPoint] = []
        used_precomputed = False
        used_realtime = False

        for b_start, b_end, b_natural_end in _bucket_bounds(start, end, effective_gran):
            # Un bucket es parcial si su período natural todavía no cerró.
            # Se compara contra el cierre natural, no contra b_end: cuando el
            # cliente pide "hasta ahora", b_end == now y la comparación directa
            # marcaría el día en curso como cerrado.
            is_partial = b_natural_end > now
            bucket_deploys = sum(1 for d in deploy_times if b_start <= d < b_end)

            # Ruta rápida: bucket diario cerrado con proyección disponible.
            if (
                effective_gran == Granularity.DAY
                and not is_partial
                and b_start.date() in precomputed
            ):
                w = precomputed[b_start.date()]
                points.append(
                    AvailabilityPoint(
                        period_start=w.window_date,
                        uptime_percentage=w.uptime_percentage,
                        downtime_seconds=w.downtime_seconds,
                        incident_count=w.incident_count,
                        deployment_count=w.deployment_count or bucket_deploys,
                        is_partial=False,
                    )
                )
                used_precomputed = True
                continue

            downtime, count = compute_downtime(incidents, b_start, b_end, now)
            span = (min(b_end, now) - b_start).total_seconds()
            points.append(
                AvailabilityPoint(
                    period_start=b_start.date() if effective_gran != Granularity.HOUR else b_start,
                    uptime_percentage=_uptime_pct(downtime, span),
                    downtime_seconds=int(downtime),
                    incident_count=count,
                    deployment_count=bucket_deploys,
                    is_partial=is_partial,
                )
            )
            used_realtime = True

        total_downtime = sum(p.downtime_seconds for p in points)
        total_span = (min(end, now) - start).total_seconds()
        overall = _uptime_pct(total_downtime, total_span)
        status, budget = _slo_status(overall, service.slo_target)
        any_partial = any(p.is_partial for p in points)

        source = (
            DataSource.MIXED
            if used_precomputed and used_realtime
            else DataSource.PRECOMPUTED
            if used_precomputed
            else DataSource.REALTIME
        )

        response = AvailabilityResponse.model_validate(
            {
                "service_id": service_id,
                "from": start,
                "to": end,
                "granularity": effective_gran,
                "uptime_percentage": overall,
                "total_downtime_seconds": int(total_downtime),
                "incident_count": len({i.id for i in incidents}),
                "slo_target": service.slo_target,
                "slo_status": status,
                "error_budget_remaining_pct": budget,
                "windows": points,
            }
        )
        meta = AvailabilityMeta(
            computed_at=now,
            source=source,
            is_partial=any_partial,
            granularity_adjusted=adjusted,
            requested_granularity=granularity if adjusted else None,
        )
        return response, meta
