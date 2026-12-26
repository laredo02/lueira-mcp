# Recordatorios de clases (Skiclass Baqueira)

Lee en Lueira las clases del día siguiente y prepara un email de recordatorio por cliente.
**No envía nada**: solo guarda los mensajes en `salida/` para revisarlos.

## Puesta en marcha

1. Pega tu clave de API de Lueira en `.env`, en la línea `LUEIRA_API_KEY=` (sin comillas).
   La clave solo necesita `customers:read`, `orders:read` y `products:read`.
2. Comprueba la conexión (gasta 1 petición):

   ```bash
   python3 -m recordatorios --comprobar
   ```

3. Genera los recordatorios de mañana:

   ```bash
   python3 -m recordatorios
   ```

Otras opciones: `--fecha 2026-12-27` para otro día y `--demo` para probar con datos inventados.

## Qué genera

En `salida/<fecha>/`:

- `vista_previa.md`: todos los emails tal como se leerían, con avisos (pedido sin confirmar, sin monitor…).
- `resumen.csv`: una fila por email (se abre con Excel o LibreOffice).
- `mensajes.json`: lo mismo en formato para programas, más las clases de clientes sin email.

Si la carpeta del día ya existe, crea `<fecha> (2)` en vez de sobrescribirla.

## Configuración (`.env`)

| Variable | Para qué |
|---|---|
| `MODO_PRUEBA=1` | Todos los emails se dirigen a `EMAILS_PRUEBA` en vez de al cliente real. |
| `ESTADOS_INCLUIDOS` | Estados de pedido que reciben aviso. Por defecto `CONFIRMED,COMPLETED,IN_PROGRESS`: todo lo que está en el calendario, pagado o no. Presupuestos y cancelados no reciben aviso. |
| `CURSILLOS_SOLO_PRIMER_DIA=1` | En cursillos, cada alumno recibe aviso solo antes de su primer día. |
| `PUNTO_ENCUENTRO_CURSILLOS` | Lueira no da el punto de encuentro de los cursillos; pon aquí el habitual. |
| `ESCUELA_*` | Nombre, teléfono y email que salen en el pie del mensaje. |

## Plantillas

Una por idioma en `plantillas/` (`es`, `ca`, `en`, `fr`). Cada una tiene tres secciones:
`[asunto]`, `[cuerpo]` y `[clase]` (se repite por cada clase del cliente). El idioma se elige
por el idioma del cliente en Lueira y, si no lo tiene, por el de la clase.

## Cuota de la API

Cada llamada gasta cuota mensual de Lueira. Como en Lueira puede cambiar cualquier cosa en
cualquier momento (grupos, días, estados, clientes), cada ejecución lo lee todo de nuevo y no
reutiliza nada de la anterior. Para no leer todos los pedidos del cursillo, pregunta a Lueira qué
pedidos con cursillo tienen actividad ese día; si con eso no cuadra el número de alumnos de algún
grupo, vuelve a leerlos todos. Una ejecución normal gasta unas 20 peticiones (algo más en días con
muchos cursillos).

Los datos son los de la hora a la que se ejecuta: lo que cambie después no está incluido. Ejecútalo
lo más cerca posible del envío.

## Seguridad

- `.env` y `salida/` tienen permisos solo para tu usuario y están en `.gitignore`:
  contienen la clave y datos personales de clientes.
- La clave es de solo lectura. `--comprobar` avisa si permite escribir.
- Si la clave se filtra, rótala en Lueira → Configuración → Desarrolladores → API Keys.
