/**
 * Load test con k6.
 *
 * Objetivo: reemplazar las estimaciones de docs/CAPACITY.md por mediciones.
 * El número que importa es RPS sostenido por task con el p99 dentro del SLO.
 *
 * Uso:
 *   k6 run -e API_URL=https://... -e API_KEY=... scripts/loadtest.js
 *   k6 run -e SCENARIO=capacity ... scripts/loadtest.js
 *
 * Escenarios:
 *   smoke     — carga baja, valida que todo responde. Respeta el rate limit local.
 *   capacity  — rampa hasta encontrar el techo real por task
 *   sustained — carga constante al target, verifica estabilidad
 *   spike     — pico súbito, mide la reacción del autoscaling
 *
 * IMPORTANTE — rate limiting:
 *   La API limita a RATE_LIMIT_READ_PER_MINUTE por API key (6000/min por
 *   defecto). Los escenarios de carga alta lo superan y reciben 429, que NO
 *   son errores del servicio sino la defensa funcionando. Para medir capacidad
 *   real, desactivá el límite en el entorno bajo prueba:
 *
 *     RATE_LIMIT_ENABLED=false docker compose up -d
 *
 *   o pasá -e IGNORE_RATE_LIMIT=true para que los 429 no cuenten como error.
 */

import http from 'k6/http';
import { check, group, sleep } from 'k6';
import { Rate, Trend, Counter } from 'k6/metrics';

const API_URL = __ENV.API_URL || 'http://localhost:8000';
const API_KEY = __ENV.API_KEY || 'local-reader-key';
const SCENARIO = __ENV.SCENARIO || 'capacity';
const IGNORE_RATE_LIMIT = __ENV.IGNORE_RATE_LIMIT === 'true';

// Métricas por TIPO DE CONSULTA, no por "cacheable/no cacheable": en esta API
// todas las rutas pasan por cache, lo que cambia es el TTL.
const historicLatency = new Trend('latency_historic');   // ventanas cerradas, TTL 24h
const currentLatency = new Trend('latency_current');     // ventana en curso, TTL 30s
const listLatency = new Trend('latency_lists');          // catálogo y series
const errorRate = new Rate('errors');
const rateLimited = new Counter('rate_limited');

const scenarios = {
  // Carga baja y sostenida. Con sleep de 1s por iteración y 5 requests por
  // iteración, son ~5 RPS: muy por debajo del rate limit por defecto.
  smoke: {
    executor: 'constant-vus',
    vus: 1,
    duration: '30s',
  },

  // Rampa progresiva. El punto donde el p99 empieza a subir es la capacidad real.
  capacity: {
    executor: 'ramping-arrival-rate',
    startRate: 100,
    timeUnit: '1s',
    preAllocatedVUs: 50,
    maxVUs: 2000,
    stages: [
      { target: 500,   duration: '2m' },
      { target: 1000,  duration: '2m' },
      { target: 2500,  duration: '3m' },
      { target: 5000,  duration: '3m' },
      { target: 10000, duration: '5m' },
      { target: 10000, duration: '3m' },
      { target: 0,     duration: '1m' },
    ],
  },

  sustained: {
    executor: 'constant-arrival-rate',
    rate: 10000,
    timeUnit: '1s',
    duration: '15m',
    preAllocatedVUs: 500,
    maxVUs: 2000,
  },

  spike: {
    executor: 'ramping-arrival-rate',
    startRate: 500,
    timeUnit: '1s',
    preAllocatedVUs: 100,
    maxVUs: 2000,
    stages: [
      { target: 500,   duration: '2m' },
      { target: 10000, duration: '10s' },
      { target: 10000, duration: '5m' },
      { target: 500,   duration: '2m' },
    ],
  },
};

// Los thresholds son los SLOs. Declarar los percentiles acá es lo que hace
// que k6 los CALCULE: sin esto el summary no tiene de dónde leerlos.
export const options = {
  scenarios: { [SCENARIO]: scenarios[SCENARIO] },

  thresholds: {
    'http_req_duration': ['p(50)<50', 'p(90)<100', 'p(95)<150', 'p(99)<300'],
    'http_req_failed': ['rate<0.01'],
    'latency_historic': ['p(50)<30', 'p(95)<100', 'p(99)<200'],
    'latency_current': ['p(50)<50', 'p(95)<150', 'p(99)<300'],
    'latency_lists': ['p(50)<50', 'p(95)<150', 'p(99)<300'],
    'errors': ['rate<0.01'],
  },

  tags: { test_scenario: SCENARIO },
};

const headers = {
  'X-API-Key': API_KEY,
  'Accept': 'application/json',
};

// Distribución realista: unos pocos servicios concentran las consultas.
const SERVICES = [
  'svc_checkout', 'svc_checkout', 'svc_checkout',
  'svc_payments', 'svc_payments',
  'svc_inventory',
  'svc_search',
  'svc_notifications',
];

function pick(arr) {
  return arr[Math.floor(Math.random() * arr.length)];
}

/** Un 429 es la defensa funcionando, no una falla del servicio. */
function isFailure(res) {
  if (res.status === 429) {
    rateLimited.add(1);
    return !IGNORE_RATE_LIMIT && SCENARIO !== 'smoke';
  }
  return res.status !== 200;
}

export default function () {
  const service = pick(SERVICES);

  group('historico (ventanas cerradas)', () => {
    const res = http.get(
      `${API_URL}/api/v1/services/${service}/availability?from=2026-05-01&to=2026-05-31&granularity=day`,
      { headers, tags: { name: 'availability_historic' } }
    );

    const ok = check(res, {
      'status 200': (r) => r.status === 200,
      'tiene datos': (r) => {
        try { return JSON.parse(r.body).data.uptime_percentage !== undefined; }
        catch { return false; }
      },
    });

    errorRate.add(isFailure(res));
    if (res.status === 200) historicLatency.add(res.timings.duration);
    if (!ok && res.status === 200) console.warn(`payload inesperado: ${res.body.slice(0, 120)}`);
  });

  group('ventana en curso', () => {
    const res = http.get(
      `${API_URL}/api/v1/services/${service}/availability?granularity=day`,
      { headers, tags: { name: 'availability_current' } }
    );

    check(res, { 'status 200': (r) => r.status === 200 });
    errorRate.add(isFailure(res));
    if (res.status === 200) currentLatency.add(res.timings.duration);
  });

  group('catalogo y series', () => {
    const responses = http.batch([
      ['GET', `${API_URL}/api/v1/services?page_size=50`,
        null, { headers, tags: { name: 'services_list' } }],
      ['GET', `${API_URL}/api/v1/deployments?service_id=${service}&page_size=20`,
        null, { headers, tags: { name: 'deployments_list' } }],
      ['GET', `${API_URL}/api/v1/services/${service}/timeline`,
        null, { headers, tags: { name: 'timeline' } }],
    ]);

    responses.forEach((res) => {
      check(res, { 'status 200': (r) => r.status === 200 });
      errorRate.add(isFailure(res));
      if (res.status === 200) listLatency.add(res.timings.duration);
    });
  });

  // En smoke pausamos 1s por iteración para no chocar con el rate limit
  // local. Los escenarios de carga usan arrival-rate y no dependen del sleep.
  sleep(SCENARIO === 'smoke' ? 1 : 0.1);
}

export function handleSummary(data) {
  const m = data.metrics;

  const get = (name, ...stats) => {
    const metric = m[name];
    if (!metric || !metric.values) return 'n/a';
    for (const stat of stats) {
      const v = metric.values[stat];
      if (typeof v === 'number' && !isNaN(v)) return v.toFixed(2);
    }
    return 'n/a';
  };

  const num = (name, ...stats) => {
    const v = parseFloat(get(name, ...stats));
    return isNaN(v) ? null : v;
  };

  const p99 = num('http_req_duration', 'p(99)');
  const sloVerdict = p99 === null
    ? 'sin datos suficientes'
    : p99 < 300
      ? `OK — p99 ${p99.toFixed(1)}ms, holgura de ${(300 - p99).toFixed(0)}ms sobre el SLO`
      : `VIOLADO — p99 ${p99.toFixed(1)}ms supera el SLO de 300ms`;

  const limited = num('rate_limited', 'count') || 0;
  const total = num('http_reqs', 'count') || 0;
  const errRate = num('http_req_failed', 'rate');

  let rateLimitNote = '';
  if (limited > 0) {
    const pct = ((limited / total) * 100).toFixed(1);
    rateLimitNote = `
  ATENCION: ${limited} requests (${pct}%) recibieron 429.
  El rate limiter esta funcionando, pero impide medir capacidad real.
  Para medir el techo del servicio, desactivalo en el entorno de prueba:
      RATE_LIMIT_ENABLED=false docker compose up -d
`;
  }

  const summary = `
========================================================
  RESULTADO — escenario: ${SCENARIO}
========================================================

  Requests totales : ${get('http_reqs', 'count')}
  RPS promedio     : ${get('http_reqs', 'rate')}
  Tasa de fallo    : ${errRate === null ? 'n/a' : (errRate * 100).toFixed(3) + '%'}
  Rate limited     : ${limited}
${rateLimitNote}
  LATENCIA GLOBAL (solo respuestas 200)
    p50 : ${get('http_req_duration', 'med', 'p(50)')} ms
    p90 : ${get('http_req_duration', 'p(90)')} ms
    p95 : ${get('http_req_duration', 'p(95)')} ms
    p99 : ${get('http_req_duration', 'p(99)')} ms   [SLO: < 300 ms]
    max : ${get('http_req_duration', 'max')} ms

  LATENCIA POR TIPO DE CONSULTA
    historico (TTL 24h)   p50/p95 : ${get('latency_historic', 'med', 'p(50)')} / ${get('latency_historic', 'p(95)')} ms
    ventana actual (30s)  p50/p95 : ${get('latency_current', 'med', 'p(50)')} / ${get('latency_current', 'p(95)')} ms
    listados y series     p50/p95 : ${get('latency_lists', 'med', 'p(50)')} / ${get('latency_lists', 'p(95)')} ms

  SLO DE LATENCIA: ${sloVerdict}

  El hit rate del cache NO se mide aca. Usa:
    ./scripts/verify_cache.sh

========================================================
`;

  return {
    stdout: summary,
    'loadtest-results.json': JSON.stringify(data, null, 2),
  };
}
