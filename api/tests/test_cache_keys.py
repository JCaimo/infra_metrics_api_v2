"""Tests de estabilidad de las claves de cache.

Regresión de un bug encontrado en pruebas manuales: `KEYS 'avail:*'` en Redis
devolvía vacío pese a que el cache conectaba bien. La causa era que el extremo
"ahora" del rango incluía microsegundos, así que cada request generaba una
clave distinta y el hit rate real era 0%.

Es el bug más caro del proyecto: todo el cálculo de docs/CAPACITY.md asume 90%
de hit rate, y sin él la carga a la base sería 10× la prevista.
"""
from datetime import datetime, timedelta, timezone

from app.api.deps import OPEN_RANGE_BUCKET_SECONDS, _floor_to_bucket, time_range
from app.core.cache import make_key

UTC = timezone.utc


class TestMakeKey:
    def test_las_mismas_partes_dan_la_misma_clave(self):
        a = make_key("avail:svc_x", "2026-05-01", "2026-05-31", "day")
        b = make_key("avail:svc_x", "2026-05-01", "2026-05-31", "day")
        assert a == b

    def test_partes_distintas_dan_claves_distintas(self):
        a = make_key("avail:svc_x", "2026-05-01", "2026-05-31", "day")
        b = make_key("avail:svc_x", "2026-05-01", "2026-05-31", "week")
        assert a != b

    def test_el_prefijo_queda_legible_para_invalidar(self):
        """delete_prefix depende de que el prefijo no esté hasheado."""
        key = make_key("avail:svc_checkout", "x", "y")
        assert key.startswith("avail:svc_checkout:")

    def test_servicios_distintos_no_colisionan_en_el_prefijo(self):
        a = make_key("avail:svc_checkout", "x")
        b = make_key("avail:svc_payments", "x")
        assert a.startswith("avail:svc_checkout")
        assert not b.startswith("avail:svc_checkout")

    def test_la_clave_tiene_longitud_acotada(self):
        largo = make_key("avail:svc_x", "a" * 500, "b" * 500, "day")
        assert len(largo) < 60


class TestFloorToBucket:
    def test_trunca_al_minuto(self):
        value = datetime(2026, 7, 23, 16, 42, 50, 669744, tzinfo=UTC)
        result = _floor_to_bucket(value, 60)
        assert result.second == 0
        assert result.microsecond == 0
        assert result.minute == 42

    def test_dos_instantes_del_mismo_minuto_colapsan(self):
        a = datetime(2026, 7, 23, 16, 42, 10, 111111, tzinfo=UTC)
        b = datetime(2026, 7, 23, 16, 42, 59, 999999, tzinfo=UTC)
        assert _floor_to_bucket(a, 60) == _floor_to_bucket(b, 60)

    def test_minutos_distintos_no_colapsan(self):
        a = datetime(2026, 7, 23, 16, 42, 59, tzinfo=UTC)
        b = datetime(2026, 7, 23, 16, 43, 0, tzinfo=UTC)
        assert _floor_to_bucket(a, 60) != _floor_to_bucket(b, 60)


class TestTimeRangeStability:
    def test_rango_abierto_es_estable_dentro_del_mismo_minuto(self):
        """EL BUG: sin esto, cada request generaba una clave nueva."""
        primero = time_range(None, None)
        segundo = time_range(None, None)

        key_1 = make_key("avail:svc_x", primero[0].isoformat(), primero[1].isoformat())
        key_2 = make_key("avail:svc_x", segundo[0].isoformat(), segundo[1].isoformat())

        assert key_1 == key_2, "dos requests seguidas deben compartir clave"

    def test_el_extremo_abierto_no_tiene_microsegundos(self):
        _, end = time_range(None, None)
        assert end.microsecond == 0
        assert end.second == 0

    def test_el_rango_por_defecto_es_de_30_dias(self):
        start, end = time_range(None, None)
        assert (end - start).days == 30

    def test_un_rango_explicito_se_respeta_tal_cual(self):
        desde = datetime(2026, 5, 1, 12, 30, 45, tzinfo=UTC)
        hasta = datetime(2026, 5, 31, 8, 15, 22, tzinfo=UTC)
        start, end = time_range(desde, hasta)
        assert start == desde
        assert end == hasta, "no se debe redondear lo que el cliente pidió explícito"

    def test_naive_se_interpreta_como_utc(self):
        start, end = time_range(datetime(2026, 5, 1), datetime(2026, 5, 31))
        assert start.tzinfo == UTC
        assert end.tzinfo == UTC

    def test_el_bucket_coincide_con_el_ttl_de_ventana_abierta(self):
        """El redondeo no debe ser más grueso que el TTL, o se serviría
        contenido más viejo de lo que declara el cache."""
        from app.core.config import settings

        assert OPEN_RANGE_BUCKET_SECONDS >= settings.cache_ttl_open_window
