# Uso de IA en este challenge

El challenge dice: *"opcional: si usaste IA, qué y cómo"*. Usé IA de forma
intensiva. Este documento explica **cómo**, porque la diferencia entre usar IA
con criterio y sin criterio es lo que se nota en la defensa.

**Regla que seguí**: si no lo puedo explicar línea por línea, no va al repo.

---

## 1. Dónde la IA aportó y dónde no

| Área | Aporte | Qué hice yo |
|---|---|---|
| Boilerplate (Dockerfile, estructura, envelopes) | **Alto** | Revisar y ajustar |
| Sintaxis de Terraform, nombres de recursos | **Alto** | Verificar contra la doc de AWS |
| Estructura de tests y casos borde | **Alto** | Definir qué probar |
| Redacción de la documentación | **Alto** | Aportar el contenido y los números |
| **Modelo de dominio** | Bajo | **Decisión propia** |
| **Cálculos de capacidad y costo** | Bajo | **Los verifiqué ejecutando código** |
| **Trade-offs de arquitectura** | Medio | **Decisión propia, IA como contraparte** |

---

## 2. Los cálculos no se le preguntan a un LLM

Este es el punto más importante del documento.

Un LLM produce números plausibles. Plausible no es correcto, y en capacity
planning un número plausible pero equivocado es exactamente el tipo de error
que se descubre en producción.

**Lo que hice**: escribir scripts en Python y ejecutarlos.

```python
# Ejemplo real del proceso: verificación de la lógica de downtime
def compute_downtime(incidents, w_start, w_end, now):
    ...

# 12 casos borde, incluyendo:
#   - incidente que cruza el límite de la ventana
#   - incidente abierto que no debe inventar downtime futuro
#   - cap al tamaño de la ventana con incidentes simultáneos
# Resultado: 12/12 PASS
```

Los cálculos de `CAPACITY.md` y `COST.md` **salieron de scripts ejecutados**,
no de estimaciones generadas. Y eso cambió decisiones reales — ver la sección 4.

---

## 3. Cómo usé la IA como contraparte, no como oráculo

El uso más valioso no fue pedir código. Fue **pedir que atacara mis decisiones**:

> *"Soy un entrevistador senior de Mercado Libre. Atacá esta decisión de
> arquitectura. ¿Dónde se cae?"*

De ahí salieron tres cosas que terminaron en el diseño:

1. **La distinción liveness/readiness.** Mi primera versión tenía un solo
   `/health` que chequeaba la base. La objeción: *"si RDS parpadea, ECS mata
   todas las tasks y convertís una degradación en una caída total"*. Correcto.
   Ahora son dos endpoints con propósitos distintos.

2. **La explosión de cardinalidad en métricas.** Estaba etiquetando con la URL
   concreta. Con 500 servicios eso son 10.000 series temporales para lo que
   deberían ser 20. Ahora se usa el template de ruta, y hay un test que lo
   verifica.

3. **El fail-open del rate limiter.** Mi versión fallaba cerrado si Redis no
   respondía. A 10k RPS eso convierte una caída de cache en una caída total de
   la API. Ahora es fail-open, documentado.

**Ninguna de las tres es código que la IA escribió.** Son objeciones que me
hicieron cambiar decisiones propias.

---

## 4. Tres momentos donde verificar cambió el diseño

### 4.1 El cálculo de conexiones invalidó mi configuración

Mi configuración inicial: `pool_size=10, max_overflow=20`, y un factor de
seguridad muy conservador para la capacidad por worker.

Al ejecutar el cálculo:

```
129 tasks × 2 workers × 30 conexiones = 7.740 conexiones
db.r6g.2xlarge permite 5.000 → NO CABE
```

**Los números no cerraban contra ninguna instancia razonable.** El factor de
seguridad del 40% era absurdo para un servicio async con I/O dominante.

Recalculé con parámetros defendibles (500 RPS/worker, que sigue siendo 6-16×
menos que los benchmarks públicos de FastAPI):

```
21 tasks mínimo, 63 máximo
63 × 2 × 15 = 1.890 conexiones (66% de max_connections) → CABE
```

Y **actualicé el código y el Terraform** para que coincidieran: `pool_size` bajó
a 5, `min_capacity` a 21, `max_capacity` a 63, `db_instance_class` a
`r6g.xlarge`.

> Si no hubiera ejecutado ese cálculo, habría llevado a la defensa una
> configuración que no funciona, con la confianza de que sí.

### 4.2 El cálculo de costos reveló que el WAF domina la factura

Primera estimación completa:

| Concepto | Costo/mes |
|---|---:|
| WAF | **$15.768** |
| CloudWatch Logs | **$6.570** |
| ALB (LCU) | $1.722 |
| Fargate | $692 |

**El WAF cuesta 23 veces más que el cómputo.** Es completamente contraintuitivo
y no lo habría descubierto sin multiplicar 26.280 millones de requests por
$0,60 el millón.

Eso produjo tres decisiones documentadas en `COST.md`, y una de ellas la
**implementé en el código**: el sampling de logs de acceso.

### 4.3 Escribí un parser de HCL para verificar el Terraform

No tenía red en el entorno, así que no podía correr `terraform validate`.
En vez de asumir que el HCL estaba bien, escribí un verificador:

- Balance de delimitadores, manejando strings, heredocs y comentarios.
- Toda `var.X` usada en un módulo debe estar declarada.
- Todo argumento requerido (variable sin `default`) debe pasarse.
- Toda referencia `module.X.Y` debe apuntar a un output real.

Resultado: **24 archivos, 7 módulos, todo resuelve.** No reemplaza a
`terraform validate`, pero atrapa la clase de error más común.

---

## 5. Lo que descarté de lo que la IA propuso

Esto es lo que más diferencia el uso con criterio del uso sin criterio.

| Propuesta | Por qué la descarté |
|---|---|
| **Airflow / Step Functions para el precómputo** | Es un UPSERT sobre unos miles de filas. Una ECS Scheduled Task alcanza. Sobre-ingenierizar invita a la pregunta *"¿por qué tanta infra para esto?"* |
| **Aurora Serverless v2** | Para una carga con piso estable cuesta más que una instancia provisionada. Tiene sentido para cargas intermitentes; no es este caso |
| **Kinesis delante de las escrituras** | Son decenas de writes por día. Una cola acá resuelve un problema que no tengo |
| **Multi-región activo-activo** | El SLO de 99,9% se cumple con Multi-AZ. Multi-región es para 99,99% y multiplica costo y complejidad |
| **CRUD completo sobre todas las entidades** | Convierte la API en un ABM genérico sin dominio. Los eventos son append-only a propósito |
| **`readonlyRootFilesystem: true`** | Suena bien pero gunicorn escribe temporales. Lo habría puesto sin probar y habría fallado en producción |
| **OpenTelemetry activado** | Con un solo servicio agrega overhead para responder preguntas que los logs ya responden. Dejé el hook y documenté cuándo activarlo |
| **Comentarios línea por línea** | Los comentarios explican **por qué**, no **qué**. Un `# incrementa el contador` es ruido |

---

## 6. Errores que cometí durante el proceso

Para ser honesto sobre cómo fue realmente:

1. **Rompí un bloque de código con un `str.replace` mal armado.** Al refactorizar
   la construcción de `AvailabilityResponse` dejé un bloque mezclando sintaxis
   de dict y kwargs. Lo detecté verificando sintaxis después de cada cambio, no
   al final.

2. **Mi primer verificador de HCL daba falsos positivos** con interpolaciones
   `${...}` y heredocs. Tuve que escribir un parser que manejara strings y
   comentarios correctamente antes de poder confiar en el resultado.

3. **Usé `**{"from": start}` mezclado con kwargs.** Es sintaxis válida pero
   frágil. Lo cambié a `model_validate` con un dict explícito.

Ninguno de los tres habría aparecido si hubiera aceptado el código sin
verificarlo.

---

## 7. Lo que NO está verificado

**El código se ejecutó y aparecieron ocho bugs.** El entorno donde lo construí
no tenía red, así que la primera entrega fue verificada estructuralmente pero
nunca corrida. Al levantarla con `docker compose` y correr los tests, apareció
lo siguiente:

| # | Bug | Cómo apareció |
|---|---|---|
| 1 | `is_partial` siempre `false` | Prueba manual del endpoint |
| 2 | *(falso positivo — idempotencia OK)* | Ruido de zsh |
| 3 | `pool_size` rechazado por SQLite | `pytest` no arrancaba |
| 4 | `JSONB` no compila en SQLite | 29 tests fallando en setup |
| 5 | naive vs aware datetimes | 4 tests fallando |
| 6 | **Cache con 0% de hit rate** | `redis-cli KEYS` vacío |
| 7 | Terraform: `name_prefix` y no-ASCII | `terraform validate` |
| 8 | Falso positivo en el load test | Veredicto que no cerraba |

**El #6 es el más grave**: el cache conectaba, los logs decían `cache_connected`
y las métricas mostraban actividad, pero Redis estaba vacío. La clave incluía
`now()` con microsegundos, así que cada request escribía una entrada que nadie
volvía a leer. Sin ese fix, todo el cálculo de 10k RPS de `docs/CAPACITY.md`
se apoyaba en algo que no funcionaba.

Los bugs 3, 4 y 5 son la misma familia: **supuestos sobre el entorno que solo
se rompen al ejecutar**. El 7 es de otra clase — restricciones del provider de
AWS que ningún análisis sintáctico puede detectar.

### Estado tras la verificación

| Componente | Estado |
|---|---|
| `docker compose up` | **Funciona** |
| `pytest` | **78 tests pasan** |
| `terraform validate` | **Limpio** en 7 módulos + prod |
| Cache | **Medido**: 16× más rápido en hit |
| Latencia p50 | **Medida**: 5,16 ms vs 5,2 calculados |
| Deploy en AWS | **Pendiente** |
| Load test a 10k RPS | **Pendiente** — requiere el deploy |

Los números de dimensionamiento siguen siendo **cálculos**, pero ahora con un
ancla medida: la latencia real cayó a menos del 1% del valor predicho por el
modelo de componentes. Cada documento indica dónde termina el cálculo y empieza
la suposición.

---

## 8. Qué me llevo del proceso

**Lo que la IA hace bien**: acelerar la escritura, recordar sintaxis, generar
estructura de tests, actuar como contraparte crítica.

**Lo que no hace**: decidir. El modelo de dominio, el perfil de carga, qué
sobre-ingeniería evitar, qué trade-off tomar — eso no se delega, porque es
exactamente lo que hay que defender después.

**Lo más útil que hice**: no confiar. Cada número que importaba lo verifiqué
ejecutando código, y en dos casos eso invalidó decisiones que ya había tomado.
La IA es buena generando cosas plausibles; el trabajo es distinguir lo plausible
de lo correcto.
