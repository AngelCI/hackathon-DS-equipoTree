"""Hub de datos del escenario DANA (Valencia, 29-oct-2024).

Un único backend HTTP, sin dependencias, que hace de sistema de origen para
todos los participantes del espacio de datos efímero. Cada agente EUNOMIA
publica sólo los endpoints que le corresponden (su connector apunta aquí).

PULL (snapshot)
  GET  /avisos                    avisos AEMET (en vivo si AEMET_API_KEY y AEMET_LIVE=1)
  GET  /caudales                  caudales SAIH Júcar
  GET  /vias                      estado de carreteras
  GET  /suministros               necesidades de suministros (voluntariado)
  GET  /albergues                 albergues y plazas libres (voluntariado)

  ?fuente=<id> identifica al participante que pide o se suscribe: los
  eventos llevan "fuente" y suministros/albergues se filtran por `operador`.
  GET  /atrapados                 localización de personas atrapadas
  GET  /reportes                  reportes ciudadanos tal cual llegan (con bulos)
  GET  /anegamientos/verificados  reportes con trust_score y veredicto
  GET  /telemetria                última lectura del sensor del nodo de campo

PUSH (mismo contrato que la fábrica de la demo de EUNOMIA)
  POST /subscriptions/subscribe          {"url": ..., "event_type": ...} -> 201 {"data": {"ID": n}}
  POST /subscriptions/unsubscribe/{id}
  event_type: anegamiento | atrapados | telemetria-campo | suministros
"""

from __future__ import annotations

import io
import json
import math
import os
import tarfile
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

DATA = Path(os.environ.get("HUB_DATA", Path(__file__).resolve().parent / "data"))
PORT = int(os.environ.get("HUB_PORT", "8080"))
PERIOD = float(os.environ.get("HUB_EVENT_PERIOD", "2.5"))
THRESHOLD = float(os.environ.get("HUB_TRUST_THRESHOLD", "0.6"))
AEMET_KEY = os.environ.get("AEMET_API_KEY", "").strip()
AEMET_LIVE = os.environ.get("AEMET_LIVE", "0") == "1"
AEMET_AREA = os.environ.get("AEMET_AREA", "77")  # 77 = Comunitat Valenciana


def load(name: str) -> Any:
    return json.loads((DATA / f"{name}.json").read_text(encoding="utf-8"))


AVISOS = load("avisos")
CAUDALES = load("caudales")
VIAS = load("vias")
SUMINISTROS = load("suministros")
ATRAPADOS = load("atrapados")
REPORTES = load("reportes")
ALBERGUES = load("albergues")


def of(items: List[Dict[str, Any]], fuente: str) -> List[Dict[str, Any]]:
    """Los registros de una organización (campo `operador`). Si no tiene ninguno, todos:
    así una organización que se suma sin datos propios ve el conjunto de demo."""
    mine = [x for x in items if x.get("operador") == fuente]
    return mine or items


def now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds")


def km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


# ---------------------------------------------------------------------------
# Telemetría del nodo de campo (sensor de nivel que lleva el voluntariado)
# ---------------------------------------------------------------------------

SENSOR = {
    "id": "CAMPO-VOL-01",
    "operador": "voluntarios",
    "punto": "Barranco del Poyo - puente de Paiporta",
    "lat": 39.429,
    "lon": -0.419,
    "umbral_alerta_m": 1.0,
    "umbral_peligro_m": 2.0,
}
_level = {"m": 0.6}
_level_lock = threading.Lock()


def telemetry_reading(i: int) -> Dict[str, Any]:
    """La lectura i-ésima de una suscripción: cada consumidor ve la crecida desde el principio."""
    m = round(min(0.6 + 0.15 * (i + 1), 3.2), 2)
    with _level_lock:
        _level["m"] = m
    estado = "peligro" if m >= SENSOR["umbral_peligro_m"] else "alerta" if m >= SENSOR["umbral_alerta_m"] else "normal"
    return {**SENSOR, "nivel_m": m, "estado": estado, "medido": now()}


def telemetry_current() -> Dict[str, Any]:
    with _level_lock:
        m = round(_level["m"], 2)
    estado = "peligro" if m >= SENSOR["umbral_peligro_m"] else "alerta" if m >= SENSOR["umbral_alerta_m"] else "normal"
    return {**SENSOR, "nivel_m": m, "estado": estado, "medido": now()}


# ---------------------------------------------------------------------------
# Verificación de reportes ciudadanos: evitar bulos, aprovechar lo bueno
# ---------------------------------------------------------------------------

MAX_PLAUSIBLE_CM = 400


def verify(rep: Dict[str, Any]) -> Dict[str, Any]:
    """trust_score en [0,1] cruzando el reporte con fuentes oficiales y de campo."""
    lat, lon = rep["lat"], rep["lon"]
    score, motivos = 0.0, []

    # 1. ¿Hay aviso meteorológico activo en la zona?
    best = None
    for a in AVISOS:
        if km(lat, lon, a["centro"]["lat"], a["centro"]["lon"]) <= a["radio_km"]:
            if best is None or (a["nivel"] == "rojo" and best["nivel"] != "rojo"):
                best = a
    if best and best["nivel"] == "rojo":
        score += 0.4
        motivos.append(f"aviso rojo AEMET ({best['zona']})")
    elif best:
        score += 0.25
        motivos.append(f"aviso {best['nivel']} AEMET ({best['zona']})")
    else:
        motivos.append("sin aviso meteorológico en la zona")

    # 2. ¿Algún sensor oficial (SAIH) o de campo cercano está en alerta?
    near: List[Tuple[float, str]] = []
    for c in CAUDALES:
        d = km(lat, lon, c["lat"], c["lon"])
        if d <= 15 and c["caudal_m3s"] >= c["umbral_alerta_m3s"]:
            near.append((d, f"{c['punto']} {c['caudal_m3s']} m3/s"))
    t = telemetry_current()
    if km(lat, lon, t["lat"], t["lon"]) <= 5 and t["estado"] != "normal":
        near.append((0.0, f"nodo de campo {t['id']} {t['nivel_m']} m"))
    if near:
        near.sort()
        score += 0.35
        motivos.append(f"sensor en alerta a {near[0][0]:.1f} km: {near[0][1]}")
    else:
        motivos.append("ningún sensor cercano en alerta")

    # 3. Plausibilidad física: un nivel imposible invalida el reporte.
    if rep["nivel_agua_cm"] > MAX_PLAUSIBLE_CM:
        score = min(score, 0.3)
        motivos.append(f"nivel implausible ({rep['nivel_agua_cm']} cm)")
    else:
        score += 0.25

    score = round(min(score, 1.0), 2)
    return {
        **rep,
        "trust_score": score,
        "veredicto": "verificado" if score >= THRESHOLD else "descartado",
        "motivos": motivos,
    }


# ---------------------------------------------------------------------------
# AEMET OpenData en vivo (opcional): avisos CAP del área
# ---------------------------------------------------------------------------

_live_cache: Dict[str, Any] = {"t": 0.0, "avisos": None}
CAP = "{urn:oasis:names:tc:emergency:cap:1.2}"


def _fetch(url: str, timeout: float = 8) -> bytes:
    req = urllib.request.Request(url, headers={"Accept": "*/*", "cache-control": "no-cache"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _cap_to_aviso(xml: bytes) -> List[Dict[str, Any]]:
    out = []
    root = ET.fromstring(xml)
    for info in root.findall(f"{CAP}info"):
        if not (info.findtext(f"{CAP}language") or "").startswith("es"):
            continue
        nivel = ""
        for p in info.findall(f"{CAP}parameter"):
            if (p.findtext(f"{CAP}valueName") or "").endswith("nivel"):
                nivel = (p.findtext(f"{CAP}value") or "").lower()
        for area in info.findall(f"{CAP}area"):
            pts = []
            for pair in (area.findtext(f"{CAP}polygon") or "").split():
                la, lo = pair.split(",")
                pts.append((float(la), float(lo)))
            if not pts:
                continue
            clat = sum(p[0] for p in pts) / len(pts)
            clon = sum(p[1] for p in pts) / len(pts)
            out.append({
                "id": root.findtext(f"{CAP}identifier"),
                "fuente": "AEMET OpenData",
                "evento": info.findtext(f"{CAP}event"),
                "nivel": nivel or (info.findtext(f"{CAP}severity") or "").lower(),
                "zona": area.findtext(f"{CAP}areaDesc"),
                "centro": {"lat": round(clat, 3), "lon": round(clon, 3)},
                "radio_km": round(max(km(clat, clon, a, b) for a, b in pts), 1),
                "desde": info.findtext(f"{CAP}onset"),
                "hasta": info.findtext(f"{CAP}expires"),
                "descripcion": info.findtext(f"{CAP}description"),
            })
    return out


def live_avisos() -> Optional[List[Dict[str, Any]]]:
    if not (AEMET_KEY and AEMET_LIVE):
        return None
    if time.time() - _live_cache["t"] < 300 and _live_cache["avisos"] is not None:
        return _live_cache["avisos"]
    try:
        meta = json.loads(_fetch(
            f"https://opendata.aemet.es/opendata/api/avisos_cap/ultimoelaborado/area/{AEMET_AREA}?api_key={AEMET_KEY}"
        ))
        if meta.get("estado") != 200 or not meta.get("datos"):
            # 404 = no hay avisos en vigor: es una respuesta válida en vivo.
            avisos: List[Dict[str, Any]] = []
        else:
            blob = _fetch(meta["datos"])
            avisos = []
            with tarfile.open(fileobj=io.BytesIO(blob), mode="r:*") as tar:
                for m in tar.getmembers():
                    f = tar.extractfile(m) if m.isfile() else None
                    if f:
                        avisos.extend(_cap_to_aviso(f.read()))
        _live_cache.update(t=time.time(), avisos=avisos)
        return avisos
    except Exception as e:  # noqa: BLE001 - cualquier fallo cae al snapshot
        print(f"[hub] AEMET en vivo no disponible ({e}); uso el snapshot", flush=True)
        return None


def avisos_payload() -> Dict[str, Any]:
    live = live_avisos()
    if live is not None:
        return {"origen": "live", "consultado": now(), "avisos": live}
    return {"origen": "recorded", "consultado": now(), "avisos": AVISOS}


# ---------------------------------------------------------------------------
# Suscripciones y simulador de eventos (PUSH)
# ---------------------------------------------------------------------------

_subs: Dict[int, Dict[str, Any]] = {}
_subs_lock = threading.Lock()
_next_id = {"v": 1}

def _cycle(items: List[Dict[str, Any]], i: int) -> Dict[str, Any]:
    return items[i % len(items)]


# Cada generador recibe (índice del evento en la suscripción, fuente que se suscribió).
STREAMS = {
    "anegamiento": lambda i, f: verify(_cycle(REPORTES, i)),
    "atrapados": lambda i, f: {**_cycle(ATRAPADOS, i), "estado": "pendiente de rescate"},
    "suministros": lambda i, f: _cycle(of(SUMINISTROS, f), i),
    "telemetria-campo": lambda i, f: telemetry_reading(i),
}


def subscribe(url: str, event_type: str, fuente: str = "") -> Dict[str, Any]:
    with _subs_lock:
        sid = _next_id["v"]
        _next_id["v"] += 1
        sub = {"ID": sid, "url": url, "event_type": event_type, "fuente": fuente, "created_at": now(), "seq": 0, "fails": 0}
        _subs[sid] = sub
    print(f"[hub] + suscripción {sid} {event_type} ({fuente or 'sin fuente'}) -> {url}", flush=True)
    return {k: sub[k] for k in ("ID", "url", "event_type", "created_at")}


def unsubscribe(sid: int) -> bool:
    with _subs_lock:
        gone = _subs.pop(sid, None)
    print(f"[hub] - suscripción {sid}", flush=True)
    return gone is not None


def _post(url: str, body: Dict[str, Any]) -> None:
    data = json.dumps(body, ensure_ascii=False).encode()
    req = urllib.request.Request(url, data=data, method="POST", headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=3) as r:
        r.read()


def simulator() -> None:
    while True:
        time.sleep(PERIOD)
        with _subs_lock:
            subs = list(_subs.values())
        for sub in subs:
            make = STREAMS.get(sub["event_type"])
            if not make:
                continue
            event = {"tipo": sub["event_type"], "fuente": sub["fuente"], "seq": sub["seq"] + 1, "emitido": now(),
                     "dato": make(sub["seq"], sub["fuente"])}
            try:
                _post(sub["url"], event)
                sub["seq"] += 1
                sub["fails"] = 0
            except Exception as e:  # noqa: BLE001
                sub["fails"] += 1
                print(f"[hub] ! suscripción {sub['ID']}: {e}", flush=True)
                if sub["fails"] >= 20:
                    unsubscribe(sub["ID"])


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

# Cada GET recibe la fuente (?fuente=<id del participante>) que hace la petición.
GETS = {
    "/health": lambda f: {"ok": True, "escenario": "dana", "suscripciones": len(_subs)},
    "/avisos": lambda f: avisos_payload(),
    "/caudales": lambda f: CAUDALES,
    "/vias": lambda f: VIAS,
    "/suministros": lambda f: of(SUMINISTROS, f),
    "/albergues": lambda f: of(ALBERGUES, f),
    "/atrapados": lambda f: ATRAPADOS,
    "/reportes": lambda f: REPORTES,
    "/anegamientos/verificados": lambda f: sorted((verify(r) for r in REPORTES), key=lambda r: -r["trust_score"]),
    "/telemetria": lambda f: telemetry_current(),
}


def query(path: str) -> Dict[str, str]:
    from urllib.parse import parse_qs, urlsplit
    return {k: v[0] for k, v in parse_qs(urlsplit(path).query).items()}


class Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, body: Any) -> None:
        raw = json.dumps(body, ensure_ascii=False, indent=2).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        fn = GETS.get(path)
        if fn:
            self._send(200, fn(query(self.path).get("fuente", "")))
        else:
            self._send(404, {"error": f"no such resource {path}", "endpoints": sorted(GETS)})

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0].rstrip("/")
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if path == "/subscriptions/subscribe":
            try:
                body = json.loads(raw or b"{}")
                url, etype = body["url"], body["event_type"]
            except (ValueError, KeyError):
                return self._send(400, {"error": "body must be {\"url\": ..., \"event_type\": ...}"})
            if etype not in STREAMS:
                return self._send(400, {"error": f"unknown event_type {etype}", "event_types": sorted(STREAMS)})
            fuente = body.get("fuente") or query(self.path).get("fuente", "")
            return self._send(201, {"message": "Subscribed successfully", "data": subscribe(url, etype, fuente)})
        if path.startswith("/subscriptions/unsubscribe/"):
            try:
                sid = int(path.rsplit("/", 1)[1])
            except ValueError:
                return self._send(400, {"error": "invalid subscription id"})
            unsubscribe(sid)
            return self._send(200, {"message": "Unsubscribed successfully"})
        self._send(404, {"error": f"no such resource {path}"})

    def log_message(self, fmt: str, *args: Any) -> None:
        print(f"[hub] {self.address_string()} {fmt % args}", flush=True)


def main() -> None:
    threading.Thread(target=simulator, daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"[hub] escenario DANA en :{PORT} (AEMET en vivo: {'sí' if AEMET_KEY and AEMET_LIVE else 'no'})", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
