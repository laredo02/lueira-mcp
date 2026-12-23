"""Lectura de la configuración desde el archivo .env del proyecto."""

from __future__ import annotations

import os
import stat
import sys
from dataclasses import dataclass, field
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
RUTA_ENV = RAIZ / ".env"
DIR_PLANTILLAS = RAIZ / "plantillas"
DIR_SALIDA = RAIZ / "salida"
DIR_CACHE = RAIZ / "cache"


def _leer_env(ruta: Path) -> dict[str, str]:
    valores: dict[str, str] = {}
    if not ruta.exists():
        return valores
    for linea in ruta.read_text(encoding="utf-8").splitlines():
        linea = linea.strip()
        if not linea or linea.startswith("#") or "=" not in linea:
            continue
        clave, valor = linea.split("=", 1)
        valores[clave.strip()] = valor.strip().strip('"').strip("'")
    return valores


def _avisar_permisos(ruta: Path) -> None:
    if not ruta.exists():
        return
    modo = ruta.stat().st_mode
    if modo & (stat.S_IRWXG | stat.S_IRWXO):
        print(
            f"⚠️  {ruta.name} lo pueden leer otros usuarios del ordenador. "
            f"Arréglalo con: chmod 600 {ruta}",
            file=sys.stderr,
        )


@dataclass
class Config:
    api_key: str
    rest_url: str
    mcp_url: str
    zona_horaria: str
    escuela_nombre: str
    escuela_telefono: str
    escuela_email: str
    idioma_defecto: str
    estados_incluidos: set[str]
    cursillos_solo_primer_dia: bool
    modo_prueba: bool
    punto_encuentro_cursillos: str = ""
    emails_prueba: list[str] = field(default_factory=list)


def cargar() -> Config:
    _avisar_permisos(RUTA_ENV)
    env = _leer_env(RUTA_ENV)

    def valor(clave: str, defecto: str = "") -> str:
        # Una variable de entorno con el mismo nombre tiene prioridad sobre el .env.
        return os.environ.get(clave) or env.get(clave) or defecto

    return Config(
        api_key=valor("LUEIRA_API_KEY"),
        rest_url=valor("LUEIRA_REST_URL", "https://api.lueira.com/api/v1").rstrip("/"),
        mcp_url=valor("LUEIRA_MCP_URL", "https://mcp.lueira.com").rstrip("/"),
        zona_horaria=valor("ZONA_HORARIA", "Europe/Madrid"),
        escuela_nombre=valor("ESCUELA_NOMBRE", "Skiclass Baqueira"),
        escuela_telefono=valor("ESCUELA_TELEFONO"),
        escuela_email=valor("ESCUELA_EMAIL"),
        idioma_defecto=valor("IDIOMA_DEFECTO", "es"),
        estados_incluidos={
            e.strip().upper()
            for e in valor("ESTADOS_INCLUIDOS", "CONFIRMED,COMPLETED,IN_PROGRESS").split(",")
            if e.strip()
        },
        cursillos_solo_primer_dia=valor("CURSILLOS_SOLO_PRIMER_DIA", "1") not in ("0", "no", "false", ""),
        modo_prueba=valor("MODO_PRUEBA", "1") not in ("0", "no", "false", ""),
        punto_encuentro_cursillos=valor("PUNTO_ENCUENTRO_CURSILLOS"),
        emails_prueba=[e.strip() for e in valor("EMAILS_PRUEBA").split(",") if e.strip()],
    )
