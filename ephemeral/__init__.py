"""Espacios de datos efímeros: se abren para un fin, caducan y sólo dejan logs.

  eunomia ephemeral scenarios
  eunomia ephemeral open dana --scenario dana --ttl 72h
  eunomia ephemeral join dana cruz-roja --role voluntariado --label "Cruz Roja Española"
  eunomia ephemeral watch dana anegamientos --consumer ume
  eunomia ephemeral pull dana vias --consumer ume
  eunomia ephemeral status
  eunomia ephemeral close dana -y
  eunomia ephemeral verify dana
"""

from __future__ import annotations

import argparse
import getpass
import json
from typing import List

from eunomia.ext import ComposeService, Extension, Peer, exchange, http, log

from . import audit, consume, lifecycle, scenario


def _flow_peers(a: argparse.Namespace):
    """Consumidor y proveedores del flujo (todos los que lo publican, o sólo --provider)."""
    st = lifecycle.load_state(a.ds)
    sc = scenario.load(st["scenario"])
    sc.flow(a.flow)
    if a.consumer not in st["participants"]:
        raise log.fail(f"{a.consumer!r} no forma parte de {a.ds}. Participantes: {', '.join(st['participants'])}")
    provs = lifecycle.providers_of(st, a.flow)
    if a.provider:
        provs = [p for p in provs if p["id"] == a.provider]
    provs = [p for p in provs if p["id"] != a.consumer]
    if not provs:
        roles = ", ".join(sc.roles_with_flow(a.flow))
        raise log.fail(f"Nadie publica {a.flow!r} en {a.ds}" + (f" (con --provider {a.provider})" if a.provider else "")
                       + f". Lo publican los roles: {roles}. Ej.: eunomia ephemeral join {a.ds} <id> --role <rol>")
    providers = [(lifecycle.peer(a.ds, p["id"]), p["label"], p["datasets"][a.flow]) for p in provs]
    labels = {p["id"]: p["label"] for p in st["participants"].values()}
    return lifecycle.peer(a.ds, a.consumer), providers, labels


def _pull(a: argparse.Namespace) -> int:
    consumer, providers, _ = _flow_peers(a)
    data = consume.pull(consumer, providers, a.verbose)
    print(json.dumps(data if len(data) > 1 else next(iter(data.values())), indent=2, ensure_ascii=False))
    return 0


def _watch(a: argparse.Namespace) -> int:
    consumer, providers, labels = _flow_peers(a)
    return consume.watch(consumer, providers, labels, a.count, a.verbose)


def _scenarios(a: argparse.Namespace) -> int:
    for sc in scenario.all_scenarios():
        print(f"{sc.name:<10} {sc.title}")
        print(f"           {sc.spec.get('description', '')}")
        print("           roles:")
        for r, v in sc.roles.items():
            k = "oficial" if v.get("official") else "no oficial"
            flows = ", ".join(f"{f} ({sc.flows[f]['mode']})" for f in v.get("flows", [])) or "sólo consume"
            print(f"           - {r:<13} {k:<10} {flows}")
        print("           al abrir: " + ", ".join(f"{p['id']} ({p['role']})" for p in sc.initial()))
    return 0


class Ephemeral(Extension):
    name = "ephemeral"
    help = "espacios de datos efímeros: abrir, sumar nodos, intercambiar en tiempo real, cerrar dejando sólo logs"

    def commands(self, parser: argparse.ArgumentParser, actions: "argparse._SubParsersAction") -> None:
        p = actions.add_parser("scenarios", help="lista los escenarios disponibles")
        p.set_defaults(run=_scenarios)

        p = actions.add_parser("open", help="el gestor abre un espacio: authority, agentes con VC, backend y catálogos")
        p.add_argument("ds", help="nombre corto del espacio, p. ej. dana")
        p.add_argument("--scenario", default="dana")
        p.add_argument("--ttl", default="72h", help="caducidad: 30m, 72h, 7d (default 72h)")
        p.add_argument("--manager", default=getpass.getuser(), help="quién lo abre (queda en el archivo)")
        p.add_argument("--title", help="nombre del incidente, p. ej. 'DANA Valencia dic-2026' (default: el de la plantilla)")
        p.add_argument("--participant", action="append", metavar="ID:ROL[:ETIQUETA]",
                       help="participante inicial; repetible. Sustituye a los `initial` de la plantilla")
        p.set_defaults(run=lambda a: lifecycle.open_ds(a.ds, a.scenario, a.ttl, a.manager, a.participant, a.title))

        p = actions.add_parser("join", help="canal de contingencia: un participante nuevo se suma al espacio en minutos")
        p.add_argument("ds")
        p.add_argument("participant", help="id del participante, p. ej. cruz-roja")
        p.add_argument("--role", required=True, help="rol de la plantilla, p. ej. voluntariado (ver: eunomia ephemeral scenarios)")
        p.add_argument("--label", help="nombre visible, p. ej. 'Cruz Roja Española'")
        p.add_argument("--source", help="URL base de su fuente de datos, vista desde los contenedores (default: hub del escenario)")
        p.set_defaults(run=lambda a: lifecycle.join(a.ds, a.participant, a.role, a.label, a.source))

        p = actions.add_parser("extend", help="amplía la caducidad del espacio y renueva sus políticas ODRL")
        p.add_argument("ds")
        p.add_argument("--ttl", required=True, help="cuánto ampliar: 30m, 24h, 2d")
        p.add_argument("--from-now", action="store_true", help="contar desde ahora en vez de desde la caducidad actual")
        p.set_defaults(run=lambda a: lifecycle.extend(a.ds, a.ttl, a.from_now))

        p = actions.add_parser("status", help="espacios abiertos, participantes y caducidad")
        p.add_argument("ds", nargs="?")
        p.set_defaults(run=lambda a: lifecycle.status(a.ds))

        for action, helptext in (("pull", "negocia y trae un snapshot de un flujo"), ("watch", "negocia y muestra un flujo en tiempo real")):
            p = actions.add_parser(action, help=helptext)
            p.add_argument("ds")
            p.add_argument("flow")
            p.add_argument("--consumer", required=True, help="participante que consume (p. ej. ume)")
            p.add_argument("--provider", help="sólo este proveedor (default: todos los que publican el flujo)")
            p.add_argument("-v", "--verbose", action="store_true")
            if action == "watch":
                p.add_argument("-n", "--count", type=int, help="parar tras N eventos (default: Ctrl+C)")
                p.set_defaults(run=_watch)
            else:
                p.set_defaults(run=_pull)

        p = actions.add_parser("close", help="archiva los logs con hash encadenado y destruye el espacio")
        p.add_argument("ds")
        p.add_argument("-y", "--yes", action="store_true")
        p.set_defaults(run=lambda a: lifecycle.close(a.ds, a.yes))

        p = actions.add_parser("verify", help="comprueba la integridad del archivo de un espacio cerrado")
        p.add_argument("ds")
        p.set_defaults(run=lambda a: audit.verify(a.ds))

    def services(self) -> List[ComposeService]:
        return [sc.service() for sc in scenario.all_scenarios()]

    def test(self, consumer: Peer, provider: Peer, args: argparse.Namespace) -> int:
        """E2E genérico: el primer dataset HTTP_PULL del proveedor."""
        s = exchange.Session(consumer, provider, empty_hint="eunomia ephemeral open <ds>")
        pulls = [d for d in s.discover() if "HTTP_PULL" in exchange.formats(d) and d.get("hasPolicy")]
        if not pulls:
            raise log.fail(f"{provider.name} no publica ningún dataset HTTP_PULL")
        chosen = pulls[0]
        log.info(f"Dataset: {chosen.get('title')}")
        agreement = s.negotiate(exchange.offer(chosen["hasPolicy"][0], chosen["@id"]))
        pids = s.request_transfer(agreement, "HTTP_PULL")
        url = exchange.dataplane_url(s.start(pids), provider)
        try:
            r = http.checked("GET", url, timeout=60)
            print(r.text[:1500])
        finally:
            s.complete(pids)
        log.ok("EPHEMERAL TEST PASSED")
        return 0


extension = Ephemeral()
