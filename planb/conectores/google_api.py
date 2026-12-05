"""Capa de red y OAuth del conector de Google: tokens, refresco, reintentos y errores.

Nada de lo que hay aquí conoce las herramientas. Reglas que cumple:
- Los tokens viven solo en `ctx.almacen`. No se guardan en atributos, no se registran y no entran
  en ningún mensaje de error (todo texto que viene de Google pasa por `depurar`).
- Solo se habla con los hosts fijos de este módulo y no se siguen redirecciones: el token de
  acceso nunca viaja a una dirección que haya dicho Google en una respuesta.
- Un solo refresco a la vez (bloqueo por bucle de eventos); `invalid_grant` marca "reconectar".
- Reintentos con retroceso para 429, 5xx y errores de red, respetando Retry-After. Las
  operaciones que no se pueden repetir sin riesgo (enviar un correo, crear un evento) solo se
  repiten si Google dijo que no las procesó (429 y límites de cuota) o si no hubo conexión.
- Cuerpos de respuesta con tope de bytes y un tiempo máximo por llamada.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import random
import re
import secrets
import time
import weakref
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import quote, urlencode

import httpx

from .base import Contexto, ErrorConector

log = logging.getLogger("planb.conectores.google")

ID = "google"


class _SinDireccionesDeGoogle(logging.Filter):
    """httpx registra en INFO cada petición con su URL completa, parámetros incluidos. Para
    Google eso filtraría al registro la búsqueda de Gmail y los identificadores de archivos:
    este filtro descarta solo esas líneas y deja pasar el resto de lo que registre httpx."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            m = record.getMessage()
        except Exception:
            return True
        return "googleapis.com" not in m and "accounts.google.com" not in m


def _silenciar_urls_de_httpx() -> None:
    for nombre in ("httpx", "httpcore"):
        lg = logging.getLogger(nombre)
        if not any(isinstance(f, _SinDireccionesDeGoogle) for f in lg.filters):
            lg.addFilter(_SinDireccionesDeGoogle())


_silenciar_urls_de_httpx()

# --- direcciones fijas (verificadas en developers.google.com; ver docs/GUIA_GOOGLE.md) -----------
URL_AUTORIZAR = "https://accounts.google.com/o/oauth2/v2/auth"
URL_TOKEN = "https://oauth2.googleapis.com/token"
URL_REVOCAR = "https://oauth2.googleapis.com/revoke"
URL_USERINFO = "https://openidconnect.googleapis.com/v1/userinfo"
URL_GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
URL_CALENDAR = "https://www.googleapis.com/calendar/v3"
URL_DRIVE = "https://www.googleapis.com/drive/v3"
URL_DRIVE_SUBIDA = "https://www.googleapis.com/upload/drive/v3"
URL_SHEETS = "https://sheets.googleapis.com/v4/spreadsheets"
URL_PERMISOS_CUENTA = "https://myaccount.google.com/permissions"
RUTA_CALLBACK = "/api/conectores/google/callback"

# --- alcances (nombres exactos de developers.google.com/identity/protocols/oauth2/scopes) ------
_A = "https://www.googleapis.com/auth/"
S_GMAIL_LEER = _A + "gmail.readonly"
S_GMAIL_REDACTAR = _A + "gmail.compose"
S_CAL_EVENTOS = _A + "calendar.events"
S_CAL_LISTA = _A + "calendar.calendarlist.readonly"
S_DRIVE_LEER = _A + "drive.readonly"
S_DRIVE_ARCHIVO = _A + "drive.file"
S_SHEETS = _A + "spreadsheets"
ALCANCES_BASE = ("openid", "email")

# clave de API -> (nombre en la consola de Google Cloud, id del servicio para el enlace de activación)
APIS: dict[str, tuple[str, str]] = {
    "gmail": ("Gmail API", "gmail.googleapis.com"),
    "calendar": ("Google Calendar API", "calendar-json.googleapis.com"),
    "drive": ("Google Drive API", "drive.googleapis.com"),
    "sheets": ("Google Sheets API", "sheets.googleapis.com"),
}
_API_POR_HOST = {
    "gmail.googleapis.com": "gmail",
    "calendar-json.googleapis.com": "calendar",
    "drive.googleapis.com": "drive",
    "sheets.googleapis.com": "sheets",
}


def enlace_habilitar(api: str) -> str:
    return f"https://console.cloud.google.com/apis/enableflow;apiid={APIS[api][1]}"


# --- límites y relojes inyectables ---------------------------------------------------------------
TIEMPO_MAX_S = 60.0  # por llamada completa, reintentos incluidos
MAX_REINTENTOS = 3
MAX_ESPERA_S = 20.0  # si Google pide esperar más, no esperamos: avisamos
RETROCESO_BASE_S = 1.0
MARGEN_TOKEN_S = 120.0
MAX_JSON = 8 * 1024 * 1024
MAX_LLAMADAS = 60  # por ejecución de herramienta: freno a bucles
PENDIENTE_TTL_S = 600.0

_reloj = time.time
_dormir = asyncio.sleep
_azar = random.random

_BLOQUEOS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
    weakref.WeakKeyDictionary()
)


def _bloqueo() -> asyncio.Lock:
    bucle = asyncio.get_running_loop()
    b = _BLOQUEOS.get(bucle)
    if b is None:
        b = _BLOQUEOS[bucle] = asyncio.Lock()
    return b


# --- almacén -------------------------------------------------------------------------------------
def leer(ctx: Contexto, clave: str) -> str | None:
    return ctx.almacen.leer(ID, clave)


def guardar(ctx: Contexto, clave: str, valor: str) -> None:
    ctx.almacen.guardar(ID, clave, valor)


def borrar(ctx: Contexto, clave: str) -> None:
    ctx.almacen.borrar(ID, clave)


def alcances_concedidos(ctx: Contexto) -> set[str]:
    return set((leer(ctx, "alcances") or "").split())


# --- texto seguro --------------------------------------------------------------------------------
_PATRON_TOKENS = re.compile(r"ya29\.[\w\-.]{10,}|1//[\w\-]{20,}|GOCSPX-[\w\-]{8,}")
_CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f​-‏‪-‮⁦-⁩﻿]+")
MASCARA = "[REDACTADO]"


def depurar(ctx: Contexto | None, texto: object, largo: int = 240) -> str:
    """Una línea corta sin caracteres de control ni secretos (los guardados y los que parecen uno)."""
    t = _CTRL.sub(" ", str(texto))
    t = _PATRON_TOKENS.sub(MASCARA, t)
    if ctx is not None:
        for clave in ("access_token", "refresh_token", "client_secret"):
            try:
                v = leer(ctx, clave)
            except Exception:
                v = None
            if v and len(v) >= 8:
                t = t.replace(v, MASCARA)
    t = re.sub(r"\s+", " ", t).strip()
    return t if len(t) <= largo else t[: largo - 1] + "…"


# --- PKCE ----------------------------------------------------------------------------------------
def generar_pkce() -> tuple[str, str]:
    """(code_verifier, code_challenge S256). El verifier tiene 86 caracteres (43 a 128 permitidos)."""
    verifier = secrets.token_urlsafe(64)
    desafio = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, desafio.rstrip(b"=").decode("ascii")


def url_autorizacion(
    client_id: str, redirect_uri: str, alcances: list[str], state: str, desafio: str
) -> str:
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": " ".join(alcances),
        "state": state,
        "code_challenge": desafio,
        "code_challenge_method": "S256",
        "access_type": "offline",
        "prompt": "consent",
    }
    return f"{URL_AUTORIZAR}?{urlencode(params, quote_via=quote)}"


# --- respuestas y errores --------------------------------------------------------------------------
@dataclass(slots=True)
class Respuesta:
    status: int
    cuerpo: bytes
    cabeceras: httpx.Headers
    truncado: bool = False

    def json(self) -> dict[str, Any]:
        try:
            v = json.loads(self.cuerpo)
        except (ValueError, UnicodeDecodeError):
            return {}
        return v if isinstance(v, dict) else {}

    def texto(self) -> str:
        return self.cuerpo.decode("utf-8", errors="replace")


@dataclass(slots=True)
class InfoError:
    status: int
    mensaje: str = ""
    razones: tuple[str, ...] = ()
    estado: str = ""
    servicio_api: str = ""
    oauth: str = ""


def info_error(resp: Respuesta) -> InfoError:
    cuerpo = resp.json()
    err = cuerpo.get("error")
    info = InfoError(resp.status)
    if isinstance(err, str):
        info.oauth = err
        info.mensaje = str(cuerpo.get("error_description") or "")
        return info
    if not isinstance(err, dict):
        return info
    info.mensaje = str(err.get("message") or "")
    info.estado = str(err.get("status") or "")
    razones: list[str] = []
    for e in err.get("errors") or []:
        if isinstance(e, dict) and e.get("reason"):
            razones.append(str(e["reason"]))
    for d in err.get("details") or []:
        if isinstance(d, dict):
            if d.get("reason"):
                razones.append(str(d["reason"]))
            meta = d.get("metadata")
            if isinstance(meta, dict) and meta.get("service"):
                info.servicio_api = str(meta["service"])
    info.razones = tuple(razones)
    return info


_RAZONES_CUOTA = frozenset(
    {
        "rateLimitExceeded",
        "userRateLimitExceeded",
        "dailyLimitExceeded",
        "quotaExceeded",
        "sharingRateLimitExceeded",
        "RATE_LIMIT_EXCEEDED",
        "RESOURCE_EXHAUSTED",
    }
)
_RAZONES_API_APAGADA = frozenset({"accessNotConfigured", "SERVICE_DISABLED"})
_RAZONES_ALCANCE = frozenset(
    {"insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT", "insufficientScopes"}
)


def _api_apagada(i: InfoError) -> bool:
    if any(r in _RAZONES_API_APAGADA for r in i.razones):
        return True
    m = i.mensaje.lower()
    return i.status == 403 and (
        "has not been used in project" in m or "api has not been enabled" in m
    )


def _alcance_insuficiente(i: InfoError) -> bool:
    if any(r in _RAZONES_ALCANCE for r in i.razones):
        return True
    return i.status == 403 and "insufficient authentication scopes" in i.mensaje.lower()


def es_limite_cuota(resp: Respuesta) -> bool:
    if resp.status == 429:
        return True
    if resp.status != 403:
        return False
    return any(r in _RAZONES_CUOTA for r in info_error(resp).razones)


def _segundos(s: float) -> str:
    return f"{s:.0f}" if s >= 10 or float(s).is_integer() else f"{s:.1f}"


def traducir_error(
    ctx: Contexto | None,
    resp: Respuesta,
    *,
    api: str,
    necesita: str = "",
    espera: float | None = None,
    ambiguo: bool = False,
) -> ErrorConector:
    """Convierte una respuesta de error de Google al formato de tres partes."""
    i = info_error(resp)
    nombre_api = APIS.get(api, (api, ""))[0]
    msg = depurar(ctx, i.mensaje)
    st = resp.status
    if _api_apagada(i):
        api_real = _API_POR_HOST.get(i.servicio_api, api)
        if api_real in APIS:
            return ErrorConector(
                f"La {APIS[api_real][0]} no está habilitada en tu proyecto de Google Cloud.",
                "Google exige activar cada API por separado en el proyecto donde creaste el "
                "cliente OAuth.",
                f"Actívala en {enlace_habilitar(api_real)} (elige el mismo proyecto), espera un "
                "par de minutos y reintenta.",
                estado_http=424,
            )
    if st == 403 and _alcance_insuficiente(i):
        que = f" «{necesita}»" if necesita else ""
        return ErrorConector(
            "Google rechazó la llamada por permisos insuficientes.",
            f"La conexión actual no incluye el permiso que pide esta herramienta{que}.",
            f"Reconecta Google en Conectores activando{que or ' ese servicio'} y deja marcadas "
            "todas las casillas en la pantalla de permisos de Google.",
            estado_http=403,
        )
    if es_limite_cuota(resp):
        cuando = (
            f"Google pide esperar {_segundos(espera)} s."
            if espera
            else "Se reintentó con pausas y siguió el límite."
        )
        return ErrorConector(
            f"Google limitó las llamadas de la {nombre_api} (cuota).",
            f"Se alcanzó el límite de peticiones por minuto o por día de tu proyecto. {cuando}",
            "Espera unos minutos y reintenta con menos resultados; las cuotas se ven en la "
            "consola de Google Cloud > APIs y servicios > Cuotas.",
            estado_http=429,
        )
    if st == 401:
        return ErrorConector(
            "Google rechazó la sesión guardada.",
            "El token de acceso venció o el permiso fue revocado.",
            "Reconecta Google en Conectores.",
            estado_http=401,
        )
    if st == 403:
        return ErrorConector(
            "Google no permite esta acción sobre ese elemento.",
            f"Dice: {msg or 'sin detalle'}.",
            "Revisa que la cuenta conectada tenga acceso (por ejemplo, permiso de edición) "
            "o usa otro elemento.",
            estado_http=403,
        )
    if st == 404:
        return ErrorConector(
            "Google no encontró lo que pediste.",
            "El identificador no existe o la cuenta conectada no tiene acceso.",
            "Cópialo de nuevo desde una búsqueda o revisa que sea de esta cuenta.",
            estado_http=404,
        )
    if st == 413:
        return ErrorConector(
            "Google rechazó los datos por ser demasiado grandes.",
            "Superan el tamaño máximo que acepta esa API.",
            "Envía menos contenido.",
            estado_http=413,
        )
    if st in (400, 409, 412, 422):
        return ErrorConector(
            "Google rechazó los datos enviados.",
            f"Dice: {msg or 'sin detalle'}.",
            "Corrige el dato que señala el mensaje y reintenta.",
            estado_http=400,
        )
    if st >= 500:
        extra = (
            " Como era un envío o una creación, no se repitió: revisa en Gmail o en el "
            "calendario si quedó hecho antes de reintentar."
            if ambiguo
            else ""
        )
        return ErrorConector(
            f"Google tuvo un fallo interno (HTTP {st}).",
            "Es un problema temporal del lado de Google; ya se reintentó con pausas.",
            f"Espera unos minutos y reintenta.{extra}",
            estado_http=502,
        )
    return ErrorConector(
        f"Google respondió con un error inesperado (HTTP {st}).",
        f"Dice: {msg or 'sin detalle'}.",
        "Reintenta; si se repite, vuelve a conectar Google.",
        estado_http=502,
    )


def _espera_retry_after(resp: Respuesta) -> float | None:
    v = resp.cabeceras.get("retry-after")
    if not v:
        return None
    v = v.strip()
    try:
        return max(0.0, float(v))
    except ValueError:
        pass
    try:
        fecha = parsedate_to_datetime(v)
        return max(0.0, fecha.timestamp() - _reloj())
    except (TypeError, ValueError, OverflowError):
        return None


def _espera_retroceso(intento: int) -> float:
    base = min(RETROCESO_BASE_S * (2**intento), 16.0)
    return base * (0.75 + 0.5 * _azar())


def codificar_ruta(valor: str) -> str:
    """Un segmento de ruta: se escapa todo, incluida la barra. «.» y «..» se rechazan porque el
    cliente HTTP los resolvería como directorios y cambiarían a qué endpoint se llama."""
    if not valor or re.fullmatch(r"\.+", valor):
        raise ErrorConector(
            "Un identificador no es válido.",
            "Está vacío o solo tiene puntos.",
            "Copia el identificador de nuevo desde una búsqueda.",
        )
    return quote(valor, safe="")


# --- sesión HTTP ---------------------------------------------------------------------------------
class Sesion:
    """Un cliente HTTP con autenticación y reintentos. Una por ejecución de herramienta."""

    def __init__(self, ctx: Contexto) -> None:
        self.ctx = ctx
        self._cliente: Any = None
        self._llamadas = 0

    def __repr__(self) -> str:
        return "Sesion(google)"

    async def __aenter__(self) -> Sesion:
        tiempos = httpx.Timeout(connect=10.0, read=30.0, write=30.0, pool=10.0)
        if self.ctx.http is not None:
            self._cliente = self.ctx.http(timeout=tiempos, follow_redirects=False)
        else:
            self._cliente = httpx.AsyncClient(timeout=tiempos, follow_redirects=False)
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._cliente is not None:
            await self._cliente.aclose()

    # -- una petición, con reintentos, sin interpretar el estado --------------------------------
    async def _una_vez(
        self,
        metodo: str,
        url: str,
        *,
        params: Any,
        json_: Any,
        formulario: dict[str, str] | None,
        contenido: bytes | None,
        cabeceras: dict[str, str],
        max_bytes: int,
        truncar: bool,
    ) -> Respuesta:
        self._llamadas += 1
        if self._llamadas > MAX_LLAMADAS:
            raise ErrorConector(
                "Se hicieron demasiadas llamadas a Google en una sola acción.",
                f"Se alcanzó el tope de {MAX_LLAMADAS} llamadas por herramienta.",
                "Pide menos resultados o divide la tarea.",
            )
        kw: dict[str, Any] = {"headers": cabeceras}
        if params is not None:
            kw["params"] = params
        if json_ is not None:
            kw["json"] = json_
        if formulario is not None:
            kw["data"] = formulario
        if contenido is not None:
            kw["content"] = contenido
        async with self._cliente.stream(metodo, url, **kw) as r:
            trozos: list[bytes] = []
            total = 0
            truncado = False
            async for t in r.aiter_bytes():
                total += len(t)
                if total > max_bytes:
                    if not truncar:
                        raise ErrorConector(
                            "La respuesta de Google es demasiado grande.",
                            f"Supera el tope de {max_bytes // 1024} KB que Plan B acepta.",
                            "Pide un rango o una búsqueda más acotada.",
                        )
                    trozos.append(t[: len(t) - (total - max_bytes)])
                    truncado = True
                    break
                trozos.append(t)
            return Respuesta(r.status_code, b"".join(trozos), r.headers, truncado)

    async def enviar(
        self,
        metodo: str,
        url: str,
        *,
        params: Any = None,
        json_: Any = None,
        formulario: dict[str, str] | None = None,
        contenido: bytes | None = None,
        cabeceras: dict[str, str] | None = None,
        token: str | None = None,
        idempotente: bool | None = None,
        max_bytes: int = MAX_JSON,
        truncar: bool = False,
    ) -> Respuesta:
        """Envía con reintentos. Devuelve la respuesta tal cual, sea cual sea su estado."""
        idem = metodo in ("GET", "HEAD", "PUT", "DELETE") if idempotente is None else idempotente
        cab = dict(cabeceras or {})
        if token:
            cab["Authorization"] = f"Bearer {token}"
        intento = 0
        while True:
            try:
                r = await self._una_vez(
                    metodo,
                    url,
                    params=params,
                    json_=json_,
                    formulario=formulario,
                    contenido=contenido,
                    cabeceras=cab,
                    max_bytes=max_bytes,
                    truncar=truncar,
                )
            except httpx.TransportError as e:
                seguro = idem or isinstance(e, httpx.ConnectError | httpx.ConnectTimeout)
                if seguro and intento < MAX_REINTENTOS:
                    await _dormir(_espera_retroceso(intento))
                    intento += 1
                    continue
                raise ErrorConector(
                    "No pude hablar con Google.",
                    f"Falló la conexión ({type(e).__name__}).",
                    "Revisa tu internet o el proxy y reintenta."
                    + ("" if seguro else " Si era un envío, revisa si quedó hecho antes."),
                ) from None
            reintentable = (
                es_limite_cuota(r) or (r.status in (500, 502, 503, 504) and idem)
            ) and intento < MAX_REINTENTOS
            if not reintentable:
                return r
            espera = _espera_retry_after(r)
            if espera is not None and espera > MAX_ESPERA_S:
                return r
            await _dormir(espera if espera is not None else _espera_retroceso(intento))
            intento += 1

    # -- con autenticación ----------------------------------------------------------------------
    async def pedir(
        self,
        metodo: str,
        url: str,
        *,
        api: str,
        necesita: str = "",
        params: Any = None,
        json_: Any = None,
        contenido: bytes | None = None,
        cabeceras: dict[str, str] | None = None,
        idempotente: bool | None = None,
        max_bytes: int = MAX_JSON,
        truncar: bool = False,
    ) -> Respuesta:
        """Llamada autenticada. Devuelve la respuesta 2xx o lanza ErrorConector traducido."""
        idem = metodo in ("GET", "HEAD", "PUT", "DELETE") if idempotente is None else idempotente
        try:
            async with asyncio.timeout(TIEMPO_MAX_S):
                token = await self.token()
                kw: dict[str, Any] = {
                    "params": params,
                    "json_": json_,
                    "contenido": contenido,
                    "cabeceras": cabeceras,
                    "idempotente": idempotente,
                    "max_bytes": max_bytes,
                    "truncar": truncar,
                }
                r = await self.enviar(metodo, url, token=token, **kw)
                if r.status == 401:
                    token = await self.token(forzar=True, rechazado=token)
                    r = await self.enviar(metodo, url, token=token, **kw)
        except TimeoutError:
            raise ErrorConector(
                "Google tardó demasiado en responder.",
                f"La llamada superó el máximo de {_segundos(TIEMPO_MAX_S)} s.",
                "Reintenta; si se repite, prueba con una consulta más pequeña.",
            ) from None
        log.debug("google %s %s -> %s", metodo, _etiqueta(url), r.status)
        if r.status >= 300:  # incluye redirecciones: no se siguen
            raise traducir_error(
                self.ctx,
                r,
                api=api,
                necesita=necesita,
                espera=_espera_retry_after(r),
                ambiguo=not idem,
            )
        return r

    # -- tokens ---------------------------------------------------------------------------------
    async def token(self, *, forzar: bool = False, rechazado: str | None = None) -> str:
        """Token de acceso vigente. Refresca con margen y un solo refresco simultáneo."""
        ctx = self.ctx
        if not leer(ctx, "refresh_token"):
            raise _no_conectado(ctx)
        if not forzar:
            t = _token_vigente(ctx)
            if t:
                return t
        async with _bloqueo():
            actual = leer(ctx, "access_token")
            # Otro refresco pudo terminar mientras esperábamos el bloqueo.
            if (
                actual
                and _token_vigente(ctx)
                and (not forzar or (rechazado is not None and actual != rechazado))
            ):
                return actual
            return await self._refrescar()

    async def _refrescar(self) -> str:
        ctx = self.ctx
        refresh = leer(ctx, "refresh_token")
        client_id = leer(ctx, "client_id")
        if not refresh or not client_id:
            raise _no_conectado(ctx)
        datos = {
            "client_id": client_id,
            "refresh_token": refresh,
            "grant_type": "refresh_token",
        }
        secreto = leer(ctx, "client_secret")
        if secreto:
            datos["client_secret"] = secreto
        r = await self.enviar("POST", URL_TOKEN, formulario=datos, idempotente=True)
        cuerpo = r.json()
        if r.status != 200 or not cuerpo.get("access_token"):
            raise self._error_token(r, "refresh")
        self._guardar_token(cuerpo)
        return str(cuerpo["access_token"])

    def _guardar_token(self, cuerpo: dict[str, Any]) -> None:
        ctx = self.ctx
        try:
            dur = float(cuerpo.get("expires_in") or 3600)
        except (TypeError, ValueError):
            dur = 3600.0
        guardar(ctx, "access_token", str(cuerpo["access_token"]))
        guardar(ctx, "expira", repr(_reloj() + dur))
        if cuerpo.get("refresh_token"):
            guardar(ctx, "refresh_token", str(cuerpo["refresh_token"]))
        if cuerpo.get("scope"):
            guardar(ctx, "alcances", str(cuerpo["scope"]))

    def _error_token(self, r: Respuesta, fase: str) -> ErrorConector:
        """Errores del endpoint de tokens. En el refresco, invalid_grant marca 'reconectar'."""
        ctx = self.ctx
        i = info_error(r)
        codigo = i.oauth or (i.razones[0] if i.razones else "")
        desc = depurar(ctx, i.mensaje)
        if fase == "refresh" and codigo == "invalid_grant":
            marcar_reconectar(ctx, "invalid_grant")
            return ErrorConector(
                "Google ya no acepta la conexión guardada.",
                "El permiso se revocó, el token no se usó en meses, cambiaste la contraseña de "
                "Google o el proyecto está en estado «Pruebas» (los tokens duran 7 días).",
                "Reconecta Google en Conectores. Para que no vuelva a caducar, publica el "
                "proyecto en «En producción» (docs/GUIA_GOOGLE.md).",
                estado_http=401,
            )
        if codigo == "invalid_grant":
            return ErrorConector(
                "Google rechazó el código de autorización.",
                "El código ya se usó, venció o el desafío PKCE no coincide.",
                "Pulsa Conectar otra vez y completa el proceso sin repetir la pestaña.",
            )
        if "client_secret" in desc.lower() and "missing" in desc.lower():
            return ErrorConector(
                "Google exige el secreto del cliente.",
                "Tu cliente OAuth lo requiere para canjear el código y no lo pegaste.",
                "Pega el client_secret (consola de Google > Clientes > tu cliente) y vuelve a "
                "Conectar.",
            )
        if codigo in ("invalid_client", "unauthorized_client"):
            return ErrorConector(
                "Google no reconoce el cliente OAuth.",
                f"El client_id o el secreto no coinciden con un cliente válido ({codigo}).",
                "Revisa que el cliente sea de tipo «Aplicación de escritorio» y vuelve a "
                "copiar client_id y client_secret completos.",
                estado_http=401,
            )
        if r.status >= 500 or r.status == 429:
            return ErrorConector(
                "Google no pudo emitir el token ahora.",
                f"Respondió HTTP {r.status}.",
                "Espera un momento y reintenta.",
                estado_http=502,
            )
        return ErrorConector(
            "Google rechazó la solicitud de token.",
            f"Dice: {codigo or 'sin código'}{': ' + desc if desc else ''}.",
            "Vuelve a Conectar; si se repite, revisa client_id y client_secret.",
        )


def _etiqueta(url: str) -> str:
    """Solo host y ruta: nada de parámetros (la búsqueda de Gmail es contenido privado)."""
    sin = url.split("?", 1)[0]
    return re.sub(r"/[A-Za-z0-9_\-]{16,}", "/{id}", sin)


def _token_vigente(ctx: Contexto) -> str | None:
    t = leer(ctx, "access_token")
    if not t:
        return None
    try:
        exp = float(leer(ctx, "expira") or 0)
    except ValueError:
        return None
    return t if exp - _reloj() > MARGEN_TOKEN_S else None


def marcar_reconectar(ctx: Contexto, motivo: str) -> None:
    for k in ("access_token", "refresh_token", "expira"):
        borrar(ctx, k)
    guardar(ctx, "reconectar", motivo)


def _no_conectado(ctx: Contexto) -> ErrorConector:
    if leer(ctx, "reconectar"):
        return ErrorConector(
            "Google necesita que vuelvas a conectar.",
            "La conexión guardada dejó de valer (permiso revocado o token caducado).",
            "Ve a Conectores > Google > Conectar. Si el proyecto está en «Pruebas», publícalo en "
            "«En producción» para que no caduque cada 7 días (docs/GUIA_GOOGLE.md).",
            estado_http=401,
        )
    return ErrorConector(
        "Google no está conectado.",
        "Falta autorizar a Plan B en tu cuenta.",
        "Ve a Conectores > Google, pega client_id y client_secret y pulsa Conectar.",
        estado_http=401,
    )


async def revocar(ctx: Contexto) -> bool:
    """Pide a Google que revoque el permiso. Nunca lanza: devuelve si Google confirmó (HTTP 200)."""
    token = leer(ctx, "refresh_token") or leer(ctx, "access_token")
    if not token:
        return False
    try:
        async with asyncio.timeout(15):
            async with Sesion(ctx) as s:
                r = await s.enviar(
                    "POST", URL_REVOCAR, formulario={"token": token}, idempotente=False
                )
        return r.status == 200
    except Exception as e:
        log.info("revocación de Google no confirmada: %s", type(e).__name__)
        return False
