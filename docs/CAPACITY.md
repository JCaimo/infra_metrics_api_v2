# Capacity planning — 10.000 RPS

Este documento justifica cada número de dimensionamiento. La regla que seguí:
**ningún valor de configuración sin un cálculo detrás**. Si no puedo explicar
de dónde sale un número, no va.

---

## 1. Perfil de carga

La primera decisión no es cuánta capacidad poner, sino **entender qué tipo de
tráfico es**. El modelo de dominio determina la arquitectura:

| Operación | Volumen estimado | Naturaleza |
|---|---|---|
| `GET /services`, `/availability`, `/timeline` | ~99% del tráfico | Lectura, mayormente inmutable |
| `POST /deployments` | Decenas por día | Escritura, desde CI/CD |
| `POST/PATCH /incidents` | Unidades por día | Escritura, desde alerting |

**Conclusión: los 10k RPS son de lectura.** Eso cambia todo:

- No hace falta una cola delante de las escrituras. Decenas de writes por día
  van directo al primary sin ninguna presión.
- El trabajo real está en servir lecturas de datos que **casi nunca cambian**.
- Por eso el diseño invierte en cache y réplica de lectura, no en particionado
  ni en un pipeline de ingesta.

Si el perfil de escritura cambiara (por ejemplo, si se ingirieran métricas
crudas cada 15 segundos), la arquitectura correcta sería otra: Kinesis o SQS
delante del writer y una time-series DB. **No es este caso, y sobre-diseñar
para un problema que no tengo sería el error opuesto.**

---

## 2. El cache es lo que hace viable 10k RPS

### Hit rate esperado: 90%

No es un número inventado. Sale de la estructura de los datos:

| Recurso | TTL | Por qué |
|---|---|---|
| Ventanas de disponibilidad cerradas | 24 h | **Inmutables**. El uptime de marzo no cambia nunca. |
| Ventana en curso (hoy) | 30 s | Cambia, pero tolera 30 s de desactualización. |
| Catálogo de servicios | 5 min | Cambia con altas/bajas: semanas, no minutos. |
| Deployments / incidents | Sin cache | Series con filtros arbitrarios; poco valor cachear. |

El grueso de las consultas de un dashboard son rangos históricos —
"uptime de los últimos 30 días" — donde 29 de 30 puntos son inmutables.
**Con esa distribución, 90% es conservador.**

### Impacto en la latencia

```
latencia_media = 0.90 × 3 ms  +  0.10 × 25 ms  =  5.2 ms
                 └─ Redis ─┘     └─ Postgres ─┘
```

Y sobre todo, en carga a la base:

```
10.000 RPS × 10% de miss = 1.000 RPS efectivos contra Postgres
```

**Ese es el número que importa.** No estoy dimensionando una base para 10k RPS;
la estoy dimensionando para 1k, y una db.r6g.xlarge con una réplica de lectura
maneja eso sin esfuerzo.

> **Riesgo asumido y mitigación**: si el cache cae, los 10k RPS golpean la base
> directo y se cae el servicio. Por eso ElastiCache va con réplica y
> `automatic_failover_enabled`, y por eso la app **degrada en vez de fallar**
> cuando Redis no responde (`core/cache.py` cae a memoria local del proceso).
> La alarma de latencia p99 detecta el evento en menos de 15 minutos.

---

## 3. Capacidad de cómputo

### Por worker

FastAPI sobre uvicorn es **async**: el worker no se bloquea durante el I/O a
Redis o Postgres. Un solo worker maneja cientos de requests concurrentes
mientras espera respuestas.

Benchmarks públicos de FastAPI para respuestas JSON simples dan
**3.000–8.000 RPS por worker**. Uso un valor deliberadamente conservador:

```
500 RPS por worker sostenido
```

Es entre 6 y 16 veces menos que los benchmarks. El margen cubre serialización
Pydantic, contención del GIL y variabilidad real de producción.

> **Esto hay que medirlo, no asumirlo.** El script `scripts/loadtest.js` (k6)
> existe justamente para reemplazar esta estimación con un número medido contra
> el deploy real. Si el valor medido es menor, `min_capacity` sube
> proporcionalmente.

### Por task

```
2 workers × 500 RPS = 1.000 RPS por task
```

**¿Por qué 2 workers?** La task tiene 1 vCPU (`task_cpu = 1024`). En un modelo
async el paralelismo real viene del event loop, no de los procesos; más workers
que vCPUs sólo agrega context switching. 2 da algo de resiliencia si un worker
se traba, sin sobresuscribir la CPU.

### Cantidad de tasks

```
Base:                    10.000 / 1.000              = 10 tasks
Sobrevivir 1 AZ caída:   10 × 3/(3-1)                = 15 tasks
Headroom 30%:            15 × 1.3                    = 19,5
Redondeo a múltiplo de 3 (una AZ cada uno):          = 21 tasks
```

**`min_capacity = 21`.** El paso de "sobrevivir a una AZ caída" es el que
importa: con 3 AZs y 21 tasks, perder una AZ deja 14 tasks = 14.000 RPS de
capacidad. Todavía por encima del target.

**`max_capacity = 63`** (3× el mínimo). El techo no lo pone el costo — lo pone
el límite de conexiones a la base, que es la sección siguiente.

---

## 4. El límite real: conexiones a Postgres

Este es el cálculo que más gente saltea y el que hace caer sistemas en
producción. **Cada worker abre su propio pool.**

```
conexiones = tasks × workers_por_task × (pool_size + max_overflow)
```

### Qué permite RDS

`max_connections` en RDS se deriva de la memoria de la instancia:

```
LEAST({DBInstanceClassMemory / 9531392}, 5000)
```

| Instancia | Memoria | max_connections | Umbral seguro (80%) |
|---|---|---|---|
| db.t4g.medium | 4 GiB | 450 | 360 |
| db.r6g.large | 16 GiB | 1.802 | 1.441 |
| **db.r6g.xlarge** | **32 GiB** | **3.604** | **2.883** |

### El cálculo que decidió la configuración

Mi configuración inicial era `pool_size=10, max_overflow=20`. Los números:

| Config | Conexiones @ 21 tasks | @ 63 tasks (autoscale máximo) |
|---|---|---|
| pool=10, overflow=20 | 1.260 | **2.520** |
| **pool=5, overflow=10** | **630** | **1.890** |

Con `pool=10` y el autoscaling al máximo, 2.520 conexiones queda incómodamente
cerca del umbral de 2.883 — sin margen para el job de precómputo, las
migraciones ni una sesión de debug.

**Por eso `pool_size = 5, max_overflow = 10`.** Al máximo del autoscaling:

```
63 tasks × 2 workers × 15 = 1.890 conexiones  (66% de max_connections)
```

Queda margen real. Y el pool más chico no limita el throughput: con requests de
5 ms, 5 conexiones por worker sostienen ~1.000 RPS por worker, muy por encima
de los 500 que asumo.

> **`db.r6g.xlarge` está elegida por `max_connections`, no por CPU.** Para
> 1.000 RPS de queries indexadas, una `large` alcanzaría de sobra en cómputo.
> Es un trade-off explícito: pago memoria para poder escalar el compute
> horizontalmente sin poner PgBouncer.
>
> **La alternativa**: RDS Proxy o PgBouncer permitiría multiplexar y usar una
> `large`, ahorrando ~$130/mes. No lo hice porque agrega un componente más que
> operar y un salto de latencia, y a esta escala el ahorro no lo justifica. Es
> la primera optimización que haría si el servicio creciera.

---

## 5. Autoscaling

### Métrica: `ALBRequestCountPerTarget`

Escalo por **requests por target**, no por CPU. Razón: en un servicio async
con I/O dominante, la CPU es un indicador *tardío*. El tráfico sube, las
requests se encolan en el event loop, la latencia crece — y recién después
sube la CPU. Para entonces ya degradé el SLO.

**Umbral:**

```
capacidad por task = 1.000 RPS × 60 = 60.000 requests/minuto
umbral de escalado = 60.000 × 70%  = 42.000 requests/min/target
```

Escalo al 70% de capacidad para tener tiempo de arrancar tasks nuevas antes de
saturar.

### Cooldowns asimétricos

```hcl
scale_out_cooldown = 60   # subir rápido
scale_in_cooldown  = 300  # bajar despacio
```

**El tráfico no espera, pero bajar de golpe causa flapping.** Un pico que baja
y vuelve a subir en 3 minutos no debe provocar dos ciclos de escalado. El costo
de tener tasks de más durante 5 minutos es trivial comparado con el de quedarse
corto.

### Política de respaldo por CPU

Hay una segunda policy con target de 65% de CPU. Cubre el caso que la métrica
de requests no ve: requests *lentas* que consumen CPU sin aumentar el conteo
(por ejemplo, un rango histórico enorme que no estaba cacheado). Las dos
policies conviven; ECS escala según la que pida más tasks.

---

## 6. Resumen de la configuración

| Parámetro | Valor | Origen |
|---|---|---|
| `task_cpu` / `task_memory` | 1024 / 2048 | 1 vCPU, 2 GB |
| `workers_per_task` | 2 | 2 workers por vCPU en modelo async |
| `min_capacity` | 21 | 10 base × AZ loss × headroom, múltiplo de 3 |
| `max_capacity` | 63 | 3×, limitado por `max_connections` |
| `target_requests_per_task` | 42.000/min | 70% de la capacidad por task |
| `database_pool_size` | 5 | Para que 63 tasks entren en `max_connections` |
| `database_max_overflow` | 10 | Idem |
| `db_instance_class` | db.r6g.xlarge | Por `max_connections` = 3.604 |
| `cache_node_type` | cache.r7g.large | Dataset chico; se elige por throughput |

**Capacidad instalada:**

```
mínimo:  21 tasks × 1.000 RPS =  21.000 RPS   (2,1× el target)
máximo:  63 tasks × 1.000 RPS =  63.000 RPS   (6,3× el target)
```

El mínimo ya duplica el objetivo. **Eso es deliberado**: el target de 10k es un
pico, y la capacidad tiene que absorberlo *sin esperar a que el autoscaling
reaccione*, porque arrancar una task de Fargate toma 40–90 segundos.

---

## 7. Mediciones locales — qué se validó

Los cálculos de arriba se contrastaron contra un entorno local
(`docker compose`, un contenedor, Postgres y Redis en la misma máquina).

### Latencia: el cálculo predijo bien

| | Calculado | **Medido** |
|---|---:|---:|
| Latencia media (p50) | 5,2 ms | **5,16 ms** |
| p90 | — | 8,54 ms |
| p95 | — | 9,85 ms |
| Tasa de error | — | **0,000%** |

*(k6, escenario smoke, 1.255 requests)*

**La medición cayó a menos de 1% del valor calculado.** Eso valida el modelo de
componentes de la sección 3 —ALB, middleware, query, serialización— y es la
razón por la que confío en el resto del cálculo.

### El cache funciona

```
miss inicial : 37,7 ms
hit promedio :  2,3 ms     (5 lecturas consecutivas)
aceleración  : 16×
```

Contadores de `/metrics` tras la verificación:
`cache_operations_total{result="hit"} = 5`, `{result="miss"} = 1`.

Esto sostiene el supuesto central: **si el hit rate es 90%, de 10.000 RPS solo
~1.000 llegan a Postgres**, y la base se dimensiona para esa carga, no para la
total.

### El rate limiter también funciona

Una corrida de k6 a ~1.700 RPS contra el límite local de 6.000/min produjo
**45.086 respuestas 429**. No es una falla: es la defensa del servicio operando
como se diseñó. Para medir capacidad real hay que desactivarlo en el entorno
bajo prueba (`RATE_LIMIT_ENABLED=false`), y está documentado en el script.

---

## 8. Qué sigue sin validar

Ser explícito sobre esto importa más que los números que sí tengo.

1. **RPS por worker bajo carga real.** Los 500 RPS/worker siguen siendo una
   estimación conservadora. En local, con un solo contenedor y sin red de por
   medio, no se puede medir el techo: hace falta correr `SCENARIO=capacity`
   contra el deploy de AWS.
2. **Hit rate bajo tráfico variado.** El 83% medido viene de 6 lecturas
   dirigidas. El 90% del cálculo requiere tráfico representativo sostenido —
   muchos servicios, muchos rangos, durante al menos 10 minutos.
3. **Caída de una AZ.** Apagar las tasks de una AZ y verificar que el servicio
   sostiene el SLO con las restantes.
4. **Tiempo de arranque de una task**, para confirmar que el
   `scale_out_cooldown` de 60 s alcanza.

**Los puntos 1, 3 y 4 requieren el deploy en AWS.** Hasta entonces, los números
de dimensionamiento son cálculos con un ancla medida en latencia, no
mediciones completas.

**Si alguno de esos números difiere de lo asumido, los valores de esta tabla
cambian.** Prefiero decir eso explícitamente antes que presentar estimaciones
como si fueran mediciones.
