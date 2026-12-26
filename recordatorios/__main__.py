"""Uso:

    python3 -m recordatorios                    # clases de mañana
    python3 -m recordatorios --fecha 2026-12-27 # clases de un día concreto
    python3 -m recordatorios --demo             # datos de ejemplo, sin conectar a Lueira
    python3 -m recordatorios --comprobar        # prueba la clave y la conexión (1 petición)

Solo genera archivos en salida/. No envía ningún email.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from . import config
from .lueira import ClienteMCP, ClienteREST, Contador, ErrorLueira
from .mensajes import construir
from .recoger import Clase, Recogedor
from .salida import guardar

# El MCP solo se usa para los cursillos (la REST no tiene listado de cursillos).
HERRAMIENTAS_NECESARIAS = {"list_instructor_course_sessions", "list_course_bookings", "list_orders"}


def _clientes(cfg: config.Config) -> tuple[ClienteMCP, ClienteREST, Contador]:
    if not cfg.api_key:
        sys.exit("Falta la clave: abre el archivo .env y pégala en LUEIRA_API_KEY=")
    if not cfg.api_key.startswith("luk_"):
        print("⚠️  La clave no empieza por luk_; comprueba que la has copiado bien.", file=sys.stderr)
    contador = Contador()
    return ClienteMCP(cfg.mcp_url, cfg.api_key, contador), ClienteREST(cfg.rest_url, cfg.api_key, contador), contador


def comprobar(cfg: config.Config) -> None:
    mcp, rest, contador = _clientes(cfg)
    print("1. Conectando al MCP de Lueira (no gasta cuota)...")
    info = mcp.iniciar()
    print(f"   ✔ Conectado a {info.get('serverInfo', {}).get('name', 'Lueira')}")
    disponibles = set(mcp.herramientas())
    print(f"   ✔ La clave permite {len(disponibles)} herramientas")
    faltan = HERRAMIENTAS_NECESARIAS - disponibles
    if faltan:
        print(f"   ✘ Faltan herramientas (revisa los permisos de la clave): {', '.join(sorted(faltan))}")
    escritura = sorted(h for h in disponibles if h.split("_")[0] in {"create", "update", "delete", "send", "set", "publish"})
    if escritura:
        print(f"   ⚠️  La clave permite ESCRIBIR: {', '.join(escritura)}. Quítale esos permisos.")
    else:
        print("   ✔ La clave es de solo lectura")
    print("2. Probando la API REST (1 petición)...")
    rest.get("/meeting-points?limit=1")
    print(f"   ✔ Responde. Cuota: {rest.cuota()}")
    print(f"Peticiones gastadas: {contador.total}")


def datos_demo(dia: date) -> list[Clase]:
    """Clases inventadas para probar plantillas y salida sin tocar Lueira."""
    f = dia.isoformat()
    return [
        Clase("particular", f, "10:00", "12:00", "Clases Particulares de Esquí", ["Laura Ejemplo", "Pablo Ejemplo"], 2,
              "Baqueira 1800 (TS del Bosque)", ["MONITOR Prueba"], "es", "CONFIRMED", "DEMO0001",
              "c1", "Marta Ejemplo", "marta@example.com", "+34600000001", "Marta", "es"),
        Clase("particular", f, "12:00", "14:00", "Clases Particulares de Snow", ["Pablo Ejemplo"], 1,
              "Beret 1800", [], "es", "IN_PROGRESS", "DEMO0002",
              "c1", "Marta Ejemplo", "marta@example.com", "+34600000001", "Marta", "es"),
        Clase("colectiva", f, "10:00", "13:00", "Cursillo Nivel B", ["Tom Sample"], 1,
              "Baqueira 1800 (TS del Bosque)", ["MONITOR Prueba"], "en", "CONFIRMED", "DEMO0003",
              "c2", "Tom Sample", "tom@example.com", None, "Tom", "en"),
        Clase("cursillo", f, "10:00", "13:00", "Cursillos Navidad · Nivel C (5 a 8 años)", ["Léa Exemple"], 1,
              "", ["MONITOR Prueba"], "", "COMPLETED", "DEMO0004",
              None, "Claire Exemple", "claire@example.com", None, "Claire", "fr"),
        Clase("cursillo", f, "10:00", "13:00", "Cursillos Navidad · Nivel D (9 a 12 años)", ["Jordi Exemple"], 1,
              "", [], "", "COMPLETED", "DEMO0005",
              None, "Núria Exemple", "nuria@example.com", None, "Núria", "ca"),
        Clase("particular", f, "13:00", "15:00", "Clases Particulares de Esquí", ["Sin Email"], 1,
              "Baqueira 1800 (TS del Bosque)", ["MONITOR Prueba"], "es", "CONFIRMED", "DEMO0006",
              "c3", "Cliente Sin Email", None, "+34600000003", "Cliente", "es"),
    ]


def main() -> None:
    parser = argparse.ArgumentParser(prog="recordatorios", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--fecha", help="día de las clases, YYYY-MM-DD (por defecto: mañana)")
    parser.add_argument("--demo", action="store_true", help="usar datos de ejemplo, sin conectar a Lueira")
    parser.add_argument("--comprobar", action="store_true", help="probar la clave y la conexión")
    args = parser.parse_args()

    cfg = config.cargar()
    try:
        if args.comprobar:
            comprobar(cfg)
            return

        hoy = datetime.now(ZoneInfo(cfg.zona_horaria)).date()
        dia = date.fromisoformat(args.fecha) if args.fecha else hoy + timedelta(days=1)

        problemas: list[str] = []
        excluidas: dict[str, int] = {}
        peticiones = 0
        if args.demo:
            clases = datos_demo(dia)
        else:
            mcp, rest, contador = _clientes(cfg)
            mcp.iniciar()
            recogedor = Recogedor(cfg, mcp, rest)
            clases = recogedor.recoger(dia)
            problemas = recogedor.problemas
            excluidas = recogedor.excluidas
            peticiones = contador.total

        mensajes, sin_email = construir(clases, dia, cfg)
        carpeta = guardar(dia, mensajes, sin_email, clases, problemas, peticiones, cfg, demo=args.demo, excluidas=excluidas)
    except ErrorLueira as e:
        sys.exit(f"✘ {e}")

    print(f"Clases del {dia.isoformat()}: {len(clases)}")
    print(f"Emails preparados: {len(mensajes)}  ·  Clases sin email: {len(sin_email)}")
    for motivo, n in excluidas.items():
        print(f"Sin aviso por {motivo}: {n}")
    if cfg.modo_prueba:
        print(f"Modo prueba: todos irían a {', '.join(cfg.emails_prueba) or '(nadie: EMAILS_PRUEBA vacío)'}")
    if not args.demo:
        print(f"Peticiones a Lueira: {peticiones}")
    for p in problemas:
        print(f"⚠️  {p}")
    print("No se ha enviado nada.")
    print(f"Revisa: {carpeta / 'vista_previa.md'}")


if __name__ == "__main__":
    main()
