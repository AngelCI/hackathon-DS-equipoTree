"""Escenarios: plantillas de espacio de datos efímero.

Un escenario es una carpeta scenarios/<nombre>/ con un scenario.json y el
backend que sirve sus datos (un compose). No nombra a nadie concreto:

  roles     tipos de actor (oficial o no) y qué flujos publica cada uno
  flows     los flujos de datos: modo (pull/push), endpoint, título, ODRL
  initial   quién entra al abrir (id + rol + etiqueta); el resto entra con join

Los participantes reales (quién, con qué rol, con qué fuente de datos) se
deciden al abrir o al hacer join y viven en el estado del espacio.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List

from eunomia.ext import ComposeService, log

HERE = Path(__file__).resolve().parent
SCENARIOS = HERE / "scenarios"


@dataclass
class Scenario:
    name: str
    dir: Path
    spec: Dict[str, Any]

    @property
    def title(self) -> str:
        return self.spec.get("title", self.name)

    @property
    def purpose(self) -> str:
        return self.spec.get("purpose", "ephemeral-dataspace")

    @property
    def port(self) -> int:
        return int(self.spec["port"])

    @property
    def roles(self) -> Dict[str, Dict[str, Any]]:
        return self.spec["roles"]

    @property
    def flows(self) -> Dict[str, Dict[str, Any]]:
        return self.spec["flows"]

    def initial(self) -> List[Dict[str, str]]:
        return list(self.spec.get("initial", []))

    def role(self, name: str) -> Dict[str, Any]:
        if name not in self.roles:
            raise log.fail(f"El escenario {self.name} no tiene el rol {name!r}. Roles: {', '.join(self.roles)}")
        return self.roles[name]

    def flows_of_role(self, role: str) -> Dict[str, Dict[str, Any]]:
        return {f: self.flows[f] for f in self.role(role).get("flows", [])}

    def flow(self, name: str) -> Dict[str, Any]:
        if name not in self.flows:
            raise log.fail(f"El escenario {self.name} no tiene el flujo {name!r}. Flujos: {', '.join(self.flows)}")
        return self.flows[name]

    def roles_with_flow(self, flow: str) -> List[str]:
        return [r for r, v in self.roles.items() if flow in v.get("flows", [])]

    def service(self) -> ComposeService:
        return ComposeService(
            f"ephemeral-{self.name}",
            self.dir / self.spec["service"],
            ports=(self.port,),
            label=f"hub del escenario {self.name}",
            start_hint=f"eunomia ephemeral open <ds> --scenario {self.name}",
        )

    def backend_url(self, docker: bool = True) -> str:
        host = "host.docker.internal" if docker else "127.0.0.1"
        return f"http://{host}:{self.port}"

    def validate(self) -> None:
        for r, v in self.roles.items():
            for f in v.get("flows", []):
                if f not in self.flows:
                    raise log.fail(f"Escenario {self.name}: el rol {r} publica {f!r}, que no está en flows")
        for p in self.initial():
            self.role(p["role"])


def names() -> List[str]:
    return sorted(p.name for p in SCENARIOS.iterdir() if (p / "scenario.json").is_file())


def load(name: str) -> Scenario:
    path = SCENARIOS / name / "scenario.json"
    if not path.is_file():
        raise log.fail(f"No existe el escenario {name!r}. Disponibles: {', '.join(names()) or 'ninguno'}")
    sc = Scenario(name, path.parent, json.loads(path.read_text(encoding="utf-8")))
    sc.validate()
    return sc


def all_scenarios() -> List[Scenario]:
    return [load(n) for n in names()]
