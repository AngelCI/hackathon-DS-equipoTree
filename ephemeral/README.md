# `ephemeral`: Espacios de Datos Efímeros «al vuelo» con EUNOMIA

Extensión del CLI de [EUNOMIA](https://github.com/EunomiaUPM/eunomia-deployment) para el **Reto 1** de la hackatón Gaia-X: *Espacios de Datos Efímeros «Al Vuelo» ante Catástrofes (escenario DANA)*.

Un **gestor** abre un espacio de datos con finalidad y caducidad. Los participantes, oficiales y no oficiales, entran con **VC** emitidas por la authority del propio espacio y comparten **flujos en tiempo real** bajo contratos **ODRL** limitados a esa finalidad y a ese plazo. Al cerrarlo **se destruye todo** (authority, agentes, wallets, backend) y solo queda un **archivo de trazabilidad con hashes encadenados**.

> **Nota sobre ODRL:** EUNOMIA guarda en el acuerdo la finalidad y el plazo, pero **no evalúa las restricciones al negociar** (lo hemos comprobado, tanto con `userId` como con `dateTime`). El corte efectivo del acceso es `close`: al destruir la authority, ninguna VC del espacio puede volver a verificarse. Ver [PITCH.md](PITCH.md).
>
> **Resiliencia probada:** con la authority y el 112 caídos, la telemetría siguió llegando a la UME (40/40 eventos) y una negociación nueva se completó. Detalles en [PITCH.md](PITCH.md).

## Cómo responde al reto

| Requisito del reto | Cómo se cubre |
|---|---|
| Aprovisionamiento en minutos | `open` crea authority (Heimdall, rol `eco`) + agentes con alta y VC automáticas + catálogos, y **mide el tiempo** |
| Ingesta e intercambio inmediato | anegamientos, personas atrapadas y telemetría por **HTTP_PUSH** (DSP); vías, avisos y suministros por HTTP_PULL |
| Coexistencia de oficiales y no oficiales | **roles** de la plantilla: meteorología, emergencias y rescate (oficiales); voluntariado y observador (no oficiales). La condición de oficial la fija el rol, no el participante |
| Canales de contingencia | `join <id> --role <rol>`: cualquier organización nueva (Cruz Roja, Cáritas…) se da de alta, recibe sus VC, publica los flujos de su rol y se conecta a los oficiales **en segundos**, sin tocar la plantilla |
| Evitar datos falsos y aprovechar los buenos | cada reporte ciudadano lleva un `trust_score` que lo cruza con avisos AEMET, sensores SAIH y el sensor del nodo de campo; los bulos salen **DESCARTADOS** |
| Efímero: solo quedan los logs | `close` archiva acuerdos, negociaciones, transferencias y logs en `archive/<ds>/audit.jsonl` (cadena sha256) y destruye las instancias; `verify` comprueba la integridad |

## Plantilla, roles y participantes

`scenarios/dana/scenario.json` es una **plantilla reutilizable para cualquier DANA**. No nombra a nadie concreto:

- **`roles`**: tipos de actor, si son oficiales o no, y qué flujos publica cada uno.
- **`flows`**: cada flujo con su modo (`pull` o `push`), su endpoint, su título y sus prohibiciones ODRL.
- **`initial`**: quién entra al abrir (`id` + `rol` + `etiqueta`). Se puede sustituir con `open --participant id:rol[:etiqueta]`.

Los **participantes reales** se deciden al abrir o al hacer `join` y viven en el estado del espacio (`state/<ds>.json`) y, al cerrarlo, en el archivo, nunca en la plantilla. Cada uno:
- se llama `<ds>-<id>`;
- publica los flujos de su rol con título `[<ds>] <flujo> · <etiqueta>`;
- puede traer **su propia fuente de datos** (`--source URL`), que debe exponer los mismos endpoints que el hub. Si no la trae, usa el hub del escenario.

Varios participantes pueden publicar **el mismo flujo** (por ejemplo, Cruz Roja y Cáritas publicando `suministros`). `pull` y `watch` negocian con todos y etiquetan cada dato con su origen, o solo con uno si se pasa `--provider <id>`.

```bash
./eunomia ephemeral join dana cruz-roja --role voluntariado --label "Cruz Roja Española"
./eunomia ephemeral join dana caritas   --role voluntariado --label "Cáritas" --source http://host.docker.internal:8090
./eunomia ephemeral watch dana suministros --consumer ume                       # todos los proveedores
./eunomia ephemeral pull  dana albergues  --consumer ume --provider cruz-roja   # sólo uno
```

Para otra DANA basta con abrir otro espacio con la misma plantilla:

```bash
./eunomia ephemeral open dana26 --scenario dana --title "DANA Málaga mar-2026" --ttl 96h \
    --participant aemet:meteorologia:AEMET --participant e112and:emergencias:"112 Andalucía" --participant ume:rescate:UME
```

## Arquitectura

```text
                  gestor ── eunomia ephemeral open/join/close
                                    │
        ┌───────────── <ds>-authority (Heimdall + Fafnir) ── emite VC ──┐
        │                                                                │
  dana-aemet ── avisos (pull)            dana-e112 ── anegamientos (push, verificados)
                                                  ── vias (pull) · atrapados (push)
  dana-ume  (rescate, consume)           dana-cruz-roja (join, voluntariado) ── suministros (push)
                                                                             ── albergues (pull) · telemetria-campo (push)
        └──── connectors ──► fuente propia del participante (--source) o hub del escenario (:1520) ◄────┘
```

El **hub** (`scenarios/dana/service/hub.py`, Python estándar sin dependencias) simula los sistemas de origen de cada actor. Implementa el mismo contrato de suscripción que la fábrica de la demo de EUNOMIA, así que el plano de datos push funciona igual.

## Uso

```bash
cd eunomia-deployment
export EUNOMIA_EXTENSIONS=/ruta/a/hackaton/ephemeral   # o en .env

./eunomia ephemeral scenarios
./eunomia ephemeral open dana --scenario dana --ttl 72h
./eunomia ephemeral status
./eunomia ephemeral watch dana anegamientos --consumer ume -n 12
./eunomia ephemeral pull  dana vias --consumer ume
./eunomia ephemeral join  dana voluntarios --role voluntariado --label "Voluntariado (nodo de campo)"
./eunomia ephemeral watch dana telemetria-campo --consumer ume -n 8
./eunomia ephemeral extend dana --ttl 24h        # la emergencia se alarga: +24 h
./eunomia ephemeral close dana -y
./eunomia ephemeral verify dana
```

`extend` suma el TTL a la caducidad actual (o a ahora, con `--from-now`). Publica en cada dataset una política ODRL con la nueva fecha y retira la anterior: lo que se negocie a partir de ese momento vale hasta la nueva fecha, y los acuerdos ya firmados conservan la suya. Las ampliaciones quedan en el estado y, al cerrar, en el archivo de trazabilidad.

AEMET en vivo (opcional): pon `AEMET_API_KEY=<clave>` y `AEMET_LIVE=1` en el entorno antes del `open`. El flujo `avisos` sirve entonces los avisos CAP reales de la Comunitat Valenciana. La verificación sigue usando los avisos del escenario DANA.

## Guion de la presentación (3 minutos)

1. **(30 s) Problema.** En la DANA había datos (sensores, avisos, reportes) que no llegaron a tiempo, junto con bulos. Homologar a un actor nuevo lleva semanas.
2. **(30 s) `status`** sobre el espacio ya abierto: aprovisionado en *X* minutos, 3 actores oficiales con VC, finalidad `emergency-management` y caducidad de 72 h en el propio contrato ODRL.
3. **(45 s) `watch anegamientos --consumer ume`**: los eventos llegan en tiempo real por el plano de datos. Los reportes de Morella, Castelló, Alicante y «agua a 9 metros» salen **DESCARTADOS** con su motivo.
4. **(45 s) `join dana cruz-roja --role voluntariado`** en directo: una organización no oficial que nadie había previsto entra en unos 20 s, sin tocar la plantilla. Después, `watch telemetria-campo` muestra cómo sube el nivel del Barranco del Poyo hasta **PELIGRO**.
5. **(30 s) `close` + `verify` + `./eunomia ls`**: no queda ninguna instancia, solo `archive/dana/` con su hash final.

## Ficheros

- `lifecycle.py`: open / join / status / close. Llama al CLI de EUNOMIA y guarda el estado en `state/`.
- `publish.py`: dataset, distribuciones, política ODRL y connectors por flujo.
- `consume.py`: `pull` y `watch` (negociación DSP + transferencia).
- `audit.py`: archivo con cadena de hashes y `verify`.
- `scenarios/<nombre>/`: `scenario.json` (roles, flujos y participantes iniciales) + backend. **Para otro tipo de emergencia basta una carpeta nueva; para otra DANA, la misma plantilla.**

Los espacios abiertos antes de los roles se migran solos la primera vez que se cargan: el rol se deduce del id o de los flujos que publica.
