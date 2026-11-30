"""Trazabilidad: lo único que sobrevive a un espacio de datos efímero.

Al cerrar, se recoge de cada agente lo que ocurrió (acuerdos, negociaciones,
transferencias, catálogo) y los logs de cada instancia y del hub. Todo entra
en archive/<ds>/audit.jsonl como una cadena de hashes: cada entrada lleva el
hash de la anterior, así que alterar o quitar una rompe todas las siguientes.
Los logs van en ficheros aparte y la cadena guarda su sha256.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple

from eunomia.ext import REPO_ROOT, agent, http, log, settings

HERE = Path(__file__).resolve().parent
ARCHIVE = HERE / "archive"
GENESIS = "0" * 64

AGENT_EVIDENCE = {
    "agreements": "/api/v1/negotiation-agent/agreements",
    "negotiation-processes": "/api/v1/negotiation-agent/negotiation-processes",
    "transfer-processes": "/api/v1/transfer-agent/transfer-processes",
    "catalog-datasets": "/api/v1/catalog-agent/datasets",
    "mates": "/api/v1/mates/all",
}


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def link(prev: str, entry: Dict[str, Any]) -> str:
    return sha256((prev + canonical(entry)).encode())


class Chain:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.prev = GENESIS
        self.n = 0
        self.f = path.open("w", encoding="utf-8")

    def add(self, kind: str, source: str, **payload: Any) -> None:
        self.n += 1
        entry = {"seq": self.n, "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "kind": kind, "source": source, **payload}
        h = link(self.prev, entry)
        self.f.write(canonical({**entry, "prev_hash": self.prev, "hash": h}) + "\n")
        self.prev = h

    def close(self) -> None:
        self.f.close()


def _logs(cmd: List[str]) -> bytes:
    r = subprocess.run(cmd, cwd=REPO_ROOT, capture_output=True)
    return r.stdout + r.stderr


def collect(st: Dict[str, Any], sc: Any) -> Path:
    ds = st["ds"]
    out = ARCHIVE / ds
    (out / "logs").mkdir(parents=True, exist_ok=True)
    chain = Chain(out / "audit.jsonl")
    chain.add("dataspace", ds, state=st)

    for participant, info in st["participants"].items():
        name = info["agent"]
        try:
            url = agent(name).url
        except Exception as e:  # noqa: BLE001
            chain.add("error", name, error=str(e))
            continue
        for what, path in AGENT_EVIDENCE.items():
            try:
                data = http.get_json(f"{url}{path}")
                count = len(data) if isinstance(data, list) else None
                chain.add(what, name, participant=participant, count=count, data=data)
                log.ok(f"  {name:<20} {what:<22} {count if count is not None else 'ok'}")
            except Exception as e:  # noqa: BLE001
                chain.add(what, name, participant=participant, error=str(e))
                log.warn(f"  {name:<20} {what:<22} {e}")

    targets: List[Tuple[str, List[str]]] = [
        (i["agent"], [str(REPO_ROOT / "eunomia"), "logs", i["agent"], "--tail", "all"]) for i in st["participants"].values()
    ]
    targets.append((st["authority"], [str(REPO_ROOT / "eunomia"), "logs", st["authority"], "--tail", "all"]))
    targets.append((f"hub-{sc.name}", ["docker", "logs", f"{settings.prefix()}-ephemeral-{sc.name}-hub"]))
    for name, cmd in targets:
        raw = _logs(cmd)
        f = out / "logs" / f"{name}.log"
        f.write_bytes(raw)
        chain.add("logs", name, file=f"logs/{f.name}", bytes=len(raw), sha256=sha256(raw))
        log.ok(f"  {name:<20} logs                   {len(raw)} bytes")

    chain.add("closed", ds, closed_at=st.get("closed_at"))
    chain.close()

    manifest = {
        "ds": ds,
        "scenario": st["scenario"],
        "title": st["title"],
        "purpose": st["purpose"],
        "manager": st["manager"],
        "opened_at": st["opened_at"],
        "expires_at": st["expires_at"],
        "closed_at": st.get("closed_at"),
        "provisioning_s": st.get("timings_s", {}),
        "participants": {
            p: {k: i.get(k) for k in ("agent", "label", "role", "official", "source", "did", "joined_at", "flows", "timings_s")}
            for p, i in st["participants"].items()
        },
        "entries": chain.n,
        "final_hash": chain.prev,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    log.ok(f"  cadena de {chain.n} entradas · hash final {chain.prev[:16]}…")
    return out


def verify(ds: str) -> int:
    out = ARCHIVE / ds
    if not (out / "audit.jsonl").is_file():
        raise log.fail(f"No hay archivo de {ds!r} en {out}")
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    prev, n, problems = GENESIS, 0, []
    for line_no, line in enumerate((out / "audit.jsonl").read_text(encoding="utf-8").splitlines(), start=1):
        rec = json.loads(line)
        h, p = rec.pop("hash"), rec.pop("prev_hash")
        if p != prev:
            problems.append(f"entrada {line_no}: prev_hash no encadena con la anterior")
        if link(p, rec) != h:
            problems.append(f"entrada {line_no} ({rec.get('kind')} {rec.get('source')}): contenido alterado")
        if rec.get("kind") == "logs":
            f = out / rec["file"]
            if not f.is_file() or sha256(f.read_bytes()) != rec["sha256"]:
                problems.append(f"{rec['file']}: el fichero de log no coincide con su hash")
        prev, n = h, n + 1
    if n != manifest["entries"]:
        problems.append(f"el manifest dice {manifest['entries']} entradas y hay {n}")
    if prev != manifest["final_hash"]:
        problems.append("el hash final no coincide con el del manifest")
    if problems:
        for p in problems:
            log.warn(f"  ✖ {p}")
        raise log.fail(f"Archivo de {ds!r} NO íntegro ({len(problems)} problema(s))")
    log.ok(f"Archivo de {ds!r} íntegro: {n} entradas encadenadas, hash final {prev[:16]}…")
    log.info(f"  abierto {manifest['opened_at']} · cerrado {manifest['closed_at']} · gestor {manifest['manager']}")
    for p, i in manifest["participants"].items():
        did = i["did"] or "?"
        did = f"{did[:28]}…{did[-6:]}" if len(did) > 40 else did
        log.info(f"  {'oficial   ' if i['official'] else 'no oficial'} {i['agent']:<22} {i.get('role') or '-':<13} {did}")
    return 0
