"""Ciclo de vida de un espacio de datos efímero: open, join, status, close.

Sólo usa comandos públicos del CLI de EUNOMIA (authority add, agent add,
login, rm, logs), así que funciona igual con cualquier versión que los
mantenga. El estado de cada espacio abierto vive en state/<ds>.json; al
cerrarlo, lo único que queda es archive/<ds>/ (ver audit.py).
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from eunomia.ext import REPO_ROOT, Peer, agent, http, log

from . import audit, publish, scenario

HERE = Path(__file__).resolve().parent
STATE = HERE / "state"
EUNOMIA = str(REPO_ROOT / "eunomia")

BOLD, GREEN, YELLOW, RED, RESET = "\033[1m", "\033[32m", "\033[33m", "\033[31m", "\033[0m"


# -- helpers -----------------------------------------------------------------


def utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ttl(ttl: str) -> timedelta:
    m = re.fullmatch(r"(\d+)([mhd])", ttl.strip())
    if not m:
        raise log.fail(f"TTL inválido {ttl!r}: usa p. ej. 30m, 72h o 7d")
    n, unit = int(m.group(1)), m.group(2)
    return {"m": timedelta(minutes=n), "h": timedelta(hours=n), "d": timedelta(days=n)}[unit]


def human(seconds: float) -> str:
    seconds = int(round(seconds))
    return f"{seconds // 60}m {seconds % 60:02d}s" if seconds >= 60 else f"{seconds}s"


def eunomia(*args: str, capture: bool = False) -> str:
    """Ejecuta el CLI de EUNOMIA; falla si el comando falla."""
    log.info(f"$ eunomia {' '.join(args)}")
    r = subprocess.run([EUNOMIA, *args], cwd=REPO_ROOT, text=True, capture_output=capture)
    if r.returncode != 0:
        raise log.fail(f"`eunomia {' '.join(args)}` terminó con código {r.returncode}" + (f"\n{r.stderr}" if capture else ""))
    return r.stdout if capture else ""


def state_path(ds: str) -> Path:
    return STATE / f"{ds}.json"


def load_state(ds: str) -> Dict[str, Any]:
    p = state_path(ds)
    if not p.is_file():
        open_ = ", ".join(sorted(x.stem for x in STATE.glob("*.json"))) or "ninguno"
        raise log.fail(f"No hay ningún espacio efímero abierto llamado {ds!r}. Abiertos: {open_}")
    st = json.loads(p.read_text(encoding="utf-8"))
    if any("role" not in i for i in st["participants"].values()):
        _migrate(st, scenario.load(st["scenario"]))
        save_state(st)
    return st


def _migrate(st: Dict[str, Any], sc: scenario.Scenario) -> None:
    """Estados abiertos antes de los roles: deduce el rol de cada participante.

    Por id si coincide con uno de `initial`; si no, el primer rol con la
    misma condición (oficial o no) cuyos flujos incluyan los que publica.
    Los títulos ya publicados se conservan tal cual.
    """
    initial = {p["id"]: p["role"] for p in sc.initial()}
    for pid, info in st["participants"].items():
        if "role" in info:
            continue
        flows = info.get("flows", [])
        role = initial.get(pid)
        if not role:
            role = next(
                (r for r, v in sc.roles.items()
                 if bool(v.get("official")) == bool(info.get("official")) and set(flows) <= set(v.get("flows", []))),
                "observador",
            )
        datasets = info.get("datasets") or []
        if isinstance(datasets, list):
            datasets = dict(zip(flows, datasets)) if len(datasets) == len(flows) else {}
        info.update(id=pid, role=role, source=None, datasets=datasets, flows=list(datasets))
        log.info(f"  estado migrado: {pid} -> rol {role}")


def save_state(st: Dict[str, Any]) -> None:
    STATE.mkdir(exist_ok=True)
    state_path(st["ds"]).write_text(json.dumps(st, indent=2, ensure_ascii=False), encoding="utf-8")


def agent_name(ds: str, participant: str) -> str:
    return participant if participant.startswith(f"{ds}-") else f"{ds}-{participant}"


def peer(ds: str, participant: str) -> Peer:
    return agent(agent_name(ds, participant))


def did_of(url: str) -> Optional[str]:
    try:
        return http.get_json(f"{url}/api/v1/mates/myself")["participant_id"]
    except Exception:  # noqa: BLE001
        try:
            return http.get_json(f"{url}/.well-known/did.json")["id"]
        except Exception:  # noqa: BLE001
            return None


def short_did(did: Optional[str]) -> str:
    return f"{did[:28]}…{did[-6:]}" if did and len(did) > 40 else str(did)


PARTICIPANT_ID = re.compile(r"[a-z][a-z0-9-]{1,30}")


def check_id(pid: str) -> None:
    if not PARTICIPANT_ID.fullmatch(pid):
        raise log.fail(f"Id de participante inválido {pid!r}: minúsculas, dígitos y guiones (p. ej. cruz-roja)")


def kind(official: bool) -> str:
    return "oficial" if official else "no oficial"


def add_participant(st: Dict[str, Any], sc: scenario.Scenario, pid: str, role: str,
                    label: Optional[str] = None, source: Optional[str] = None) -> Dict[str, Any]:
    """Alta (agente + wallet + VC de la authority del espacio) y publicación de los flujos de su rol.

    La condición de oficial la fija el rol, nunca el participante.
    """
    check_id(pid)
    spec = sc.role(role)
    part = {
        "id": pid,
        "role": role,
        "label": label or pid,
        "official": bool(spec.get("official")),
        "source": source,
    }
    name = agent_name(st["ds"], pid)
    t0 = time.monotonic()
    eunomia("agent", "add", name, "--authority", st["authority"])
    t_onboard = time.monotonic() - t0
    p = agent(name)
    t1 = time.monotonic()
    published = publish.publish(p, sc, part, st["ds"], st["opened_at"], st["expires_at"])
    t_publish = time.monotonic() - t1
    info = {
        **part,
        "agent": name,
        "did": did_of(p.url),
        "joined_at": utc(datetime.now(timezone.utc)),
        "flows": list(published),
        "datasets": published,
        "timings_s": {"onboarding": round(t_onboard, 1), "publish": round(t_publish, 1)},
    }
    st["participants"][pid] = info
    save_state(st)
    return info


def providers_of(st: Dict[str, Any], flow: str) -> List[Dict[str, Any]]:
    """Participantes del espacio que publican `flow`."""
    return [i for i in st["participants"].values() if flow in (i.get("datasets") or {})]


def parse_participant(spec: str) -> Dict[str, str]:
    """id:rol[:etiqueta], para --participant en open."""
    parts = spec.split(":", 2)
    if len(parts) < 2:
        raise log.fail(f"--participant {spec!r}: usa id:rol[:etiqueta], p. ej. aemet:meteorologia:AEMET")
    return {"id": parts[0], "role": parts[1], **({"label": parts[2]} if len(parts) == 3 else {})}


# -- commands ----------------------------------------------------------------


def open_ds(ds: str, scenario_name: str, ttl: str, manager: str,
            participants: Optional[List[str]] = None, title: Optional[str] = None) -> int:
    if state_path(ds).is_file():
        raise log.fail(f"El espacio {ds!r} ya está abierto: eunomia ephemeral status {ds}")
    if not re.fullmatch(r"[a-z][a-z0-9]{1,15}", ds):
        raise log.fail("El nombre del espacio debe ser corto, en minúsculas y sin guiones (p. ej. dana)")
    sc = scenario.load(scenario_name)
    initial = [parse_participant(p) for p in participants] if participants else sc.initial()
    for p in initial:
        check_id(p["id"])
        sc.role(p["role"])
    if len({p["id"] for p in initial}) != len(initial):
        raise log.fail("Hay ids de participante repetidos")
    now = datetime.now(timezone.utc)
    st: Dict[str, Any] = {
        "ds": ds,
        "scenario": sc.name,
        "title": title or sc.title,
        "purpose": sc.purpose,
        "manager": manager,
        "authority": f"{ds}-authority",
        "opened_at": utc(now),
        "expires_at": utc(now + parse_ttl(ttl)),
        "ttl": ttl,
        "participants": {},
        "timings_s": {},
        "status": "opening",
    }
    log.step(f"{BOLD}Abriendo el espacio de datos efímero {ds!r}{RESET} · {st['title']} (plantilla {sc.name})")
    log.info(f"Gestor: {manager} · finalidad: {sc.purpose} · caduca: {st['expires_at']} (TTL {ttl})")
    t0 = time.monotonic()
    save_state(st)

    log.step("1 · Backend del escenario")
    sc.service().up()
    log.ok(f"  hub en {sc.backend_url(docker=False)}")

    log.step(f"2 · Authority del espacio: {st['authority']}")
    t = time.monotonic()
    eunomia("authority", "add", st["authority"], "--role", "eco")
    st["timings_s"]["authority"] = round(time.monotonic() - t, 1)
    st["authority_did"] = None

    for i, p in enumerate(initial, start=3):
        log.step(f"{i} · Alta de {p.get('label', p['id'])} (rol {p['role']}, {kind(bool(sc.role(p['role']).get('official')))})")
        info = add_participant(st, sc, p["id"], p["role"], p.get("label"), p.get("source"))
        log.ok(f"  {info['agent']} operativo · DID {short_did(info['did'])}")

    st["timings_s"]["open_total"] = round(time.monotonic() - t0, 1)
    st["status"] = "open"
    save_state(st)
    log.ok(f"\n{GREEN}{BOLD}Espacio {ds!r} operativo en {human(st['timings_s']['open_total'])}{RESET} "
           f"con {len(st['participants'])} participantes. Ver: eunomia ephemeral status {ds}")
    return 0


def join(ds: str, participant: str, role: str, label: Optional[str], source: Optional[str]) -> int:
    st = load_state(ds)
    sc = scenario.load(st["scenario"])
    check_id(participant)
    spec = sc.role(role)
    if participant in st["participants"]:
        log.ok(f"{participant} ya forma parte de {ds} (rol {st['participants'][participant]['role']})")
        return 0
    log.step(f"{BOLD}Canal de contingencia: {label or participant} se une a {ds!r}{RESET} "
             f"como {role} ({kind(bool(spec.get('official')))})")
    log.info(f"Fuente de datos: {source or 'hub del escenario'}")
    t0 = time.monotonic()
    info = add_participant(st, sc, participant, role, label, source)

    log.step("Conexión GNAP con los participantes oficiales")
    t = time.monotonic()
    for other, o in st["participants"].items():
        if other != participant and o.get("official"):
            eunomia("login", info["agent"], o["agent"])
    info["timings_s"]["connect"] = round(time.monotonic() - t, 1)
    info["timings_s"]["total"] = round(time.monotonic() - t0, 1)
    save_state(st)
    log.ok(f"\n{GREEN}{BOLD}Nodo {info['agent']} operativo en {human(info['timings_s']['total'])}{RESET} "
           f"(alta + VC {human(info['timings_s']['onboarding'])}, publicación {human(info['timings_s']['publish'])}, "
           f"conexiones {human(info['timings_s']['connect'])}). Publica: {', '.join(info['flows']) or '-'}")
    return 0


def extend(ds: str, ttl: str, from_now: bool) -> int:
    """Amplía la caducidad: suma `ttl` a la actual (o la fija a ahora + ttl) y renueva las políticas ODRL."""
    st = load_state(ds)
    sc = scenario.load(st["scenario"])
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    old = datetime.strptime(st["expires_at"], fmt).replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    base = now if (from_now or old < now) else old
    new = utc(base + parse_ttl(ttl))
    if new <= st["expires_at"]:
        raise log.fail(f"La nueva caducidad ({new}) no amplía la actual ({st['expires_at']})")
    log.step(f"{BOLD}Ampliando {ds!r}{RESET}: {st['expires_at']} -> {new}")
    renewed = 0
    for info in st["participants"].values():
        renewed += publish.renew_policies(agent(info["agent"]), sc, info, ds, st["opened_at"], new)
    st.setdefault("extensions", []).append({"at": utc(now), "from": st["expires_at"], "to": new, "ttl": ttl})
    st["expires_at"] = new
    save_state(st)
    log.ok(f"\n{GREEN}{BOLD}{ds!r} caduca ahora el {new}{RESET} ({renewed} política(s) renovadas). "
           f"Los acuerdos ya firmados mantienen su fecha.")
    return 0


def status(ds: Optional[str]) -> int:
    names = [ds] if ds else sorted(p.stem for p in STATE.glob("*.json"))
    if not names:
        log.info("No hay espacios efímeros abiertos. Abre uno: eunomia ephemeral open <ds> --scenario dana")
        return 0
    for name in names:
        st = load_state(name)
        sc = scenario.load(st["scenario"])
        left = datetime.strptime(st["expires_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) - datetime.now(timezone.utc)
        exp = f"{RED}EXPIRADO: ciérralo con eunomia ephemeral close {name}{RESET}" if left.total_seconds() <= 0 else f"quedan {str(left).split('.')[0]}"
        print(f"\n{BOLD}{name}{RESET} · {st['title']} · {st['status']} · gestor {st['manager']}")
        print(f"  finalidad {st['purpose']} · abierto {st['opened_at']} · caduca {st['expires_at']} ({exp})")
        if st["timings_s"].get("open_total"):
            print(f"  aprovisionado en {human(st['timings_s']['open_total'])}")
        print(f"  authority  {st['authority']}")
        for p, info in st["participants"].items():
            k = "oficial   " if info["official"] else f"{YELLOW}no oficial{RESET}"
            src = "" if not info.get("source") else f"  fuente {info['source']}"
            print(f"  {k} {info['agent']:<22} {info['label']:<22} {info['role']:<13} publica: {', '.join(info['flows']) or '-'}{src}")
        roles = ", ".join(f"{r} ({kind(bool(v.get('official')))})" for r, v in sc.roles.items())
        print(f"  roles      {roles}")
        print(f"             nuevo participante: eunomia ephemeral join {name} <id> --role <rol> [--label ...] [--source URL]")
        print(f"  hub        {sc.backend_url(docker=False)} ({'arriba' if sc.service().is_running() else 'parado'})")
    return 0


def close(ds: str, yes: bool) -> int:
    st = load_state(ds)
    sc = scenario.load(st["scenario"])
    instances = [i["agent"] for i in st["participants"].values()] + [st["authority"]]
    if not yes:
        answer = input(f"Cerrar {ds!r}: se archivan los logs y se DESTRUYEN {', '.join(instances)}. ¿Seguro? [y/N] ")
        if answer.strip().lower() not in ("y", "s", "yes", "si", "sí"):
            log.info("Cancelado")
            return 1
    log.step(f"{BOLD}Cerrando el espacio efímero {ds!r}{RESET}")
    st["closed_at"] = utc(datetime.now(timezone.utc))
    st["status"] = "closing"
    save_state(st)

    log.step("1 · Evidencias para trazabilidad")
    archive = audit.collect(st, sc)

    log.step("2 · Destrucción de agentes, wallets y authority")
    eunomia("rm", "-y", *instances)

    others = [p for p in STATE.glob("*.json") if p.stem != ds and json.loads(p.read_text()).get("scenario") == sc.name]
    if not others:
        log.step("3 · Backend del escenario")
        sc.service().down()

    state_path(ds).unlink()
    log.ok(f"\n{GREEN}{BOLD}Espacio {ds!r} cerrado.{RESET} Sólo queda {archive} "
           f"(verificable con: eunomia ephemeral verify {ds})")
    return 0
