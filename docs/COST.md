# Costo como variable de diseño

Este documento no es una tabla de precios. Es el registro de **cómo el costo
cambió decisiones de arquitectura**.

El hallazgo principal: a 10.000 RPS, el cómputo es lo barato. Fargate cuesta
$692/mes; el WAF cuesta $15.768. **Los servicios que cobran por request dominan
la factura, y ninguno de ellos aparece en un diagrama de arquitectura típico.**

---

## 1. El cálculo que cambió el diseño

Primera estimación, con la arquitectura tal como la había diseñado:

| Concepto | Costo/mes | % |
|---|---:|---:|
| **WAF** | $15.768 | 59% |
| **CloudWatch Logs** | $6.570 | 25% |
| **ALB (LCU)** | $1.722 | 6% |
| RDS primary Multi-AZ | $739 | 3% |
| ECS Fargate (24 tasks) | $692 | 3% |
| RDS read replica | $369 | 1% |
| ElastiCache | $301 | 1% |
| VPC Endpoints | $110 | <1% |
| Resto | $117 | <1% |
| **TOTAL** | **$26.784** | |

Los tres primeros son el 90% del costo, y los tres cobran **por request o por
volumen procesado**, no por capacidad. A 26.280 millones de requests mensuales,
cualquier costo por unidad se multiplica de forma brutal.

---

## 2. Tres decisiones que salieron de ese cálculo

### 2.1 CloudFront delante del ALB

**El problema**: WAF cobra $0,60 por millón de requests inspeccionadas. Con
26.280M requests/mes son $15.768.

**Lo que NO funciona**: sacar el WAF. Es exposición pública a internet; el WAF
es la primera línea contra SQLi, bots y abuso. No es negociable.

**Lo que sí funciona**: poner CloudFront adelante para que absorba tráfico en
el edge antes de que llegue al WAF. El WAF **no se mueve** a CloudFront — se
queda exactamente donde estaba, en el ALB. Un WAF con scope `CLOUDFRONT`
exige crearse en `us-east-1` sin importar la región del resto de la
infraestructura, lo que hubiera requerido un segundo provider aliased y, peor,
un segundo WAF cobrando aparte. Dejando el WAF regional intacto y solo
reduciendo cuánto tráfico lo alcanza, se logra el mismo ahorro con la mitad
de la complejidad.

```
Con 60% de hit rate en el edge:
  WAF (sin moverse, en el ALB) inspecciona 40% de 26.280M = 10.512M  →  $6.307
  CloudFront requests + transfer                                     →  $  240
  ──────────────────────────────────────────────────────────────────────────
  Ahorro neto                                                           $9.221/mes
```

**Qué se cachea**: dos rutas de lectura (`/availability` y `/timeline`), con
un TTL fijo de 60 segundos — no basado en `Cache-Control` del origen, porque
la aplicación todavía no emite ese header. Es la primera mejora pendiente:
que el endpoint de disponibilidad mande `Cache-Control` con el mismo criterio
que ya usa para Redis (24h si `meta.source` es `precomputed`, 30s si es
`mixed` o `realtime`), y que la política de cache de CloudFront pase a
respetar eso en vez de un TTL fijo.

**Trade-off asumido con el TTL fijo de 60s**: en el peor caso, un dato que en
Redis tendría 24 horas de vida útil (una ventana ya cerrada) puede quedar
"atascado" en el edge por hasta 60 segundos de más si cambia justo después de
cachearse — en la práctica irrelevante para datos que por definición no
cambian, pero es una imprecisión del diseño actual que vale la pena nombrar.

**Un detalle de seguridad no negociable**: la API key va en la clave de cache.
Sin eso, un acierto de cache serviría la respuesta de una key válida a un
cliente con una key distinta o inválida, sin volver a autenticar — el acierto
nunca toca el origen. Con la key en la clave, eso no puede pasar.

**Implementado en `iac/modules/cloudfront/`.** El security group del ALB
además ahora solo acepta tráfico desde los edge locations de CloudFront (vía
el prefix list administrado por AWS), así que nadie puede saltarse el cache
pegándole directo al balanceador.

### 2.2 Sampling de logs de acceso

**El problema**: un log estructurado por request, ~500 bytes, son 13.140 GB
mensuales. A $0,50/GB de ingesta: $6.570.

**La tentación**: bajar el nivel de log a WARNING. **Error** — se pierde
exactamente lo que sirve para diagnosticar a las 3am.

**La decisión**: samplear los accesos exitosos, conservar el 100% de los
errores.

| Estrategia | Volumen | Costo |
|---|---:|---:|
| Todo | 13.153 GB | $6.577 |
| **10% de éxitos + 100% de errores** | **1.327 GB** | **$664** |
| 1% de éxitos + 100% de errores | 145 GB | $72 |

Elijo **10%**: un décimo del tráfico exitoso sigue siendo 2.600 millones de
muestras mensuales, más que suficiente para análisis estadístico de latencia,
y conservo cada error con su `trace_id` completo.

**Por qué no 1%**: cuando alguien reporta "una request falló hace 20 minutos y
tengo el trace_id", quiero encontrarla. Con 1% de sampling, hay 99% de
probabilidad de que ese log no exista. Los errores siempre se guardan, pero
a veces el problema es una request lenta que devolvió 200.

### 2.3 Compresión para bajar LCUs del ALB

**El problema**: una LCU del ALB equivale a 1 GB/hora procesado. A 10k RPS con
respuestas de 8 KB son 295 LCU = $1.722/mes.

**La decisión**: `GZipMiddleware` con `minimum_size=1000` — ya está en
`app/main.py`. Las respuestas JSON con muchos puntos de disponibilidad
comprimen muy bien (3-4x).

| Tamaño de respuesta | LCU | Costo/mes |
|---|---:|---:|
| 8 KB (sin comprimir) | 295 | $1.722 |
| **2,5 KB (gzip)** | **92** | **$538** |

Ahorro: $1.184/mes por una línea de middleware.

**Trade-off**: gzip consume CPU en cada respuesta. Con `minimum_size=1000` sólo
se comprime lo que vale la pena; una respuesta de health check de 200 bytes no
paga el costo de CPU.

---

## 3. Costo después de las optimizaciones

| Concepto | Costo/mes |
|---|---:|
| WAF (detrás de CloudFront) | $6.307 |
| RDS primary Multi-AZ (r6g.xlarge) | $739 |
| CloudWatch (10% sampling) | $714 |
| ECS Fargate (24 tasks, ARM64) | $692 |
| ALB LCU (con gzip) | $538 |
| RDS read replica | $369 |
| ElastiCache (2× r7g.large) | $301 |
| CloudFront | $240 |
| VPC Endpoints | $110 |
| Data transfer | $45 |
| RDS storage (300 GB gp3) | $35 |
| ALB (fijo) | $16 |
| Secrets Manager / KMS / ECR | $3 |
| **TOTAL** | **$10.109** |

**$26.784 → $10.109. Reducción del 62%, sin tocar la capacidad ni el SLO.**

Costo unitario: **$0,385 por millón de requests**.

---

## 4. El número que realmente se factura

Todo lo anterior asume **10k RPS sostenidos las 24 horas**. Eso no es realista
para una API interna: 10k es el *pico*, no el promedio.

Patrón típico: pico durante 8 horas hábiles, ~20% del pico el resto del tiempo.

```
Factor de utilización = (8×5 + 0,2×(168−40)) / 168 = 0,39
```

| Tipo | Monto |
|---|---:|
| Costos fijos (cómputo, RDS, cache, endpoints) | $2.310 |
| Costos por uso × 0,39 | $3.045 |
| **TOTAL ESPERADO** | **$5.355/mes** |

**Este es el número que le diría al CTO.** Los $10.109 son el techo si el
tráfico fuera constante al pico; los $26.784 son lo que costaría sin haber
mirado la factura al diseñar.

---

## 5. Optimizaciones evaluadas y descartadas

### Fargate Spot para parte de las tasks
- **Ahorro**: ~$242/mes (50% de tasks en Spot, 70% de descuento)
- **Descartada porque**: Spot puede recuperar la capacidad con 2 minutos de
  aviso. El ahorro es el 2,4% de la factura; el riesgo de perder capacidad
  durante un pico no lo compensa. El módulo lo soporta
  (`fargate_spot_weight`) pero está en 0.

### RDS Proxy y bajar a `db.r6g.large`
- **Ahorro**: ~$554/mes
- **Descartada porque**: agrega un componente más que operar y un salto de
  latencia. El cálculo de `docs/CAPACITY.md` muestra que `xlarge` está elegida
  por `max_connections` (3.604), no por CPU. Con RDS Proxy multiplexando,
  `large` alcanzaría. **Es la primera optimización que haría si el servicio
  creciera**, no la primera que haría hoy.

### Savings Plans a 1 año
- **Ahorro**: ~$630/mes (35% sobre cómputo y RDS)
- **No descartada, pero fuera de alcance**: es una decisión financiera, no
  técnica. Requiere confianza en que la arquitectura no cambia en 12 meses.
  Recomendaría esperar 2-3 meses de operación real antes de comprometerse.

### Aurora Serverless v2
- **Descartada porque**: para una carga con piso estable (el servicio nunca
  baja a cero), Aurora Serverless cuesta más que una instancia provisionada.
  Tiene sentido para cargas intermitentes, que no es este caso.

---

## 6. Guardarraíles contra sorpresas

Presupuestar bien no sirve si nadie se entera cuando se rompe la previsión:

1. **AWS Budgets** con alerta al 80% y al 100% del presupuesto mensual.
2. **Alarma de anomalía de costo** (Cost Anomaly Detection) — detecta saltos
   que un umbral fijo no captura.
3. **`max_allocated_storage = 200`** en RDS: el autoscaling de storage tiene
   techo. Sin eso, un bug que escribe en loop puede generar una factura enorme.
4. **`max_capacity = 63`** en el autoscaling: el mismo principio aplicado al
   cómputo. Un ataque que pase el WAF no puede escalar indefinidamente.
5. **Tags obligatorios** (`Project`, `Environment`, `CostCenter`) en todos los
   recursos vía `default_tags` del provider, para poder atribuir el gasto.

---

## 7. Costo de desarrollar este challenge

Distinto del costo de operación. Lo que gasté yo:

| Escenario | Costo |
|---|---:|
| `terraform apply` → verificar → `destroy` (4-6 h por ciclo) | $3-6 por ciclo |
| 4 ciclos durante la semana | **$15-25** |
| Load test hacia 10k RPS (30 min, capacidad completa) | $10-20 |

**Trampas que evité:**
- Sin NAT Gateway (VPC endpoints en su lugar): la causa #1 de facturas sorpresa.
  Además cuestan menos ($110 vs $121) *y* reducen la superficie de exfiltración.
- Billing alarm en $20 configurada el primer día.
- `deletion_protection = false` y `skip_final_snapshot = true` en el ambiente
  descartable, para que `terraform destroy` no deje recursos huérfanos.

---

## 8. Fuentes y validez

Precios de **us-east-1, julio 2026**, tomados de las páginas públicas de AWS.
Los cálculos están en el historial de este repositorio y son reproducibles.

**Los números tienen incertidumbre**, y conviene ser explícito sobre dónde:

- **Alta confianza**: costos fijos por hora (Fargate, RDS, ElastiCache). Son
  precios de lista sin ambigüedad.
- **Confianza media**: LCUs del ALB. Dependen del tamaño real de respuesta, que
  estimé en 2,5 KB comprimido. Hay que medirlo.
- **Baja confianza**: el hit rate del 60% en CloudFront. Es una suposición
  basada en la estructura de los datos, no una medición. Si fuera 30%, el WAF
  costaría $11.038 en vez de $6.307 y el total subiría a ~$14.800.

**El hit rate de CloudFront es la variable de mayor impacto en la factura.**
Es lo primero que mediría en producción.
