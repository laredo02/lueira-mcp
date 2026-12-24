"""Guarda en salida/<fecha>/ los mensajes y a quién irían dirigidos.

Nunca sobrescribe: si la carpeta del día ya existe, crea "<fecha> (2)", "(3)"...
"""

from __future__ import annotations

import csv
import json
import os
from dataclasses import asdict
from datetime import date, datetime
from pathlib import Path

from .config import DIR_SALIDA, Config
from .mensajes import Mensaje
from .recoger import Clase, a_dict


def _carpeta_nueva(dia: date, demo: bool) -> Path:
    DIR_SALIDA.mkdir(mode=0o700, exist_ok=True)
    base = DIR_SALIDA / (f"{dia.isoformat()}-demo" if demo else dia.isoformat())
    carpeta, n = base, 2
    while carpeta.exists():
        carpeta = base.with_name(f"{base.name} ({n})")
        n += 1
    carpeta.mkdir(mode=0o700)
    return carpeta


def _escribir(ruta: Path, texto: str) -> None:
    with open(ruta, "x", encoding="utf-8") as f:  # "x": falla si ya existiera
        f.write(texto)
    os.chmod(ruta, 0o600)


def guardar(
    dia: date,
    mensajes: list[Mensaje],
    sin_email: list[Clase],
    todas: list[Clase],
    problemas: list[str],
    peticiones: int,
    cfg: Config,
    demo: bool = False,
    excluidas: dict[str, int] | None = None,
) -> Path:
    carpeta = _carpeta_nueva(dia, demo)
    generado = datetime.now().isoformat(timespec="seconds")

    datos = {
        "fecha_clases": dia.isoformat(),
        "generado": generado,
        "demo": demo,
        "modo_prueba": cfg.modo_prueba,
        "enviado": False,
        "peticiones_lueira": peticiones,
        "total_clases": len(todas),
        "total_mensajes": len(mensajes),
        "problemas": problemas,
        "excluidas": excluidas or {},
        "mensajes": [asdict(m) for m in mensajes],
        "clases_sin_email": [a_dict(c) for c in sin_email],
    }
    _escribir(carpeta / "mensajes.json", json.dumps(datos, ensure_ascii=False, indent=2))

    # Resumen en CSV (se abre con Excel / LibreOffice).
    ruta_csv = carpeta / "resumen.csv"
    with open(ruta_csv, "x", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["enviar_a", "email_cliente", "nombre", "idioma", "n_clases", "primera_hora", "clases", "avisos", "asunto"])
        for m in mensajes:
            w.writerow([
                ", ".join(m.enviar_a),
                m.para,
                m.nombre,
                m.idioma,
                len(m.clases),
                m.clases[0]["hora"] if m.clases else "",
                " | ".join(f"{c['fecha']} {c['hora']} {c['actividad']}" for c in m.clases),
                " | ".join(m.avisos),
                m.asunto,
            ])
    os.chmod(ruta_csv, 0o600)

    # Vista previa legible de todos los emails.
    partes = [
        f"# Recordatorios para el {dia.isoformat()}",
        "",
        f"- Generado: {generado}" + (" · **DATOS DE EJEMPLO**" if demo else ""),
        "- Datos de Lueira leídos en ese momento: lo que haya cambiado después no está incluido.",
        f"- Modo prueba: {'sí, todo iría a ' + ', '.join(cfg.emails_prueba) if cfg.modo_prueba else 'NO, iría a los clientes reales'}",
        "- **No se ha enviado nada.**",
        f"- Clases encontradas: {len(todas)} · Emails: {len(mensajes)} · Sin email: {len(sin_email)}",
        f"- Peticiones a Lueira: {peticiones}",
        *[f"- Sin aviso por {motivo}: {n}" for motivo, n in (excluidas or {}).items()],
    ]
    if problemas:
        partes += ["", "## ⚠️ Problemas", *[f"- {p}" for p in problemas]]
    for i, m in enumerate(mensajes, 1):
        partes += [
            "",
            "---",
            f"## {i}. {m.nombre or m.para}",
            f"**Para:** {', '.join(m.enviar_a)}" + (f"  _(cliente real: {m.para})_" if m.enviar_a != [m.para] else ""),
            f"**Idioma:** {m.idioma}  ",
            f"**Asunto:** {m.asunto}",
        ]
        if m.avisos:
            partes += ["", *[f"> ⚠️ {a}" for a in m.avisos]]
        partes += ["", "```", m.cuerpo, "```"]
    if sin_email:
        partes += ["", "---", "## Clases sin email del cliente (no recibirían recordatorio)"]
        for c in sin_email:
            partes.append(f"- {c.fecha} {c.hora_inicio} {c.actividad} · {c.cliente_nombre or '¿?'} · tel: {c.telefono or '—'} · ref {c.referencia}")
    _escribir(carpeta / "vista_previa.md", "\n".join(partes) + "\n")
    return carpeta
