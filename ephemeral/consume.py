"""Consumir un flujo del espacio efímero: `pull` (snapshot) y `watch` (tiempo real).

Un flujo puede tenerlo publicado más de un participante (p. ej. dos
organizaciones de voluntariado). Se negocia con cada proveedor por separado
—un acuerdo y una transferencia por proveedor, cada uno con su trazabilidad—
y en `watch` todos empujan al mismo EventSink local.

Mismo recorrido que extensions/demo/consume.py: login GNAP, catálogo,
negociación de 8 pasos y transferencia.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from eunomia.ext import Peer, exchange, http, log

GREEN, RED, YELLOW, CYAN, DIM, RESET = "\033[32m", "\033[31m", "\033[33m", "\033[36m", "\033[2m", "\033[0m"

# (agente proveedor, etiqueta del participante, título del dataset)
Provider = Tuple[Peer, str, str]


def agreement(consumer: Peer, provider: Peer, wanted_title: str, verbose: bool = False) -> Tuple[exchange.Session, str, Dict[str, Any]]:
    exchange.verbose(verbose)
    s = exchange.Session(consumer, provider, empty_hint="eunomia ephemeral status")
    chosen = exchange.pick_dataset(s.discover(), wanted_title, is_default=False)
    log.info(f"Dataset  : {chosen.get('title')}")
    log.info(f"Formatos : {', '.join(exchange.formats(chosen))}")
    return s, s.negotiate(exchange.offer(chosen["hasPolicy"][0], chosen["@id"])), chosen


def pull(consumer: Peer, providers: List[Provider], verbose: bool = False) -> Dict[str, Any]:
    """Un snapshot por proveedor: {etiqueta: datos}."""
    out: Dict[str, Any] = {}
    for provider, label, title in providers:
        log.step(f"── {label} ({provider.name}) ──")
        s, agr, _ = agreement(consumer, provider, title, verbose)
        log.step("Transferencia HTTP_PULL")
        pids = s.request_transfer(agr, "HTTP_PULL")
        url = exchange.dataplane_url(s.start(pids), provider)
        if not url:
            raise log.fail("La transferencia arrancó sin dirección de dataplane")
        try:
            r = http.checked("GET", url, timeout=60)
            log.ok(f"GET {url} -> {r.status}")
            out[label] = r.json()
        finally:
            s.complete(pids)
    return out


def stamp(event: Any) -> str:
    """Hora de llegada y latencia extremo a extremo (fuente -> dataplane -> consumidor)."""
    now = datetime.now(timezone.utc)
    lat = ""
    try:
        sent = datetime.fromisoformat(event["emitido"])
        lat = f" {int((now - sent).total_seconds() * 1000):>4} ms"
    except (KeyError, TypeError, ValueError):
        pass
    return now.astimezone().strftime("%H:%M:%S") + lat


def describe(event: Any, labels: Dict[str, str]) -> str:
    """Una línea legible por evento, con el participante que lo publica."""
    if not isinstance(event, dict):
        return str(event)[:200]
    d = event.get("dato") or {}
    tipo = event.get("tipo", "?")
    seq = event.get("seq", "")
    who = labels.get(event.get("fuente") or "", event.get("fuente") or "")
    head = f"#{seq:<3} " + (f"{CYAN}[{who}]{RESET} " if who else "")
    if tipo == "anegamiento":
        ok = d.get("veredicto") == "verificado"
        mark = f"{GREEN}✔ VERIFICADO{RESET}" if ok else f"{RED}✖ DESCARTADO{RESET}"
        why = "; ".join(d.get("motivos", []))
        return f"{head}{mark} {d.get('trust_score', 0):.2f}  {d.get('municipio')}: {d.get('texto')}  {DIM}[{d.get('canal')}] {why}{RESET}"
    if tipo == "telemetria-campo":
        col = {"normal": GREEN, "alerta": YELLOW, "peligro": RED}.get(d.get("estado"), "")
        return f"{head}{d.get('id')} {d.get('punto')}: nivel {d.get('nivel_m'):.2f} m  {col}{str(d.get('estado')).upper()}{RESET}"
    if tipo == "atrapados":
        extra = f" ({d['vulnerables']})" if d.get("vulnerables") else ""
        return f"{head}{RED}SOS{RESET} {d.get('personas')} persona(s) en {d.get('municipio')}, {d.get('lugar')}{extra}  [{d.get('lat')}, {d.get('lon')}]"
    if tipo == "suministros":
        return f"{head}{d.get('municipio')} · {d.get('punto')}: {d.get('necesidad')} ({d.get('cantidad')}) prioridad {d.get('prioridad')}"
    return head + json.dumps(event, ensure_ascii=False)[:200]


def watch(consumer: Peer, providers: List[Provider], ids: Dict[str, str], count: Optional[int], verbose: bool = False) -> int:
    """Una transferencia HTTP_PUSH por proveedor, todas hacia el mismo sink."""
    received = 0
    open_transfers: List[Tuple[exchange.Session, Dict[str, str], Peer]] = []
    with exchange.EventSink(exchange.sink_port()) as sink:
        try:
            for provider, label, title in providers:
                log.step(f"── {label} ({provider.name}) ──")
                s, agr, chosen = agreement(consumer, provider, title, verbose)
                if "HTTP_PUSH" not in exchange.formats(chosen):
                    log.warn(f"  {label} no ofrece HTTP_PUSH para este flujo; se omite")
                    continue
                log.step("Transferencia HTTP_PUSH (tiempo real)")
                pids = s.request_transfer(agr, "HTTP_PUSH", sink.data_address)
                s.start(pids)
                open_transfers.append((s, pids, provider))
            if not open_transfers:
                raise log.fail("Ningún proveedor ofrece este flujo en tiempo real; usa `eunomia ephemeral pull`")
            names = ", ".join(p.name for _, _, p in open_transfers)
            log.ok(f"\nEventos de {names} -> {consumer.name}" + (f" (hasta {count})" if count else ", Ctrl+C para parar") + "\n")
            while count is None or received < count:
                event = sink.wait(timeout=60)
                if event is None:
                    log.warn("Sin eventos en 60 s; ¿están arriba las fuentes? (eunomia ephemeral status)")
                    continue
                received += 1
                print(f"{DIM}{stamp(event)}{RESET} " + describe(event, ids), flush=True)
        except KeyboardInterrupt:
            print(file=sys.stderr)
        finally:
            for s, pids, provider in open_transfers:
                log.step(f"Cerrando la transferencia: {provider.name} se desuscribe de su fuente")
                try:
                    s.complete(pids)
                except BaseException as e:  # noqa: BLE001 - un proveedor caído no impide cerrar el resto
                    log.warn(f"  {provider.name} no responde ({str(e).splitlines()[0][:120] if str(e) else type(e).__name__}); "
                             "su transferencia queda abierta en su agente")
    log.ok(f"{received} evento(s) recibidos")
    return 0
