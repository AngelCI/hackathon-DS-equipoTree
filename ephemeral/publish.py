"""Publicar los flujos de un participante en el catálogo de su agente.

El participante publica los flujos de su rol. Por flujo: dataset, una
distribución por modo (HTTP_PULL siempre que haya un snapshot; HTTP_PUSH si
es un flujo en tiempo real), la política ODRL del espacio efímero y un
connector instance por distribución apuntando a la fuente de datos del
participante (su propia API, o el hub del escenario si no tiene). Mismo
patrón que extensions/demo/publish.py.

Una fuente propia debe exponer los mismos endpoints que el hub: los `path`
de cada flujo para pull y /subscriptions/subscribe|unsubscribe para push.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Dict, List

from eunomia.ext import Peer, catalog, http, log

from .scenario import Scenario

TEMPLATES = Path(__file__).resolve().parent / "templates"


def _tpl(name: str) -> Dict[str, Any]:
    return json.loads((TEMPLATES / f"{name}.json").read_text(encoding="utf-8"))


def title(flow: Dict[str, Any], ds: str, label: str) -> str:
    """Único por participante: varios pueden publicar el mismo flujo."""
    return f"[{ds}] {flow['title']} · {label}"


def policy(sc: Scenario, flow: Dict[str, Any], opened_at: str, expires_at: str) -> Dict[str, Any]:
    """Uso permitido sólo para la finalidad del espacio y mientras esté abierto."""
    return {
        "odrlOffer": {
            "permission": [
                {
                    "action": "use",
                    "constraint": [
                        {"leftOperand": "purpose", "operator": "isA", "rightOperand": sc.purpose},
                        {"leftOperand": "dateTime", "operator": "gteq", "rightOperand": opened_at},
                        {"leftOperand": "dateTime", "operator": "lteq", "rightOperand": expires_at},
                    ],
                }
            ],
            "obligation": [
                {"action": "attribute", "constraint": [{"leftOperand": "recipient", "operator": "isA", "rightOperand": "coordinacion-emergencia"}]}
            ],
            "prohibition": [{"action": a, "constraint": []} for a in flow.get("prohibit", [])],
        },
        "entityType": "Dataset",
        "description": f"Espacio de datos efímero ({sc.purpose}): uso sólo para esa finalidad entre {opened_at} y {expires_at}.",
    }


def distributions(flow: Dict[str, Any]) -> List[str]:
    out = []
    if flow["mode"] == "push":
        out.append("HTTP_PUSH")
    if flow.get("path") or flow.get("pull_path"):
        out.append("HTTP_PULL")
    return out


def source_base(sc: Scenario, part: Dict[str, Any]) -> str:
    """La fuente de datos del participante, tal como la alcanza su agente (desde su contenedor)."""
    return (part.get("source") or sc.backend_url(docker=True)).rstrip("/")


def connector(fmt: str, flow: Dict[str, Any], sc: Scenario, part: Dict[str, Any]) -> Dict[str, Any]:
    base = source_base(sc, part)
    # ?fuente= identifica al participante ante la fuente (el hub filtra y etiqueta con él).
    q = f"?fuente={part['id']}"
    owner = part["id"].upper()
    if fmt == "HTTP_PULL":
        path = flow.get("path") or flow["pull_path"]
        return {
            "metadata": {"description": f"GET {path} de la fuente de {part['label']}", "ownerId": owner},
            "dryRun": False,
            "parameters": {"ACCESS_URL": f"{base}{path}{q}", "ACCESS_METHODS": ["GET"], "ACCESS_HEADERS": {"Accept": "application/json"}},
        }
    return {
        "metadata": {"description": f"Suscripción a eventos {flow['event_type']} de la fuente de {part['label']}", "ownerId": owner},
        "parameters": {
            "SUB_URL": f"{base}/subscriptions/subscribe{q}",
            "UNSUB_URL": f"{base}/subscriptions/unsubscribe",
            "EVENT_TYPE": flow["event_type"],
        },
    }


def renew_policies(agent: Peer, sc: Scenario, part: Dict[str, Any], ds: str, opened_at: str, expires_at: str) -> int:
    """Publica la política con la nueva caducidad y retira las anteriores.

    Los acuerdos ya firmados conservan sus términos; sólo cambia lo que se
    ofrece a partir de ahora. Devuelve cuántos datasets se renovaron.
    """
    cat = catalog.Catalog(agent.url)
    by_title = {d.get("dctTitle"): d["id"] for d in cat.datasets()}
    renewed = 0
    for name, t in (part.get("datasets") or {}).items():
        dataset_id = by_title.get(t)
        if not dataset_id:
            log.warn(f"  {agent.name}: {name} no está en el catálogo, se omite")
            continue
        old = cat.get(f"/catalog-agent/odrl-policies/entity/{dataset_id}") or []
        pol = policy(sc, sc.flow(name), opened_at, expires_at)
        pol["entityId"] = dataset_id
        new_id = cat.post("/catalog-agent/odrl-policies", pol).get("id")
        for p in old:
            if p.get("id") and p["id"] != new_id:
                r = http.request("DELETE", f"{cat.api}/catalog-agent/odrl-policies/{p['id']}")
                if not r.ok:
                    log.warn(f"  {agent.name}: no se pudo retirar la política {p['id']} (HTTP {r.status})")
        log.ok(f"  {agent.name}: {name:<17} política renovada hasta {expires_at}")
        renewed += 1
    return renewed


def publish(agent: Peer, sc: Scenario, part: Dict[str, Any], ds: str, opened_at: str, expires_at: str) -> Dict[str, str]:
    """Publica en `agent` los flujos del rol del participante. Devuelve {flujo: título del dataset}."""
    flows = sc.flows_of_role(part["role"])
    if not flows:
        log.info(f"  {agent.name}: rol {part['role']}, no publica flujos (sólo consume)")
        return {}
    cat = catalog.Catalog(agent.url)
    existing = {d.get("dctTitle") for d in cat.datasets()}
    catalog_id = cat.main_catalog_id()
    data_service_id = cat.main_data_service_id()
    templates: Dict[str, Any] = {"HTTP_PULL": None, "HTTP_PUSH": None}
    published: Dict[str, str] = {}

    for name, flow in flows.items():
        t = title(flow, ds, part["label"])
        if t in existing:
            log.ok(f"  {agent.name}: {name} ya publicado")
            published[name] = t
            continue
        dataset_id = cat.post(
            "/catalog-agent/datasets",
            {"dctTitle": t, "dctDescription": f"{flow['description']} Fuente: {part['label']}.", "catalogId": catalog_id},
        )["id"]
        pol = policy(sc, flow, opened_at, expires_at)
        pol["entityId"] = dataset_id
        cat.post("/catalog-agent/odrl-policies", pol)

        for fmt in distributions(flow):
            dist_id = cat.post(
                "/catalog-agent/distributions",
                {
                    "dctTitle": f"{t} - {fmt.replace('_', ' ')}",
                    "dctDescription": flow["description"],
                    "dcatAccessService": data_service_id,
                    "datasetId": dataset_id,
                    "dctFormats": fmt,
                },
            )["id"]
            if templates[fmt] is None:
                templates[fmt] = cat.template(_tpl("connector-pull" if fmt == "HTTP_PULL" else "connector-push"))
            body = copy.deepcopy(connector(fmt, flow, sc, part))
            body["templateName"] = templates[fmt]["name"]
            body["templateVersion"] = templates[fmt]["version"]
            body["distributionId"] = dist_id
            cat.post("/connector/instances", body)
        log.ok(f"  {agent.name}: {name:<17} {' + '.join(distributions(flow))}")
        published[name] = t
    return published
