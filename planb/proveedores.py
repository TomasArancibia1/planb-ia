"""Proveedores de IA: streaming SSE a mano con httpx, errores en tres partes, salto y salud.

Todos los proveedores hablan el protocolo de OpenAI en /chat/completions. No hay SDK: el flujo
se lee línea a línea para controlar la cancelación, los reintentos y qué se emite y cuándo.
"""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import json
import logging
import os
import random
import re
import statistics
import threading
import time
from collections import deque
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from . import __version__, config
from .config import PROVEEDORES, ErrorConfig, ErrorTresPartes, Proveedor

__all__ = [
    "ErrorProveedor",
    "borrar_clave",
    "cadena_por_defecto",
    "estado_proveedores",
    "guardar_clave",
    "listar_modelos",
    "listar_modelos_con_origen",
    "probar",
    "reiniciar",
    "stream_chat",
    "stream_con_salto",
]

log = logging.getLogger("planb.proveedores")

# --- constantes y relojes inyectables -----------------------------------------------------

TOPE_ESPERA_S = 60.0
REINTENTOS_DEFECTO = 2
FALLOS_PARA_ENFRIAR = 3
ENFRIAMIENTO_S = 300.0
TTL_MODELOS_S = 600.0
TTL_MODELOS_FALLO_S = 60.0
CONEXION_S = 10.0
MAX_LINEA = 8 * 1024 * 1024
MAX_CUERPO_ERROR = 64 * 1024
MAX_CUERPO_JSON = 8 * 1024 * 1024

# Las pruebas sustituyen estas tres para no esperar de verdad ni depender del reloj real.
_reloj = time.time
_dormir = asyncio.sleep
_azar = random.random

# Fallos que dicen algo sobre la salud del proveedor. bad_request, config y cancelado no.
_CUENTAN = frozenset({"auth", "model", "url", "network", "timeout", "rate_limit", "server"})
_FIN = object()


# --- errores ------------------------------------------------------------------------------


class ErrorProveedor(ErrorTresPartes):
    """Fallo de un proveedor, explicado en tres partes.

    kind: auth|model|url|network|timeout|rate_limit|server|bad_request|config|cancelado.
    `texto_parcial` trae lo que se alcanzó a emitir antes del fallo. En un salto agotado,
    `intentos` trae el detalle de cada proveedor probado.
    """

    def __init__(
        self,
        kind: str,
        que: str,
        por_que: str,
        como: str,
        *,
        provider: str = "",
        status: int | None = None,
        reintentable: bool = False,
        espera_s: float | None = None,
        detalle: str | None = None,
    ):
        super().__init__(que, por_que, como)
        self.kind = kind
        self.provider = provider
        self.status = status
        self.reintentable = reintentable
        self.espera_s = espera_s
        self.detalle = detalle
        self.texto_parcial = ""
        self.intentos: list[dict[str, Any]] = []

    def a_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "que": self.que,
            "por_que": self.por_que,
            "como": self.como,
            "provider": self.provider,
            "status": self.status,
            "reintentable": self.reintentable,
            "espera_s": self.espera_s,
        }


def _seg(s: float) -> str:
    return f"{s:.0f}" if s >= 10 or float(s).is_integer() else f"{s:.1f}"


def _limpiar(texto: Any, largo: int = 300) -> str:
    """Una línea corta, sin caracteres de control. La clave la borra ErrorTresPartes."""
    t = re.sub(
        r"\s+", " ", "".join(c if c.isprintable() or c.isspace() else " " for c in str(texto))
    )
    t = t.strip()
    return t if len(t) <= largo else t[: largo - 1] + "…"


def _servidor(detalle: str | None) -> str:
    return f" El servidor dice: {detalle}" if detalle else ""


def _fabricar(
    kind: str,
    prov: Proveedor,
    model: str,
    *,
    status: int | None = None,
    detalle: str | None = None,
    espera: float | None = None,
    segundos: float | None = None,
    corte: bool = False,
) -> ErrorProveedor:
    """Arma el error de tres partes de cada tipo. Todo el texto visible nace aquí."""
    nombre = prov.nombre
    host = _host(_base_cruda(prov))
    srv = _servidor(detalle)
    http = f" (HTTP {status})" if status else ""
    kw: dict[str, Any] = {"provider": prov.id, "status": status, "detalle": detalle}
    if kind == "auth":
        pago = status == 402
        return ErrorProveedor(
            "auth",
            f"{nombre} no aceptó la petición{http}."
            if pago
            else f"{nombre} rechazó la clave{http}.",
            (
                "La cuenta no tiene créditos o el plan gratuito no cubre este modelo."
                if pago
                else f"La clave de {prov.variable_clave} está mal copiada, venció, fue revocada "
                "o no tiene permiso para este modelo."
            )
            + srv,
            f"Revisa tu cuenta de {nombre}"
            + (
                " o elige un modelo gratuito."
                if pago
                else ", crea una clave nueva y pégala en Ajustes > Claves."
            ),
            **kw,
        )
    if kind == "model":
        arreglo = (
            f"Descárgalo con `ollama pull {model}` o elige otro modelo en el selector."
            if prov.local and prov.id == "ollama"
            else "Elige otro modelo en el selector; la lista se actualiza desde el proveedor."
        )
        return ErrorProveedor(
            "model",
            f"El modelo «{model}» no está disponible en {nombre}{http}.",
            "El nombre está mal escrito, el proveedor lo retiró o tu cuenta no tiene acceso." + srv,
            arreglo,
            **kw,
        )
    if kind == "url":
        return ErrorProveedor(
            "url",
            f"{host} no tiene el servicio esperado en esa dirección{http}.",
            "Falta o sobra un tramo de la ruta, casi siempre /v1 o /openai/v1." + srv,
            "Revisa la dirección del proveedor en Ajustes > Claves y vuelve a agregarlo."
            if prov.propio
            else f"Si cambiaste la dirección con PLANB_BASE_{prov.id.upper()}, bórrala para volver a la oficial.",
            **kw,
        )
    if kind == "network":
        if corte:
            return ErrorProveedor(
                "network",
                f"La conexión con {host} se cortó a mitad de la respuesta.",
                "La red se cayó o el proveedor cerró la conexión antes de terminar." + srv,
                "Repite la pregunta. Con el salto automático encendido, Plan B cambia de modelo solo.",
                reintentable=True,
                **kw,
            )
        if prov.local:
            programa = "Ollama" if prov.id == "ollama" else nombre
            return ErrorProveedor(
                "network",
                f"No se pudo conectar con {programa} en {host}.",
                f"{programa} no está corriendo o escucha en otro puerto." + srv,
                "Abre la aplicación Ollama (o ejecuta `ollama serve`) y comprueba con `ollama list`."
                if prov.id == "ollama"
                else f"Inicia {nombre} en tu PC y comprueba que escucha en {host}.",
                reintentable=True,
                **kw,
            )
        return ErrorProveedor(
            "network",
            f"No se pudo conectar con {host}.",
            "No hay internet, un proxy o una VPN bloquea la conexión, o el servidor no responde."
            + srv,
            "Abre la página del proveedor en el navegador. Si carga, reinicia Plan B; si no, "
            "prueba otra red o el hotspot del móvil.",
            reintentable=True,
            **kw,
        )
    if kind == "timeout":
        return ErrorProveedor(
            "timeout",
            f"{host} no respondió en {_seg(segundos)} s."
            if segundos
            else f"{host} no respondió a tiempo.",
            "El modelo tarda en arrancar o el proveedor está saturado." + srv,
            "Repite en un minuto o elige otro modelo.",
            reintentable=True,
            **kw,
        )
    if kind == "rate_limit":
        cuando = f" Reintenta en unos {_seg(espera)} s." if espera else ""
        return ErrorProveedor(
            "rate_limit",
            f"{nombre} limitó las peticiones{http}.",
            "El plan gratuito tiene topes por minuto y por día, y ya llegaste a uno." + srv,
            f"Espera un momento y repite.{cuando} Con el salto automático encendido, "
            "Plan B pasa a otro proveedor.",
            reintentable=True,
            espera_s=espera,
            **kw,
        )
    if kind == "server":
        return ErrorProveedor(
            "server",
            f"{nombre} falló por su lado{http}.",
            "Es un error del proveedor, no de tu equipo." + srv,
            "Repite en un minuto. Con el salto automático encendido, Plan B pasa al siguiente.",
            reintentable=True,
            espera_s=espera,
            **kw,
        )
    return ErrorProveedor(
        "bad_request",
        f"{nombre} rechazó la petición{http}.",
        (srv.strip() or "La petición tiene un dato que el proveedor no acepta."),
        "Si estabas usando herramientas, prueba con otro modelo. Si no, revisa el nombre del modelo.",
        **kw,
    )


def _cancelado(provider: str = "") -> ErrorProveedor:
    return ErrorProveedor(
        "cancelado",
        "Cancelaste la respuesta.",
        "Pulsaste detener antes de que terminara.",
        "Puedes volver a preguntar cuando quieras.",
        provider=provider,
    )


def _error_config(provider: str, que: str, por_que: str, como: str) -> ErrorProveedor:
    return ErrorProveedor("config", que, por_que, como, provider=provider)


# --- direcciones y credenciales -----------------------------------------------------------

_LOOPBACK = {"localhost", "127.0.0.1", "::1"}
_RE_CUENTA = re.compile(r"[A-Za-z0-9_-]{8,64}")


def _base_cruda(prov: Proveedor) -> str:
    if prov.propio:
        # Un proveedor propio fija su dirección al agregarlo y ahí se valida (propios.py): una
        # variable de entorno no puede redirigirlo, porque podría sacar a un proveedor «local»
        # de loopback sin que nadie lo vea.
        return prov.base
    return os.environ.get(f"PLANB_BASE_{prov.id.upper()}", "").strip() or prov.base


def _host(url: str) -> str:
    return urlparse(url).netloc or "el servidor"


def _es_loopback(url: str) -> bool:
    return (urlparse(url).hostname or "") in _LOOPBACK


def _prov(provider: str) -> Proveedor:
    try:
        return PROVEEDORES[provider]
    except (KeyError, TypeError):
        raise _error_config(
            str(provider)[:40],
            f"El proveedor {str(provider)[:40]!r} no existe en Plan B.",
            "Plan B solo conoce: " + ", ".join(PROVEEDORES) + ".",
            "Elige uno de esos en el selector.",
        ) from None


def _resolver_base(prov: Proveedor) -> str:
    base = _base_cruda(prov)
    if "{CLOUDFLARE_ACCOUNT_ID}" in base:
        cuenta = config._leer_variable("CLOUDFLARE_ACCOUNT_ID")
        if not cuenta:
            raise _error_config(
                prov.id,
                "Falta el ID de cuenta de Cloudflare.",
                "La dirección de Workers AI lleva tu CLOUDFLARE_ACCOUNT_ID y no está en el "
                "entorno ni en los archivos .env.",
                "Copia el ID de cuenta desde el panel de Cloudflare y pégalo en Ajustes > Claves, "
                "en el campo del ID de cuenta.",
            )
        if not _RE_CUENTA.fullmatch(cuenta):
            raise _error_config(
                prov.id,
                "El ID de cuenta de Cloudflare no tiene el formato esperado.",
                "Debe ser un texto de letras y números sin espacios, y el que hay no lo es.",
                "Cópialo otra vez desde el panel de Cloudflare y pégalo en Ajustes > Claves.",
            )
        base = base.replace("{CLOUDFLARE_ACCOUNT_ID}", cuenta)
    u = urlparse(base)
    if u.scheme not in ("http", "https") or not u.netloc:
        raise _error_config(
            prov.id,
            f"La dirección de {prov.nombre} no es una URL válida.",
            "Debe empezar por http:// o https:// e incluir el servidor.",
            f"Borra la variable PLANB_BASE_{prov.id.upper()} para volver a la dirección oficial.",
        )
    return base.rstrip("/")


def _credenciales(prov: Proveedor) -> tuple[str, dict[str, str]]:
    """Dirección base y cabeceras. Lanza un error de configuración si falta algo."""
    base = _resolver_base(prov)
    if prov.propio and prov.local and not _es_loopback(base):
        # Defensa en profundidad: nunca se envía nada a un host remoto bajo la etiqueta «local».
        raise _error_config(
            prov.id,
            f"{prov.nombre} figura como local pero su dirección no es de tu PC.",
            "Solo cuenta como local una dirección localhost, 127.0.0.1 o ::1.",
            "Quita la IA y vuelve a agregarla sin marcarla como local.",
        )
    if prov.variable_clave is None:
        clave = "ollama"  # Ollama exige un valor en la cabecera, pero lo ignora.
    else:
        secreto = config._leer_clave(prov.id)
        if secreto is None:
            raise _error_config(
                prov.id,
                f"Falta la clave de {prov.nombre}.",
                f"No hay ninguna variable {prov.variable_clave} en el entorno ni en los "
                "archivos .env, y los proveedores en la nube no responden sin clave.",
                f"Pega la clave en Ajustes > Claves. La obtienes con una cuenta gratuita de {prov.nombre}.",
            )
        clave = secreto.revelar()
    return base, {
        "Authorization": f"Bearer {clave}",
        "Content-Type": "application/json",
        "Accept": "text/event-stream, application/json",
        "User-Agent": f"planb/{__version__}",
    }


def _timeouts(prov: Proveedor, timeout: float, base: str) -> httpx.Timeout:
    """Conexión corta y lectura larga: openrouter, nvidia y ollama tardan en el primer byte."""
    lectura = max(float(timeout), prov.lectura_min_s)
    conexion = 3.0 if _es_loopback(base) else CONEXION_S
    return httpx.Timeout(connect=conexion, read=lectura, write=30.0, pool=10.0)


# --- lectura de errores del servidor ------------------------------------------------------

_RE_MODELO = re.compile(
    r"model_not_found|(?:invalid|unknown|not a valid) model|no such model|no endpoints found"
    r"|model[^.\n]{0,80}(?:not found|does not exist|doesn't exist|not exist|unknown|decommission"
    r"|no longer|not available|not supported on)"
    r"|(?:not found|does not exist|unknown|decommissioned)[^.\n]{0,40}model",
    re.IGNORECASE,
)
_RE_RETRY_CUERPO = re.compile(r'retryDelay"?\s*[:=]\s*"?(\d+(?:\.\d+)?)s', re.IGNORECASE)


def _mensaje_y_codigo(crudo: bytes) -> tuple[str, Any]:
    """Saca el mensaje del servidor de los formatos conocidos: OpenAI, Gemini, Cloudflare, texto."""
    try:
        datos = json.loads(crudo.decode("utf-8", errors="replace"))
    except ValueError:
        return _limpiar(crudo.decode("utf-8", errors="replace")), None
    if isinstance(datos, list) and datos:
        datos = datos[0]
    if isinstance(datos, dict):
        err = datos.get("error", datos)
        if isinstance(err, dict):
            msg = err.get("message") or err.get("detail") or err.get("error")
            if msg:
                return _limpiar(msg), err.get("code") or err.get("type")
        elif isinstance(err, str) and err:
            return _limpiar(err), None
        errores = datos.get("errors")
        if isinstance(errores, list) and errores and isinstance(errores[0], dict):
            return _limpiar(errores[0].get("message", "")), errores[0].get("code")
        for clave in ("message", "detail", "msg"):
            if isinstance(datos.get(clave), str):
                return _limpiar(datos[clave]), None
    return _limpiar(json.dumps(datos, ensure_ascii=False) if datos is not None else ""), None


def _espera_pedida(cabeceras: httpx.Headers | None, crudo: bytes) -> float | None:
    """Segundos que pide el proveedor: retry-after-ms, retry-after (segundos o fecha) o el cuerpo."""
    if cabeceras is not None:
        ms = cabeceras.get("retry-after-ms")
        if ms:
            with contextlib.suppress(ValueError):
                return max(float(ms) / 1000, 0.0)
        valor = cabeceras.get("retry-after")
        if valor:
            try:
                return max(float(valor), 0.0)
            except ValueError:
                with contextlib.suppress(TypeError, ValueError, IndexError):
                    fecha = parsedate_to_datetime(valor)
                    return max(fecha.timestamp() - _reloj(), 0.0)
    m = _RE_RETRY_CUERPO.search(crudo[:4096].decode("utf-8", errors="replace"))
    return float(m.group(1)) if m else None


def _error_http(
    prov: Proveedor,
    model: str,
    status: int,
    crudo: bytes,
    cabeceras: httpx.Headers | None,
) -> ErrorProveedor:
    msg, _codigo = _mensaje_y_codigo(crudo)
    habla_de_modelo = bool(_RE_MODELO.search(msg))
    kw: dict[str, Any] = {"status": status, "detalle": msg or None}
    if status in (401, 403, 402):
        return _fabricar("auth", prov, model, **kw)
    if status == 404:
        return _fabricar("model" if habla_de_modelo else "url", prov, model, **kw)
    if status == 408:
        return _fabricar("timeout", prov, model, **kw)
    if status == 429:
        return _fabricar("rate_limit", prov, model, espera=_espera_pedida(cabeceras, crudo), **kw)
    if status >= 500:
        return _fabricar("server", prov, model, espera=_espera_pedida(cabeceras, crudo), **kw)
    if status in (400, 422) and habla_de_modelo:
        return _fabricar("model", prov, model, **kw)
    return _fabricar("bad_request", prov, model, **kw)


def _error_en_stream(prov: Proveedor, model: str, err: Any) -> ErrorProveedor:
    """Error que llega como un dato dentro del stream (OpenRouter lo hace con HTTP 200)."""
    if isinstance(err, dict):
        msg = _limpiar(err.get("message") or err.get("detail") or err)
        codigo = err.get("code")
    else:
        msg, codigo = _limpiar(err), None
    try:
        status = int(codigo)
    except (TypeError, ValueError):
        status = 0
    crudo = json.dumps({"error": {"message": msg}}).encode()
    if status >= 400:
        return _error_http(prov, model, status, crudo, None)
    return _fabricar("model" if _RE_MODELO.search(msg) else "server", prov, model, detalle=msg)


def _error_httpx(
    e: Exception, prov: Proveedor, model: str, base: str, timeout: httpx.Timeout, *, a_mitad: bool
) -> ErrorProveedor:
    if isinstance(e, httpx.ConnectTimeout):
        return _fabricar("timeout", prov, model, segundos=timeout.connect or 0)
    if isinstance(e, httpx.TimeoutException):
        return _fabricar("timeout", prov, model, segundos=timeout.read or 0)
    if isinstance(e, httpx.UnsupportedProtocol | httpx.InvalidURL):
        return _fabricar("url", prov, model)
    if isinstance(e, httpx.RemoteProtocolError | httpx.ReadError | httpx.WriteError):
        return _fabricar("network", prov, model, corte=a_mitad)
    return _fabricar("network", prov, model)


# --- salud: ventana de las últimas 20 llamadas y enfriamiento -----------------------------

_cerrojo_salud = threading.Lock()
_salud: dict[str, deque[dict[str, Any]]] = {}
_salud_home: Path | None = None


def _salud_cargar() -> None:
    global _salud, _salud_home
    h = config.home()
    if _salud_home != h:
        datos = config._leer_salud()
        _salud = {p: deque(datos.get(p, []), maxlen=config.VENTANA_SALUD) for p in PROVEEDORES}
        _salud_home = h


def _registrar(provider: str, ok: bool, latencia: float | None, kind: str | None) -> None:
    if not ok and kind not in _CUENTAN:
        return
    with _cerrojo_salud:
        _salud_cargar()
        _salud.setdefault(provider, deque(maxlen=config.VENTANA_SALUD)).append(
            {
                "t": _reloj(),
                "ok": ok,
                "s": round(latencia, 3) if latencia is not None else None,
                "k": None if ok else kind,
            }
        )
        try:
            config._escribir_salud({p: list(d) for p, d in _salud.items() if d})
        except Exception as e:  # la salud es un extra: nunca debe romper una respuesta
            log.warning("No se pudo guardar la salud (%s).", type(e).__name__)


def _resumen_salud(provider: str) -> dict[str, Any]:
    with _cerrojo_salud:
        _salud_cargar()
        entradas = list(_salud.get(provider, ()))
    ok_recientes = sum(1 for e in entradas if e["ok"])
    seguidos = 0
    for e in reversed(entradas):
        if e["ok"]:
            break
        seguidos += 1
    lat = [e["s"] for e in entradas if e["ok"] and e["s"] is not None]
    hasta = None
    if seguidos >= FALLOS_PARA_ENFRIAR:
        limite = entradas[-1]["t"] + ENFRIAMIENTO_S
        if limite > _reloj():
            hasta = limite
    return {
        "ok_recientes": ok_recientes,
        "fallos_seguidos": seguidos,
        "latencia_mediana_s": round(statistics.median(lat), 2) if lat else None,
        "en_enfriamiento_hasta": hasta,
        "total_recientes": len(entradas),
        "ultimo_fallo": next((e["k"] for e in reversed(entradas) if not e["ok"]), None)
        if seguidos
        else None,
    }


def _punto(provider: str, configurado: bool, salud: dict[str, Any]) -> str:
    if not configurado:
        return "gris"
    if salud["en_enfriamiento_hasta"]:
        return "rojo"
    if salud["fallos_seguidos"]:
        return "ambar"
    return "verde" if salud["ok_recientes"] else "gris"


def olvidar(provider: str) -> None:
    """Borra de memoria y de config.json la salud y los modelos de un proveedor quitado."""
    with _cerrojo_salud:
        _salud_cargar()
        _salud.pop(provider, None)
        with contextlib.suppress(Exception):
            config._escribir_salud({p: list(d) for p, d in _salud.items() if d})
    _cache_modelos.pop(provider, None)


def reiniciar() -> None:
    """Olvida salud y modelos en memoria (la salud vuelve a leerse de config.json)."""
    global _salud_home
    with _cerrojo_salud:
        _salud_home = None
        _salud.clear()
    _cache_modelos.clear()


# --- lectura del stream -------------------------------------------------------------------


class _FiltroPensamiento:
    """Quita un bloque <think>...</think> al inicio de la respuesta, aunque llegue partido."""

    ABRE, CIERRA = "<think>", "</think>"

    def __init__(self) -> None:
        self.estado = "inicio"
        self.buf = ""
        self.recortar = False

    def alimentar(self, texto: str) -> str:
        if self.estado == "fuera":
            return self._salida(texto)
        self.buf += texto
        if self.estado == "inicio":
            s = self.buf.lstrip()
            if not s or (len(s) < len(self.ABRE) and self.ABRE.startswith(s)):
                return ""
            if not s.startswith(self.ABRE):
                self.estado, salida, self.buf = "fuera", self.buf, ""
                return salida
            self.estado, self.buf = "dentro", s[len(self.ABRE) :]
        i = self.buf.find(self.CIERRA)
        if i < 0:
            self.buf = self.buf[-(len(self.CIERRA) - 1) :]
            return ""
        resto = self.buf[i + len(self.CIERRA) :]
        self.estado, self.buf, self.recortar = "fuera", "", True
        return self._salida(resto)

    def _salida(self, texto: str) -> str:
        if self.recortar and texto:
            texto = texto.lstrip("\r\n")
            self.recortar = not texto
        return texto

    def terminar(self) -> str:
        pendiente = self.buf if self.estado == "inicio" else ""
        self.buf = ""
        return pendiente


def _texto_de_contenido(contenido: Any) -> str:
    """El texto visible de un delta. Mistral puede mandar una lista con partes de razonamiento."""
    if isinstance(contenido, str):
        return contenido
    if isinstance(contenido, list):
        partes = []
        for p in contenido:
            if isinstance(p, str):
                partes.append(p)
            elif (
                isinstance(p, dict)
                and p.get("type") in (None, "text")
                and isinstance(p.get("text"), str)
            ):
                partes.append(p["text"])
        return "".join(partes)
    return ""


@dataclass
class _Llamadas:
    """Junta los fragmentos de tool_calls y entrega las llamadas completas al final."""

    slots: list[dict[str, Any]] = field(default_factory=list)
    por_indice: dict[int, dict[str, Any]] = field(default_factory=dict)

    def alimentar(self, fragmentos: Any) -> None:
        if not isinstance(fragmentos, list):
            return
        for frag in fragmentos:
            if not isinstance(frag, dict):
                continue
            idx = frag.get("index")
            fid = frag.get("id") or None
            fn = frag.get("function") if isinstance(frag.get("function"), dict) else {}
            slot = None
            if isinstance(idx, int):
                slot = self.por_indice.get(idx)
                # Gemini repite el índice 0 con un id distinto para cada llamada.
                if slot and fid and slot["id"] and fid != slot["id"]:
                    slot = None
            elif fid:
                slot = next((s for s in self.slots if s["id"] == fid), None)
            elif self.slots:
                slot = self.slots[-1]
            if slot is None:
                slot = {"id": None, "nombre": "", "args": ""}
                self.slots.append(slot)
                if isinstance(idx, int):
                    self.por_indice[idx] = slot
            if fid and not slot["id"]:
                slot["id"] = fid
            # Gemini 3 firma cada llamada (extra_content.google.thought_signature) y exige que
            # se la devuelvan intacta en el turno siguiente; sin ella responde HTTP 400.
            extra = frag.get("extra_content")
            if isinstance(extra, dict) and extra:
                slot["extra"] = extra
            nombre = fn.get("name")
            if isinstance(nombre, str) and nombre and nombre != slot["nombre"]:
                slot["nombre"] += nombre
            args = fn.get("arguments")
            if isinstance(args, dict):
                args = json.dumps(args, ensure_ascii=False)
            if isinstance(args, str):
                slot["args"] += args

    def completas(self) -> list[dict[str, Any]]:
        salida = []
        for n, s in enumerate(self.slots):
            llamada: dict[str, Any] = {
                "id": s["id"] or f"call_{n}",
                "nombre": s["nombre"],
                "args": {},
            }
            crudo = s["args"].strip()
            if crudo:
                try:
                    args = json.loads(crudo)
                except ValueError:
                    args = None
                if isinstance(args, dict):
                    llamada["args"] = args
                else:
                    # El modelo mandó argumentos rotos: se avisa sin inventar nada.
                    llamada["args_invalidos"] = _limpiar(crudo, 500)
            if isinstance(s.get("extra"), dict):
                llamada["extra_content"] = s["extra"]
            salida.append(llamada)
        return salida


class _Lector:
    """Convierte los chunks SSE de una respuesta en eventos del contrato."""

    def __init__(self, prov: Proveedor, model: str, cola: asyncio.Queue) -> None:
        self.prov, self.model, self.cola = prov, model, cola
        self.filtro = _FiltroPensamiento()
        self.llamadas = _Llamadas()
        self.uso: tuple[int | None, int | None] | None = None
        self.razon: str | None = None
        self.emitido = False
        self.malos = 0

    def _poner(self, ev: dict[str, Any]) -> None:
        if ev["tipo"] in ("delta", "llamadas"):
            self.emitido = True
        self.cola.put_nowait(ev)

    def linea(self, linea: str) -> bool:
        """Procesa una línea. Devuelve True cuando llega [DONE]."""
        if not linea or linea[0] == ":":
            return False
        if linea.startswith(("event:", "id:", "retry:")):
            return False
        if linea.startswith("data:"):
            dato = linea[5:].lstrip(" ")
        elif linea[0] == "{":
            dato = linea  # algunos servidores mandan JSON suelto, sin el prefijo data:
        else:
            return False
        if dato.strip() == "[DONE]":
            return True
        try:
            chunk = json.loads(dato)
        except ValueError:
            self.malos += 1
            if self.malos > 5:
                raise _fabricar(
                    "server", self.prov, self.model, detalle="la respuesta no es un stream legible"
                ) from None
            return False
        self.chunk(chunk)
        return False

    def chunk(self, chunk: Any) -> None:
        if not isinstance(chunk, dict):
            return
        if chunk.get("error"):
            raise _error_en_stream(self.prov, self.model, chunk["error"])
        uso = chunk.get("usage") or (chunk.get("x_groq") or {}).get("usage")
        if isinstance(uso, dict):
            entrada, salida = uso.get("prompt_tokens"), uso.get("completion_tokens")
            self.uso = (
                entrada if isinstance(entrada, int) else None,
                salida if isinstance(salida, int) else None,
            )
        choices = chunk.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            return
        c0 = choices[0]
        delta = c0.get("delta") or c0.get("message") or {}
        if isinstance(delta, dict):
            # delta["reasoning"], ["reasoning_content"] y similares se ignoran a propósito:
            # el razonamiento del modelo no se mezcla con la respuesta.
            texto = _texto_de_contenido(delta.get("content"))
            if texto:
                visible = self.filtro.alimentar(texto)
                if visible:
                    self._poner({"tipo": "delta", "texto": visible})
            self.llamadas.alimentar(delta.get("tool_calls"))
        if c0.get("finish_reason"):
            self.razon = str(c0["finish_reason"]).lower()

    def terminar(self) -> None:
        resto = self.filtro.terminar()
        if resto:
            self._poner({"tipo": "delta", "texto": resto})
        llamadas = self.llamadas.completas()
        if llamadas:
            self._poner({"tipo": "llamadas", "llamadas": llamadas})
        if self.uso:
            self._poner({"tipo": "uso", "entrada": self.uso[0], "salida": self.uso[1]})
        razon = self.razon or "stop"
        if llamadas and razon in ("stop", "end_turn"):
            razon = "tool_calls"
        self._poner({"tipo": "fin", "razon": razon})


async def _leer_limitado(resp: httpx.Response, limite: int) -> bytes:
    partes: list[bytes] = []
    total = 0
    async for p in resp.aiter_bytes():
        partes.append(p)
        total += len(p)
        if total > limite:
            break
    return b"".join(partes)[:limite]


async def _un_intento(
    client: httpx.AsyncClient,
    prov: Proveedor,
    model: str,
    base: str,
    headers: dict[str, str],
    cuerpo: dict[str, Any],
    lector: _Lector,
    tiempos: httpx.Timeout,
) -> None:
    async with client.stream(
        "POST", f"{base}/chat/completions", json=cuerpo, headers=headers
    ) as resp:
        if resp.status_code >= 400:
            crudo = await _leer_limitado(resp, MAX_CUERPO_ERROR)
            raise _error_http(prov, model, resp.status_code, crudo, resp.headers)
        tipo = resp.headers.get("content-type", "").lower()
        if "json" in tipo and "event-stream" not in tipo:
            # El proveedor ignoró stream=true y mandó la respuesta entera.
            crudo = await _leer_limitado(resp, MAX_CUERPO_JSON)
            try:
                lector.chunk(json.loads(crudo))
            except ValueError:
                raise _fabricar(
                    "server", prov, model, detalle="la respuesta no es JSON válido"
                ) from None
            lector.terminar()
            return
        decodificador = codecs.getincrementaldecoder("utf-8")(errors="replace")
        buf = ""
        hecho = False
        async for pedazo in resp.aiter_bytes():
            buf += decodificador.decode(pedazo)
            while (i := buf.find("\n")) >= 0:
                linea, buf = buf[:i].rstrip("\r"), buf[i + 1 :]
                if lector.linea(linea):
                    hecho = True
                    break
            if hecho:
                break
            if len(buf) > MAX_LINEA:
                raise _fabricar(
                    "server", prov, model, detalle="una línea del stream es demasiado larga"
                )
        if not hecho:
            buf += decodificador.decode(b"", final=True)
            if buf.strip():
                hecho = lector.linea(buf.rstrip("\r"))
        if not hecho and lector.razon is None:
            # El stream terminó sin [DONE] ni razón de fin: la respuesta quedó cortada.
            if lector.emitido:
                raise _fabricar("network", prov, model, corte=True)
            if not lector.llamadas.slots:
                raise _fabricar(
                    "server", prov, model, detalle="el servidor cerró la conexión sin responder"
                )
            raise _fabricar("network", prov, model, corte=True)
        lector.terminar()


# Valor que Google documenta para llamadas de herramienta que no vienen de Gemini (por ejemplo,
# cuando el salto automático llega a Gemini a mitad de un turno de agente).
_FIRMA_NEUTRA = {"google": {"thought_signature": "skip_thought_signature_validator"}}


def _mensajes_para(prov: Proveedor, messages: list[dict]) -> list[dict]:
    """Ajusta las llamadas de herramienta del historial al proveedor que las va a recibir.

    Gemini exige la firma de pensamiento en cada llamada: se conserva la real y, si falta, se
    pone la neutra. Los demás proveedores no conocen el campo y se les quita.
    """
    es_gemini = prov.id == "gemini"
    salida: list[dict] = []
    for m in messages:
        calls = m.get("tool_calls") if isinstance(m, dict) else None
        if not isinstance(calls, list) or not calls:
            salida.append(m)
            continue
        nuevas = []
        for c in calls:
            if not isinstance(c, dict):
                nuevas.append(c)
                continue
            c2 = {k: v for k, v in c.items() if k != "extra_content"}
            if es_gemini:
                extra = c.get("extra_content")
                c2["extra_content"] = extra if isinstance(extra, dict) and extra else _FIRMA_NEUTRA
            nuevas.append(c2)
        salida.append({**m, "tool_calls": nuevas})
    return salida


def _cuerpo(
    prov: Proveedor, model: str, messages: list[dict], tools: list[dict] | None, temperature: float
) -> tuple[dict[str, Any], dict[str, Any]]:
    cuerpo: dict[str, Any] = {
        "model": model,
        "messages": _mensajes_para(prov, messages),
        "stream": True,
        "temperature": temperature,
    }
    if tools:
        cuerpo["tools"] = tools
    # Parámetros opcionales: si el proveedor los rechaza se reintenta sin ellos.
    opcionales: dict[str, Any] = {}
    # Verificado el 2026-10-07 en https://console.groq.com/docs/reasoning: gpt-oss acepta
    # include_reasoning (true/false) y no acepta reasoning_format.
    if prov.id == "groq" and model.startswith("openai/gpt-oss"):
        opcionales["include_reasoning"] = False
    # Verificado en https://docs.ollama.com/openai: stream_options.include_usage está soportado.
    if prov.usage_en_stream:
        opcionales["stream_options"] = {"include_usage": True}
    cuerpo.update(opcionales)
    return cuerpo, opcionales


async def _productor(
    prov: Proveedor,
    model: str,
    base: str,
    headers: dict[str, str],
    messages: list[dict],
    tools: list[dict] | None,
    temperature: float,
    timeout: float,
    reintentos: int,
    cola: asyncio.Queue,
) -> None:
    """Hace la petición en su propia tarea y deja los eventos en la cola."""
    tiempos = _timeouts(prov, timeout, base)
    cuerpo, opcionales = _cuerpo(prov, model, messages, tools, temperature)
    lector = _Lector(prov, model, cola)
    try:
        async with httpx.AsyncClient(
            timeout=tiempos, trust_env=not _es_loopback(base), follow_redirects=False
        ) as client:
            intento = 0
            while True:
                try:
                    await _un_intento(client, prov, model, base, headers, cuerpo, lector, tiempos)
                    break
                except ErrorProveedor as e:
                    sobrantes = [k for k in opcionales if k in (e.detalle or "")]
                    if e.kind == "bad_request" and sobrantes and not lector.emitido:
                        for k in sobrantes:
                            cuerpo.pop(k, None)
                            opcionales.pop(k, None)
                        continue
                    espera = _espera_reintento(e, intento, reintentos, lector.emitido)
                    if espera is None:
                        raise
                    intento += 1
                    log.info("%s: %s, reintento %d en %.1f s.", prov.id, e.kind, intento, espera)
                    await _dormir(espera)
                    lector = _Lector(prov, model, cola)
                except httpx.HTTPError as e:
                    raise _error_httpx(
                        e, prov, model, base, tiempos, a_mitad=lector.emitido
                    ) from None
    except ErrorProveedor as e:
        cola.put_nowait(e)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.warning("%s: error inesperado %s", prov.id, type(e).__name__)
        cola.put_nowait(
            _fabricar(
                "server",
                prov,
                model,
                detalle=f"error interno al leer la respuesta ({type(e).__name__})",
            )
        )
    else:
        cola.put_nowait(_FIN)


def _espera_reintento(e: ErrorProveedor, intento: int, maximo: int, emitido: bool) -> float | None:
    """Cuánto esperar antes de reintentar, o None si no corresponde reintentar."""
    if emitido or intento >= maximo or e.kind not in ("rate_limit", "server") or e.status is None:
        return None
    if e.espera_s is not None:
        if e.espera_s > TOPE_ESPERA_S:
            return None  # un tope diario no se arregla esperando un minuto: mejor saltar
        base = max(e.espera_s, 0.5)
    else:
        base = min(2.0**intento, TOPE_ESPERA_S)
    return min(base + _azar() * 0.25 * base + _azar() * 0.5, TOPE_ESPERA_S)


async def _sacar(cola: asyncio.Queue, cancelar: asyncio.Event | None) -> Any:
    if cancelar is None:
        return await cola.get()
    if cancelar.is_set():
        raise _cancelado()
    obtener = asyncio.ensure_future(cola.get())
    espera = asyncio.ensure_future(cancelar.wait())
    try:
        await asyncio.wait({obtener, espera}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in (obtener, espera):
            if not t.done():
                t.cancel()
    if cancelar.is_set():
        raise _cancelado()
    return obtener.result()


# --- API pública: stream_chat y stream_con_salto ------------------------------------------


async def stream_chat(
    provider: str,
    model: str,
    messages: list[dict],
    *,
    tools: list[dict] | None = None,
    temperature: float = 0.3,
    timeout: float = 60.0,
    cancelar: asyncio.Event | None = None,
    reintentos: int = REINTENTOS_DEFECTO,
) -> AsyncIterator[dict]:
    """Respuesta en stream de un modelo.

    Eventos: delta, llamadas (completas), uso y fin. Lanza ErrorProveedor; si ya salió texto,
    el error trae `texto_parcial`. `timeout` es la espera entre bytes (se sube a 120 s en
    openrouter y nvidia, y a 180 s en ollama). `reintentos` solo cuenta antes del primer delta.
    """
    prov = _prov(provider)
    if cancelar is not None and cancelar.is_set():
        raise _cancelado(provider)
    base, headers = _credenciales(prov)
    t0 = time.perf_counter()
    cola: asyncio.Queue = asyncio.Queue()
    tarea = asyncio.create_task(
        _productor(
            prov, model, base, headers, messages, tools, temperature, timeout, reintentos, cola
        )
    )
    texto = ""
    primero: float | None = None
    registrado = False
    try:
        while True:
            item = await _sacar(cola, cancelar)
            if item is _FIN:
                return
            if isinstance(item, ErrorProveedor):
                raise item
            if primero is None and item["tipo"] in ("delta", "llamadas"):
                primero = time.perf_counter() - t0
            if item["tipo"] == "delta":
                texto += item["texto"]
            elif item["tipo"] == "fin":
                _registrar(
                    provider,
                    True,
                    primero if primero is not None else time.perf_counter() - t0,
                    None,
                )
                registrado = True
            yield item
    except ErrorProveedor as e:
        e.texto_parcial = texto
        e.provider = e.provider or provider
        if e.kind != "cancelado":
            _registrar(provider, False, None, e.kind)
            registrado = True
        raise
    finally:
        tarea.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await tarea
        if not registrado and primero is not None:
            _registrar(provider, True, primero, None)


def _par(par: Any) -> tuple[str, str]:
    if not (
        isinstance(par, tuple | list) and len(par) == 2 and all(isinstance(x, str) for x in par)
    ):
        raise _error_config(
            "",
            "La cadena de modelos tiene un elemento mal formado.",
            f"Cada elemento debe ser (proveedor, modelo) y llegó {par!r}.",
            "Revisa la prioridad en Ajustes o el selector de modelos.",
        )
    return par[0], par[1]


_FALLOS_DE_PROVEEDOR = frozenset({"auth", "url", "config", "network"})


def _con_respaldos(pares: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Tras cada modelo, los modelos de respaldo de su proveedor (sin repetir ninguno)."""
    resultado: list[tuple[str, str]] = []
    pedidos = set(pares)
    for par in pares:
        if par not in resultado:
            resultado.append(par)
        prov = PROVEEDORES.get(par[0])
        if prov is None:
            continue
        for extra in prov.modelos_respaldo:
            nuevo = (par[0], extra)
            if nuevo not in resultado and nuevo not in pedidos:
                resultado.append(nuevo)
    return resultado


async def stream_con_salto(
    cadena: list[tuple[str, str]],
    messages: list[dict],
    *,
    tools: list[dict] | None = None,
    temperature: float = 0.3,
    timeout: float = 60.0,
    cancelar: asyncio.Event | None = None,
    salto: bool = True,
) -> AsyncIterator[dict]:
    """Como stream_chat, pero pasa al siguiente modelo si el actual falla antes del primer delta.

    Con salto=False usa solo cadena[0]. Todos menos el último candidato se prueban sin esperas
    de reintento: si uno se cae o limita, se salta de inmediato. Si falla con texto ya emitido,
    lanza el error con `texto_parcial`; nunca cambia de modelo a mitad de una respuesta.
    """
    pares = [_par(p) for p in cadena]
    if salto:
        pares = _con_respaldos(pares)
    if not pares:
        raise _error_config(
            "",
            "No hay ningún modelo con quien hablar.",
            "La cadena de modelos llegó vacía: no hay claves guardadas ni Ollama disponible.",
            "Pega una clave gratuita en Ajustes > Claves o abre Ollama.",
        )
    candidatos = pares if salto else pares[:1]
    intentos: list[dict[str, Any]] = []
    caidos: set[str] = set()  # proveedores con clave, red o URL mala: sus respaldos no sirven
    for i, (prov, model) in enumerate(candidatos):
        ultimo = i == len(candidatos) - 1
        if prov in caidos and not ultimo:
            continue
        emitido = False
        try:
            async for ev in stream_chat(
                prov,
                model,
                messages,
                tools=tools,
                temperature=temperature,
                timeout=timeout,
                cancelar=cancelar,
                reintentos=REINTENTOS_DEFECTO if ultimo else 0,
            ):
                if ev["tipo"] in ("delta", "llamadas"):
                    emitido = True
                yield ev
            return
        except ErrorProveedor as e:
            if e.kind == "cancelado" or emitido:
                raise
            intentos.append({"proveedor": prov, "modelo": model, **e.a_dict()})
            if e.kind in _FALLOS_DE_PROVEEDOR:
                caidos.add(prov)
            if ultimo:
                if len(intentos) == 1:
                    raise
                resumen = "; ".join(
                    f"{x['proveedor']}/{x['modelo']} ({x['kind']})" for x in intentos
                )
                agotado = ErrorProveedor(
                    e.kind,
                    "Ningún modelo de la cadena respondió.",
                    f"Se probaron {len(intentos)}: {resumen}.",
                    e.como,
                    provider=e.provider,
                    status=e.status,
                    reintentable=any(x["reintentable"] for x in intentos),
                    espera_s=e.espera_s,
                )
                agotado.intentos = intentos
                raise agotado from None
            siguientes = [c for c in candidatos[i + 1 :] if c[0] not in caidos]
            sig_prov, sig_model = (siguientes or candidatos[i + 1 :])[0]
            motivo = f"{e.que} {e.por_que} {e.como}"
            yield {
                "tipo": "salto",
                "de": f"{prov}/{model}",
                "a": f"{sig_prov}/{sig_model}",
                "motivo": motivo if len(motivo) <= 400 else motivo[:399] + "…",
            }


# --- probar y listar modelos --------------------------------------------------------------


async def _probar_uno(provider: str, modelo: str) -> tuple[str, str | None]:
    """Una llamada mínima a un modelo. Devuelve (texto, razón de fin) o lanza ErrorProveedor."""
    texto = ""
    razon = None
    async with contextlib.aclosing(
        stream_chat(
            provider,
            modelo,
            [{"role": "user", "content": "Responde solo: ok"}],
            temperature=0.0,
            timeout=45.0,
            reintentos=0,
        )
    ) as flujo:
        async for ev in flujo:
            if ev["tipo"] == "delta":
                texto += ev["texto"]
                break
            if ev["tipo"] == "llamadas":
                break
            if ev["tipo"] == "fin":
                razon = ev["razon"]
    return texto, razon


async def probar(provider: str, model: str | None = None) -> dict[str, Any]:
    """Una llamada mínima. Devuelve {"provider","ok","segundos","detalle"} más "kind" y "error".

    Sin `model`, si el modelo elegido falla por límite, caída o retiro, prueba los respaldos del
    proveedor y avisa cuál respondió: el proveedor está sano si alguno de sus modelos responde.
    """
    t0 = time.perf_counter()
    primer_error: ErrorProveedor | None = None
    try:
        prov = _prov(provider)
        principal = model or config.modelo_elegido(provider)
        modelos = [principal]
        if model is None:
            modelos += [m for m in prov.modelos_respaldo if m != principal]
        for n, modelo in enumerate(modelos):
            try:
                texto, razon = await _probar_uno(provider, modelo)
            except ErrorProveedor as e:
                primer_error = primer_error or e
                if n == len(modelos) - 1 or e.kind in _FALLOS_DE_PROVEEDOR or e.kind == "cancelado":
                    raise primer_error from None
                continue
            detalle = (
                f"{prov.nombre} respondió: {_limpiar(texto, 40)}"
                if texto
                else f"{prov.nombre} respondió sin texto (fin: {razon or 'llamada'})."
            )
            if n > 0 and primer_error is not None:
                detalle += (
                    f" El modelo elegido ({principal}) falló ({primer_error.kind}); "
                    f"respondió el de respaldo {modelo}."
                )
            return {
                "provider": provider,
                "ok": True,
                "segundos": round(time.perf_counter() - t0, 2),
                "detalle": detalle,
                "kind": None,
                "error": None,
            }
        raise primer_error  # pragma: no cover - el bucle siempre devuelve o lanza antes
    except ErrorProveedor as e:
        return {
            "provider": provider,
            "ok": False,
            "segundos": round(time.perf_counter() - t0, 2),
            "detalle": f"{e.que} {e.por_que} {e.como}",
            "kind": e.kind,
            "error": e.a_dict(),
        }


_cache_modelos: dict[str, tuple[float, list[str], str]] = {}
# Modelos que no sirven para chatear. Es una heurística: oculta, no bloquea.
_RE_NO_CHAT = re.compile(
    r"whisper|tts|embed|moderation|guard|transcri|rerank|dall-e|imagen|veo-|speech|ocr",
    re.IGNORECASE,
)


def _sugeridos(provider: str) -> list[str]:
    elegido = config.modelo_elegido(provider)
    return list(dict.fromkeys([elegido, *PROVEEDORES[provider].modelos_sugeridos]))


def _extraer_ids(datos: Any) -> list[str]:
    if isinstance(datos, dict):
        datos = datos.get("data") or datos.get("models") or []
    ids = []
    if isinstance(datos, list):
        for m in datos:
            ident = (
                m
                if isinstance(m, str)
                else (m.get("id") or m.get("name"))
                if isinstance(m, dict)
                else None
            )
            if isinstance(ident, str) and ident and len(ident) < 200:
                ids.append(ident)
    return ids


async def listar_modelos_con_origen(provider: str) -> tuple[list[str], str]:
    """Modelos del proveedor y su origen: "vivo" (GET /models) o "sugerido" (lista de partida)."""
    prov = _prov(provider)
    ahora = _reloj()
    c = _cache_modelos.get(provider)
    if c and ahora - c[0] < (TTL_MODELOS_S if c[2] == "vivo" else TTL_MODELOS_FALLO_S):
        return list(c[1]), c[2]
    sugeridos = _sugeridos(provider)
    try:
        base, headers = _credenciales(prov)
    except ErrorProveedor:
        return sugeridos, "sugerido"
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(10.0, connect=5.0), trust_env=not _es_loopback(base)
        ) as client:
            resp = await client.get(
                f"{base}/models", headers={**headers, "Accept": "application/json"}
            )
        if resp.status_code != 200:
            raise ValueError(f"HTTP {resp.status_code}")
        ids = [
            i.removeprefix("models/") if provider == "gemini" else i
            for i in _extraer_ids(resp.json())
        ]
        ids = [i for i in dict.fromkeys(ids) if not _RE_NO_CHAT.search(i)]
        if provider == "openrouter":
            ids = [i for i in ids if i.endswith(":free")]  # Plan B solo ofrece gratuitos
        if not ids:
            raise ValueError("lista vacía")
        ids = sorted(ids)[:300]
        if prov.modelo in ids:
            ids.insert(0, ids.pop(ids.index(prov.modelo)))
        resultado = (ahora, ids, "vivo")
    except Exception as e:  # fallo silencioso a la lista de partida, como pide el spec
        log.info("%s: no se pudo listar modelos (%s).", provider, type(e).__name__)
        resultado = (ahora, sugeridos, "sugerido")
    _cache_modelos[provider] = resultado
    return list(resultado[1]), resultado[2]


async def detectar_modelos(base: str, clave: str | None) -> list[str]:
    """GET {base}/models sin registrar nada, para «Detectar modelos» antes de guardar una IA propia.

    `base` ya pasó por propios.validar_base. La clave solo viaja a esa dirección, nunca se guarda.
    """
    host = _host(base)
    cabeceras = {"Accept": "application/json", "User-Agent": f"planb/{__version__}"}
    if clave:
        cabeceras["Authorization"] = f"Bearer {clave}"
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(10.0, connect=5.0),
            trust_env=not _es_loopback(base),
            follow_redirects=False,
        ) as client:
            resp = await client.get(f"{base}/models", headers=cabeceras)
    except httpx.TimeoutException:
        raise ErrorProveedor(
            "timeout",
            f"{host} no respondió a tiempo.",
            "El servidor tarda más de 10 s o no está encendido.",
            "Comprueba que el servidor está corriendo y repite, o escribe el modelo a mano.",
        ) from None
    except httpx.HTTPError:
        raise ErrorProveedor(
            "network",
            f"No se pudo conectar con {host}.",
            "La dirección no responde, el servidor está apagado o la red lo bloquea.",
            "Revisa la dirección y que el servidor esté encendido, o escribe el modelo a mano.",
        ) from None
    if resp.status_code in (401, 403):
        raise ErrorProveedor(
            "auth",
            f"{host} no aceptó la clave (HTTP {resp.status_code}).",
            "La clave falta, está mal copiada o no tiene permiso para listar modelos.",
            "Pega la clave correcta arriba y repite, o escribe el modelo a mano.",
        )
    if resp.status_code != 200:
        raise ErrorProveedor(
            "url",
            f"{host} no devolvió la lista de modelos (HTTP {resp.status_code}).",
            "La dirección no termina donde debería (casi siempre /v1) o el servidor no ofrece /models.",
            "Revisa la dirección o escribe el modelo a mano.",
        )
    try:
        ids = _extraer_ids(resp.json())
    except ValueError:
        ids = []
    ids = sorted(i for i in dict.fromkeys(ids) if not _RE_NO_CHAT.search(i))[:300]
    if not ids:
        raise ErrorProveedor(
            "url",
            f"{host} respondió, pero sin ningún modelo de chat.",
            "La lista vino vacía o con otro formato que el de OpenAI.",
            "Escribe el nombre del modelo a mano.",
        )
    return ids


async def listar_modelos(provider: str) -> list[str]:
    return (await listar_modelos_con_origen(provider))[0]


# --- estado, cadena y claves --------------------------------------------------------------


def estado_proveedores() -> list[dict[str, Any]]:
    """Una ficha por proveedor para el selector y el panel de salud. Nunca incluye claves."""
    cfg = config.cargar_config()
    fichas = []
    for pid in cfg["prioridad"]:
        p = PROVEEDORES[pid]
        configurado = config.configurada(pid)
        salud = _resumen_salud(pid)
        fichas.append(
            {
                "id": p.id,
                "nombre": p.nombre,
                "configurado": configurado,
                "local": p.local,
                "modelo": cfg["modelos"].get(pid) or p.modelo,
                "modelos_sugeridos": list(p.modelos_sugeridos),
                "tools": p.tools,
                "propio": p.propio,
                "nota_datos": p.nota_datos,
                "salud": salud,
                "host": _host(_base_cruda(p)),
                "datos_url": p.datos_url,
                "datos_revisado": p.datos_revisado,
                "limites": p.limites,
                "faltan": config.variables_faltantes(pid),
                "variables": list(p.variables),
                "clave_origen": config.origen_clave(pid),
                "punto": _punto(pid, configurado, salud),
            }
        )
    return fichas


def cadena_por_defecto(sensible: bool = False) -> list[tuple[str, str]]:
    """La cadena de salto: prioridad del usuario, con los proveedores enfriados al final.

    Solo entran los configurados. Con sensible=True, solo los locales.
    """
    cfg = config.cargar_config()
    elegido = cfg["modelos"]
    if sensible:
        return [
            (p, elegido.get(p) or PROVEEDORES[p].modelo)
            for p in cfg["prioridad"]
            if PROVEEDORES[p].local
        ]
    sanos, enfriados = [], []
    for pid in cfg["prioridad"]:
        if not config.configurada(pid):
            continue
        par = (pid, elegido.get(pid) or PROVEEDORES[pid].modelo)
        (enfriados if _resumen_salud(pid)["en_enfriamiento_hasta"] else sanos).append(par)
    return sanos + enfriados


def guardar_clave(provider: str, valor: str, *, variable: str | None = None) -> None:
    """Guarda la clave en PLANB_HOME/.env. Solo escritura.

    `variable` sirve para el ID de cuenta de Cloudflare (CLOUDFLARE_ACCOUNT_ID).
    """
    prov = _prov(provider)
    var = variable or prov.variable_clave
    if var is None or var not in prov.variables:
        raise _error_config(
            provider,
            f"{prov.nombre} no usa esa variable.",
            "Ollama corre en tu PC y no lleva clave."
            if prov.local
            else f"Las variables de {prov.nombre} son: {', '.join(prov.variables)}.",
            "Elige otro proveedor o una de esas variables.",
        )
    try:
        config.guardar_variable(var, valor)
    except ErrorConfig as e:
        raise _error_config(provider, e.que, e.por_que, e.como) from None
    _cache_modelos.pop(provider, None)


def borrar_clave(provider: str, *, variable: str | None = None) -> None:
    prov = _prov(provider)
    var = variable or prov.variable_clave
    if var is None or var not in prov.variables:
        raise _error_config(
            provider,
            f"{prov.nombre} no usa esa variable.",
            f"Las variables de {prov.nombre} son: {', '.join(prov.variables) or 'ninguna'}.",
            "Elige otro proveedor o una de esas variables.",
        )
    try:
        config.borrar_variable(var)
    except ErrorConfig as e:
        raise _error_config(provider, e.que, e.por_que, e.como) from None
    _cache_modelos.pop(provider, None)
