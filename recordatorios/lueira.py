"""Clientes de solo lectura para Lueira: el servidor MCP y la API REST.

Se usan los dos con la misma clave de API:
- MCP (https://mcp.lueira.com): sus herramientas filtran por fecha, así que traer
  las reservas de un día cuesta 1-2 peticiones en vez de recorrer todo el historial.
- REST (https://api.lueira.com/api/v1): para lo que el MCP no da, como el cliente
  y los días de una reserva de cursillo (/orders/{id}/items) o el idioma del cliente.

Cada llamada a una herramienta MCP y cada GET de la REST gasta cuota mensual de la
API. Conectarse al MCP (initialize) no gasta. El contador `peticiones` lleva la cuenta.

Aquí no hay ninguna operación de escritura.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any

AGENTE = "recordatorios-escuela/0.1"
TIEMPO_MAX = 60


class ErrorLueira(Exception):
    pass


class Contador:
    def __init__(self) -> None:
        self.mcp = 0
        self.rest = 0

    @property
    def total(self) -> int:
        return self.mcp + self.rest


def _abrir(req: urllib.request.Request, reintentos: int = 2):
    """Abre la petición y reintenta tras un 429 respetando Retry-After."""
    for intento in range(reintentos + 1):
        try:
            return urllib.request.urlopen(req, timeout=TIEMPO_MAX)
        except urllib.error.HTTPError as e:
            cuerpo = e.read().decode("utf-8", "replace")[:500]
            if e.code == 429 and intento < reintentos:
                espera = int(e.headers.get("Retry-After", "5") or 5)
                time.sleep(min(espera, 60))
                continue
            if e.code == 401:
                raise ErrorLueira("401: la clave de API no es válida o está revocada.") from None
            if e.code == 402:
                raise ErrorLueira("402: se ha agotado la cuota mensual de la API.") from None
            if e.code == 403:
                raise ErrorLueira(f"403: a la clave le falta un permiso. {cuerpo}") from None
            raise ErrorLueira(f"HTTP {e.code} en {req.full_url}: {cuerpo}") from None
        except urllib.error.URLError as e:
            raise ErrorLueira(f"No se pudo conectar con {req.full_url}: {e.reason}") from None
    raise ErrorLueira("Demasiados reintentos")


# ── MCP ─────────────────────────────────────────────────────────────────────


def _leer_sse(texto: str, id_esperado: int) -> dict:
    eventos, datos = [], []
    for linea in texto.splitlines():
        if linea.startswith("data:"):
            datos.append(linea[5:].lstrip())
        elif not linea.strip() and datos:
            eventos.append("\n".join(datos))
            datos = []
    if datos:
        eventos.append("\n".join(datos))
    for evento in eventos:
        try:
            mensaje = json.loads(evento)
        except json.JSONDecodeError:
            continue
        if isinstance(mensaje, dict) and mensaje.get("id") == id_esperado:
            return mensaje
    raise ErrorLueira("El servidor MCP no devolvió respuesta para la petición.")


class ClienteMCP:
    def __init__(self, url: str, api_key: str, contador: Contador) -> None:
        self.url = url
        self.api_key = api_key
        self.contador = contador
        self.sesion: str | None = None
        self._id = 0

    def _enviar(self, metodo: str, params: dict | None = None, notificacion: bool = False) -> Any:
        cuerpo: dict[str, Any] = {"jsonrpc": "2.0", "method": metodo}
        if params is not None:
            cuerpo["params"] = params
        if not notificacion:
            self._id += 1
            cuerpo["id"] = self._id
        cabeceras = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-06-18",
            "User-Agent": AGENTE,
        }
        if self.sesion:
            cabeceras["Mcp-Session-Id"] = self.sesion
        req = urllib.request.Request(
            self.url, data=json.dumps(cuerpo).encode(), headers=cabeceras, method="POST"
        )
        with _abrir(req) as resp:
            sesion = resp.headers.get("Mcp-Session-Id")
            if sesion:
                self.sesion = sesion
            tipo = resp.headers.get("Content-Type", "")
            texto = resp.read().decode("utf-8", "replace")
        if notificacion:
            return None
        if "text/event-stream" in tipo:
            mensaje = _leer_sse(texto, self._id)
        else:
            mensaje = json.loads(texto)
        if "error" in mensaje:
            raise ErrorLueira(f"MCP {metodo}: {mensaje['error']}")
        return mensaje.get("result")

    def iniciar(self) -> dict:
        """Abre la sesión MCP. No gasta cuota."""
        resultado = self._enviar(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "recordatorios-escuela", "version": "0.1"},
            },
        )
        self._enviar("notifications/initialized", notificacion=True)
        return resultado or {}

    def herramientas(self) -> list[str]:
        """Nombres de las herramientas que permite la clave. No gasta cuota."""
        resultado = self._enviar("tools/list", {})
        return [h["name"] for h in (resultado or {}).get("tools", [])]

    def llamar(self, nombre: str, **argumentos: Any) -> Any:
        self.contador.mcp += 1
        resultado = self._enviar(
            "tools/call",
            {"name": nombre, "arguments": {k: v for k, v in argumentos.items() if v is not None}},
        )
        texto = "".join(
            c.get("text", "") for c in (resultado or {}).get("content", []) if c.get("type") == "text"
        )
        if (resultado or {}).get("isError"):
            raise ErrorLueira(f"{nombre}: {texto[:500]}")
        if isinstance(resultado, dict) and resultado.get("structuredContent") is not None:
            return resultado["structuredContent"]
        try:
            return json.loads(texto)
        except json.JSONDecodeError:
            raise ErrorLueira(f"{nombre} devolvió algo que no es JSON: {texto[:200]}") from None

    def listar_todo(self, nombre: str, limite: int = 200, **argumentos: Any) -> list[dict]:
        """Recorre todas las páginas de una herramienta list_*."""
        elementos: list[dict] = []
        desplazamiento = 0
        while True:
            pagina = self.llamar(nombre, limit=limite, offset=desplazamiento, **argumentos)
            items = pagina.get("items", []) if isinstance(pagina, dict) else (pagina or [])
            elementos.extend(items)
            if isinstance(pagina, dict) and "has_more" in pagina:
                if not pagina["has_more"]:
                    break
                desplazamiento = pagina.get("next_offset") or desplazamiento + len(items)
            else:
                if len(items) < limite:
                    break
                desplazamiento += len(items)
            if not items:
                break
        return elementos


# ── REST ────────────────────────────────────────────────────────────────────


class ClienteREST:
    def __init__(self, url_base: str, api_key: str, contador: Contador) -> None:
        self.url_base = url_base
        self.api_key = api_key
        self.contador = contador
        self.ultimas_cabeceras: dict[str, str] = {}

    def get(self, ruta: str) -> Any:
        self.contador.rest += 1
        req = urllib.request.Request(
            self.url_base + ruta,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Accept": "application/json",
                "User-Agent": AGENTE,
            },
        )
        with _abrir(req) as resp:
            self.ultimas_cabeceras = {
                k.lower(): v for k, v in resp.headers.items() if k.lower().startswith("x-")
            }
            datos = json.loads(resp.read().decode("utf-8", "replace"))
        # La documentación no deja claro si las respuestas van envueltas en {"data": ...}.
        if isinstance(datos, dict) and "data" in datos and set(datos) <= {"data", "meta", "links"}:
            return datos["data"]
        return datos

    def listar_todo(self, ruta: str, limite: int = 100) -> list[dict]:
        """Recorre las páginas de un listado (offset/limit, total en X-Total-Count).

        Los filtros starts_from / starts_to no están en la documentación de Lueira, pero
        funcionan en /private-lessons/orders y /group-lessons/orders (comprobado).
        """
        separador = "&" if "?" in ruta else "?"
        elementos: list[dict] = []
        while True:
            pagina = self.get(f"{ruta}{separador}limit={limite}&offset={len(elementos)}")
            pagina = pagina if isinstance(pagina, list) else []
            elementos.extend(pagina)
            total = self.ultimas_cabeceras.get("x-total-count")
            if not pagina or len(pagina) < limite or (total and len(elementos) >= int(total)):
                return elementos

    def cuota(self) -> str:
        c = self.ultimas_cabeceras
        if "x-ratelimit-remaining" in c:
            ventana = c.get("x-ratelimit-window", "?")
            return f"{c['x-ratelimit-remaining']} de {c.get('x-ratelimit-limit')} restantes (ventana: {ventana})"
        return "sin datos de cuota en la respuesta"
