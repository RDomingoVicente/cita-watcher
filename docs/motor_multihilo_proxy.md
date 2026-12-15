# Especificación Técnica: Motor Multihilo con Pool de Proxies Parametrizable

**Proyecto:** Motor de peticiones concurrentes al ICP con rotación de IPs
**Destinatario:** Agente IA (Claude Code)
**Versión:** 1.0
**Idioma del código:** Inglés (identificadores, docstrings, logs).
**Idioma de la documentación y comentarios de configuración:** Castellano.

---

## 1. Objetivo

Refactorizar el motor actual (secuencial, monohilo, sin gestión de IPs) a un **motor multihilo** que consuma un **pool de proxies parametrizable**, con capacidad de:

- Ejecutar peticiones concurrentes al ICP usando distintas IPs de salida.
- Rotar IPs según estrategia configurable (`round_robin`, `sticky`, `random`).
- Aplicar límites de uso por IP y cuarentenas automáticas.
- Detectar proxies caídos (health checks) y hacer failover transparente.
- Cambiar de proveedor de proxies **sin modificar el código del motor** (solo configuración).

El diseño debe permitir pasar de un proveedor gratuito de staging (Webshare Free) a un proveedor de producción de pago cambiando únicamente variables de configuración.

---

## 2. Requisitos Funcionales

### RF-01: Concurrencia
- El motor debe procesar una lista de tareas (peticiones al ICP) de forma concurrente.
- El número de hilos debe ser configurable (`engine.max_workers`).
- Cada tarea debe ejecutarse de forma aislada; un fallo en una tarea no debe afectar al resto.

### RF-02: Pool de proxies thread-safe
- El pool debe ser seguro frente a acceso concurrente desde múltiples hilos.
- Debe exponer, como mínimo: `acquire()`, `release(proxy)`, `mark_failed(proxy)`, `mark_success(proxy)`, `stats()`.

### RF-03: Estrategias de rotación
Debe soportarse al menos:
- `round_robin`: asigna el siguiente proxy disponible en cola.
- `sticky`: cada worker mantiene el mismo proxy durante toda su vida útil (o hasta que falle).
- `random`: selección aleatoria ponderada por salud del proxy.

La estrategia se selecciona por configuración (`proxy_pool.rotation_strategy`).

### RF-04: Límites y cuarentena por IP
- `max_requests_per_ip`: número máximo de peticiones consecutivas antes de poner la IP en cuarentena.
- `cooldown_seconds`: tiempo que una IP permanece en cuarentena antes de volver al pool.
- Al agotar el límite o al fallar, la IP entra en cuarentena.

### RF-05: Health checks
Dos modos configurables (`proxy_pool.health_check.mode`):
- `passive`: solo se detecta el fallo cuando una petición real falla (reactivo).
- `active`: un hilo demonio verifica periódicamente cada proxy contra un endpoint de eco (`health_check.url`), con intervalo configurable (`health_check.interval_seconds`).

### RF-06: Failover
- Ante un fallo de proxy (`ProxyError`, `ConnectTimeout`, `ReadTimeout`, HTTP 407/429/403), el motor debe:
  1. Marcar el proxy como fallido.
  2. Reintentar la tarea con otro proxy del pool.
  3. Respetar `engine.max_retries` (por defecto 3).
- Si se agotan los reintentos, la tarea se marca como fallida y se registra.

### RF-07: Proveedor parametrizable
El pool debe obtener la lista de proxies desde una **fuente configurable** (`proxy_pool.provider.type`). Deben soportarse como mínimo:

| Tipo | Descripción |
|---|---|
| `static_list` | Lista literal de proxies en la configuración (para tests). |
| `webshare` | Descarga dinámica vía API de Webshare (staging por defecto). |
| `file` | Lee una lista desde un fichero CSV/JSON local. |
| `http_endpoint` | Descarga la lista desde una URL configurable (genérico, para cualquier proveedor). |

El código debe estructurarse con una interfaz abstracta `ProxyProvider` y una implementación por tipo. Añadir un proveedor nuevo no debe requerir cambios en el motor ni en el pool.

---

## 3. Requisitos No Funcionales

- **RNF-01:** Compatible con Python 3.11+.
- **RNF-02:** Dependencias mínimas: `requests`, `pydantic` (o `dataclasses` + validación manual). Evitar frameworks pesados.
- **RNF-03:** La configuración se carga desde YAML (`config.yaml`) y permite sobrescritura por variables de entorno con prefijo `ICPMOTOR_` (ej. `ICPMOTOR_ENGINE_MAX_WORKERS=32`).
- **RNF-04:** Los secretos (credenciales del proveedor) **nunca** estarán en el YAML versionado; se leen de variables de entorno.
- **RNF-05:** Toda operación relevante emitirá logs estructurados (JSON) con `task_id`, `proxy_id`, `attempt`, `outcome`.
- **RNF-06:** El código incluirá tests unitarios para el pool y de integración para el motor con un proveedor `static_list` simulado.

---

## 4. Arquitectura de Componentes

```
+-----------------------------------------------------+
|                    Engine (motor)                   |
|  - ThreadPoolExecutor                               |
|  - Envía tareas al pool                             |
|  - Gestiona reintentos y failover                   |
+----------------------------+------------------------+
                             |
                             v
+-----------------------------------------------------+
|              ProxyPool (thread-safe)                |
|  - acquire / release / mark_failed / mark_success   |
|  - Rotación según estrategia                        |
|  - Límites por IP, cuarentena                       |
|  - Health checks (activo/pasivo)                    |
+----------------------------+------------------------+
                             |
                             v
+-----------------------------------------------------+
|           ProxyProvider (interfaz abstracta)        |
|  Implementaciones:                                  |
|   - StaticListProvider                              |
|   - WebshareProvider                                |
|   - FileProvider                                    |
|   - HttpEndpointProvider                            |
+----------------------------+------------------------+
                             |
                             v
+-----------------------------------------------------+
|                  Configuración                      |
|  - config.yaml + variables de entorno               |
+-----------------------------------------------------+
```

---

## 5. Estructura de Directorios Propuesta

```
icp-motor/
├── config/
│   ├── config.yaml            # Configuración base (no secretos)
│   └── config.staging.yaml    # Overrides para staging (Webshare)
├── src/
│   ├── engine/
│   │   ├── __init__.py
│   │   ├── motor.py           # ThreadPoolExecutor + lógica de reintentos
│   │   └── task.py            # Definición de tarea (request al ICP)
│   ├── proxy/
│   │   ├── __init__.py
│   │   ├── pool.py            # ProxyPool thread-safe
│   │   ├── providers/
│   │   │   ├── __init__.py
│   │   │   ├── base.py        # ProxyProvider ABC
│   │   │   ├── static_list.py
│   │   │   ├── webshare.py
│   │   │   ├── file.py
│   │   │   └── http_endpoint.py
│   │   ├── health.py          # Health checker (activo/pasivo)
│   │   └── models.py          # Proxy, ProxyStatus, métricas
│   ├── config/
│   │   └── settings.py        # Carga config + env vars (pydantic)
│   └── logging/
│       └── logger.py          # Logging JSON estructurado
├── tests/
│   ├── test_pool.py
│   ├── test_providers.py
│   └── test_motor.py
├── requirements.txt
└── README.md
```

---

## 6. Contratos de Interfaz

### 6.1 `ProxyProvider` (ABC)

```python
from abc import ABC, abstractmethod
from typing import List

class ProxyProvider(ABC):
    @abstractmethod
    def load(self) -> List[Proxy]:
        """Devuelve la lista de proxies disponibles."""
        ...
    
    @abstractmethod
    def refresh(self) -> List[Proxy]:
        """Recarga la lista desde la fuente. Puede devolver la misma si no cambió."""
        ...
```

### 6.2 `Proxy` (modelo)

```python
@dataclass(frozen=True)
class Proxy:
    id: str                 # Identificador único (ej. "webshare-10.0.0.1:8080")
    host: str
    port: int
    protocol: str           # "http" | "https" | "socks4" | "socks5"
    username: Optional[str] = None
    password: Optional[str] = None
    country: Optional[str] = None
    metadata: dict = field(default_factory=dict)
```

### 6.3 `ProxyPool`

```python
class ProxyPool:
    def __init__(
        self,
        provider: ProxyProvider,
        rotation_strategy: str,
        max_requests_per_ip: int,
        cooldown_seconds: int,
        health_check_config: HealthCheckConfig,
    ): ...

    def acquire(self, worker_id: str) -> Optional[Proxy]: ...
    def release(self, proxy: Proxy, worker_id: str) -> None: ...
    def mark_failed(self, proxy: Proxy, reason: str) -> None: ...
    def mark_success(self, proxy: Proxy) -> None: ...
    def stats(self) -> PoolStats: ...
    def start_health_checker(self) -> None: ...
    def stop_health_checker(self) -> None: ...
```

### 6.4 `Engine`

```python
class Engine:
    def __init__(self, pool: ProxyPool, config: EngineConfig): ...
    def run(self, tasks: List[Task]) -> List[TaskResult]: ...
```

---

## 7. Configuración (`config.yaml`)

La configuración debe ser **completamente parametrizable**. Ejemplo:

```yaml
engine:
  max_workers: 20
  max_retries: 3
  request_timeout:
    connect: 5
    read: 15
  backoff:
    base_seconds: 1
    multiplier: 2
    max_seconds: 30

proxy_pool:
  rotation_strategy: sticky        # round_robin | sticky | random
  max_requests_per_ip: 4
  cooldown_seconds: 900
  max_acquire_wait_seconds: 60
  health_check:
    mode: passive                  # passive | active
    url: "https://httpbin.org/ip"
    interval_seconds: 300
    timeout_seconds: 10
    failure_threshold: 3           # fallos consecutivos antes de expulsar

  provider:
    type: webshare                 # static_list | webshare | file | http_endpoint

    # --- Webshare (staging por defecto) ---
    webshare:
      api_key_env: WEBSHARE_API_KEY     # nombre de la env var
      plan: free                         # free | paid
      refresh_interval_seconds: 3600

    # --- static_list (tests) ---
    static_list:
      proxies:
        - "http://user:pass@10.0.0.1:8080"
        - "http://user:pass@10.0.0.2:8080"

    # --- file ---
    file:
      path: "./proxies.json"
      format: json                   # json | csv

    # --- http_endpoint (genérico) ---
    http_endpoint:
      url: "https://api.example-provider.com/proxies"
      auth_header_env: PROVIDER_AUTH_HEADER
      parse_format: json

icp:
  base_url: "https://icp.example.com/api/v1/query"
  endpoint_path: "/query"
  extra_headers:
    User-Agent: "ICP-Motor/1.0"

logging:
  level: INFO
  format: json
```

### 7.1 Sobrescritura por entorno

- `ICPMOTOR_ENGINE_MAX_WORKERS=32`
- `ICPMOTOR_PROXY_POOL_PROVIDER_TYPE=static_list`
- `WEBSHARE_API_KEY=<secreto>` (leída por el proveedor Webshare)

---

## 8. Flujo de Ejecución del Motor

1. **Arranque**
   - Cargar configuración (`settings.py`).
   - Instanciar `ProxyProvider` según `provider.type`.
   - Instanciar `ProxyPool` con la lista inicial de proxies.
   - Si `health_check.mode == active`, arrancar el hilo demonio del health checker.
   - Crear `ThreadPoolExecutor(max_workers=config.engine.max_workers)`.

2. **Por cada tarea**
   - El worker solicita un proxy a `pool.acquire(worker_id)`.
   - Ejecuta la petición al ICP con timeout configurado.
   - En caso de éxito: `pool.mark_success(proxy)` y `pool.release(proxy, worker_id)`.
   - En caso de fallo de red/proxy: `pool.mark_failed(proxy, reason)`. Si quedan reintentos, se vuelve a intentar con un nuevo proxy.
   - Los errores de negocio (ej. HTTP 400 por payload inválido) **no** deben marcar el proxy como fallido; solo los errores de transporte o los códigos 407/429/403.

3. **Apagado**
   - Esperar a que terminen las tareas en curso (`executor.shutdown(wait=True)`).
   - Detener health checker.
   - Emitir resumen de `pool.stats()` en logs.

---

## 9. Gestión de Errores y Reintentos

| Error | Acción sobre el proxy | Reintento |
|---|---|---|
| `requests.exceptions.ProxyError` | `mark_failed` | Sí |
| `requests.exceptions.ConnectTimeout` | `mark_failed` | Sí |
| `requests.exceptions.ReadTimeout` | `mark_success` (proxy vivo, servidor lento) | Sí |
| HTTP 407 (Proxy Auth Required) | `mark_failed` | Sí |
| HTTP 429 (Too Many Requests) | `mark_failed` + cuarentena extendida | Sí con backoff |
| HTTP 403 (Forbidden) | `mark_failed` (posible bloqueo del ICP) | Sí |
| HTTP 5xx del ICP | `mark_success` (proxy OK) | Sí con backoff |
| HTTP 4xx del ICP (excepto 403/407/429) | `mark_success` | **No** (error de negocio) |

El backoff debe ser exponencial con jitter: `min(max_seconds, base * multiplier**attempt) * random(0.5, 1.0)`.

---

## 10. Métricas y Observabilidad

`PoolStats` debe exponer, como mínimo:
- `total_proxies`
- `available`
- `in_cooldown`
- `failed_permanently`
- `requests_dispatched`
- `requests_success`
- `requests_failed`
- `avg_requests_per_proxy`
- `top_failing_proxies` (últimos 5)

Estas métricas deben emitirse en el log final y, opcionalmente, exponerse vía un endpoint HTTP local (`metrics.enabled: true`, puerto configurable) para integración con Prometheus.

---

## 11. Estrategia de Migración Staging → Producción

El código debe permitir cambiar de proveedor **sin tocar código**, solo cambiando `config.yaml` o variables de entorno:

| Entorno | `provider.type` | Credenciales |
|---|---|---|
| Staging (gratis) | `webshare` con `plan: free` | `WEBSHARE_API_KEY` (plan gratuito, 10 proxies, 1 GB/mes) |
| Producción | `webshare` con `plan: paid` **o** `http_endpoint` apuntando al proveedor final | `WEBSHARE_API_KEY` o `PROVIDER_AUTH_HEADER` |

**Requisito crítico**: añadir un `config.staging.yaml` y un `config.production.yaml` como ejemplos versionados, y documentar en el README cómo alternar entre ellos (`ICPMOTOR_CONFIG=config/config.staging.yaml`).

---

## 12. Criterios de Aceptación

La implementación se considera completa cuando:

1. ✅ `python -m src.engine.motor --config config/config.staging.yaml --input tasks.json` ejecuta peticiones concurrentes al ICP usando proxies de Webshare.
2. ✅ Cambiar `engine.max_workers` de 20 a 40 no requiere cambios de código.
3. ✅ Cambiar `proxy_pool.provider.type` de `webshare` a `static_list` permite ejecutar tests sin red externa.
4. ✅ Un test que simula un proxy caído verifica que el motor hace failover y completa la tarea.
5. ✅ Un test que simula 5 peticiones seguidas con `max_requests_per_ip: 4` verifica que la IP entra en cuarentena.
6. ✅ Los logs estructurados contienen `task_id`, `proxy_id`, `attempt` y `outcome` en cada línea de petición.
7. ✅ El README documenta cómo añadir un nuevo proveedor implementando `ProxyProvider`.
8. ✅ `pytest` pasa con cobertura ≥ 80% en `src/proxy/` y `src/engine/`.

---

## 13. Notas para el Agente IA

- **Prioriza la claridad sobre la micro-optimización**: el código lo mantendrá un humano.
- **No introduzcas dependencias no listadas** en `requirements.txt` sin justificarlo en el PR.
- **Toda función pública debe tener docstring** en inglés, con tipo de retorno.
- **Los secretos se leen siempre de `os.environ`**; nunca se escriben en logs ni se imprimen.
- **Los tests deben usar `pytest` + `responses` o `requests-mock`** para simular el ICP y el proveedor de proxies; no deben depender de red real.
- **Estructura de commits sugerida**:
  1. `feat(proxy): add ProxyProvider ABC and models`
  2. `feat(proxy): implement StaticListProvider and WebshareProvider`
  3. `feat(proxy): add thread-safe ProxyPool with rotation and cooldown`
  4. `feat(proxy): add active/passive health checker`
  5. `feat(engine): refactor motor to ThreadPoolExecutor with failover`
  6. `feat(config): add pydantic settings loader with env overrides`
  7. `test: add unit and integration tests`
  8. `docs: add README with staging/production migration guide`

---

## 14. Proveedor de Staging Recomendado: Webshare (Plan Gratuito)

Para la fase de desarrollo y staging se usará **Webshare** con su plan gratuito, que ofrece:

- **10 proxies de datacenter compartidos**
- **1 GB de ancho de banda al mes**
- **Sin fecha de expiración**
- **API REST** para listar y gestionar proxies

### 14.1 Endpoint de Webshare

- **Listado de proxies:** `GET https://proxy.webshare.io/api/v2/proxy/list/`
- **Autenticación:** header `Authorization: Token <API_KEY>`
- **Paginación:** parámetros `page` y `page_size` (máx. 100)
- **Respuesta (ejemplo simplificado):**

```json
{
  "count": 10,
  "next": null,
  "previous": null,
  "results": [
    {
      "id": "abc123",
      "username": "user1",
      "password": "pass1",
      "proxy_address": "10.0.0.1",
      "port": 8080,
      "country_code": "US"
    }
  ]
}
```

### 14.2 Consideraciones importantes para staging

- **IPs compartidas de datacenter**: es posible que el ICP bloquee estas IPs con más frecuencia que las residenciales. Esto es **esperado** en staging; sirve para validar la lógica del pool, no para medir rendimiento real.
- **Rate limit de la API de Webshare**: 240 peticiones/minuto. El `WebshareProvider` debe respetar `refresh_interval_seconds >= 10` para no agotar la cuota.
- **Verificación de conectividad**: al arrancar, el pool debe verificar que al menos un proxy es alcanzable; si no, debe emitir un WARNING claro.

### 14.3 Migración a producción

Cuando la lógica esté validada en staging, la migración a producción se hace **solo cambiando configuración**:

- **Opción A**: seguir con Webshare pero cambiar a `plan: paid` (proxies residenciales o de datacenter dedicados).
- **Opción B**: implementar un nuevo `ProxyProvider` (ej. `BrightDataProvider`, `OxylabsProvider`) que implemente la misma interfaz `ProxyProvider`. El motor y el pool **no cambian**.

---

## 15. Anexo: Preguntas Frecuentes para el Agente

**P: ¿Debo implementar todos los proveedores desde cero?**
R: No. Prioriza `StaticListProvider` (necesario para tests) y `WebshareProvider` (proveedor de staging). Los demás (`FileProvider`, `HttpEndpointProvider`) pueden quedar como stubs con `NotImplementedError` en una primera iteración, siempre que la interfaz `ProxyProvider` esté bien definida.

**P: ¿Qué hago si el pool se queda sin proxies disponibles durante una ejecución?**
R: `acquire()` debe bloquearse hasta `max_acquire_wait_seconds` esperando a que algún proxy salga de cuarentena o se libere. Si se agota el timeout, lanza `ProxyPoolExhaustedError` y el motor debe registrarlo y abortar la tarea (no el motor completo).

**P: ¿Cómo garantizo que el código es thread-safe?**
R: El pool debe usar `threading.Lock` o `threading.RLock` en todas las operaciones que mutan estado compartido. Los tests deben incluir al menos un test de concurrencia con `concurrent.futures.ThreadPoolExecutor` que ejecute `acquire`/`release` desde múltiples hilos simultáneamente y verifique que no hay corrupción de estado.

**P: ¿Qué logging debo usar?**
R: `structlog` o el módulo `logging` con un `Formatter` JSON personalizado. Cada línea debe incluir como mínimo: `timestamp`, `level`, `event`, `task_id` (si aplica), `proxy_id` (si aplica), `attempt` (si aplica).

**P: ¿Debo incluir un CLI?**
R: Sí, un CLI mínimo con `argparse` o `click` que permita:
- `python -m src.engine.motor --config <path> --input <tasks.json>`
- `python -m src.engine.motor --config <path> --validate-only` (valida la config y carga los proxies sin ejecutar tareas)

---

**Fin del documento.**