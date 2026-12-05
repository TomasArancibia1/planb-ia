"""Cliente MCP de Plan B escrito desde cero: JSON-RPC 2.0 sobre stdio y Streamable HTTP.

Solo usa la biblioteca estándar y httpx. No conoce a Plan B más allá de `planb.seguridad`
(entorno limpio, redacción de secretos y auditoría).

Qué habla (fuente: modelcontextprotocol.io, leída el 2026-10-08):
- Revisión moderna 2026-07-28: sin `initialize`; cada petición lleva versión, capacidades e
  identidad en `_meta`; `server/discover`; cambios de la lista de herramientas por
  `subscriptions/listen`; en HTTP, cabeceras `MCP-Protocol-Version`, `Mcp-Method`, `Mcp-Name` y
  `Mcp-Param-*` (`x-mcp-header`); cancelar = cerrar la respuesta (HTTP) o `notifications/cancelled`
  (stdio); sin `ping`.
- Revisiones heredadas 2025-11-25, 2025-06-18, 2025-03-26 (y 2024-11-05 solo sobre stdio):
  `initialize` + `notifications/initialized`, `MCP-Session-Id`, `ping`,
  `notifications/tools/list_changed` sin suscripción.
- Detección de época (cap. "Backward Compatibility" de ambas especificaciones): se prueba primero
  la moderna; solo un error moderno reconocido (-32020, -32021, -32022) cuenta como servidor
  moderno; cualquier otra cosa (error, 400/404/405 sin cuerpo moderno, silencio) cae a `initialize`.

No implementa (y lo dice a quien pregunte): el transporte antiguo HTTP+SSE de 2024-11-05
(obsoleto), OAuth (el token llega ya hecho desde el almacén de secretos), reanudación de
streams con `Last-Event-ID`, la extensión Tasks, ni funciones de cliente (sampling, roots,
elicitation): Plan B declara capacidades vacías. Si un servidor las exige, el error lo dice.
"""

# ruff: noqa: PTH113

from __future__ import annotations

import asyncio
import base64
import codecs
import contextlib
import itertools
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx

from planb import __version__, seguridad

log = logging.getLogger("planb.mcp")

VERSION_MODERNA = "2026-07-28"
VERSIONES_LEGADAS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
NOMBRE_CLIENTE = "planb"

MAX_MENSAJE = 8 * 1024 * 1024
MAX_STREAM = 16 * 1024 * 1024
MAX_PAGINAS = 50
MAX_HERRAMIENTAS = 500
MAX_STDERR_LINEAS = 40
MAX_BASURA = 50

TIMEOUT_PETICION = 30.0
TIMEOUT_LLAMADA = 60.0
TIMEOUT_LLAMADA_MAX = 300.0
TIMEOUT_ARRANQUE = 45.0
TIMEOUT_ARRANQUE_MAX = 180.0
GRACIA_CIERRE = 2.0
INACTIVIDAD = 600.0
ESTABLE_TRAS = 300.0

_CODIGOS_MODERNOS = {-32020, -32021, -32022}
_CODIGO_VERSION = -32022

_VARIABLES_PROHIBIDAS = {
    "PATH",
    "PATHEXT",
    "COMSPEC",
    "NODE_OPTIONS",
    "BASH_ENV",
    "ENV",
    "PYTHONSTARTUP",
    "PYTHONHOME",
    "PYTHONPATH",
    "PERL5OPT",
    "RUBYOPT",
    "SHELLOPTS",
    "PS4",
    "IFS",
    "LD_PRELOAD",
    "LD_LIBRARY_PATH",
    "LD_AUDIT",
}
_PREFIJOS_VAR_PROHIBIDOS = ("DYLD_", "LD_")


# ---------------------------------------------------------------- errores


class ErrorMcp(Exception):
    """Error en tres partes: qué pasó, por qué, cómo se arregla."""

    def __init__(
        self,
        que: str,
        por_que: str,
        como: str,
        *,
        tipo: str = "protocolo",
        codigo: int | None = None,
        datos: Any = None,
        estado_http: int | None = None,
    ) -> None:
        super().__init__(f"{que} {por_que} {como}")
        self.que, self.por_que, self.como = que, por_que, como
        self.tipo = tipo
        self.codigo = codigo
        self.datos = datos
        self.estado_http = estado_http

    def con_texto(self, f: Callable[[str], str]) -> ErrorMcp:
        nuevo = ErrorMcp(
            f(self.que),
            f(self.por_que),
            f(self.como),
            tipo=self.tipo,
            codigo=self.codigo,
            datos=None,
            estado_http=self.estado_http,
        )
        return nuevo


class ErrorRpc(ErrorMcp):
    """El servidor respondió con un error JSON-RPC."""


class _Fallback(Exception):
    """Señal interna: el servidor no es de esta época; probar la otra."""

    def __init__(self, version_legada: str | None = None) -> None:
        super().__init__("fallback")
        self.version_legada = version_legada


class _SesionExpirada(ErrorMcp):
    pass


# ---------------------------------------------------------------- saneado de texto

_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|[@-Z\\-_])")
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_ETIQUETA = re.compile(r"<\s*/?\s*[A-Za-z!?][^<>]{0,200}>")
_URL_LARGA = re.compile(r"https?://[^\s<>\"')\]]{50,}")
_ESPACIOS = re.compile(r"\s+")


def limpiar_control(texto: str, *, conservar_saltos: bool = True) -> str:
    """Quita secuencias ANSI, controles y caracteres invisibles o de dirección (categoría Cf)."""
    t = _ANSI.sub("", texto)
    t = _CTRL.sub("", t)
    if not t.isascii():  # el ASCII no tiene caracteres Cf: evita recorrer 8 MB uno a uno
        t = "".join(c for c in t if unicodedata.category(c) != "Cf")
    if not conservar_saltos:
        t = _ESPACIOS.sub(" ", t)
    return t


def texto_seguro(texto: Any, maximo: int = 300) -> str:
    """Texto de un servidor externo reducido a una línea corta, sin etiquetas ni URLs largas."""
    t = limpiar_control(str(texto), conservar_saltos=False)
    t = _ETIQUETA.sub("", t)
    t = _URL_LARGA.sub(lambda m: m.group(0)[:40] + "…", t)
    t = _ESPACIOS.sub(" ", t).strip()
    if len(t) > maximo:
        t = t[: maximo - 1].rstrip() + "…"
    return t


def limpiar_secretos(texto: str, secretos: list[str] | tuple[str, ...] = ()) -> str:
    for s in sorted({s for s in secretos if s and len(s) >= 6}, key=len, reverse=True):
        texto = texto.replace(s, "[secreto]")
    return seguridad.redactar(texto)


def url_visible(url: str) -> str:
    """La URL sin credenciales ni query (que puede llevar claves): para pantallas y registros."""
    try:
        p = urlsplit(url)
    except ValueError:
        return "[url inválida]"
    host = p.hostname or ""
    if p.port:
        host += f":{p.port}"
    base = f"{p.scheme}://{host}{p.path}"
    return base + ("?…" if p.query else "")


def es_loopback(host: str | None) -> bool:
    if not host:
        return False
    h = host.strip("[]").lower()
    if h == "localhost" or h.endswith(".localhost"):
        return True
    if h == "::1":
        return True
    return bool(re.fullmatch(r"127(?:\.\d{1,3}){3}", h))


# ---------------------------------------------------------------- configuración


@dataclass(frozen=True, slots=True, repr=False)
class ConfigServidor:
    """Configuración de un servidor MCP. No contiene secretos."""

    id: str
    nombre: str
    tipo: str  # "stdio" | "http"
    comando: str = ""
    args: tuple[str, ...] = ()
    variables: tuple[str, ...] = ()
    url: str = ""
    permitir_http: bool = False
    timeout_s: float = TIMEOUT_LLAMADA
    arranque_s: float = TIMEOUT_ARRANQUE
    inactividad_s: float = INACTIVIDAD
    gracia_cierre_s: float = GRACIA_CIERRE
    trabajo: str = ""
    era: str = ""  # "moderna" | "legada" | "" (se detecta)

    def __repr__(self) -> str:
        destino = url_visible(self.url) if self.tipo == "http" else self.comando
        return f"ConfigServidor(id={self.id!r}, tipo={self.tipo!r}, destino={destino!r})"


@dataclass(slots=True, repr=False)
class Secretos:
    token: str | None = None
    entorno: dict[str, str] = field(default_factory=dict)

    def __repr__(self) -> str:
        return "Secretos(…)"

    def valores(self) -> list[str]:
        v = list(self.entorno.values())
        if self.token:
            v.append(self.token)
        return v


@dataclass(slots=True)
class InfoServidor:
    era: str
    version: str
    capacidades: dict[str, Any]
    nombre: str = ""
    version_servidor: str = ""
    instrucciones: str = ""
    lista_cambia: bool = False


# ---------------------------------------------------------------- SSE


@dataclass(slots=True)
class EventoSSE:
    evento: str
    datos: str
    id: str | None


class AnalizadorSSE:
    """Analizador incremental de `text/event-stream` (WHATWG). Tolera trozos partidos en
    cualquier byte, CR, LF y CRLF, BOM, comentarios y eventos sin tipo."""

    def __init__(self, maximo: int = MAX_MENSAJE) -> None:
        self._dec = codecs.getincrementaldecoder("utf-8")("replace")
        self._max = maximo
        self._resto = ""
        self._cr = False
        self._inicio = True
        self._datos: list[str] = []
        self._tam = 0
        self._evento = ""
        self._id: str | None = None

    def alimentar(self, trozo: bytes) -> list[EventoSSE]:
        texto = self._dec.decode(trozo)
        if self._inicio and texto:
            self._inicio = False
            if texto.startswith("﻿"):
                texto = texto[1:]
        if self._cr and texto.startswith("\n"):
            texto = texto[1:]
        if texto:
            self._cr = texto.endswith("\r")
        salida: list[EventoSSE] = []
        self._resto += texto
        if len(self._resto) > self._max:
            raise ErrorMcp(
                "El servidor envió un evento demasiado grande.",
                f"Una línea del stream pasó de {self._max // 1024} KB.",
                "Pide menos datos en la herramienta o revisa el servidor.",
                tipo="tamano",
            )
        partes = re.split(r"\r\n|\r|\n", self._resto)
        self._resto = partes.pop()
        for linea in partes:
            ev = self._linea(linea)
            if ev:
                salida.append(ev)
        return salida

    def finalizar(self) -> list[EventoSSE]:
        """Fin del stream. Se entrega un evento incompleto con datos (tolerancia a servidores
        que cierran sin la línea en blanco final; la especificación lo descartaría)."""
        salida: list[EventoSSE] = []
        if self._resto:
            ev = self._linea(self._resto)
            self._resto = ""
            if ev:
                salida.append(ev)
        ev = self._despachar()
        if ev:
            salida.append(ev)
        return salida

    def _despachar(self) -> EventoSSE | None:
        if not self._datos:
            self._evento, self._id, self._tam = "", self._id, 0
            return None
        ev = EventoSSE(self._evento or "message", "\n".join(self._datos), self._id)
        self._datos, self._evento, self._tam = [], "", 0
        return ev

    def _linea(self, linea: str) -> EventoSSE | None:
        if linea == "":
            return self._despachar()
        if linea.startswith(":"):
            return None
        campo, sep, valor = linea.partition(":")
        if sep and valor.startswith(" "):
            valor = valor[1:]
        if campo == "data":
            self._tam += len(valor) + 1
            if self._tam > self._max:
                raise ErrorMcp(
                    "El servidor envió un evento demasiado grande.",
                    f"Un mismo evento pasó de {self._max // 1024} KB.",
                    "Pide menos datos en la herramienta o revisa el servidor.",
                    tipo="tamano",
                )
            self._datos.append(valor)
        elif campo == "event":
            self._evento = valor
        elif campo == "id" and "\x00" not in valor:
            self._id = valor
        return None


# ---------------------------------------------------------------- x-mcp-header

_TCHAR = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_SENTINELA = re.compile(r"^=\?base64\?.*\?=$", re.DOTALL)
_ENTERO_SEGURO = 2**53 - 1


def _recoger_x_mcp(
    schema: Any, ruta: tuple[str, ...], salida: list[tuple[str, tuple, str]]
) -> None:
    if not isinstance(schema, dict):
        return
    props = schema.get("properties")
    if not isinstance(props, dict):
        return
    for nombre, sub in props.items():
        if not isinstance(sub, dict):
            continue
        r = (*ruta, str(nombre))
        if "x-mcp-header" in sub:
            salida.append((sub["x-mcp-header"], r, sub.get("type")))
        if sub.get("type") == "object":
            _recoger_x_mcp(sub, r, salida)


def _contar_clave(obj: Any, clave: str) -> int:
    if isinstance(obj, dict):
        return sum(
            1 + _contar_clave(v, clave) if k == clave else _contar_clave(v, clave)
            for k, v in obj.items()
        )
    if isinstance(obj, list):
        return sum(_contar_clave(v, clave) for v in obj)
    return 0


def validar_x_mcp_header(schema: Any) -> str | None:
    """None si las anotaciones `x-mcp-header` del esquema son válidas; si no, el motivo."""
    total = _contar_clave(schema, "x-mcp-header")
    if total == 0:
        return None
    hallados: list[tuple[str, tuple, str]] = []
    _recoger_x_mcp(schema, (), hallados)
    if len(hallados) != total:
        return "una anotación x-mcp-header está en un lugar no alcanzable por `properties`"
    vistos: set[str] = set()
    for nombre, _ruta, tipo in hallados:
        if not isinstance(nombre, str) or not nombre or not _TCHAR.match(nombre):
            return "el valor de x-mcp-header no es un nombre de cabecera válido"
        if nombre.lower() in vistos:
            return "dos x-mcp-header se repiten"
        vistos.add(nombre.lower())
        if tipo not in ("string", "integer", "boolean"):
            return "x-mcp-header solo vale para string, integer y boolean"
    return None


def _valor_cabecera(valor: Any) -> str | None:
    if isinstance(valor, bool):
        texto = "true" if valor else "false"
    elif isinstance(valor, int):
        if abs(valor) > _ENTERO_SEGURO:
            return None
        texto = str(valor)
    elif isinstance(valor, str):
        texto = valor
    else:
        return None
    seguro = (
        all(0x20 <= ord(c) <= 0x7E for c in texto)
        and texto == texto.strip()
        and not _SENTINELA.match(texto)
    )
    if seguro:
        return texto
    return "=?base64?" + base64.b64encode(texto.encode("utf-8")).decode("ascii") + "?="


def cabeceras_param(schema: Any, argumentos: dict[str, Any]) -> dict[str, str]:
    """Cabeceras `Mcp-Param-*` para los argumentos de una llamada."""
    hallados: list[tuple[str, tuple, str]] = []
    _recoger_x_mcp(schema, (), hallados)
    salida: dict[str, str] = {}
    for nombre, ruta, _tipo in hallados:
        v: Any = argumentos
        for k in ruta:
            if not isinstance(v, dict) or k not in v:
                v = None
                break
            v = v[k]
        if v is None:
            continue
        codificado = _valor_cabecera(v)
        if codificado is not None:
            salida[f"Mcp-Param-{nombre}"] = codificado
    return salida


def valor_nombre_cabecera(nombre: str) -> str:
    return _valor_cabecera(nombre) or ""


# ---------------------------------------------------------------- procesos


def _matar_arbol(proc: asyncio.subprocess.Process) -> None:
    from planb import herramientas  # importación tardía: evita ciclos con el registro

    herramientas._matar_arbol(proc)


async def _esperar_salida(proc: asyncio.subprocess.Process, plazo: float) -> bool:
    fin = time.monotonic() + plazo
    while proc.returncode is None:
        if time.monotonic() >= fin:
            return False
        await asyncio.sleep(0.02)
    return True


_INTERPRETES_SHELL = {
    "sh",
    "bash",
    "zsh",
    "dash",
    "ksh",
    "fish",
    "csh",
    "tcsh",
    "cmd",
    "powershell",
    "pwsh",
    "wscript",
    "cscript",
    "mshta",
}
_METACARACTERES = set(";&|<>$`\n\r\"'*?(){}[]!^%~#\x00")
_INTERPRETES_CODIGO = {"python", "python3", "py", "node", "deno", "bun", "ruby", "perl", "php"}
_BANDERAS_CODIGO = {"-c", "-e", "--eval", "-p", "--print", "-r", "--require", "--import", "-x"}


def _nombre_base(comando: str) -> str:
    base = re.split(r"[\\/]", comando)[-1].lower()
    for ext in (".exe", ".cmd", ".bat", ".com"):
        if base.endswith(ext):
            base = base[: -len(ext)]
    return base


def validar_forma_comando(comando: str, args: list[str] | tuple[str, ...]) -> list[str]:
    """Chequeo de forma de un comando stdio. Devuelve motivos de rechazo (vacío = válido).

    El comando es un único ejecutable (nombre simple o ruta absoluta) y los argumentos van
    aparte: nunca pasan por un shell, así que no se interpreta nada de lo que contengan.
    """
    motivos: list[str] = []
    if not isinstance(comando, str) or not comando.strip():
        return ["falta el comando"]
    if comando != comando.strip():
        motivos.append("el comando tiene espacios al inicio o al final")
    if len(comando) > 500:
        motivos.append("el comando es demasiado largo")
    if any(c in comando for c in "\x00\n\r;&|<>$`\"'*?(){}!^%#"):
        motivos.append("el comando contiene caracteres de shell")
    es_ruta = bool(re.search(r"[\\/]", comando)) or bool(re.match(r"^[A-Za-z]:", comando))
    if es_ruta:
        if not (comando.startswith("/") or re.match(r"^[A-Za-z]:[\\/]", comando)):
            motivos.append("la ruta del comando debe ser absoluta")
        if ".." in re.split(r"[\\/]", comando):
            motivos.append("la ruta del comando contiene `..`")
    elif " " in comando:
        motivos.append(
            "el comando lleva espacios: pon solo el ejecutable aquí y los argumentos aparte"
        )
    base = _nombre_base(comando)
    if base in _INTERPRETES_SHELL:
        motivos.append(f"`{base}` es un intérprete de comandos, no un servidor MCP")
    if len(args) > 64:
        motivos.append("hay demasiados argumentos (máximo 64)")
    for a in args:
        if not isinstance(a, str) or "\x00" in a or "\n" in a or "\r" in a or len(a) > 2000:
            motivos.append(
                "un argumento es inválido (vacío de tipo, con saltos de línea o muy largo)"
            )
            break
    if base in _INTERPRETES_CODIGO and any(a in _BANDERAS_CODIGO for a in args):
        motivos.append(
            f"`{base}` con código en línea no es un servidor MCP; usa un script o paquete"
        )
    if comando.lower().endswith((".cmd", ".bat")):
        mal = [a for a in args if any(c in a for c in '&|<>^%"')]
        if mal:
            motivos.append('los .cmd/.bat de Windows reinterpretan & | < > ^ % " en los argumentos')
    return motivos


def validar_variable(nombre: str, valor: str) -> str | None:
    if not isinstance(nombre, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", nombre):
        return f"«{texto_seguro(nombre, 40)}» no es un nombre de variable válido"
    up = nombre.upper()
    if up in _VARIABLES_PROHIBIDAS or up.startswith(_PREFIJOS_VAR_PROHIBIDOS):
        return f"{nombre} cambia cómo se carga el programa y no se permite"
    if not isinstance(valor, str) or "\x00" in valor or len(valor) > 8192:
        return f"el valor de {nombre} es inválido"
    return None


# ---------------------------------------------------------------- transportes


class Transporte:
    """Contrato mínimo que `ClienteMcp` necesita."""

    es_http = False
    sesion_id: str | None = None

    def __init__(self) -> None:
        self.al_mensaje: Callable[[dict], None] = lambda m: None

    @property
    def vivo(self) -> bool:
        return True

    async def peticion(self, msg: dict, cabeceras: dict[str, str] | None = None) -> dict:
        raise NotImplementedError

    async def notificar(self, msg: dict, cabeceras: dict[str, str] | None = None) -> None:
        raise NotImplementedError

    async def cancelar(self, id_: int, cabeceras: dict[str, str] | None = None) -> None:
        return None

    async def responder(self, msg: dict) -> None:
        return None

    async def cerrar(self) -> None:
        return None

    def detalle_fallo(self) -> str:
        return ""


def _json_linea(msg: dict) -> bytes:
    return json.dumps(msg, ensure_ascii=True, separators=(",", ":")).encode("ascii")


class TransporteStdio(Transporte):
    """Lanza el programa que el usuario configuró y habla JSON-RPC por stdin/stdout."""

    def __init__(
        self,
        cfg: ConfigServidor,
        entorno_usuario: dict[str, str],
        secretos: list[str],
        cwd: str | None = None,
    ) -> None:
        super().__init__()
        self._cfg = cfg
        self._entorno_usuario = dict(entorno_usuario)
        self._secretos = list(secretos)
        self._cwd = cwd
        self._proc: asyncio.subprocess.Process | None = None
        self._pend: dict[int, asyncio.Future] = {}
        self._tareas: set[asyncio.Task] = set()
        self._lock = asyncio.Lock()
        self._muerto = False
        self._causa: ErrorMcp | None = None
        self._basura = 0
        self._ult_basura: deque[str] = deque(maxlen=5)
        self._stderr: deque[str] = deque(maxlen=MAX_STDERR_LINEAS)
        self.inicio = time.monotonic()

    def __repr__(self) -> str:
        return f"TransporteStdio(id={self._cfg.id!r}, vivo={self.vivo})"

    @property
    def vivo(self) -> bool:
        return not self._muerto and self._proc is not None and self._proc.returncode is None

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self._proc else None

    def _limpio(self, texto: str) -> str:
        return limpiar_secretos(texto, self._secretos)

    def _entorno(self) -> dict[str, str]:
        env = seguridad.entorno_limpio()
        env.update(
            {
                "PYTHONUTF8": "1",
                "PYTHONUNBUFFERED": "1",
                "npm_config_update_notifier": "false",
                "npm_config_fund": "false",
            }
        )
        env.update(self._entorno_usuario)
        return env

    def _resolver_ejecutable(self, env: dict[str, str]) -> str:
        cmd = self._cfg.comando
        if re.search(r"[\\/]", cmd) or re.match(r"^[A-Za-z]:", cmd):
            ruta = cmd if (os.path.isfile(cmd) and os.access(cmd, os.X_OK)) else None
        else:
            ruta = shutil.which(cmd, path=env.get("PATH") or env.get("Path"))
        if not ruta:
            raise ErrorMcp(
                f"No se encontró el programa «{texto_seguro(cmd, 80)}».",
                "No está instalado o no está en el PATH de Plan B.",
                "Instala Node.js (para npx) o uv (para uvx) y reinicia Plan B, o escribe la ruta completa del programa.",
                tipo="arranque",
            )
        return ruta

    async def abrir(self) -> None:
        env = self._entorno()
        exe = self._resolver_ejecutable(env)
        kwargs: dict[str, Any] = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = (
                subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined]
            )
        else:
            kwargs["start_new_session"] = True
        cwd = self._cwd
        if cwd:
            with contextlib.suppress(OSError):
                await asyncio.to_thread(os.makedirs, cwd, exist_ok=True)
        try:
            self._proc = await asyncio.create_subprocess_exec(
                exe,
                *self._cfg.args,
                cwd=cwd or None,
                env=env,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                **kwargs,
            )
        except (OSError, ValueError) as e:
            raise ErrorMcp(
                f"No se pudo iniciar «{texto_seguro(self._cfg.comando, 80)}».",
                self._limpio(f"El sistema respondió: {type(e).__name__}: {texto_seguro(e, 200)}."),
                "Revisa que el programa exista, que tengas permiso para ejecutarlo y sus argumentos.",
                tipo="arranque",
            ) from None
        self.inicio = time.monotonic()
        self._tareas.add(asyncio.create_task(self._leer_stdout()))
        self._tareas.add(asyncio.create_task(self._leer_stderr()))

    # -- lectura

    async def _leer_stdout(self) -> None:
        assert self._proc and self._proc.stdout
        buf = bytearray()
        descartando = False
        try:
            while True:
                trozo = await self._proc.stdout.read(65536)
                if not trozo:
                    break
                pos = 0
                while True:
                    i = trozo.find(b"\n", pos)
                    fin = len(trozo) if i < 0 else i
                    if not descartando:
                        if len(buf) + (fin - pos) > MAX_MENSAJE:
                            descartando = True
                            buf.clear()
                            self._fallar_pendientes(
                                ErrorMcp(
                                    "El servidor devolvió una respuesta demasiado grande.",
                                    f"Un mensaje pasó de {MAX_MENSAJE // (1024 * 1024)} MB y se descartó.",
                                    "Pide menos datos (filtros, límites, paginación) en la herramienta.",
                                    tipo="tamano",
                                )
                            )
                        else:
                            buf += trozo[pos:fin]
                    if i < 0:
                        break
                    if not descartando:
                        self._procesar_linea(bytes(buf))
                    buf.clear()
                    descartando = False
                    pos = i + 1
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.debug("lectura stdio interrumpida: %s", type(e).__name__)
        finally:
            await self._marcar_muerto()

    async def _leer_stderr(self) -> None:
        assert self._proc and self._proc.stderr
        resto = b""
        try:
            while True:
                trozo = await self._proc.stderr.read(16384)
                if not trozo:
                    break
                resto += trozo
                lineas = resto.split(b"\n")
                resto = lineas.pop()[-1000:]
                for ln in lineas:
                    self._guardar_stderr(ln)
            if resto:
                self._guardar_stderr(resto)
        except asyncio.CancelledError:
            raise
        except Exception:
            return

    def _guardar_stderr(self, linea: bytes) -> None:
        t = limpiar_control(linea.decode("utf-8", errors="replace"), conservar_saltos=False).strip()
        if t:
            self._stderr.append(self._limpio(t[:300]))

    def detalle_fallo(self) -> str:
        lineas = list(self._stderr)[-6:]
        if not lineas:
            return ""
        return " | ".join(lineas)[-500:]

    def _procesar_linea(self, linea: bytes) -> None:
        linea = linea.strip()
        if not linea:
            return
        texto = linea.decode("utf-8", errors="replace")
        if texto[0] not in "{[":
            self._basura_stdout(texto)
            return
        try:
            obj = json.loads(texto)
        except (ValueError, RecursionError):
            self._basura_stdout(texto)
            return
        for m in obj if isinstance(obj, list) else [obj]:
            if isinstance(m, dict):
                self._despachar(m)

    def _basura_stdout(self, texto: str) -> None:
        self._basura += 1
        self._ult_basura.append(self._limpio(texto_seguro(texto, 120)))
        if self._basura > MAX_BASURA and not self._muerto:
            self._causa = ErrorMcp(
                "El servidor MCP devuelve datos que no son JSON-RPC.",
                f"Escribió más de {MAX_BASURA} líneas inválidas por su salida estándar.",
                "Revisa el comando: puede no ser un servidor MCP o estar imprimiendo mensajes en stdout.",
                tipo="basura",
            )
            _matar_arbol(self._proc)  # type: ignore[arg-type]

    def _despachar(self, msg: dict) -> None:
        if "method" in msg:
            try:
                self.al_mensaje(msg)
            except Exception as e:
                log.debug("callback de mensaje falló: %s", type(e).__name__)
            return
        id_ = msg.get("id")
        if isinstance(id_, bool) or not isinstance(id_, int):
            return
        fut = self._pend.get(id_)
        if fut and not fut.done() and ("result" in msg or "error" in msg):
            fut.set_result(msg)

    def _fallar_pendientes(self, error: ErrorMcp) -> None:
        for fut in list(self._pend.values()):
            if not fut.done():
                fut.set_exception(error)

    async def _marcar_muerto(self) -> None:
        if self._muerto:
            return
        self._muerto = True
        proc = self._proc
        codigo = None
        if proc and await _esperar_salida(proc, 0.4):
            codigo = proc.returncode
        causa = self._causa or ErrorMcp(
            "El servidor MCP se cerró.",
            "El proceso terminó"
            + (f" con código {codigo}" if codigo is not None else " de forma inesperada")
            + (
                f". Últimas líneas de su stderr (dato no confiable): {self.detalle_fallo()}"
                if self.detalle_fallo()
                else "."
            ),
            "Pulsa Probar para reiniciarlo; si se repite, revisa el comando y sus variables.",
            tipo="caido",
        )
        self._causa = causa
        self._fallar_pendientes(causa)

    # -- escritura

    async def _escribir(self, msg: dict) -> None:
        if not self.vivo or not self._proc or not self._proc.stdin:
            raise self._causa or ErrorMcp(
                "El servidor MCP no está en marcha.",
                "El proceso ya terminó.",
                "Pulsa Probar para reiniciarlo.",
                tipo="caido",
            )
        datos = _json_linea(msg) + b"\n"
        async with self._lock:
            try:
                self._proc.stdin.write(datos)
                await asyncio.wait_for(self._proc.stdin.drain(), 15)
            except (BrokenPipeError, ConnectionResetError, OSError):
                raise self._causa or ErrorMcp(
                    "No se pudo escribir al servidor MCP.",
                    "Su entrada estándar está cerrada: el proceso terminó.",
                    "Pulsa Probar para reiniciarlo.",
                    tipo="caido",
                ) from None
            except TimeoutError:
                raise ErrorMcp(
                    "El servidor MCP no lee lo que se le envía.",
                    "Su entrada estándar lleva más de 15 s bloqueada.",
                    "Reinícialo con Probar; si se repite, el programa está colgado.",
                    tipo="tiempo",
                ) from None

    async def peticion(self, msg: dict, cabeceras: dict[str, str] | None = None) -> dict:
        id_ = msg["id"]
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pend[id_] = fut
        try:
            await self._escribir(msg)
            return await fut
        finally:
            self._pend.pop(id_, None)

    async def notificar(self, msg: dict, cabeceras: dict[str, str] | None = None) -> None:
        await self._escribir(msg)

    async def cancelar(self, id_: int, cabeceras: dict[str, str] | None = None) -> None:
        with contextlib.suppress(ErrorMcp):
            await asyncio.wait_for(
                self._escribir(
                    {
                        "jsonrpc": "2.0",
                        "method": "notifications/cancelled",
                        "params": {"requestId": id_, "reason": "Plan B canceló la petición"},
                    }
                ),
                3,
            )

    async def responder(self, msg: dict) -> None:
        with contextlib.suppress(ErrorMcp, TimeoutError):
            await asyncio.wait_for(self._escribir(msg), 5)

    # -- cierre

    def matar_ahora(self) -> None:
        """Cierre síncrono y brusco (para llamarlo fuera del bucle de eventos)."""
        self._muerto = True
        if self._proc is not None:
            with contextlib.suppress(Exception):
                _matar_arbol(self._proc)

    async def cerrar(self) -> None:
        proc = self._proc
        self._muerto = True
        if proc is not None:
            if proc.stdin is not None:
                with contextlib.suppress(Exception):
                    proc.stdin.close()
            await _esperar_salida(proc, self._cfg.gracia_cierre_s)
            # siempre: también mata hijos huérfanos que sigan en el grupo del proceso
            with contextlib.suppress(Exception):
                _matar_arbol(proc)
            await _esperar_salida(proc, 3.0)
        for t in list(self._tareas):
            t.cancel()
        for t in list(self._tareas):
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        self._tareas.clear()
        self._fallar_pendientes(
            ErrorMcp(
                "La conexión con el servidor MCP se cerró.",
                "Plan B cerró la sesión.",
                "Vuelve a intentarlo.",
                tipo="caido",
            )
        )


class ErrorHttp(ErrorMcp):
    pass


class TransporteHttp(Transporte):
    """Streamable HTTP: un POST por mensaje; la respuesta es JSON o un stream SSE."""

    es_http = True

    def __init__(
        self,
        cfg: ConfigServidor,
        token: str | None,
        secretos: list[str],
        fabrica: Callable[..., Any] | None = None,
    ) -> None:
        super().__init__()
        self._cfg = cfg
        self._token = token
        self._secretos = list(secretos)
        self._fabrica = fabrica or httpx.AsyncClient
        self._http: Any = None
        self._tareas: set[asyncio.Task] = set()
        self.sesion_id = None
        self.version_cabecera: str | None = None
        self._cerrado = False

    def __repr__(self) -> str:
        return f"TransporteHttp(id={self._cfg.id!r}, url={url_visible(self._cfg.url)!r})"

    @property
    def vivo(self) -> bool:
        return not self._cerrado and self._http is not None

    def _limpio(self, texto: str) -> str:
        return limpiar_secretos(texto, self._secretos)

    async def abrir(self) -> None:
        self._http = self._fabrica(
            follow_redirects=False,
            timeout=httpx.Timeout(connect=10.0, read=None, write=30.0, pool=10.0),
        )

    def _cabeceras(self, extra: dict[str, str] | None) -> dict[str, str]:
        h = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "User-Agent": f"planb-mcp/{__version__}",
        }
        if self._token:
            h["Authorization"] = f"Bearer {self._token}"
        if self.sesion_id:
            h["MCP-Session-Id"] = self.sesion_id
        if extra:
            h.update(extra)
        return h

    def _error_red(self, e: Exception) -> ErrorMcp:
        if isinstance(e, httpx.TimeoutException):
            return ErrorMcp(
                "El servidor MCP no respondió a tiempo.",
                "La conexión o la lectura se agotó.",
                "Revisa tu conexión y la URL; vuelve a intentarlo.",
                tipo="tiempo",
            )
        return ErrorMcp(
            "No se pudo hablar con el servidor MCP.",
            self._limpio(f"Falló la conexión ({type(e).__name__}: {texto_seguro(e, 160)})."),
            "Revisa que la URL sea correcta, que el servidor esté en marcha y tu conexión.",
            tipo="transporte",
        )

    async def _leer_limitado(self, r: Any, maximo: int) -> bytes:
        datos = bytearray()
        async for trozo in r.aiter_bytes():
            datos += trozo
            if len(datos) > maximo:
                raise ErrorMcp(
                    "El servidor devolvió una respuesta demasiado grande.",
                    f"La respuesta pasó de {maximo // 1024} KB.",
                    "Pide menos datos (filtros, límites, paginación) en la herramienta.",
                    tipo="tamano",
                )
        return bytes(datos)

    def _error_estado(self, status: int, cuerpo: bytes) -> ErrorMcp:
        rpc = None
        with contextlib.suppress(ValueError, RecursionError):
            obj = json.loads(cuerpo.decode("utf-8", errors="replace")) if cuerpo else None
            if isinstance(obj, dict) and isinstance(obj.get("error"), dict):
                rpc = obj["error"]
        if rpc is not None and isinstance(rpc.get("code"), int):
            return ErrorRpc(
                "El servidor MCP rechazó la petición.",
                f"Respondió HTTP {status} con el error {rpc['code']}: «{texto_seguro(rpc.get('message', ''), 200)}».",
                "Revisa los datos enviados o la configuración del servidor.",
                tipo="rpc",
                codigo=rpc["code"],
                datos=rpc.get("data"),
                estado_http=status,
            )
        if status in (401, 403):
            que, como = (
                "El servidor MCP no aceptó tus credenciales.",
                "Revisa el token en Conectores: debe ser válido, no estar vencido y tener los permisos que pide el servicio.",
            )
        elif status == 404:
            que, como = (
                "El servidor MCP no existe en esa dirección.",
                "Revisa la URL (suele terminar en /mcp) y que el servicio la ofrezca.",
            )
        elif status >= 500:
            que, como = (
                "El servidor MCP falló por su lado.",
                "Espera un momento y reintenta; si sigue, avisa al proveedor.",
            )
        else:
            que, como = (
                "El servidor MCP rechazó la petición.",
                "Revisa la URL y la configuración del servidor.",
            )
        return ErrorHttp(
            que,
            f"Respondió HTTP {status}.",
            como,
            tipo="http",
            estado_http=status,
        )

    def _mensaje_para(self, msg: dict, id_: int) -> dict | None:
        if "method" in msg:
            try:
                self.al_mensaje(msg)
            except Exception as e:
                log.debug("callback de mensaje falló: %s", type(e).__name__)
            return None
        if ("result" in msg or "error" in msg) and (msg.get("id") == id_ or msg.get("id") is None):
            if isinstance(msg.get("id"), bool):
                return None
            return msg
        return None

    async def peticion(self, msg: dict, cabeceras: dict[str, str] | None = None) -> dict:
        if self._http is None:
            raise ErrorMcp(
                "La conexión HTTP no está abierta.", "Se cerró antes.", "Reconecta.", tipo="caido"
            )
        id_ = msg["id"]
        try:
            async with self._http.stream(
                "POST",
                self._cfg.url,
                content=_json_linea(msg),
                headers=self._cabeceras(cabeceras),
                follow_redirects=False,
            ) as r:
                return await self._procesar(r, msg, id_)
        except ErrorMcp:
            raise
        except httpx.HTTPError as e:
            raise self._error_red(e) from None

    async def _procesar(self, r: Any, msg: dict, id_: int) -> dict:
        st = r.status_code
        if 300 <= st < 400:
            raise ErrorMcp(
                "El servidor MCP redirige a otra dirección.",
                f"Respondió HTTP {st}. Plan B no sigue redirecciones para no enviar tu token a otro sitio.",
                "Escribe en Conectores la URL final que usa el servicio.",
                tipo="redireccion",
                estado_http=st,
            )
        if st >= 400:
            cuerpo = await self._leer_limitado(r, 65536)
            if st == 404 and self.sesion_id and msg.get("method") != "initialize":
                raise _SesionExpirada(
                    "La sesión con el servidor MCP venció.",
                    "El servidor respondió 404 a una petición con sesión.",
                    "Plan B inicia una sesión nueva.",
                    tipo="sesion",
                    estado_http=404,
                )
            raise self._error_estado(st, cuerpo)
        if msg.get("method") == "initialize":
            sid = r.headers.get("mcp-session-id")
            if sid and re.fullmatch(r"[\x21-\x7e]{1,256}", sid):
                self.sesion_id = sid
        tipo = r.headers.get("content-type", "").split(";")[0].strip().lower()
        if tipo == "application/json":
            cuerpo = await self._leer_limitado(r, MAX_MENSAJE)
            try:
                obj = json.loads(cuerpo.decode("utf-8", errors="replace"))
            except (ValueError, RecursionError):
                raise ErrorMcp(
                    "El servidor MCP devolvió algo que no es JSON.",
                    "El cuerpo de la respuesta no se pudo leer como JSON.",
                    "Revisa que la URL sea la del endpoint MCP y no una página web.",
                    tipo="basura",
                ) from None
            for m in obj if isinstance(obj, list) else [obj]:
                if isinstance(m, dict):
                    res = self._mensaje_para(m, id_)
                    if res is not None:
                        return res
            raise ErrorMcp(
                "La respuesta del servidor MCP no contiene el resultado esperado.",
                "No trae un resultado ni un error para la petición enviada.",
                "Revisa que la URL sea la del endpoint MCP.",
                tipo="basura",
            )
        if tipo == "text/event-stream":
            analizador = AnalizadorSSE()
            total = 0
            basura = 0
            async for trozo in r.aiter_bytes():
                total += len(trozo)
                if total > MAX_STREAM:
                    raise ErrorMcp(
                        "El servidor MCP envió demasiados datos.",
                        f"El stream pasó de {MAX_STREAM // (1024 * 1024)} MB.",
                        "Pide menos datos en la herramienta.",
                        tipo="tamano",
                    )
                for ev in analizador.alimentar(trozo):
                    res, malo = self._evento(ev, id_)
                    basura += malo
                    if res is not None:
                        return res
                    if basura > MAX_BASURA:
                        raise ErrorMcp(
                            "El servidor MCP envía eventos que no son JSON-RPC.",
                            "Más de 50 eventos inválidos en un mismo stream.",
                            "Revisa la URL y el servidor.",
                            tipo="basura",
                        )
            for ev in analizador.finalizar():
                res, _ = self._evento(ev, id_)
                if res is not None:
                    return res
            raise ErrorMcp(
                "El servidor MCP cerró la respuesta sin dar resultado.",
                "El stream terminó antes de enviar la respuesta a la petición.",
                "Vuelve a intentarlo; si se repite, el servidor está fallando.",
                tipo="caido",
            )
        raise ErrorMcp(
            "El servidor MCP respondió con un formato inesperado.",
            f"Content-Type «{texto_seguro(tipo or '(vacío)', 60)}» en vez de JSON o event-stream.",
            "Revisa que la URL sea la del endpoint MCP y no una página web.",
            tipo="basura",
        )

    def _evento(self, ev: EventoSSE, id_: int) -> tuple[dict | None, int]:
        if ev.evento != "message":
            return None, 0
        try:
            obj = json.loads(ev.datos)
        except (ValueError, RecursionError):
            return None, 1
        for m in obj if isinstance(obj, list) else [obj]:
            if isinstance(m, dict):
                res = self._mensaje_para(m, id_)
                if res is not None:
                    return res, 0
        return None, 0

    async def notificar(self, msg: dict, cabeceras: dict[str, str] | None = None) -> None:
        await self._publicar(msg, cabeceras, obligatorio=True)

    async def responder(self, msg: dict) -> None:
        await self._publicar(msg, None, obligatorio=False)

    async def _publicar(
        self, msg: dict, cabeceras: dict[str, str] | None, obligatorio: bool
    ) -> None:
        if self._http is None:
            return
        h = self._cabeceras(cabeceras)
        if self.version_cabecera:
            h.setdefault("MCP-Protocol-Version", self.version_cabecera)
        try:
            async with self._http.stream(
                "POST",
                self._cfg.url,
                content=_json_linea(msg),
                headers=h,
                follow_redirects=False,
            ) as r:
                st = r.status_code
                cuerpo = await self._leer_limitado(r, 65536) if st >= 400 else b""
        except ErrorMcp:
            raise
        except httpx.HTTPError as e:
            if obligatorio:
                raise self._error_red(e) from None
            return
        if st >= 400 and obligatorio:
            raise self._error_estado(st, cuerpo)

    async def cancelar(self, id_: int, cabeceras: dict[str, str] | None = None) -> None:
        # En la revisión moderna cerrar el stream ya cancela; en la heredada hay que avisar.
        if self.version_cabecera and self.version_cabecera != VERSION_MODERNA:
            with contextlib.suppress(ErrorMcp, TimeoutError):
                await asyncio.wait_for(
                    self._publicar(
                        {
                            "jsonrpc": "2.0",
                            "method": "notifications/cancelled",
                            "params": {"requestId": id_, "reason": "Plan B canceló la petición"},
                        },
                        cabeceras,
                        obligatorio=False,
                    ),
                    3,
                )

    async def cerrar(self) -> None:
        self._cerrado = True
        http, self._http = self._http, None
        for t in list(self._tareas):
            t.cancel()
        if http is None:
            return
        if self.sesion_id:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(
                    http.request(
                        "DELETE",
                        self._cfg.url,
                        headers=self._cabeceras(
                            {"MCP-Protocol-Version": self.version_cabecera}
                            if self.version_cabecera
                            else None
                        ),
                        follow_redirects=False,
                    ),
                    3,
                )
        with contextlib.suppress(Exception):
            await asyncio.wait_for(http.aclose(), 5)


# ---------------------------------------------------------------- cliente del protocolo


@dataclass(slots=True)
class Plazos:
    peticion: float = TIMEOUT_PETICION
    llamada: float = TIMEOUT_LLAMADA
    arranque: float = TIMEOUT_ARRANQUE


class ClienteMcp:
    """Un servidor, una conexión. Habla la época moderna o la heredada según detecte."""

    def __init__(
        self,
        transporte: Transporte,
        *,
        plazos: Plazos | None = None,
        al_cambiar_herramientas: Callable[[], None] | None = None,
        era_pista: str = "",
    ) -> None:
        self.t = transporte
        self.plazos = plazos or Plazos()
        self.al_cambiar_herramientas = al_cambiar_herramientas or (lambda: None)
        self.era_pista = era_pista
        self.info: InfoServidor | None = None
        self._ids = itertools.count(1)
        self._escucha: asyncio.Task | None = None
        self._cerrado = False
        self.t.al_mensaje = self._al_mensaje
        self._esquemas_http: dict[str, Any] = {}
        self._tareas: set[asyncio.Task] = set()

    def __repr__(self) -> str:
        return f"ClienteMcp(transporte={self.t!r}, era={self.info.era if self.info else None!r})"

    @property
    def vivo(self) -> bool:
        return not self._cerrado and self.t.vivo and self.info is not None

    # -- mensajes del servidor

    def _al_mensaje(self, msg: dict) -> None:
        metodo = msg.get("method")
        if "id" in msg and metodo is not None:
            t = asyncio.get_running_loop().create_task(self._responder_servidor(msg))
            self._tareas.add(t)
            t.add_done_callback(self._tareas.discard)
            return
        if metodo == "notifications/tools/list_changed":
            self.al_cambiar_herramientas()

    async def _responder_servidor(self, msg: dict) -> None:
        if msg.get("method") == "ping":
            resp = {"jsonrpc": "2.0", "id": msg["id"], "result": {}}
        else:
            resp = {
                "jsonrpc": "2.0",
                "id": msg["id"],
                "error": {
                    "code": -32601,
                    "message": "Plan B no declara capacidades de cliente (sampling, roots, elicitation)",
                },
            }
        await self.t.responder(resp)

    # -- peticiones

    def _meta(self) -> dict[str, Any]:
        return {
            "io.modelcontextprotocol/protocolVersion": VERSION_MODERNA,
            "io.modelcontextprotocol/clientInfo": {"name": NOMBRE_CLIENTE, "version": __version__},
            "io.modelcontextprotocol/clientCapabilities": {},
        }

    async def _pedir(
        self,
        metodo: str,
        params: dict | None = None,
        *,
        timeout: float | None,
        moderna: bool | None = None,
        cabeceras_extra: dict[str, str] | None = None,
        reintento: bool = True,
    ) -> dict:
        params = dict(params or {})
        es_moderna = (
            (self.info.era == "moderna") if moderna is None and self.info else bool(moderna)
        )
        if es_moderna:
            meta = dict(params.get("_meta") or {})
            meta.update(self._meta())
            params["_meta"] = meta
        id_ = next(self._ids)
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": id_, "method": metodo}
        if params:
            msg["params"] = params
        if self.t.es_http:
            if es_moderna:
                cab = {"MCP-Protocol-Version": VERSION_MODERNA, "Mcp-Method": metodo}
                nombre = params.get("name") if metodo in ("tools/call", "prompts/get") else None
                if metodo == "resources/read":
                    nombre = params.get("uri")
                if isinstance(nombre, str):
                    cab["Mcp-Name"] = valor_nombre_cabecera(nombre)
            elif self.info is not None and metodo != "initialize":
                cab = {"MCP-Protocol-Version": self.info.version}
            else:
                cab = {}
            cab.update(cabeceras_extra or {})
        else:
            cab = None
        try:
            if timeout is None:
                resp = await self.t.peticion(msg, cab)
            else:
                resp = await asyncio.wait_for(self.t.peticion(msg, cab), timeout)
        except _SesionExpirada:
            if reintento and self.info is not None and self.info.era == "legada":
                await self._reiniciar_legado()
                return await self._pedir(
                    metodo,
                    params,
                    timeout=timeout,
                    cabeceras_extra=cabeceras_extra,
                    reintento=False,
                )
            raise
        except TimeoutError:
            await self.t.cancelar(id_, cab)
            raise ErrorMcp(
                "El servidor MCP no respondió a tiempo.",
                f"«{metodo}» superó los {timeout:g} s y Plan B canceló la petición.",
                "Reintenta; si la herramienta tarda de verdad, sube el tiempo máximo del servidor en Conectores.",
                tipo="tiempo",
            ) from None
        except asyncio.CancelledError:
            await asyncio.shield(asyncio.ensure_future(self.t.cancelar(id_, cab)))
            raise
        return self._resultado(resp, metodo)

    def _resultado(self, resp: dict, metodo: str) -> dict:
        err = resp.get("error")
        if err is not None:
            if not isinstance(err, dict):
                raise ErrorMcp(
                    "El servidor MCP devolvió un error mal formado.",
                    "El campo `error` no es un objeto.",
                    "Revisa el servidor.",
                    tipo="basura",
                )
            codigo = err.get("code")
            raise ErrorRpc(
                "El servidor MCP devolvió un error.",
                f"«{metodo}» falló con el código {codigo if isinstance(codigo, int) else '?'}: «{texto_seguro(err.get('message', ''), 300)}».",
                "Revisa los argumentos de la llamada o el estado del servicio detrás del servidor.",
                tipo="rpc",
                codigo=codigo if isinstance(codigo, int) else None,
                datos=err.get("data"),
            )
        res = resp.get("result")
        if not isinstance(res, dict):
            raise ErrorMcp(
                "El servidor MCP devolvió un resultado mal formado.",
                f"El resultado de «{metodo}» no es un objeto JSON.",
                "Revisa el servidor.",
                tipo="basura",
            )
        rt = res.get("resultType")
        if rt is not None and rt not in ("complete", "input_required"):
            raise ErrorMcp(
                "El servidor MCP devolvió un tipo de resultado desconocido.",
                f"`resultType` = «{texto_seguro(rt, 40)}».",
                "El servidor usa una extensión que Plan B no entiende.",
                tipo="protocolo",
            )
        return res

    # -- conexión

    async def conectar(self) -> InfoServidor:
        orden = ["legada", "moderna"] if self.era_pista == "legada" else ["moderna", "legada"]
        ultimo: ErrorMcp | None = None
        version_legada: str | None = None
        for era in orden:
            try:
                if era == "moderna":
                    self.info = await self._conectar_moderna()
                else:
                    self.info = await self._conectar_legada(version_legada)
                self.t.version_cabecera = self.info.version  # type: ignore[attr-defined]
                return self.info
            except _Fallback as f:
                version_legada = f.version_legada or version_legada
                ultimo = ultimo or ErrorMcp(
                    "El servidor MCP no habla la revisión esperada.",
                    "No respondió como un servidor de esa época.",
                    "Revisa el comando o la URL.",
                    tipo="protocolo",
                )
                continue
            except ErrorRpc as e:
                if era == "legada" and e.codigo is not None:
                    ultimo = e
                    continue
                raise
        raise ultimo or ErrorMcp(
            "No se pudo establecer la conexión MCP.",
            "El servidor no respondió ni a `server/discover` ni a `initialize`.",
            "Revisa el comando o la URL; puede ser un servidor con el transporte HTTP+SSE antiguo (no soportado).",
            tipo="protocolo",
        )

    async def _conectar_moderna(self) -> InfoServidor:
        sonda = max(10.0, self.plazos.arranque * 0.6)
        try:
            res = await self._pedir("server/discover", timeout=sonda, moderna=True)
        except ErrorRpc as e:
            if e.codigo == _CODIGO_VERSION:
                raise self._por_version(e) from None
            if e.codigo in _CODIGOS_MODERNOS:
                raise
            raise _Fallback() from None
        except ErrorHttp as e:
            if e.estado_http in (401, 403) or (e.estado_http or 0) >= 500:
                raise
            raise _Fallback() from None
        except ErrorMcp as e:
            if e.tipo in ("caido", "arranque", "redireccion", "tamano"):
                raise
            raise _Fallback() from None
        versiones = res.get("supportedVersions")
        if not isinstance(versiones, list) or VERSION_MODERNA not in versiones:
            legada = (
                next((v for v in versiones or [] if v in VERSIONES_LEGADAS), None)
                if isinstance(versiones, list)
                else None
            )
            if legada:
                raise _Fallback(legada)
            raise ErrorMcp(
                "El servidor MCP usa una revisión del protocolo que Plan B no conoce.",
                f"Soporta: {texto_seguro(versiones, 120)}. Plan B habla {VERSION_MODERNA} y las heredadas.",
                "Actualiza Plan B o usa otro servidor.",
                tipo="version",
            )
        return self._info_moderna(res)

    def _por_version(self, e: ErrorRpc) -> Exception:
        datos = e.datos if isinstance(e.datos, dict) else {}
        soportadas = datos.get("supported") if isinstance(datos.get("supported"), list) else []
        legada = next((v for v in soportadas if v in VERSIONES_LEGADAS), None)
        if legada:
            return _Fallback(legada)
        return ErrorMcp(
            "El servidor MCP no comparte ninguna revisión del protocolo con Plan B.",
            f"El servidor ofrece: {texto_seguro(soportadas, 120)}. Plan B habla {VERSION_MODERNA} y las heredadas.",
            "Actualiza Plan B o usa otro servidor.",
            tipo="version",
        )

    def _info_moderna(self, res: dict) -> InfoServidor:
        meta = res.get("_meta") if isinstance(res.get("_meta"), dict) else {}
        si = meta.get("io.modelcontextprotocol/serverInfo")
        si = si if isinstance(si, dict) else {}
        cap = res.get("capabilities") if isinstance(res.get("capabilities"), dict) else {}
        tools = cap.get("tools") if isinstance(cap.get("tools"), dict) else None
        return InfoServidor(
            era="moderna",
            version=VERSION_MODERNA,
            capacidades=cap,
            nombre=texto_seguro(si.get("name", ""), 80),
            version_servidor=texto_seguro(si.get("version", ""), 40),
            instrucciones=texto_seguro(res.get("instructions", ""), 600),
            lista_cambia=bool(tools and tools.get("listChanged")),
        )

    async def _conectar_legada(self, version: str | None) -> InfoServidor:
        pedida = version if version in VERSIONES_LEGADAS else VERSIONES_LEGADAS[0]
        provisional = InfoServidor("legada", pedida, {})
        self.info = provisional
        self.t.version_cabecera = None  # type: ignore[attr-defined]
        try:
            res = await self._pedir(
                "initialize",
                {
                    "protocolVersion": pedida,
                    "capabilities": {},
                    "clientInfo": {"name": NOMBRE_CLIENTE, "version": __version__},
                },
                timeout=self.plazos.arranque,
                moderna=False,
            )
        except ErrorRpc as e:
            self.info = None
            raise ErrorRpc(
                "El servidor MCP rechazó el inicio de sesión.",
                f"Respondió al `initialize` con el código {e.codigo}.",
                "Revisa el comando, sus argumentos y sus variables de entorno.",
                tipo="rpc",
                codigo=e.codigo,
                datos=e.datos,
            ) from None
        version_neg = res.get("protocolVersion")
        if version_neg not in VERSIONES_LEGADAS:
            self.info = None
            raise ErrorMcp(
                "El servidor MCP usa una revisión del protocolo que Plan B no conoce.",
                f"Respondió con la versión «{texto_seguro(version_neg, 40)}».",
                "Actualiza Plan B o usa otro servidor.",
                tipo="version",
            )
        if self.t.es_http and version_neg == "2024-11-05":
            self.info = None
            raise ErrorMcp(
                "El servidor MCP usa el transporte HTTP+SSE antiguo.",
                "Respondió con la revisión 2024-11-05, que está obsoleta y Plan B no la implementa por HTTP.",
                "Pide a quien lo mantiene un endpoint Streamable HTTP, o usa su versión stdio.",
                tipo="version",
            )
        cap = res.get("capabilities") if isinstance(res.get("capabilities"), dict) else {}
        si = res.get("serverInfo") if isinstance(res.get("serverInfo"), dict) else {}
        tools = cap.get("tools") if isinstance(cap.get("tools"), dict) else None
        info = InfoServidor(
            era="legada",
            version=version_neg,
            capacidades=cap,
            nombre=texto_seguro(si.get("name", ""), 80),
            version_servidor=texto_seguro(si.get("version", ""), 40),
            instrucciones=texto_seguro(res.get("instructions", ""), 600),
            lista_cambia=bool(tools and tools.get("listChanged")),
        )
        self.info = info
        self.t.version_cabecera = version_neg  # type: ignore[attr-defined]
        await self.t.notificar(
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"MCP-Protocol-Version": version_neg} if self.t.es_http else None,
        )
        return info

    async def _reiniciar_legado(self) -> None:
        self.t.sesion_id = None
        self.info = await self._conectar_legada(self.info.version if self.info else None)

    # -- herramientas

    async def listar_herramientas(self) -> tuple[list[dict], dict[str, Any]]:
        """Todas las herramientas (paginado) y metadatos {"ttl_ms", "rechazadas": [...]}."""
        if self.info is None:
            raise ErrorMcp(
                "No hay conexión.", "Aún no se conectó.", "Conecta primero.", tipo="caido"
            )
        if "tools" not in self.info.capacidades and self.info.era == "legada":
            return [], {"ttl_ms": None, "rechazadas": []}
        vistas: set[str] = set()
        cursor: str | None = None
        herramientas: list[dict] = []
        rechazadas: list[str] = []
        ttl = None
        for _ in range(MAX_PAGINAS):
            res = await self._pedir(
                "tools/list",
                {"cursor": cursor} if cursor is not None else {},
                timeout=self.plazos.peticion,
            )
            if res.get("resultType") == "input_required":
                raise ErrorMcp(
                    "El servidor MCP pide datos al usuario para listar sus herramientas.",
                    "Respondió `input_required`, que requiere elicitation y Plan B no la soporta.",
                    "Usa otro servidor o revisa su configuración.",
                    tipo="entrada",
                )
            lote = res.get("tools")
            if not isinstance(lote, list):
                raise ErrorMcp(
                    "El servidor MCP devolvió una lista de herramientas mal formada.",
                    "El campo `tools` no es una lista.",
                    "Revisa el servidor.",
                    tipo="basura",
                )
            for h in lote:
                if not isinstance(h, dict) or not isinstance(h.get("name"), str):
                    continue
                nombre = h["name"]
                if not (1 <= len(nombre) <= 256) or _CTRL.search(nombre):
                    rechazadas.append(texto_seguro(nombre, 40) + " (nombre inválido)")
                    continue
                if self.t.es_http and self.info.era == "moderna":
                    motivo = validar_x_mcp_header(h.get("inputSchema"))
                    if motivo:
                        rechazadas.append(f"{texto_seguro(nombre, 40)} ({motivo})")
                        continue
                herramientas.append(h)
            if isinstance(res.get("ttlMs"), (int, float)) and not isinstance(
                res.get("ttlMs"), bool
            ):
                ttl = res["ttlMs"]
            if len(herramientas) > MAX_HERRAMIENTAS:
                herramientas = herramientas[:MAX_HERRAMIENTAS]
                rechazadas.append(f"(se ignoraron las herramientas pasadas de {MAX_HERRAMIENTAS})")
                break
            siguiente = res.get("nextCursor")
            if siguiente is None:
                break
            if not isinstance(siguiente, str) or siguiente in vistas:
                rechazadas.append("(paginación inválida: cursor repetido)")
                break
            vistas.add(siguiente)
            cursor = siguiente
        else:
            rechazadas.append(f"(se cortó tras {MAX_PAGINAS} páginas)")
        self._esquemas_http = {h["name"]: h.get("inputSchema") for h in herramientas}
        return herramientas, {"ttl_ms": ttl, "rechazadas": rechazadas}

    async def llamar_herramienta(
        self, nombre: str, argumentos: dict[str, Any], *, timeout: float | None = None
    ) -> dict:
        if self.info is None:
            raise ErrorMcp(
                "No hay conexión.", "Aún no se conectó.", "Conecta primero.", tipo="caido"
            )
        extra = None
        if self.t.es_http and self.info.era == "moderna":
            extra = cabeceras_param(self._esquemas_http.get(nombre), argumentos)
        res = await self._pedir(
            "tools/call",
            {"name": nombre, "arguments": argumentos},
            timeout=timeout or self.plazos.llamada,
            cabeceras_extra=extra,
        )
        if res.get("resultType") == "input_required":
            raise ErrorMcp(
                "El servidor MCP pide datos adicionales para ejecutar la herramienta.",
                "Respondió `input_required` (elicitation o sampling), que Plan B no soporta.",
                "Usa otra herramienta o configura el servidor para que no pida confirmaciones interactivas.",
                tipo="entrada",
            )
        return res

    async def ping(self) -> None:
        if self.info is None:
            raise ErrorMcp(
                "No hay conexión.", "Aún no se conectó.", "Conecta primero.", tipo="caido"
            )
        if self.info.era == "legada":
            await self._pedir("ping", timeout=self.plazos.peticion)
        else:
            await self._pedir("server/discover", timeout=self.plazos.peticion)

    # -- suscripción a cambios (revisión moderna)

    def iniciar_escucha(self) -> None:
        if self.info is None or self.info.era != "moderna" or self._escucha is not None:
            return
        self._escucha = asyncio.create_task(self._escuchar())

    async def _escuchar(self) -> None:
        try:
            await self._pedir(
                "subscriptions/listen",
                {"notifications": {"toolsListChanged": True}},
                timeout=None,
            )
        except asyncio.CancelledError:
            raise
        except ErrorMcp as e:
            log.debug("suscripción terminada: %s", e.tipo)
        finally:
            self._escucha = None

    async def cerrar(self) -> None:
        self._cerrado = True
        if self._escucha is not None:
            self._escucha.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._escucha
            self._escucha = None
        await self.t.cerrar()


# ---------------------------------------------------------------- sesión con ciclo de vida


def _auditar(evento: dict) -> None:
    with contextlib.suppress(Exception):
        seguridad.auditar(evento)


class SesionMcp:
    """Conexión perezosa a un servidor: reinicio con retroceso, cierre por inactividad,
    lista de herramientas en caché y secretos leídos al conectar."""

    def __init__(
        self,
        cfg: ConfigServidor,
        resolver: Callable[[], Secretos],
        *,
        fabrica_http: Callable[..., Any] | None = None,
        al_detectar_era: Callable[[str], None] | None = None,
    ) -> None:
        self.cfg = cfg
        self._resolver = resolver
        self._fabrica_http = fabrica_http
        self._al_detectar_era = al_detectar_era or (lambda era: None)
        self._cliente: ClienteMcp | None = None
        self._lock = asyncio.Lock()
        self._lock_lista = asyncio.Lock()
        self._secretos: list[str] = []
        self._fallos = 0
        self._no_antes = 0.0
        self._ultimo_uso = time.monotonic()
        self._en_vuelo = 0
        self._idle: asyncio.TimerHandle | None = None
        self._tareas: set[asyncio.Task] = set()
        self.ultimo_error: ErrorMcp | None = None
        self.info: InfoServidor | None = None
        self._lista: list[dict] = []
        self._lista_t = 0.0
        self._lista_ttl = 120.0
        self._obsoleta = True
        self.rechazadas: list[str] = []
        self.conectado_desde = 0.0
        self.cerrada_por_inactividad = False

    def __repr__(self) -> str:
        return f"SesionMcp(id={self.cfg.id!r}, conectado={self.conectado})"

    @property
    def conectado(self) -> bool:
        return self._cliente is not None and self._cliente.vivo

    # -- errores sin secretos

    def _limpio(self, e: ErrorMcp) -> ErrorMcp:
        return e.con_texto(lambda t: limpiar_secretos(t, self._secretos))

    # -- transporte

    def _crear_transporte(self, sec: Secretos) -> Transporte:
        cfg = self.cfg
        todos = sec.valores()
        if cfg.tipo == "stdio":
            return TransporteStdio(cfg, sec.entorno, todos, cwd=cfg.trabajo or None)
        return TransporteHttp(cfg, sec.token, todos, self._fabrica_http)

    def _marcar_obsoleta(self) -> None:
        self._obsoleta = True

    async def asegurar(self, *, forzar: bool = False) -> InfoServidor:
        async with self._lock:
            if self._cliente is not None and self._cliente.vivo:
                self._tocar()
                assert self.info is not None
                return self.info
            if self._cliente is not None:
                self._registrar_caida()
                await self._cerrar_cliente()  # la caída se cuenta una sola vez
            ahora = time.monotonic()
            if not forzar and ahora < self._no_antes:
                espera = max(1, round(self._no_antes - ahora))
                causa = self.ultimo_error.por_que if self.ultimo_error else "falló al conectar"
                raise ErrorMcp(
                    f"El servidor MCP «{texto_seguro(self.cfg.nombre, 60)}» no está disponible.",
                    f"Falló hace poco ({texto_seguro(causa, 200)}) y Plan B reintenta en {espera} s.",
                    "Espera unos segundos o pulsa Probar para reintentar ahora.",
                    tipo="caido",
                )
            await self._cerrar_cliente()
            sec = self._resolver()
            self._secretos = sec.valores()
            faltan = [v for v in self.cfg.variables if v not in sec.entorno]
            if faltan:
                raise ErrorMcp(
                    f"Faltan datos para conectar «{texto_seguro(self.cfg.nombre, 60)}».",
                    f"No hay valor guardado para: {', '.join(faltan)}.",
                    "Escríbelos en Conectores, en el formulario de este servidor.",
                    tipo="falta",
                )
            _auditar(
                {
                    "evento": "mcp_inicio",
                    "id": self.cfg.id,
                    "tipo": self.cfg.tipo,
                    "comando": self.cfg.comando,
                    "args": list(self.cfg.args),
                    "variables": list(self.cfg.variables),
                    "url": url_visible(self.cfg.url) if self.cfg.url else "",
                }
            )
            transporte = self._crear_transporte(sec)
            cliente = ClienteMcp(
                transporte,
                plazos=Plazos(self.cfg.arranque_s, self.cfg.timeout_s, self.cfg.arranque_s),
                al_cambiar_herramientas=self._marcar_obsoleta,
                era_pista=self.cfg.era,
            )
            cliente.plazos.peticion = min(TIMEOUT_PETICION, self.cfg.arranque_s)
            try:
                await asyncio.wait_for(transporte.abrir(), self.cfg.arranque_s)
                info = await asyncio.wait_for(cliente.conectar(), self.cfg.arranque_s + 5)
            except asyncio.CancelledError:
                await cliente.cerrar()
                raise
            except BaseException as e:
                detalle = transporte.detalle_fallo()
                await cliente.cerrar()
                if isinstance(e, TimeoutError):
                    err = ErrorMcp(
                        "El servidor MCP tardó demasiado en arrancar.",
                        f"No completó el saludo inicial en {self.cfg.arranque_s:g} s"
                        + (f" (stderr, dato no confiable: {detalle})." if detalle else "."),
                        "Si es la primera vez con npx/uvx, puede estar descargando el paquete: reintenta con Probar.",
                        tipo="tiempo",
                    )
                elif isinstance(e, ErrorMcp):
                    err = e
                    if (
                        detalle
                        and e.tipo in ("caido", "arranque", "protocolo")
                        and "stderr" not in e.por_que
                    ):
                        err = ErrorMcp(
                            e.que,
                            f"{e.por_que} stderr (dato no confiable): {detalle}",
                            e.como,
                            tipo=e.tipo,
                            codigo=e.codigo,
                        )
                else:
                    err = ErrorMcp(
                        "Falló la conexión con el servidor MCP.",
                        f"Error inesperado ({type(e).__name__}).",
                        "Reintenta; si se repite, revisa el servidor.",
                        tipo="interno",
                    )
                err = self._limpio(err)
                self._registrar_fallo(err)
                _auditar(
                    {"evento": "mcp_fallo", "id": self.cfg.id, "tipo_error": err.tipo, "texto": ""}
                )
                raise err from None
            self._cliente = cliente
            self.info = info
            self._fallos = 0
            self._no_antes = 0.0
            self.ultimo_error = None
            self.conectado_desde = time.monotonic()
            self.cerrada_por_inactividad = False
            self._obsoleta = True
            if info.lista_cambia:
                cliente.iniciar_escucha()
            self._al_detectar_era(info.era)
            _auditar(
                {
                    "evento": "mcp_conectado",
                    "id": self.cfg.id,
                    "era": info.era,
                    "version_protocolo": info.version,
                }
            )
            self._tocar()
            return info

    def _registrar_fallo(self, err: ErrorMcp) -> None:
        self._fallos += 1
        self.ultimo_error = err
        self._no_antes = time.monotonic() + min(60.0, float(2 ** (self._fallos - 1)))

    def _registrar_caida(self) -> None:
        cli = self._cliente
        if cli is not None and isinstance(cli.t, TransporteStdio):
            if time.monotonic() - cli.t.inicio > ESTABLE_TRAS:
                self._fallos = 0
            causa = cli.t._causa
        else:
            causa = None
        err = causa or ErrorMcp(
            "El servidor MCP se desconectó.",
            "La conexión se cerró.",
            "Plan B lo reconecta en el siguiente uso.",
            tipo="caido",
        )
        self._registrar_fallo(self._limpio(err))
        _auditar({"evento": "mcp_caido", "id": self.cfg.id, "tipo_error": err.tipo})
        self._lista = list(self._lista)

    async def _cerrar_cliente(self) -> None:
        cli, self._cliente = self._cliente, None
        if cli is not None:
            await cli.cerrar()

    # -- inactividad

    def _tocar(self) -> None:
        self._ultimo_uso = time.monotonic()
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None
        if self.cfg.inactividad_s > 0:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            self._idle = loop.call_later(self.cfg.inactividad_s, self._vencio_inactividad)

    def _vencio_inactividad(self) -> None:
        self._idle = None
        if (
            self._en_vuelo > 0
            or time.monotonic() - self._ultimo_uso < self.cfg.inactividad_s - 0.01
        ):
            self._tocar()
            return
        t = asyncio.get_running_loop().create_task(self._cerrar_ocioso())
        self._tareas.add(t)
        t.add_done_callback(self._tareas.discard)

    async def _cerrar_ocioso(self) -> None:
        async with self._lock:
            if self._en_vuelo > 0 or self._cliente is None:
                return
            self.cerrada_por_inactividad = True
            _auditar({"evento": "mcp_cierre_inactivo", "id": self.cfg.id})
            await self._cerrar_cliente()

    # -- API

    async def herramientas(
        self, *, forzar: bool = False, nuevo_intento: bool = False
    ) -> list[dict]:
        async with self._lock_lista:
            try:
                await self.asegurar(forzar=nuevo_intento)
                cli = self._cliente
                assert cli is not None
                fresca = (
                    not self._obsoleta
                    and not forzar
                    and time.monotonic() - self._lista_t < self._lista_ttl
                )
                if fresca:
                    return self._lista
                lista, meta = await cli.listar_herramientas()
            except ErrorMcp as e:
                raise self._limpio(e) from None
            self._lista = lista
            self._lista_t = time.monotonic()
            ttl = meta.get("ttl_ms")
            self._lista_ttl = max(5.0, min(300.0, ttl / 1000)) if ttl else 120.0
            self._obsoleta = False
            self.rechazadas = meta.get("rechazadas", [])
            self._tocar()
            return lista

    @property
    def lista_en_cache(self) -> list[dict]:
        return self._lista

    async def llamar(
        self, nombre: str, argumentos: dict[str, Any], *, timeout: float | None = None
    ) -> dict:
        self._en_vuelo += 1
        try:
            await self.asegurar()
            cli = self._cliente
            assert cli is not None
            res = await cli.llamar_herramienta(nombre, argumentos, timeout=timeout)
            return res
        except ErrorMcp as e:
            raise self._limpio(e) from None
        finally:
            self._en_vuelo -= 1
            self._tocar()

    async def cerrar(self) -> None:
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None
        async with self._lock:
            await self._cerrar_cliente()
        for t in list(self._tareas):
            t.cancel()

    def matar_ahora(self) -> None:
        """Cierre síncrono (fuera del bucle de eventos)."""
        if self._idle is not None:
            with contextlib.suppress(Exception):
                self._idle.cancel()
        cli = self._cliente
        if cli is not None and isinstance(cli.t, TransporteStdio):
            cli.t.matar_ahora()


AsyncFn = Callable[..., Awaitable[Any]]
