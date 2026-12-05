"""Chats de Plan B: un JSON por chat, escrito de forma atómica y con bloqueo.

Los chats de un proyecto viven en ``<dir_planb>/chats/<chat_id>.json``; los chats
sin proyecto, en ``PLANB_HOME/general/chats/``.
"""

from __future__ import annotations

import copy
import re
import secrets
from datetime import UTC, datetime
from pathlib import Path

from . import proyectos
from .proyectos import (
    ErrorAlmacen,
    ErrorValidacion,
    NoEncontrado,
    Proyecto,
    bloqueo,
    escribir_json_atomico,
    leer_json,
)

FORMATO = 1
TITULO_NUEVO = "Chat nuevo"
ROLES = ("user", "assistant", "tool")
_ID_CHAT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

# Cache de listados: evita releer cientos de chats cuando nada cambió.
_cache_meta: dict[str, tuple[int, int, dict]] = {}


def _ts() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _nuevo_id() -> str:
    return f"{datetime.now(UTC):%Y%m%d%H%M%S}-{secrets.token_hex(3)}"


def _tres(que: str, por_que: str, como: str) -> ErrorValidacion:
    return ErrorValidacion(que, por_que, como)


def _validar_id(chat_id: object) -> str:
    if not isinstance(chat_id, str) or not _ID_CHAT.match(chat_id):
        raise NoEncontrado(
            f"No existe el chat «{chat_id}».",
            "El identificador no tiene el formato de un chat.",
            "Actualiza la lista de chats y ábrelo de nuevo.",
        )
    return chat_id


def _carpeta_chats(p: Proyecto) -> Path:
    assert p.dir_planb is not None
    return p.dir_planb / "chats"


def archivos_de(p: Proyecto) -> list[Path]:
    """Rutas de los JSON de chats de un proyecto disponible (sin temporales ni bloqueos)."""
    if not p.disponible:
        return []
    carpeta = _carpeta_chats(p)
    try:
        return sorted(
            f for f in carpeta.glob("*.json") if f.is_file() and not f.name.startswith(".")
        )
    except OSError:
        return []


def _ubicar(chat_id: str) -> tuple[Proyecto, Path]:
    chat_id = _validar_id(chat_id)
    # Se mira solo el registro: cargar cada proyecto entero en cada escritura sería un desperdicio.
    carpetas = [(proyectos.GENERAL, proyectos.planb_home() / proyectos.GENERAL)]
    carpetas += [
        (i, proyectos._dir_planb_de(i, e))
        for i, e in proyectos._leer_registro().items()
        if Path(e["raiz"]).is_dir()
    ]
    for pid, base in carpetas:
        ruta = base / "chats" / f"{chat_id}.json"
        if ruta.is_file():
            p = proyectos.obtener_proyecto(pid)
            if p.disponible:
                return p, ruta
    raise NoEncontrado(
        f"No existe el chat «{chat_id}».",
        "No está en ningún proyecto disponible.",
        "Puede que se haya borrado o que su carpeta esté desconectada.",
    )


def _leer(ruta: Path) -> dict:
    try:
        datos = leer_json(ruta)
    except (OSError, ValueError) as e:
        raise ErrorAlmacen(
            f"No pude leer el chat «{ruta.stem}».",
            f"El archivo está dañado o ilegible ({e}).",
            f"Restaura {ruta.name} desde una copia o bórralo; el resto de chats no se ve afectado.",
        ) from e
    if not isinstance(datos, dict) or not isinstance(datos.get("mensajes"), list):
        raise ErrorAlmacen(
            f"No pude leer el chat «{ruta.stem}».",
            "No tiene la estructura de un chat de Plan B.",
            f"Restaura {ruta.name} desde una copia o bórralo.",
        )
    if int(datos.get("version", 1)) > FORMATO:
        raise ErrorAlmacen(
            f"No pude abrir el chat «{ruta.stem}».",
            f"Se guardó con una versión más nueva de Plan B (formato {datos['version']}).",
            "Actualiza Plan B.",
        )
    return datos


def _escribir(ruta: Path, chat: dict) -> None:
    chat["version"] = FORMATO
    chat["actualizado"] = _ts()
    escribir_json_atomico(ruta, chat)
    _cache_meta.pop(str(ruta), None)


def _normalizar_mensaje(mensaje: dict) -> dict:
    if not isinstance(mensaje, dict):
        raise _tres(
            "El mensaje no es válido.",
            "Debe ser un objeto con al menos «rol» y «contenido».",
            "Revisa el código que lo envía.",
        )
    rol = mensaje.get("rol")
    if rol not in ROLES:
        raise _tres(
            "El mensaje no es válido.",
            f"El rol «{rol}» no es uno de {', '.join(ROLES)}.",
            "Usa user, assistant o tool.",
        )
    contenido = mensaje.get("contenido")
    if contenido is None:
        contenido = ""
    if not isinstance(contenido, str):
        raise _tres(
            "El mensaje no es válido.",
            "«contenido» debe ser texto.",
            "Convierte el contenido a texto.",
        )
    msg = copy.deepcopy(mensaje)
    msg.update(
        {
            "rol": rol,
            "contenido": contenido,
            "proveedor": msg.get("proveedor"),
            "modelo": msg.get("modelo"),
            "herramientas": msg.get("herramientas") or [],
            "alternativas": msg.get("alternativas") or None,
        }
    )
    return msg


def titulo_automatico(texto: str) -> str:
    """Primera línea con contenido, sin marcas de Markdown, cortada en una palabra a ~60 caracteres."""
    for linea in (texto or "").splitlines():
        limpia = re.sub(r"[`*_#>~\[\]]+", " ", linea)
        limpia = " ".join(limpia.split())
        if limpia:
            if len(limpia) <= 60:
                return limpia
            corte = limpia[:60].rsplit(" ", 1)[0] if " " in limpia[:60] else limpia[:60]
            return corte.rstrip(" ,.;:-") + "…"
    return TITULO_NUEVO


def _resumen(chat: dict) -> tuple[str, str]:
    mensajes = [m for m in chat["mensajes"] if m.get("rol") in ("user", "assistant")]
    if not mensajes:
        return "", chat.get("creado", "")
    ultimo = mensajes[-1]
    texto = " ".join(str(ultimo.get("contenido", "")).split())
    return (texto[:120] + "…" if len(texto) > 120 else texto), ultimo.get("ts") or chat.get(
        "creado", ""
    )


def _bloqueo_chat(ruta: Path):
    return bloqueo(ruta.with_name(ruta.name + ".lock"))


def crear_chat(proyecto_id: str, titulo: str | None = None) -> dict:
    p = proyectos.obtener_proyecto(proyecto_id)
    proyectos._exigir_disponible(p)
    carpeta = _carpeta_chats(p)
    try:
        carpeta.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise ErrorAlmacen(
            "No pude crear el chat.",
            f"No se puede escribir en {carpeta} ({e.strerror}).",
            "Revisa los permisos de la carpeta o el espacio en disco.",
        ) from e
    titulo = " ".join((titulo or "").split())[:120] or TITULO_NUEVO
    chat = {
        "version": FORMATO,
        "id": _nuevo_id(),
        "proyecto_id": p.id,
        "titulo": titulo,
        "creado": _ts(),
        "mensajes": [],
    }
    _escribir(carpeta / f"{chat['id']}.json", chat)
    return chat


def obtener_chat(chat_id: str) -> dict:
    _, ruta = _ubicar(chat_id)
    return _leer(ruta)


def listar_chats(proyecto_id: str | None = None) -> list[dict]:
    """Chats sin mensajes, con resumen del último y su ts; el más reciente primero."""
    if proyecto_id is None:
        lista = proyectos.listar_proyectos()
    else:
        lista = [proyectos.obtener_proyecto(proyecto_id)]
    salida: list[dict] = []
    for p in lista:
        for ruta in archivos_de(p):
            try:
                st = ruta.stat()
            except OSError:
                continue
            clave = str(ruta)
            en_cache = _cache_meta.get(clave)
            if en_cache and en_cache[:2] == (st.st_mtime_ns, st.st_size):
                salida.append(dict(en_cache[2]))
                continue
            try:
                chat = _leer(ruta)
            except ErrorAlmacen:
                continue  # un chat dañado no debe esconder a los demás
            resumen, ts = _resumen(chat)
            meta = {
                "id": chat.get("id", ruta.stem),
                "proyecto_id": p.id,
                "titulo": chat.get("titulo", TITULO_NUEVO),
                "creado": chat.get("creado", ""),
                "resumen": resumen,
                "ts": ts,
                "mensajes_n": len(chat["mensajes"]),
            }
            _cache_meta[clave] = (st.st_mtime_ns, st.st_size, meta)
            salida.append(dict(meta))
    salida.sort(key=lambda c: (c["ts"], c["id"]), reverse=True)
    return salida


def agregar_mensaje(chat_id: str, mensaje: dict) -> dict:
    """Añade el mensaje con id y ts nuevos; el primer mensaje del usuario titula un chat sin título."""
    msg = _normalizar_mensaje(mensaje)
    msg["id"] = f"m{secrets.token_hex(5)}"
    msg["ts"] = _ts()
    _, ruta = _ubicar(chat_id)
    with _bloqueo_chat(ruta):
        chat = _leer(ruta)
        chat["mensajes"].append(msg)
        if msg["rol"] == "user" and chat.get("titulo") == TITULO_NUEVO:
            chat["titulo"] = titulo_automatico(msg["contenido"])
        _escribir(ruta, chat)
    return msg


def reemplazar_ultimo_mensaje(chat_id: str, mensaje: dict) -> dict:
    """Sustituye el último mensaje conservando su id (el cliente ya lo conoce); típico al cerrar un stream."""
    nuevo = _normalizar_mensaje(mensaje)
    _, ruta = _ubicar(chat_id)
    with _bloqueo_chat(ruta):
        chat = _leer(ruta)
        if not chat["mensajes"]:
            raise _tres(
                "No hay mensaje que reemplazar.", "El chat está vacío.", "Usa agregar_mensaje."
            )
        anterior = chat["mensajes"][-1]
        nuevo["id"] = anterior.get("id") or f"m{secrets.token_hex(5)}"
        nuevo["ts"] = mensaje.get("ts") or anterior.get("ts") or _ts()
        chat["mensajes"][-1] = nuevo
        _escribir(ruta, chat)
    return nuevo


def reemplazar_mensaje(chat_id: str, mensaje_id: str, cambios: dict) -> dict:
    """Cambia campos de un mensaje cualquiera (no solo el último), p. ej. al elegir una comparación."""
    _, ruta = _ubicar(chat_id)
    with _bloqueo_chat(ruta):
        chat = _leer(ruta)
        for i, anterior in enumerate(chat["mensajes"]):
            if anterior.get("id") == mensaje_id:
                nuevo = _normalizar_mensaje({**anterior, **cambios})
                nuevo["id"], nuevo["ts"] = anterior["id"], anterior.get("ts") or _ts()
                chat["mensajes"][i] = nuevo
                _escribir(ruta, chat)
                return nuevo
    raise NoEncontrado(
        f"No existe el mensaje «{mensaje_id}».",
        "No está en este chat.",
        "Recarga el chat y vuelve a intentarlo.",
    )


def renombrar_chat(chat_id: str, titulo: str) -> dict:
    limpio = " ".join((titulo or "").split())[:120]
    if not limpio:
        raise _tres(
            "El título del chat no puede estar vacío.",
            "Llegó en blanco.",
            "Escribe al menos una letra.",
        )
    _, ruta = _ubicar(chat_id)
    with _bloqueo_chat(ruta):
        chat = _leer(ruta)
        chat["titulo"] = limpio
        _escribir(ruta, chat)
    return chat


def borrar_chat(chat_id: str) -> None:
    _, ruta = _ubicar(chat_id)
    with _bloqueo_chat(ruta):
        ruta.unlink(missing_ok=True)
    _cache_meta.pop(str(ruta), None)
    try:
        from . import indice  # import tardío: indice importa este módulo

        indice.olvidar_chat(chat_id)
    except Exception:
        pass
