"""Convierte las clases de un día en un mensaje por destinatario usando las plantillas."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import date
from string import Template

from .config import DIR_PLANTILLAS, Config
from .recoger import Clase

IDIOMAS = ("es", "ca", "en", "fr")

_DIAS = {
    "es": ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"],
    "ca": ["dilluns", "dimarts", "dimecres", "dijous", "divendres", "dissabte", "diumenge"],
    "en": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
    "fr": ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"],
}
_MESES = {
    "es": ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
           "septiembre", "octubre", "noviembre", "diciembre"],
    "ca": ["gener", "febrer", "març", "abril", "maig", "juny", "juliol", "agost",
           "setembre", "octubre", "novembre", "desembre"],
    "en": ["January", "February", "March", "April", "May", "June", "July", "August",
           "September", "October", "November", "December"],
    "fr": ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août",
           "septembre", "octobre", "novembre", "décembre"],
}
_SIN_DATO = {
    "es": "te lo confirmamos por teléfono",
    "ca": "t'ho confirmem per telèfon",
    "en": "we'll confirm it by phone",
    "fr": "nous vous le confirmerons par téléphone",
}
_POR_ASIGNAR = {"es": "por asignar", "ca": "per assignar", "en": "to be confirmed", "fr": "à confirmer"}


def fecha_larga(dia: date, idioma: str) -> str:
    dia_semana = _DIAS[idioma][dia.weekday()]
    mes = _MESES[idioma][dia.month - 1]
    if idioma == "es":
        return f"{dia_semana} {dia.day} de {mes}"
    if idioma == "ca":
        de = "d'" if mes[0] in "aeiouàèéíòóú" else "de "
        return f"{dia_semana} {dia.day} {de}{mes}"
    if idioma == "en":
        return f"{dia_semana} {dia.day} {mes}"
    return f"{dia_semana} {dia.day} {mes}"


def cargar_plantilla(idioma: str) -> dict[str, str]:
    texto = (DIR_PLANTILLAS / f"{idioma}.txt").read_text(encoding="utf-8")
    secciones: dict[str, list[str]] = {}
    actual = None
    for linea in texto.splitlines():
        if linea.startswith("#"):
            continue
        cabecera = re.fullmatch(r"\[(\w+)\]\s*", linea)
        if cabecera:
            actual = cabecera.group(1)
            secciones[actual] = []
        elif actual:
            secciones[actual].append(linea)
    resultado = {k: "\n".join(v).strip("\n") for k, v in secciones.items()}
    for necesaria in ("asunto", "cuerpo", "clase"):
        if necesaria not in resultado:
            raise ValueError(f"A la plantilla {idioma}.txt le falta la sección [{necesaria}]")
    return resultado


def elegir_idioma(clases: list[Clase], defecto: str) -> str:
    for clase in clases:
        for candidato in (clase.idioma_cliente, clase.idioma_clase):
            candidato = (candidato or "").lower()[:2]
            if candidato in IDIOMAS:
                return candidato
    return defecto if defecto in IDIOMAS else "es"


@dataclass
class Mensaje:
    para: str  # email real del cliente
    enviar_a: list[str]  # a quién se mandaría de verdad (en modo prueba, EMAILS_PRUEBA)
    nombre: str
    idioma: str
    asunto: str
    cuerpo: str
    clases: list[dict]
    avisos: list[str] = field(default_factory=list)


def _resumen_clase(c: Clase) -> dict:
    return {
        "tipo": c.tipo,
        "fecha": c.fecha,
        "hora": f"{c.hora_inicio}-{c.hora_fin}",
        "actividad": c.actividad,
        "participantes": c.participantes,
        "punto_encuentro": c.punto_encuentro,
        "monitores": c.monitores,
        "estado_pedido": c.estado_pedido,
        "referencia": c.referencia,
    }


def _juntar_iguales(clases: list[Clase]) -> list[Clase]:
    """Une las clases del mismo email que son la misma clase (mismo día, hora, actividad,
    punto de encuentro y monitor), p. ej. dos hermanos en el mismo grupo de cursillo."""
    juntas: dict[tuple, Clase] = {}
    for c in clases:
        clave = (c.fecha, c.hora_inicio, c.hora_fin, c.actividad, c.punto_encuentro, tuple(c.monitores))
        if clave not in juntas:
            juntas[clave] = replace(c, participantes=list(c.participantes), avisos=list(c.avisos))
            continue
        j = juntas[clave]
        j.participantes += [n for n in c.participantes if n not in j.participantes]
        j.num_participantes += c.num_participantes
        if c.referencia not in j.referencia.split(", "):
            j.referencia += f", {c.referencia}"
    return list(juntas.values())


def construir(clases: list[Clase], dia: date, cfg: Config) -> tuple[list[Mensaje], list[Clase]]:
    """Devuelve (mensajes, clases_sin_email)."""
    plantillas = {i: cargar_plantilla(i) for i in IDIOMAS if (DIR_PLANTILLAS / f"{i}.txt").exists()}

    por_email: dict[str, list[Clase]] = {}
    sin_email: list[Clase] = []
    for clase in clases:
        if cfg.estados_incluidos and clase.tipo != "cursillo" and clase.estado_pedido.upper() not in cfg.estados_incluidos:
            continue
        if not clase.email or "@" not in clase.email:
            sin_email.append(clase)
            continue
        por_email.setdefault(clase.email.strip().lower(), []).append(clase)

    mensajes = []
    for email, suyas in sorted(por_email.items()):
        suyas = _juntar_iguales(suyas)
        suyas.sort(key=lambda c: (c.hora_inicio, c.actividad))
        idioma = elegir_idioma(suyas, cfg.idioma_defecto)
        if idioma not in plantillas:
            idioma = "es"
        plantilla = plantillas[idioma]
        nombre = next((c.nombre_pila for c in suyas if c.nombre_pila), "") or (
            suyas[0].cliente_nombre.split()[0] if suyas[0].cliente_nombre else ""
        )

        bloques = []
        avisos: list[str] = []
        for c in suyas:
            participantes = c.participantes or ([c.cliente_nombre] if c.cliente_nombre else [])
            texto_participantes = ", ".join(participantes) or str(c.num_participantes)
            if c.num_participantes and len(participantes) < c.num_participantes:
                texto_participantes += f" ({c.num_participantes})"
            bloques.append(
                Template(plantilla["clase"]).safe_substitute(
                    hora_inicio=c.hora_inicio or "?",
                    hora_fin=c.hora_fin or "?",
                    actividad=c.actividad,
                    participantes=texto_participantes,
                    punto_encuentro=c.punto_encuentro or _SIN_DATO[idioma],
                    monitor=", ".join(c.monitores) or _POR_ASIGNAR[idioma],
                )
            )
            if not c.punto_encuentro:
                avisos.append(f"{c.actividad} {c.hora_inicio}: sin punto de encuentro en Lueira")
            if not c.monitores:
                avisos.append(f"{c.actividad} {c.hora_inicio}: sin monitor asignado")

        valores = dict(
            nombre=nombre,
            fecha=fecha_larga(dia, idioma),
            clases="\n\n".join(bloques),
            escuela=cfg.escuela_nombre,
            telefono=cfg.escuela_telefono,
            email_escuela=cfg.escuela_email,
        )
        mensajes.append(
            Mensaje(
                para=email,
                enviar_a=list(cfg.emails_prueba) if cfg.modo_prueba else [email],
                nombre=nombre,
                idioma=idioma,
                asunto=Template(plantilla["asunto"]).safe_substitute(valores),
                cuerpo=Template(plantilla["cuerpo"]).safe_substitute(valores),
                clases=[_resumen_clase(c) for c in suyas],
                avisos=sorted(set(avisos)),
            )
        )
    return mensajes, sin_email
