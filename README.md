# `ephemeral`: espacios de datos efímeros para EUNOMIA

Extensión del CLI de [EUNOMIA](https://github.com/EunomiaUPM/eunomia-deployment) que crea **espacios de datos con finalidad y caducidad**. Un espacio:

1. **nace** para un fin concreto, con su propia authority;
2. **admite participantes por rol** en segundos;
3. **intercambia datos** por DSP (catálogo, negociación ODRL y transferencia pull o push);
4. **muere** al cerrarse. Solo queda un archivo de trazabilidad con hashes encadenados.

No está ligada a un dominio. Cada caso de uso es un **escenario** (una plantilla en `scenarios/<nombre>/`). El que trae de serie es `dana`, para emergencias por inundación.


---

## 1. Conceptos

| Concepto | Qué es | Dónde vive |
|---|---|---|
| **Escenario** (plantilla) | Roles, flujos, finalidad y backend de un tipo de caso. No nombra a nadie concreto. Es reutilizable: la misma plantilla sirve para cualquier DANA | `scenarios/<nombre>/scenario.json` |
| **Rol** | Tipo de actor. Fija si es **oficial** o no y qué **flujos** publica | `roles` de la plantilla |
| **Flujo** | Un dato compartido: modo `pull` (snapshot) o `push` (tiempo real), endpoint y prohibiciones ODRL | `flows` de la plantilla |
| **Espacio** (`<ds>`) | Una instancia viva de un escenario: authority `<ds>-authority` y un agente `<ds>-<id>` por participante | `state/<ds>.json` |
| **Participante** | Organización concreta con un rol, una etiqueta y, opcionalmente, su propia fuente de datos | `participants` del estado |
| **Gestor** | Quien abre, admite, amplía y cierra. Es el único que opera la authority | `manager` del estado |
| **Archivo** | Lo único que sobrevive al cierre: evidencias y logs con hashes encadenados | `archive/<ds>/` |

## 2. Instalación

La extensión vive **fuera** del repositorio de EUNOMIA y se carga con `EUNOMIA_EXTENSIONS`:

```bash
cd eunomia-deployment
export EUNOMIA_EXTENSIONS=/ruta/a/hackaton/ephemeral   # o en .env
./eunomia ephemeral --help
```

**Requisitos:**
- EUNOMIA funcionando (`./eunomia doctor`) con Docker.
- El puerto del backend del escenario libre (1520 para `dana`).
- Memoria suficiente para la authority y un agente por participante (unos 5–6 contenedores en el escenario `dana`).

## 3. Comandos

```text
eunomia ephemeral scenarios
eunomia ephemeral open    <ds> [--scenario S] [--ttl 72h] [--title T] [--manager M] [--participant ID:ROL[:ETIQUETA]]...
eunomia ephemeral join    <ds> <id> --role R [--label L] [--source URL]
eunomia ephemeral extend  <ds> --ttl 24h [--from-now]
eunomia ephemeral status  [<ds>]
eunomia ephemeral pull    <ds> <flujo> --consumer C [--provider P] [-v]
eunomia ephemeral watch   <ds> <flujo> --consumer C [--provider P] [-n N] [-v]
eunomia ephemeral close   <ds> [-y]
eunomia ephemeral verify  <ds>
```

### `scenarios`
Lista las plantillas disponibles con sus roles (oficial o no, flujos que publican) y los participantes iniciales.

### `open`: abrir un espacio
- Valida la plantilla.
- Crea `<ds>-authority` (Heimdall + Fafnir, rol `eco`).
- Da de alta un agente por participante inicial, con sus VC emitidas por esa authority.
- Levanta el backend del escenario.
- Publica en el catálogo de cada participante los flujos de su rol.
- Guarda `state/<ds>.json` y muestra el tiempo de aprovisionamiento.

| Opción | Por defecto | Uso |
|---|---|---|
| `--scenario` | `dana` | plantilla a usar |
| `--ttl` | `72h` | caducidad: `30m`, `72h`, `7d` |
| `--title` | título de la plantilla | nombre del incidente, p. ej. `"DANA Valencia dic-2026"` |
| `--manager` | usuario del sistema | quién lo abre; queda en el archivo |
| `--participant` | los `initial` de la plantilla | `id:rol[:etiqueta]`, repetible; **sustituye** a los iniciales |

### `join`: canal de contingencia
Suma un participante a un espacio abierto **sin tocar la plantilla**:
1. alta del agente `<ds>-<id>` y emisión de sus VC;
2. publicación de los flujos de su rol;
3. login GNAP con los participantes oficiales.

Muestra cuánto ha tardado cada paso.

- `--role` (obligatorio): rol de la plantilla. La condición de oficial la da el rol.
- `--label`: nombre visible en catálogos y eventos.
- `--source`: URL base de su propia fuente, vista desde los contenedores. Debe exponer los mismos endpoints que el backend del escenario. Sin ella se usa el backend del escenario.

El `id` debe cumplir `[a-z][a-z0-9-]{1,30}`; se admiten guiones (`cruz-roja`).

### `extend`: ampliar la caducidad
Suma el TTL a la caducidad actual, o a ahora con `--from-now`.
- Publica en cada dataset una política ODRL con la nueva fecha y retira la anterior.
- Lo que se negocie después vale hasta la nueva fecha. Los acuerdos ya firmados conservan la suya.
- Cada ampliación queda en el estado y en el archivo.

### `status`
Sin argumento, lista los espacios abiertos. Con `<ds>`, muestra:
- participantes con su rol, condición (oficial o no), fuente y DID;
- caducidad y tiempo restante (marca **EXPIRADO** si ya pasó);
- flujos publicados;
- roles disponibles para `join`.

### `pull` y `watch`: consumir un flujo
Ambos hacen el recorrido DSP completo: catálogo, negociación de 8 pasos hasta `FINALIZED` y transferencia.
- **`pull`**: transferencia `HTTP_PULL`; imprime el snapshot en JSON.
- **`watch`**: transferencia `HTTP_PUSH` hacia un sink local. Imprime una línea por evento con la hora de llegada, la **latencia extremo a extremo en ms** y la etiqueta del participante que lo emite. `-n N` para tras N eventos; si no, Ctrl+C.

Si varios participantes publican el mismo flujo, se negocia con **cada uno por separado** (un acuerdo y una transferencia por proveedor) y los datos se etiquetan con su origen. `--provider <id>` limita a uno. Si un proveedor cae durante un `watch`, el cierre solo avisa y no falla.

### `close`: cerrar y destruir
1. Recoge las evidencias de cada agente: acuerdos, negociaciones, transferencias, datasets del catálogo y pares conocidos.
2. Recoge los logs de todas las instancias y del backend.
3. Escribe `archive/<ds>/` (ver §5).
4. Destruye la authority y todos los agentes (`eunomia rm -y`).
5. Para el backend si ningún otro espacio abierto usa el mismo escenario.
6. Borra el estado.

Pide confirmación salvo con `-y`.

### `verify`
Recalcula la cadena de hashes de `archive/<ds>/audit.jsonl` y la compara con el `final_hash` de `manifest.json`. Funciona sin red y sin EUNOMIA levantado. Cualquier línea alterada rompe la cadena.

### `test`
La extensión implementa el e2e genérico de EUNOMIA: negocia y descarga el primer dataset `HTTP_PULL` del proveedor.

## 4. Escribir un escenario

Para un caso nuevo (incendio, terremoto, evento deportivo…) basta una carpeta nueva. **No hay que tocar código.**

```text
scenarios/<nombre>/
├── scenario.json
└── service/
    ├── docker-compose.yaml   # backend del escenario
    └── ...
```

### `scenario.json`

```jsonc
{
  "title": "DANA / inundación",
  "description": "…",
  "purpose": "emergency-management",       // finalidad ODRL de todos los contratos
  "service": "service/docker-compose.yaml", // backend, relativo a la carpeta
  "port": 1520,                             // puerto del backend en el host

  "roles": {
    "emergencias":  { "label": "Centro de emergencias 112", "official": true,  "flows": ["anegamientos", "vias"] },
    "voluntariado": { "label": "Organización de voluntariado", "official": false, "flows": ["suministros"] },
    "observador":   { "label": "Observador (sólo consume)", "official": false, "flows": [] }
  },

  "initial": [                               // quién entra al abrir (sustituible con --participant)
    { "id": "e112", "role": "emergencias", "label": "112" }
  ],

  "flows": {
    "vias": {
      "mode": "pull", "path": "/vias",
      "title": "Estado de vías", "description": "…"
    },
    "anegamientos": {
      "mode": "push", "event_type": "anegamiento",
      "pull_path": "/anegamientos/verificados", // snapshot opcional del mismo flujo
      "title": "Puntos de anegamiento", "description": "…",
      "prohibit": ["distribute", "derive"]      // prohibiciones ODRL (opcional)
    }
  }
}
```

**Validación al cargar:**
- todo flujo citado por un rol debe existir en `flows`;
- todo participante de `initial` debe tener un rol existente.

### Qué publica cada flujo
Por cada participante y cada flujo de su rol se crean en su catálogo:
- **dataset** titulado `[<ds>] <título del flujo> · <etiqueta>`;
- **distribución** `HTTP_PULL`, `HTTP_PUSH` o ambas, según `mode` y `pull_path`;
- **política ODRL**:
  - `purpose isA <purpose>`;
  - `dateTime` entre la apertura y la caducidad;
  - obligación de atribución;
  - las prohibiciones de `prohibit`;
- **connector** NO_AUTH (`templates/connector-pull.json` o `templates/connector-push.json`) que apunta a la fuente del participante o al backend del escenario.

A la URL del connector se añade `?fuente=<id>`, para que la fuente sepa qué participante la consulta.

### Contrato del backend (o de una fuente propia con `--source`)

| Endpoint | Para |
|---|---|
| `GET <path>` / `GET <pull_path>` | flujos pull y snapshots; recibe `?fuente=<id>` |
| `POST /subscriptions/subscribe` `{"url", "event_type"}` → `201 {"data": {"ID": n}}` | alta de una suscripción push |
| `POST /subscriptions/unsubscribe/{id}` | baja |
| `GET /health` | healthcheck del compose |

Es el mismo contrato de suscripción que la fábrica de la demo de EUNOMIA, así que el plano de datos push funciona sin cambios.
- El backend envía cada evento por POST a la `url` suscrita: `{tipo, fuente, seq, emitido, dato}`.
- `emitido` va en ISO 8601 con milisegundos. Con él calcula `watch` la latencia.
- El backend llega a los agentes por `host.docker.internal`, así que el compose necesita `extra_hosts: host.docker.internal:host-gateway`.

## 5. Estado y archivo

**`state/<ds>.json`** (mientras el espacio vive):
- datos del espacio: `ds`, `scenario`, `title`, `purpose`, `manager`, `authority`, `authority_did`, `opened_at`, `expires_at`, `ttl`, `status`, `timings_s`;
- `participants`: por cada uno, `id`, `role`, `label`, `official`, `source`, `agent`, `did`, `joined_at`, `flows`, `datasets` (flujo → título) y `timings_s`.

Los estados creados antes de que existieran los roles se migran solos al cargarse.

**`archive/<ds>/`** (tras `close`):

| Fichero | Contenido |
|---|---|
| `audit.jsonl` | una entrada por evidencia: `seq`, `ts`, `kind`, `source`, datos, `prev_hash` y `hash = sha256(prev_hash + JSON canónico)`. La primera encadena con 64 ceros |
| `logs/*.log` | logs completos de cada instancia y del backend. Su sha256 va en la cadena |
| `manifest.json` | resumen: `ds`, `scenario`, `title`, `purpose`, `manager`, `opened_at`, `expires_at`, `closed_at`, `provisioning_s`, `participants` (con rol, fuente y DID), `entries` y `final_hash` |

## 6. Escenario incluido: `dana`

| Rol | Oficial | Publica |
|---|---|---|
| `meteorologia` | sí | `avisos` (pull) |
| `emergencias` | sí | `anegamientos` (push), `vias` (pull), `atrapados` (push, prohibido `distribute` y `derive`) |
| `rescate` | sí | sólo consume |
| `voluntariado` | no | `suministros` (push), `telemetria-campo` (push), `albergues` (pull) |
| `observador` | no | sólo consume |

Al abrir entran `aemet` (meteorologia), `e112` (emergencias) y `ume` (rescate).

**Backend:** `scenarios/dana/service/hub.py`, Python estándar sin dependencias, en `python:3.12-alpine`. Simula las fuentes de cada actor con datos sintéticos inspirados en la DANA de 2024 (`service/data/`).
- **Filtrado por participante:** filtra suministros y albergues por `?fuente=` (cada organización ve los suyos).
- **Verificación de reportes ciudadanos:** cada reporte de anegamiento lleva un `trust_score` y un veredicto. Se calcula cruzándolo con los avisos activos, los sensores SAIH y el nodo de campo cercanos y el nivel del agua. Los que quedan por debajo del umbral salen como **descartados**, con su motivo.

| Variable | Por defecto | Efecto |
|---|---|---|
| `EPHEMERAL_HUB_PORT` | `1520` | puerto del hub en el host |
| `HUB_EVENT_PERIOD` | `2.5` | segundos entre eventos push |
| `HUB_TRUST_THRESHOLD` | `0.6` | umbral para verificar un reporte |
| `AEMET_API_KEY` + `AEMET_LIVE=1` | — | `avisos` sirve los avisos CAP reales de AEMET OpenData (zona 77, Comunitat Valenciana). La verificación sigue usando los del escenario |

### Ejemplo de ciclo completo

```bash
./eunomia ephemeral open dana --scenario dana --ttl 72h --title "DANA Valencia"
./eunomia ephemeral status dana
./eunomia ephemeral watch dana anegamientos --consumer ume -n 12
./eunomia ephemeral pull  dana vias --consumer ume
./eunomia ephemeral join  dana cruz-roja --role voluntariado --label "Cruz Roja Española"
./eunomia ephemeral join  dana caritas   --role voluntariado --label "Cáritas" --source http://host.docker.internal:8090
./eunomia ephemeral watch dana suministros --consumer ume                       # todos los proveedores
./eunomia ephemeral pull  dana albergues  --consumer ume --provider cruz-roja   # sólo uno
./eunomia ephemeral extend dana --ttl 24h
./eunomia ephemeral close dana -y
./eunomia ephemeral verify dana
```

Para otra DANA, la misma plantilla con otros participantes:

```bash
./eunomia ephemeral open dana26 --scenario dana --title "DANA Málaga mar-2026" --ttl 96h \
    --participant aemet:meteorologia:AEMET --participant e112and:emergencias:"112 Andalucía" --participant ume:rescate:UME
```

## 7. Arquitectura

```text
                  gestor ── eunomia ephemeral open / join / extend / close
                                    │
        ┌───────────── <ds>-authority (Heimdall + Fafnir) ── emite VC ──┐
        │                                                                │
   <ds>-<id> (agente)  ◄── DSP: catálogo · negociación · transferencia ──►  <ds>-<id> (agente)
        │                                                                │
        └── connector ──► fuente propia (--source) o backend del escenario ◄── connector ──┘
```

- **P2P:** una vez admitidos, los agentes negocian y transfieren entre sí sin pasar por la authority. Con la authority caída los flujos siguen y se pueden negociar contratos nuevos, pero no dar altas (`join`). Prueba real en [PITCH.md](PITCH.md).
- **Solo comandos públicos:** la extensión usa el CLI de EUNOMIA (`authority add`, `agent add --authority`, `login`, `rm`, `logs`) y la API de los agentes. No modifica `eunomia-deployment/`.

## 8. Limitaciones conocidas

- **ODRL no se aplica al negociar.** EUNOMIA guarda en el acuerdo la finalidad, el plazo y las prohibiciones, pero no los evalúa (comprobado con `userId` y con `dateTime`). El corte efectivo es `close`: al destruir la authority, ninguna VC del espacio puede volver a verificarse.
- **Sin restricción por rol en el consumo.** Cualquier participante admitido puede negociar cualquier flujo, incluido `atrapados`. El siguiente paso es exigir VC por rol (`vcs_requested`) o añadir un punto de control en el proveedor.
- **Una sola máquina.** En la demo todos los agentes comparten host y el backend del escenario es un único punto de fallo. En real, cada organización corre su agente y trae su fuente con `--source`.
- **El gestor ejecuta todos los comandos.** No hay todavía un flujo de invitación para que cada organización haga `join` desde su propia máquina.

## 9. Ficheros

| Fichero | Responsabilidad |
|---|---|
| `__init__.py` | clase `Ephemeral(Extension)`: subcomandos, servicios compose y `test` |
| `scenario.py` | carga y valida plantillas; resuelve roles y flujos |
| `lifecycle.py` | `open`, `join`, `extend`, `status` y `close`; estado y migración; llamadas al CLI |
| `publish.py` | dataset, distribuciones, política ODRL y connector por flujo; renovación de políticas |
| `consume.py` | `pull` y `watch` (negociación DSP y transferencia, varios proveedores, latencia) |
| `audit.py` | recogida de evidencias, cadena de hashes, manifiesto y `verify` |
| `templates/` | connectors pull y push NO_AUTH |
| `scenarios/` | plantillas y sus backends |
| `state/`, `archive/` | espacios abiertos y espacios cerrados |
