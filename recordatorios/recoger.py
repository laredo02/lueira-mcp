"""Recoge las clases de un día y a quién hay que avisar.

Tres tipos de clase:
- Particulares: GET /private-lessons/orders?starts_from&starts_to (REST). Cada reserva
  ya trae el pedido con el cliente (email, idioma), así que no hace falta pedir más.
- Colectivas: GET /group-lessons/orders?starts_from&starts_to (REST), igual.
- Cursillos: la REST no tiene listado de cursillos, así que se usa el MCP:
  list_instructor_course_sessions da los grupos del día, list_course_bookings los
  pedidos de cada cursillo (sin cliente) y list_orders cuáles tienen actividad ese día y
  su estado. Después /orders/{id}/items (REST) da el
  cliente, su email, el grupo y los días de cada reserva.

Si a alguna reserva le falta el email, se intenta con /customers/{id} (REST).

En Lueira puede cambiar cualquier cosa en cualquier momento (grupos, días, estados,
clientes), así que NO se reutiliza nada de ejecuciones anteriores: cada ejecución lo lee
todo de nuevo. Dentro de una misma ejecución sí se evita pedir dos veces lo mismo.

La REST devuelve mucha más información de la necesaria (direcciones, datos de los
monitores...). Solo se conserva lo que sale en el recordatorio.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

from .config import Config
from .lueira import ClienteMCP, ClienteREST, ErrorLueira



@dataclass
class Clase:
    tipo: str  # particular | colectiva | cursillo
    fecha: str  # YYYY-MM-DD, hora local
    hora_inicio: str
    hora_fin: str
    actividad: str
    participantes: list[str]
    num_participantes: int
    punto_encuentro: str
    monitores: list[str]
    idioma_clase: str
    estado_pedido: str
    referencia: str
    cliente_id: str | None = None
    cliente_nombre: str = ""
    # Contacto: se rellena después (o ya viene, en los cursillos).
    email: str | None = None
    telefono: str | None = None
    nombre_pila: str = ""
    idioma_cliente: str = ""
    contacto_leido: bool = False  # ya tenemos lo que Lueira sabe del cliente
    grupo_id: str | None = None  # grupo de cursillo de ese día
    primer_dia: bool = True  # en cursillos: es el primer día de ese alumno
    avisos: list[str] = field(default_factory=list)


# ── Utilidades ──────────────────────────────────────────────────────────────


def _hora_local(valor: str | None, zona: ZoneInfo) -> tuple[str, str]:
    """Convierte una marca de tiempo ISO a (fecha, HH:MM) en la zona del negocio."""
    if not valor:
        return "", ""
    try:
        dt = datetime.fromisoformat(valor.replace("Z", "+00:00"))
    except ValueError:
        return "", ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo("UTC"))
    dt = dt.astimezone(zona)
    return dt.date().isoformat(), dt.strftime("%H:%M")


def _nombres(lista: Any) -> list[str]:
    nombres = []
    for elemento in lista or []:
        if isinstance(elemento, str):
            nombre = elemento
        elif isinstance(elemento, dict):
            nombre = elemento.get("name") or " ".join(
                p for p in (elemento.get("first_name"), elemento.get("last_name")) if p
            )
        else:
            nombre = ""
        nombre = " ".join(nombre.replace(" .", "").split())
        if nombre:
            nombres.append(nombre)
    return nombres


def _recortar_items(items: Any) -> list[dict]:
    """Se queda solo con lo que usa el recordatorio de cursillos."""
    campos_co = ("course_name", "group_name", "course_group_id", "customer_name",
                 "is_cancelled", "participant_count", "payment_status")
    campos_sesion = ("id", "starts_at", "ends_at", "participant_name", "course_group_session_id",
                     "course_group_id", "course_group_name")
    resultado = []
    for item in items if isinstance(items, list) else []:
        cos = []
        for co in item.get("course_orders") or []:
            # La documentación pone el cliente en co["customer"], pero en realidad llega
            # dentro de cada sesión: sessions[].customer_relative.customer (el titular).
            cliente = co.get("customer") or {}
            if not cliente.get("email"):
                for sesion in co.get("sessions") or []:
                    participante = sesion.get("customer_relative") or {}
                    titular = participante.get("customer") or {}
                    if titular.get("email") or participante.get("email"):
                        cliente = titular if titular.get("email") else participante
                        break
            if not co.get("customer_name") and cliente:
                co = {**co, "customer_name": " ".join(
                    x for x in (cliente.get("first_name"), cliente.get("last_name")) if x)}
            cos.append({
                **{k: co.get(k) for k in campos_co},
                "customer": {k: cliente.get(k) for k in ("id", "email", "phone", "first_name", "language_code")},
                "sessions": [
                    {
                        **{k: s.get(k) for k in campos_sesion},
                        # participant_name es una copia del momento de la reserva y puede estar
                        # desfasada; el nombre actual está en la ficha del participante.
                        "participante": " ".join(
                            x for x in ((s.get("customer_relative") or {}).get("first_name"),
                                        (s.get("customer_relative") or {}).get("last_name")) if x
                        ),
                    }
                    for s in co.get("sessions") or []
                ],
            })
        if cos:
            resultado.append({"course_orders": cos})
    return resultado


# ── Recogida ────────────────────────────────────────────────────────────────


class Recogedor:
    def __init__(self, cfg: Config, mcp: ClienteMCP, rest: ClienteREST) -> None:
        self.cfg = cfg
        self.mcp = mcp
        self.rest = rest
        self.zona = ZoneInfo(cfg.zona_horaria)
        # Solo para no pedir dos veces lo mismo en esta ejecución; no se guarda en disco.
        self._clientes: dict[str, dict] = {}
        self._pedidos: dict[str, dict] = {}
        self._estados: dict[str, str] = {}
        self._referencias: dict[str, str] = {}  # id de pedido -> código que se ve en Lueira
        self.problemas: list[str] = []
        self.grupos_cursillo: dict[str, dict] = {}

    def _rango(self, dia: date) -> tuple[str, str]:
        inicio = datetime.combine(dia, time(0, 0), self.zona)
        fin = datetime.combine(dia, time(23, 59, 59), self.zona)
        return inicio.isoformat(), fin.isoformat()

    # Particulares y colectivas (REST) ----------------------------------------

    def _reservas_rest(self, ruta: str, dia: date) -> list[dict]:
        desde, hasta = self._rango(dia)
        filtro = f"starts_from={quote(desde)}&starts_to={quote(hasta)}"
        return self.rest.listar_todo(f"{ruta}?{filtro}")

    def _rellenar_cliente(self, clase: Clase, pedido: dict) -> None:
        cliente = pedido.get("customer") or {}
        clase.cliente_id = cliente.get("id")
        clase.cliente_nombre = " ".join(_nombres([cliente])[:1])
        clase.email = (cliente.get("email") or "").strip() or None
        clase.telefono = (cliente.get("phone") or "").strip() or None
        clase.nombre_pila = (cliente.get("first_name") or "").strip()
        clase.idioma_cliente = cliente.get("language_code") or ""
        clase.contacto_leido = bool(cliente)

    def particulares(self, dia: date) -> list[Clase]:
        clases = []
        for r in self._reservas_rest("/private-lessons/orders", dia):
            if r.get("is_deleted"):
                continue
            fecha, inicio = _hora_local(r.get("starts_at"), self.zona)
            _, fin = _hora_local(r.get("ends_at"), self.zona)
            if fecha != dia.isoformat():
                continue
            pedido = r.get("order") or {}
            participantes = _nombres(r.get("customer_relatives"))
            clase = Clase(
                tipo="particular",
                fecha=fecha,
                hora_inicio=inicio,
                hora_fin=fin,
                actividad=((r.get("product") or {}).get("name") or "Clase particular").strip(),
                participantes=participantes,
                num_participantes=r.get("participant_count") or len(participantes),
                punto_encuentro=((r.get("meeting_point") or {}).get("name") or "").strip(),
                monitores=_nombres(r.get("instructors")),
                idioma_clase=r.get("language_code") or "",
                estado_pedido=r.get("order_status") or pedido.get("status") or "",
                referencia=r.get("order_reference") or pedido.get("reference") or "",
            )
            self._rellenar_cliente(clase, pedido)
            clases.append(clase)
        return clases

    def colectivas(self, dia: date) -> list[Clase]:
        clases = []
        for r in self._reservas_rest("/group-lessons/orders", dia):
            if r.get("is_deleted"):
                continue
            sesion = r.get("session") or {}
            if sesion.get("is_deleted"):
                continue
            fecha, inicio = _hora_local(sesion.get("starts_at"), self.zona)
            _, fin = _hora_local(sesion.get("ends_at"), self.zona)
            if fecha != dia.isoformat():
                continue
            pedido = r.get("order") or {}
            participantes = _nombres([r.get("participant_name")]) or _nombres([r.get("customer_relative")])
            clase = Clase(
                tipo="colectiva",
                fecha=fecha,
                hora_inicio=inicio,
                hora_fin=fin,
                actividad=((sesion.get("product") or {}).get("name") or "Clase colectiva").strip(),
                participantes=participantes,
                num_participantes=max(len(participantes), 1),
                punto_encuentro=((sesion.get("meeting_point") or {}).get("name") or "").strip(),
                monitores=_nombres(r.get("instructors") or sesion.get("instructors")),
                idioma_clase=sesion.get("language_code") or "",
                estado_pedido=r.get("order_status") or pedido.get("status") or "",
                referencia=r.get("order_reference") or pedido.get("reference") or "",
            )
            self._rellenar_cliente(clase, pedido)
            clases.append(clase)
        return clases

    # Cursillos -----------------------------------------------------------------
    #
    # Ojo con dos cosas que hemos visto en los datos reales:
    # - Un alumno puede estar en un grupo distinto cada día (se le cambia de nivel). El
    #   grupo bueno es el de cada sesión, no el de la reserva.
    # - El nombre del alumno guardado en la reserva (participant_name) puede ser antiguo;
    #   el bueno es el de la ficha del participante (customer_relative), que es el que sale
    #   en la lista del monitor.
    # El estado del pedido se lee aparte (/orders/{id}) para aplicar ESTADOS_INCLUIDOS.

    def cursillos(self, dia: date) -> list[Clase]:
        grupos = self.mcp.listar_todo(
            "list_instructor_course_sessions",
            **{"from": dia.isoformat(), "to": dia.isoformat()},
            include_unassigned=True,
        )
        self.grupos_cursillo = {g["course_group_id"]: g for g in grupos}
        con_alumnos = [g for g in grupos if (g.get("participant_count") or 0) > 0]
        if not con_alumnos:
            return []
        cursos = sorted({g["course_id"] for g in con_alumnos})

        # Reservas de cada cursillo, de cualquier grupo: el grupo puede cambiar por día.
        reservas: dict[str, list[str]] = {}  # curso -> pedidos
        for curso_id in cursos:
            pedidos = {
                r["order_id"]
                for r in self.mcp.listar_todo("list_course_bookings", course_id=curso_id)
                if not r.get("is_cancelled")
            }
            reservas[curso_id] = sorted(pedidos)

        # Para no leer todos los pedidos del cursillo, se pide a Lueira qué pedidos con
        # cursillo tienen actividad ese día (y su estado, de paso). Si con eso no cuadra el
        # número de alumnos por grupo, se repite leyendo todos los pedidos del cursillo.
        candidatos = self._pedidos_con_cursillo(dia)
        clases = self._clases_cursillos(dia, reservas, candidatos)
        if candidatos is not None and self._descuadres(clases):
            clases = self._clases_cursillos(dia, reservas, None)
        return clases

    def _pedidos_con_cursillo(self, dia: date) -> dict[str, str] | None:
        """{pedido: estado} de los pedidos con cursillo que tienen actividad ese día, o None si falla."""
        desde, hasta = self._rango(dia)
        pedidos: dict[str, str] = {}
        offset = 0
        try:
            while True:
                pagina = self.mcp.llamar(
                    "list_orders", starts_from=desde, starts_to=hasta, order_item_type=["COURSE"],
                    fields=["status", "reference"], limit=200, offset=offset,
                )
                filas = (pagina or {}).get("items") or []
                for f in filas:
                    pedidos[f["id"]] = f.get("status") or ""
                    if f.get("reference"):
                        self._referencias[f["id"]] = f["reference"]
                if len(filas) < 200:
                    return pedidos
                offset += len(filas)
        except ErrorLueira:
            return None

    def _clases_cursillos(self, dia: date, reservas: dict[str, list[str]],
                          candidatos: dict[str, str] | None) -> list[Clase]:
        clases: list[Clase] = []
        for curso_id, pedidos in reservas.items():
            for pedido_id in pedidos:
                if candidatos is not None and pedido_id not in candidatos:
                    continue
                datos = self._pedido_cursillo(pedido_id)
                if datos is None:
                    continue
                del_pedido = self._clases_de_cursillo(datos, pedido_id, curso_id, dia)
                for c in del_pedido:
                    c.referencia = self._referencias.get(pedido_id, pedido_id)
                # El estado solo hace falta si alguien de este pedido puede recibir aviso.
                if any(c.primer_dia or not self.cfg.cursillos_solo_primer_dia for c in del_pedido):
                    if candidatos is not None and pedido_id in candidatos:
                        self._estados.setdefault(pedido_id, candidatos[pedido_id])
                    estado = self._estado_pedido(pedido_id)
                    for c in del_pedido:
                        c.estado_pedido = estado
                clases.extend(del_pedido)
        return clases

    def _pedido_cursillo(self, pedido_id: str) -> dict | None:
        """Items recortados del pedido, leídos de Lueira en esta ejecución."""
        if pedido_id not in self._pedidos:
            try:
                items = _recortar_items(self.rest.get(f"/orders/{pedido_id}/items"))
            except ErrorLueira as e:
                self.problemas.append(f"No se pudieron leer los datos del pedido de cursillo {pedido_id}: {e}")
                return None
            self._pedidos[pedido_id] = {"items": items}
        return self._pedidos[pedido_id]

    def _estado_pedido(self, pedido_id: str) -> str:
        """Estado actual del pedido (puede pasar de en curso a confirmado o cancelado en cualquier momento)."""
        if pedido_id not in self._estados:
            try:
                self._estados[pedido_id] = (self.rest.get(f"/orders/{pedido_id}") or {}).get("status") or ""
            except ErrorLueira as e:
                self.problemas.append(f"No se pudo leer el estado del pedido de cursillo {pedido_id}: {e}")
                return ""
        return self._estados[pedido_id]

    def _clases_de_cursillo(self, datos: dict, pedido_id: str, curso_id: str, dia: date) -> list[Clase]:
        clases = []
        for item in datos.get("items") or []:
            for co in item.get("course_orders") or []:
                if co.get("is_cancelled"):
                    continue
                cliente = co.get("customer") or {}
                fechas = [_hora_local(x.get("starts_at"), self.zona)[0] for x in co.get("sessions") or []]
                primera = min((f for f in fechas if f), default="")
                for s in co.get("sessions") or []:
                    fecha, inicio = _hora_local(s.get("starts_at"), self.zona)
                    if fecha != dia.isoformat():
                        continue
                    _, fin = _hora_local(s.get("ends_at"), self.zona)
                    grupo_id = s.get("course_group_id") or co.get("course_group_id")
                    grupo = self.grupos_cursillo.get(grupo_id, {})
                    nombre_grupo = (s.get("course_group_name") or grupo.get("group_name") or co.get("group_name") or "").strip()
                    nombre_curso = (co.get("course_name") or grupo.get("course_name") or "Cursillo").strip()
                    clases.append(
                        Clase(
                            tipo="cursillo",
                            fecha=fecha,
                            hora_inicio=inicio,
                            hora_fin=fin,
                            actividad=f"{nombre_curso} · {nombre_grupo}".rstrip(" ·"),
                            participantes=_nombres([s.get("participante") or s.get("participant_name")]),
                            num_participantes=1,
                            punto_encuentro=self.cfg.punto_encuentro_cursillos,  # Lueira no lo da para cursillos
                            monitores=_nombres(grupo.get("instructors")),
                            idioma_clase="",
                            estado_pedido="",  # se rellena después, solo si hace falta
                            referencia=pedido_id,
                            cliente_id=cliente.get("id"),
                            cliente_nombre=" ".join((co.get("customer_name") or "").split()),
                            email=cliente.get("email") or None,
                            telefono=cliente.get("phone") or None,
                            nombre_pila=(cliente.get("first_name") or "").strip(),
                            idioma_cliente=cliente.get("language_code") or "",
                            contacto_leido=bool(cliente),
                            grupo_id=grupo_id,
                            primer_dia=(fecha == primera),
                        )
                    )
        return clases

    def _descuadres(self, clases: list[Clase]) -> list[str]:
        """Grupos en los que el número de alumnos encontrados no es el que da Lueira."""
        encontrados: dict[str, int] = {}
        for c in clases:
            if c.tipo == "cursillo" and c.grupo_id:
                encontrados[c.grupo_id] = encontrados.get(c.grupo_id, 0) + c.num_participantes
        avisos = []
        for grupo_id, g in self.grupos_cursillo.items():
            esperado = g.get("participant_count") or 0
            hay = encontrados.get(grupo_id, 0)
            if esperado != hay:
                avisos.append(
                    f"{(g.get('course_name') or '').strip()} · {g.get('group_name')}: Lueira dice "
                    f"{esperado} alumnos y el programa encuentra {hay}. Revisa ese grupo."
                )
        return avisos

    def comprobar_cursillos(self, clases: list[Clase]) -> None:
        """Compara los alumnos encontrados por grupo con el recuento de Lueira."""
        self.problemas.extend(self._descuadres(clases))

    # Contactos -----------------------------------------------------------------

    def completar_contactos(self, clases: list[Clase]) -> None:
        for clase in clases:
            if clase.email or clase.contacto_leido or not clase.cliente_id:
                continue
            if clase.cliente_id not in self._clientes:
                try:
                    self._clientes[clase.cliente_id] = self.rest.get(f"/customers/{clase.cliente_id}") or {}
                except ErrorLueira as e:
                    self.problemas.append(f"No se pudo leer el cliente {clase.cliente_id}: {e}")
                    continue
            c = self._clientes[clase.cliente_id]
            clase.email = (c.get("email") or "").strip() or None
            clase.telefono = (c.get("phone") or "").strip() or None
            clase.nombre_pila = (c.get("first_name") or "").strip()
            clase.idioma_cliente = c.get("language_code") or ""

    # Todo ----------------------------------------------------------------------

    def recoger(self, dia: date) -> list[Clase]:
        clases: list[Clase] = []
        for nombre, funcion in (
            ("particulares", self.particulares),
            ("colectivas", self.colectivas),
            ("cursillos", self.cursillos),
        ):
            try:
                clases.extend(funcion(dia))
            except ErrorLueira as e:
                self.problemas.append(f"Fallo al leer {nombre}: {e}")
        # Seguridad: solo clases del día pedido, nunca de otro.
        otro_dia = [c for c in clases if c.fecha != dia.isoformat()]
        for c in otro_dia:
            self.problemas.append(f"Descartada clase de otro día ({c.fecha}): {c.actividad} · ref {c.referencia}")
        clases = [c for c in clases if c.fecha == dia.isoformat()]

        # El control de recuento se hace con todos los alumnos del día, antes de filtrar,
        # porque la lista del monitor en Lueira incluye también los pedidos sin confirmar.
        self.comprobar_cursillos(clases)
        self.excluidas: dict[str, int] = {}

        def admitida(c: Clase) -> bool:
            estados = self.cfg.estados_incluidos
            if c.tipo == "cursillo" and self.cfg.cursillos_solo_primer_dia and not c.primer_dia:
                motivo = "cursillo ya empezado (solo se avisa el primer día)"
            elif estados and c.estado_pedido.upper() not in estados:
                motivo = f"pedido {c.estado_pedido or 'sin estado'}"
            else:
                return True
            self.excluidas[motivo] = self.excluidas.get(motivo, 0) + 1
            return False

        # Se filtra antes de pedir contactos para no gastar peticiones en quien no recibe aviso.
        clases = [c for c in clases if admitida(c)]
        self.completar_contactos(clases)
        return clases


def a_dict(clase: Clase) -> dict:
    return asdict(clase)
