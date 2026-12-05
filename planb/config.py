"""Configuración de Plan B: carpeta de datos, registro de proveedores, claves y config.json.

Las claves se leen aquí y se entregan solo como `_Secreto`, un objeto que no se deja imprimir.
Ninguna función pública devuelve una clave: la API de Plan B solo puede preguntar `configurada()`.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

__all__ = [
    "PROVEEDORES",
    "VARIABLES_CONOCIDAS",
    "ErrorConfig",
    "ErrorTresPartes",
    "Proveedor",
    "borrar_conector",
    "borrar_variable",
    "cargar_conectores",
    "cargar_config",
    "configurada",
    "guardar_conector",
    "guardar_config",
    "guardar_variable",
    "home",
    "importar_claves",
    "modelo_elegido",
    "origen_clave",
    "variables_faltantes",
]

log = logging.getLogger("planb.config")

VALOR_MAXIMO = 2048
TEMAS = ("auto", "claro", "oscuro")
TIMEOUT_COMANDO_DEFECTO = 60
TIMEOUT_COMANDO_MAXIMO = 300
LECTURAS_CONECTOR = ("auto", "preguntar")
_RE_ID_CONECTOR = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_RE_AJUSTE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
MAX_AJUSTES_CONECTOR = 40
_CERROJO = threading.RLock()


def _sin_secretos(texto: str) -> str:
    try:
        for secreto in _valores_secretos():
            texto = texto.replace(secreto, "***")
    except Exception:  # un fallo al leer los .env no puede tapar el error original
        pass
    return texto


class ErrorTresPartes(Exception):
    """Error explicado en tres partes: qué pasó, por qué y cómo se arregla."""

    def __init__(self, que: str, por_que: str, como: str):
        # Algunos servidores devuelven la clave dentro del mensaje de error: se borra aquí,
        # en el único punto por donde pasan todos los errores de Plan B.
        self.que, self.por_que, self.como = (_sin_secretos(t) for t in (que, por_que, como))
        super().__init__(f"{self.que}\n  Por qué: {self.por_que}\n  Cómo se arregla: {self.como}")

    def a_dict(self) -> dict[str, str]:
        return {"que": self.que, "por_que": self.por_que, "como": self.como}


class ErrorConfig(ErrorTresPartes, ValueError):
    """Un valor de configuración no es válido o un archivo de configuración no se puede usar."""


class _Secreto:
    """Envuelve una clave para que no salga por repr, str, format ni logs."""

    __slots__ = ("_valor",)

    def __init__(self, valor: str):
        self._valor = valor

    def revelar(self) -> str:
        return self._valor

    def __repr__(self) -> str:
        return "Secreto(***)"

    __str__ = __repr__

    def __format__(self, spec: str) -> str:
        return "***"

    def __bool__(self) -> bool:
        return bool(self._valor)

    def __reduce__(self):
        raise TypeError("Un Secreto no se serializa.")


@dataclass(frozen=True, slots=True)
class Proveedor:
    id: str
    nombre: str
    base: str
    variable_clave: str | None
    modelo: str
    local: bool
    # True, False o None (desconocido): solo es True si la documentación oficial lo confirma.
    tools: bool | None
    nota_datos: str
    datos_url: str | None
    datos_revisado: str | None
    limites: str | None
    modelos_sugeridos: tuple[str, ...]
    variables_extra: tuple[str, ...] = ()
    # Modelos del mismo proveedor que se prueban si el principal responde 503, 429, 404 o 410.
    modelos_respaldo: tuple[str, ...] = ()
    # Piso del timeout de lectura: openrouter, nvidia y ollama tardan en el primer byte.
    lectura_min_s: float = 0.0
    # Solo se envía stream_options.include_usage donde la documentación oficial lo confirma.
    usage_en_stream: bool = False
    # True solo para los que el usuario agrega desde la interfaz o la CLI (planb/propios.py).
    propio: bool = False

    @property
    def variables(self) -> tuple[str, ...]:
        return ((self.variable_clave,) if self.variable_clave else ()) + self.variables_extra


_REVISION = "2026-10-07"


def _nota(url: str, detalle: str) -> str:
    return (
        "Los planes gratuitos pueden usar lo que envías para mejorar modelos "
        f"(verificar en {url}). {detalle}"
    )


PROVEEDORES: dict[str, Proveedor] = {
    p.id: p
    for p in (
        Proveedor(
            id="groq",
            nombre="Groq",
            base="https://api.groq.com/openai/v1",
            variable_clave="GROQ_API_KEY",
            modelo="openai/gpt-oss-120b",
            local=False,
            tools=True,
            nota_datos=_nota(
                "https://console.groq.com/docs/your-data",
                f"Revisado el {_REVISION} en esa página: Groq no retiene por defecto los datos "
                "de inferencia, salvo registros de fiabilidad o abuso por hasta 30 días. "
                "La página no dice si se usan para entrenar (verificar).",
            ),
            datos_url="https://console.groq.com/docs/your-data",
            datos_revisado=_REVISION,
            limites=None,
            modelos_sugeridos=("openai/gpt-oss-120b",),
        ),
        Proveedor(
            id="gemini",
            nombre="Google Gemini",
            base="https://generativelanguage.googleapis.com/v1beta/openai/",
            variable_clave="GEMINI_API_KEY",
            modelo="gemini-3.5-flash-lite",
            local=False,
            tools=True,
            nota_datos=_nota(
                "https://ai.google.dev/gemini-api/terms",
                f"Confirmado el {_REVISION} en esa página: en los servicios sin pago Google puede "
                "usar lo que envías y las respuestas para mejorar sus productos, y revisores "
                "humanos pueden leerlo. En los servicios de pago no.",
            ),
            datos_url="https://ai.google.dev/gemini-api/terms",
            datos_revisado=_REVISION,
            limites=None,
            modelos_sugeridos=(
                "gemini-3.5-flash-lite",
                "gemini-flash-lite-latest",
                "gemini-3.1-flash-lite",
                "gemini-3.5-flash",
            ),
            # Medido el 08-10-2026: gemini-flash-lite-latest tardó 30 s o dio 503 a ratos.
            modelos_respaldo=("gemini-flash-lite-latest", "gemini-3.1-flash-lite"),
        ),
        Proveedor(
            id="mistral",
            nombre="Mistral",
            base="https://api.mistral.ai/v1",
            variable_clave="MISTRAL_API_KEY",
            modelo="ministral-8b-2512",
            local=False,
            tools=True,
            nota_datos=_nota(
                "https://help.mistral.ai/en/articles/347617-do-you-use-my-user-data-to-train-your-models",
                f"Revisado el {_REVISION} en esa página: en el modo gratuito de Mistral Studio "
                "pueden usar tu entrada y salida para entrenar. No aclara si eso rige también "
                "para la API del plan gratuito (verificar).",
            ),
            datos_url="https://help.mistral.ai/en/articles/347617-do-you-use-my-user-data-to-train-your-models",
            datos_revisado=_REVISION,
            limites=None,
            modelos_sugeridos=("ministral-8b-2512",),
        ),
        Proveedor(
            id="cohere",
            nombre="Cohere",
            base="https://api.cohere.ai/compatibility/v1",
            variable_clave="COHERE_API_KEY",
            modelo="command-a-03-2025",
            local=False,
            tools=True,
            nota_datos=_nota(
                "https://cohere.com/data-usage-policy",
                f"Revisado el {_REVISION} en esa página: las claves de prueba se rigen por los "
                "Términos de Uso y la Política de Privacidad de Cohere, y la página no detalla "
                "si se entrena con ellas (verificar).",
            ),
            datos_url="https://cohere.com/data-usage-policy",
            datos_revisado=_REVISION,
            limites=None,
            modelos_sugeridos=("command-a-03-2025",),
        ),
        Proveedor(
            id="cloudflare",
            nombre="Cloudflare Workers AI",
            base="https://api.cloudflare.com/client/v4/accounts/{CLOUDFLARE_ACCOUNT_ID}/ai/v1",
            variable_clave="CLOUDFLARE_API_TOKEN",
            modelo="@cf/meta/llama-3.3-70b-instruct-fp8-fast",
            local=False,
            tools=None,
            nota_datos=_nota(
                "https://developers.cloudflare.com/workers-ai/platform/data-usage/",
                f"Confirmado el {_REVISION} en esa página: Cloudflare no usa tu contenido para "
                "entrenar los modelos de Workers AI sin tu consentimiento explícito.",
            ),
            datos_url="https://developers.cloudflare.com/workers-ai/platform/data-usage/",
            datos_revisado=_REVISION,
            limites=(
                "10.000 neuronas por día sin costo; el contador se reinicia a las 00:00 UTC "
                "(fuente: https://developers.cloudflare.com/workers-ai/platform/pricing/, "
                f"revisado el {_REVISION})."
            ),
            modelos_sugeridos=("@cf/meta/llama-3.3-70b-instruct-fp8-fast",),
            variables_extra=("CLOUDFLARE_ACCOUNT_ID",),
        ),
        Proveedor(
            id="openrouter",
            nombre="OpenRouter",
            base="https://openrouter.ai/api/v1",
            variable_clave="OPENROUTER_API_KEY",
            modelo="apodex/apodex-1.1-mini:free",
            local=False,
            tools=None,
            nota_datos=_nota(
                "https://openrouter.ai/docs/features/privacy-and-logging",
                f"Confirmado el {_REVISION} en esa página: OpenRouter no guarda tus prompts "
                "salvo que lo actives, pero cada proveedor detrás de los modelos :free tiene su "
                "propia política y algunos pueden entrenar con lo que envías.",
            ),
            datos_url="https://openrouter.ai/docs/features/privacy-and-logging",
            datos_revisado=_REVISION,
            limites=(
                "Modelos :free: hasta 20 solicitudes por minuto; 50 por día si tienes menos de "
                "10 créditos comprados y 1000 por día con 10 o más "
                f"(fuente: https://openrouter.ai/docs/api-reference/limits, revisado el {_REVISION})."
            ),
            modelos_sugeridos=("apodex/apodex-1.1-mini:free",),
            lectura_min_s=120.0,
        ),
        Proveedor(
            id="nvidia",
            nombre="NVIDIA API Catalog",
            base="https://integrate.api.nvidia.com/v1",
            variable_clave="NVIDIA_API_KEY",
            modelo="nvidia/nemotron-3-super-120b-a12b",
            local=False,
            tools=None,
            nota_datos=_nota(
                "https://build.nvidia.com/terms_of_use",
                f"No pude leer esos términos el {_REVISION}: la política de datos del plan "
                "gratuito sigue sin verificar (verificar).",
            ),
            datos_url="https://build.nvidia.com/terms_of_use",
            datos_revisado=None,
            limites=None,
            modelos_sugeridos=(
                "nvidia/nemotron-3-super-120b-a12b",
                "openai/gpt-oss-20b",
                "nvidia/nemotron-3.5-lightning-30b-a3b",
                "google/gemma-4-31b-it",
                "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
            ),
            # Medido el 08-10-2026: el nano-omni daba 503 "request limit reached (16/16)".
            modelos_respaldo=("openai/gpt-oss-20b", "nvidia/nemotron-3.5-lightning-30b-a3b"),
            lectura_min_s=120.0,
        ),
        Proveedor(
            id="ollama",
            nombre="Ollama (local)",
            base="http://localhost:11434/v1",
            variable_clave=None,
            modelo="qwen3:4b",
            local=True,
            tools=True,
            nota_datos="Corre en tu PC: lo que envías no sale de tu computador. "
            "Es el único proveedor permitido en proyectos sensibles.",
            datos_url=None,
            datos_revisado=None,
            limites=None,
            modelos_sugeridos=("qwen3:4b",),
            lectura_min_s=180.0,
            usage_en_stream=True,
        ),
        Proveedor(
            id="omniroute",
            nombre="OmniRoute (pasarela local)",
            # Verificado el 2026-10-08 en https://github.com/diegosouzapw/OmniRoute: la pasarela
            # corre en tu PC (npm i -g omniroute) y expone /v1 compatible con OpenAI en el 20128.
            base="http://localhost:20128/v1",
            variable_clave="OMNIROUTE_API_KEY",
            modelo="auto",
            # La pasarela es local, pero reenvía a proveedores en la nube: NO cuenta como local
            # y por eso no se usa en proyectos sensibles.
            local=False,
            tools=None,
            nota_datos=_nota(
                "https://github.com/diegosouzapw/OmniRoute",
                "OmniRoute corre en tu PC pero reenvía cada mensaje al proveedor que elija "
                "(Groq, Gemini, OpenRouter, etc.), así que valen las reglas de ese proveedor. "
                "Por eso no se usa en proyectos sensibles.",
            ),
            datos_url="https://github.com/diegosouzapw/OmniRoute",
            datos_revisado=_REVISION,
            limites=None,
            modelos_sugeridos=(
                "auto",
                "auto/coding",
                "auto/fast",
                "auto/smart",
                "auto/cheap",
            ),
            lectura_min_s=120.0,
        ),
    )
}

VARIABLES_CONOCIDAS: tuple[str, ...] = tuple(
    dict.fromkeys(v for p in PROVEEDORES.values() for v in p.variables)
)


def _variables_conocidas() -> tuple[str, ...]:
    """Variables de los integrados más las de los proveedores propios registrados ahora."""
    propias = tuple(p.variable_clave for p in PROVEEDORES.values() if p.propio and p.variable_clave)
    return VARIABLES_CONOCIDAS + tuple(v for v in propias if v not in VARIABLES_CONOCIDAS)


# --- carpeta de datos --------------------------------------------------------------------


def home() -> Path:
    """PLANB_HOME si existe; si no, ~/.planb (en Windows, %USERPROFILE%\\.planb)."""
    crudo = os.environ.get("PLANB_HOME", "").strip()
    return Path(crudo).expanduser() if crudo else Path.home() / ".planb"


def _asegurar_home() -> Path:
    carpeta = home()
    try:
        carpeta.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise ErrorConfig(
            f"No se pudo crear la carpeta de datos {carpeta}.",
            f"El sistema respondió: {e.strerror or e}.",
            "Elige otra carpeta con la variable PLANB_HOME o revisa los permisos de esa ruta.",
        ) from None
    _restringir(carpeta, 0o700)
    return carpeta


def _restringir(ruta: Path, modo: int) -> None:
    # En Windows chmod solo cambia el atributo de solo lectura; la carpeta del perfil de
    # usuario ya es privada por herencia de permisos (verificar en Windows).
    if os.name == "nt":
        return
    with contextlib.suppress(OSError):
        ruta.chmod(modo)


def _escribir_atomico(ruta: Path, datos: bytes, *, sincronizar: bool = True) -> None:
    """Escribe en un temporal del mismo directorio y lo renombra, para no dejar archivos a medias."""
    if ruta.is_symlink():
        ruta = ruta.resolve()
    ruta.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_nombre = tempfile.mkstemp(dir=ruta.parent, prefix=f".{ruta.name}.", suffix=".tmp")
    tmp = Path(tmp_nombre)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(datos)
            f.flush()
            if sincronizar:
                os.fsync(f.fileno())
        _restringir(tmp, 0o600)
        for intento in range(6):
            try:
                tmp.replace(ruta)
                return
            except PermissionError:
                # En Windows un antivirus o el indexador pueden tener el archivo abierto un instante.
                if intento == 5:
                    raise
                time.sleep(0.05 * (intento + 1))
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


# --- claves ------------------------------------------------------------------------------

_RE_LINEA = re.compile(r"^(\s*(?:export\s+)?)([A-Za-z_][A-Za-z0-9_]*)(\s*=)")
_RE_SEGURO = re.compile(r"[A-Za-z0-9_\-./:+=@,]+")
_cache_env: dict[Path, tuple[tuple[int, int], dict[str, str]]] = {}


def _rutas_env() -> list[Path]:
    rutas = [home() / ".env"]
    # PLANB_IGNORAR_ENV_LOCAL solo existe para las pruebas: evita leer el .env del repositorio.
    if not os.environ.get("PLANB_IGNORAR_ENV_LOCAL"):
        local = Path.cwd() / ".env"
        if local not in rutas:
            rutas.append(local)
    return rutas


def _leer_env(ruta: Path) -> dict[str, str]:
    try:
        st = ruta.stat()
    except OSError:
        return {}
    firma = (st.st_mtime_ns, st.st_size)
    previo = _cache_env.get(ruta)
    if previo and previo[0] == firma:
        return previo[1]
    try:
        crudo = dotenv_values(ruta, interpolate=False, encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as e:
        log.warning("No se pudo leer %s (%s).", ruta, type(e).__name__)
        return {}
    valores = {k: v.strip() for k, v in crudo.items() if v and v.strip()}
    _cache_env[ruta] = (firma, valores)
    return valores


def _valor(variable: str) -> str:
    """Orden del spec: variables de entorno, PLANB_HOME/.env, ./.env. Uso interno."""
    v = os.environ.get(variable, "").strip()
    if v:
        return v
    for ruta in _rutas_env():
        v = _leer_env(ruta).get(variable, "")
        if v:
            return v
    return ""


def _leer_clave(provider: str) -> _Secreto | None:
    """La clave del proveedor envuelta en _Secreto. Uso interno de proveedores.py."""
    var = PROVEEDORES[provider].variable_clave
    valor = _valor(var) if var else ""
    return _Secreto(valor) if valor else None


def _leer_variable(variable: str) -> str:
    """Valor de una variable conocida que no es clave (el ID de cuenta de Cloudflare). Uso interno."""
    return _valor(variable) if variable in _variables_conocidas() else ""


def _valores_secretos() -> list[str]:
    """Todos los valores conocidos, para borrarlos de los mensajes de error. Uso interno."""
    return [v for var in _variables_conocidas() if len(v := _valor(var)) >= 6]


def _valores_secretos_propios() -> list[str]:
    """Claves de los proveedores propios, para que seguridad.redactar las enmascare. Uso interno."""
    return [
        v
        for p in PROVEEDORES.values()
        if p.propio and p.variable_clave and len(v := _valor(p.variable_clave)) >= 6
    ]


def origen_clave(provider: str) -> str | None:
    """De dónde sale la clave: "entorno", "planb" (PLANB_HOME/.env), "local" (./.env) o None."""
    prov = _proveedor(provider)
    if prov.variable_clave is None:
        return None
    var = prov.variable_clave
    if os.environ.get(var, "").strip():
        return "entorno"
    for ruta in _rutas_env():
        if _leer_env(ruta).get(var):
            return "planb" if ruta == home() / ".env" else "local"
    return None


def variables_faltantes(provider: str) -> list[str]:
    """Nombres (nunca valores) de las variables que faltan para usar el proveedor."""
    return [v for v in _proveedor(provider).variables if not _valor(v)]


def configurada(provider: str) -> bool:
    """True si el proveedor tiene todo lo necesario para recibir peticiones."""
    prov = _proveedor(provider)
    return prov.local or not variables_faltantes(provider)


def _proveedor(provider: str) -> Proveedor:
    try:
        return PROVEEDORES[provider]
    except (KeyError, TypeError):
        raise ErrorConfig(
            f"El proveedor {provider!r} no existe en Plan B.",
            "Plan B solo conoce estos: " + ", ".join(PROVEEDORES) + ".",
            "Usa uno de esos identificadores.",
        ) from None


def _validar_valor(variable: str, valor: Any) -> str:
    if not isinstance(valor, str) or not valor.strip():
        raise ErrorConfig(
            f"El valor de {variable} está vacío.",
            "No se guarda una clave en blanco, porque dejaría al proveedor sin acceso.",
            "Pega la clave completa. Para quitarla usa la opción de borrar clave.",
        )
    valor = valor.strip()
    if (
        len(valor) > VALOR_MAXIMO
        or any(c.isspace() or not c.isprintable() for c in valor)
        or "'" in valor
        or "\\" in valor
    ):
        raise ErrorConfig(
            f"El valor de {variable} tiene caracteres que una clave no lleva.",
            "Hay espacios, saltos de línea, comillas simples, barras invertidas o caracteres "
            "invisibles, casi siempre por copiar de más al pegar.",
            "Copia otra vez solo la clave, sin comillas ni espacios, y pégala de nuevo.",
        )
    return valor


def _serializar(valor: str) -> str:
    return valor if _RE_SEGURO.fullmatch(valor) else f"'{valor}'"


def _actualizar_env(cambios: dict[str, str | None]) -> None:
    """Cambia o borra variables en PLANB_HOME/.env y deja el resto del archivo tal cual."""
    with _CERROJO:
        carpeta = _asegurar_home()
        ruta = carpeta / ".env"
        try:
            texto = ruta.read_bytes().decode("utf-8-sig") if ruta.exists() else ""
        except (OSError, UnicodeDecodeError) as e:
            raise ErrorConfig(
                f"No se pudo leer {ruta}.",
                f"El archivo no se abre como texto UTF-8 ({type(e).__name__}).",
                "Ábrelo con un editor, guárdalo como UTF-8 o bórralo, y repite.",
            ) from None
        eol = "\r\n" if "\r\n" in texto else "\n"
        lineas = texto.split("\n") if texto else []
        if lineas and lineas[-1] == "":
            lineas.pop()
        pendientes = dict(cambios)
        salida: list[str] = []
        vistas: set[str] = set()
        for linea in lineas:
            m = _RE_LINEA.match(linea)
            var = m.group(2) if m else None
            if var in cambios:
                if var in vistas:
                    continue  # duplicado: se queda la primera línea, la que dotenv no pisa
                vistas.add(var)
                nuevo = cambios[var]
                pendientes.pop(var, None)
                if nuevo is None:
                    continue
                cr = "\r" if linea.endswith("\r") else ""
                salida.append(f"{m.group(1)}{var}={_serializar(nuevo)}{cr}")
            else:
                salida.append(linea)
        añadir = [
            f"{v}={_serializar(val)}" + ("\r" if eol == "\r\n" else "")
            for v, val in pendientes.items()
            if val is not None
        ]
        resultado = "\n".join(salida + añadir)
        if resultado:
            resultado += "\n"
        _escribir_atomico(ruta, resultado.encode("utf-8"))
        _cache_env.pop(ruta, None)


def guardar_variable(variable: str, valor: str) -> None:
    """Guarda una variable conocida en PLANB_HOME/.env. Solo escritura: no devuelve nada."""
    conocidas = _variables_conocidas()
    if variable not in conocidas:
        raise ErrorConfig(
            f"{variable!r} no es una variable que Plan B conozca.",
            "Solo se guardan las variables de los proveedores: " + ", ".join(conocidas),
            "Usa uno de esos nombres.",
        )
    _actualizar_env({variable: _validar_valor(variable, valor)})


def borrar_variable(variable: str) -> None:
    conocidas = _variables_conocidas()
    if variable not in conocidas:
        raise ErrorConfig(
            f"{variable!r} no es una variable que Plan B conozca.",
            "Solo se borran las variables de los proveedores.",
            "Usa uno de los nombres de " + ", ".join(conocidas) + ".",
        )
    if (home() / ".env").exists():
        _actualizar_env({variable: None})


def importar_claves(ruta: str | Path) -> dict[str, Any]:
    """Copia a PLANB_HOME/.env solo las variables conocidas de otro .env.

    Devuelve nombres y cuentas, nunca valores.
    """
    origen = Path(ruta).expanduser()
    if not origen.is_file():
        raise ErrorConfig(
            f"No existe el archivo {origen}.",
            "La ruta no apunta a un archivo, o el archivo no está donde dice.",
            "Pasa la ruta completa de tu .env, por ejemplo C:\\Users\\your-name\\project\\.env.",
        )
    try:
        crudo = dotenv_values(origen, interpolate=False, encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as e:
        raise ErrorConfig(
            f"No se pudo leer {origen}.",
            f"El archivo no se abre como texto UTF-8 ({type(e).__name__}).",
            "Guárdalo como UTF-8 y repite.",
        ) from None
    cambios: dict[str, str | None] = {}
    invalidas: list[str] = []
    for var in VARIABLES_CONOCIDAS:
        valor = (crudo.get(var) or "").strip()
        if not valor:
            continue
        try:
            cambios[var] = _validar_valor(var, valor)
        except ErrorConfig:
            invalidas.append(var)
    if cambios:
        _actualizar_env(cambios)
    ignoradas = len([k for k in crudo if k not in VARIABLES_CONOCIDAS])
    return {
        "importadas": list(cambios),
        "invalidas": invalidas,
        "ignoradas": ignoradas,
        "destino": str(home() / ".env"),
    }


# --- config.json -------------------------------------------------------------------------


def _ruta_config() -> Path:
    return home() / "config.json"


def _defecto_prioridad() -> list[str]:
    return list(PROVEEDORES)


def _defecto() -> dict[str, Any]:
    return {
        "prioridad": _defecto_prioridad(),
        "salto_automatico": True,
        "modelos": {},
        "tema": "auto",
        "comando_timeout_s": TIMEOUT_COMANDO_DEFECTO,
    }


def _error_campo(campo: str, por_que: str, como: str) -> ErrorConfig:
    return ErrorConfig(f"El ajuste «{campo}» no es válido.", por_que, como)


def _validar_prioridad(v: Any) -> list[str]:
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise _error_campo(
            "prioridad",
            "Debe ser una lista de identificadores de proveedor.",
            "Envía algo como " + json.dumps(_defecto_prioridad()[:3]) + ".",
        )
    desconocidos = [x for x in v if x not in PROVEEDORES]
    if desconocidos:
        raise _error_campo(
            "prioridad",
            f"Hay proveedores que Plan B no conoce: {', '.join(map(repr, desconocidos))}.",
            "Usa solo: " + ", ".join(PROVEEDORES) + ".",
        )
    ordenada = list(dict.fromkeys(v))
    return ordenada + [p for p in PROVEEDORES if p not in ordenada]


def _validar_modelos(v: Any) -> dict[str, str]:
    if not isinstance(v, dict):
        raise _error_campo(
            "modelos",
            "Debe ser un objeto {proveedor: modelo}.",
            'Envía algo como {"groq": "openai/gpt-oss-120b"}.',
        )
    limpio: dict[str, str] = {}
    for prov, modelo in v.items():
        if prov not in PROVEEDORES:
            raise _error_campo(
                "modelos",
                f"El proveedor {prov!r} no existe.",
                "Usa solo: " + ", ".join(PROVEEDORES) + ".",
            )
        if (
            not isinstance(modelo, str)
            or not modelo.strip()
            or len(modelo) > 200
            or any(c.isspace() or not c.isprintable() for c in modelo.strip())
        ):
            raise _error_campo(
                "modelos",
                f"El nombre de modelo de {prov} está vacío, es muy largo o tiene espacios.",
                "Copia el nombre exacto desde el selector de modelos.",
            )
        limpio[prov] = modelo.strip()
    return limpio


def _validar_campo(campo: str, v: Any) -> Any:
    if campo == "prioridad":
        return _validar_prioridad(v)
    if campo == "salto_automatico":
        if not isinstance(v, bool):
            raise _error_campo(campo, "Debe ser verdadero o falso.", "Envía true o false.")
        return v
    if campo == "modelos":
        return _validar_modelos(v)
    if campo == "tema":
        if v not in TEMAS:
            raise _error_campo(
                campo, f"Debe ser uno de {', '.join(TEMAS)}.", "Elige uno de esos tres."
            )
        return v
    if campo == "comando_timeout_s":
        if (
            isinstance(v, bool)
            or not isinstance(v, int | float)
            or not (1 <= v <= TIMEOUT_COMANDO_MAXIMO)
        ):
            raise _error_campo(
                campo,
                f"Debe ser un número de segundos entre 1 y {TIMEOUT_COMANDO_MAXIMO}.",
                f"Usa por ejemplo {TIMEOUT_COMANDO_DEFECTO}.",
            )
        return int(v)
    raise _error_campo(
        campo, "Plan B no tiene ese ajuste.", "Los ajustes son: " + ", ".join(_defecto()) + "."
    )


def _leer_json_crudo() -> dict[str, Any]:
    ruta = _ruta_config()
    try:
        texto = ruta.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as e:
        log.warning("No se pudo leer config.json (%s).", type(e).__name__)
        return {}
    try:
        datos = json.loads(texto)
        if not isinstance(datos, dict):
            raise ValueError("no es un objeto")
        return datos
    except ValueError:
        # Se conserva el original para que la persona usuaria pueda rescatarlo a mano.
        with contextlib.suppress(OSError):
            ruta.replace(ruta.with_name("config.json.corrupto"))
        log.warning("config.json estaba dañado; se guardó como config.json.corrupto.")
        return {}


def _actualizar_json(fn: Callable[[dict[str, Any]], None], *, sincronizar: bool = True) -> None:
    """Lee, modifica y escribe config.json de forma atómica, conservando las claves ajenas."""
    with _CERROJO:
        _asegurar_home()
        datos = _leer_json_crudo()
        fn(datos)
        _escribir_atomico(
            _ruta_config(),
            json.dumps(datos, indent=2, ensure_ascii=False).encode("utf-8"),
            sincronizar=sincronizar,
        )


def cargar_config() -> dict[str, Any]:
    """Ajustes del usuario, siempre completos. Un campo dañado a mano vuelve a su valor por defecto."""
    crudo = _leer_json_crudo()
    cfg = _defecto()
    for campo in cfg:
        if campo in crudo:
            try:
                cfg[campo] = _validar_campo(campo, crudo[campo])
            except ErrorConfig:
                log.warning("config.json: el ajuste %r no es válido y se ignora.", campo)
    return cfg


def guardar_config(parcial: dict[str, Any]) -> dict[str, Any]:
    """Valida y guarda ajustes (todos o solo algunos). Lanza ErrorConfig si algo no vale."""
    if not isinstance(parcial, dict):
        raise ErrorConfig(
            "La configuración debe ser un objeto.",
            "Llegó otro tipo de dato.",
            "Envía un objeto JSON.",
        )
    validado = {campo: _validar_campo(campo, v) for campo, v in parcial.items()}

    def aplicar(datos: dict[str, Any]) -> None:
        datos.update(validado)

    _actualizar_json(aplicar)
    return cargar_config()


def modelo_elegido(provider: str) -> str:
    """El modelo que el usuario fijó para el proveedor, o el de partida."""
    return cargar_config()["modelos"].get(provider) or _proveedor(provider).modelo


# --- conectores ------------------------------------------------------------------------------
# Viven en la clave "conectores" de config.json, pero no forman parte de `cargar_config()`: así la
# pantalla de Ajustes, que reenvía su copia de la configuración entera, no puede pisarlos.


def _limpiar_conector(valor: Any) -> dict[str, Any] | None:
    """Estado válido de un conector, o None si está dañado. `lectura` ausente = la de por defecto."""
    if not isinstance(valor, dict):
        return None
    limpio: dict[str, Any] = {}
    if isinstance(valor.get("activo"), bool):
        limpio["activo"] = valor["activo"]
    if valor.get("lectura") in LECTURAS_CONECTOR:
        limpio["lectura"] = valor["lectura"]
    ajustes = valor.get("ajustes")
    limpios: dict[str, str] = {}
    if isinstance(ajustes, dict):
        for k, v in list(ajustes.items())[:MAX_AJUSTES_CONECTOR]:
            if (
                isinstance(k, str)
                and _RE_AJUSTE.match(k)
                and isinstance(v, str)
                and len(v) <= VALOR_MAXIMO
            ):
                limpios[k] = v
    limpio["ajustes"] = limpios
    return limpio


def cargar_conectores() -> dict[str, dict[str, Any]]:
    """{id: {activo?, lectura?, ajustes}}. Lo dañado a mano se ignora; nunca lanza."""
    crudo = _leer_json_crudo().get("conectores")
    if not isinstance(crudo, dict):
        return {}
    salida: dict[str, dict[str, Any]] = {}
    for cid, valor in crudo.items():
        if not isinstance(cid, str) or not _RE_ID_CONECTOR.match(cid):
            continue
        limpio = _limpiar_conector(valor)
        if limpio is None:
            log.warning("config.json: el conector %r está dañado y se ignora.", cid[:40])
            continue
        salida[cid] = limpio
    return salida


def guardar_conector(
    cid: str,
    *,
    activo: bool | None = None,
    lectura: str | None = None,
    ajustes: dict[str, str] | None = None,
    quitar_lectura: bool = False,
) -> dict[str, Any]:
    """Cambia solo lo que se pasa. `ajustes` reemplaza los ajustes no secretos. Lanza ErrorConfig."""
    if not isinstance(cid, str) or not _RE_ID_CONECTOR.match(cid):
        raise _error_campo(
            "conectores",
            f"El identificador {str(cid)[:40]!r} no es válido.",
            "Usa minúsculas, números y guion bajo.",
        )
    if activo is not None and not isinstance(activo, bool):
        raise _error_campo("activo", "Debe ser verdadero o falso.", "Envía true o false.")
    if lectura is not None and lectura not in LECTURAS_CONECTOR:
        raise _error_campo(
            "lectura", "Debe ser «auto» o «preguntar».", "Elige una de las dos opciones."
        )
    if ajustes is not None:
        if not isinstance(ajustes, dict) or len(ajustes) > MAX_AJUSTES_CONECTOR:
            raise _error_campo(
                "ajustes",
                "Debe ser un objeto de textos.",
                "Envía {nombre: valor} con valores de texto.",
            )
        for k, v in ajustes.items():
            if (
                not isinstance(k, str)
                or not _RE_AJUSTE.match(k)
                or not isinstance(v, str)
                or len(v) > VALOR_MAXIMO
            ):
                raise _error_campo(
                    "ajustes",
                    f"El ajuste {str(k)[:40]!r} no es válido o su valor es demasiado largo.",
                    f"Usa nombres simples y valores de hasta {VALOR_MAXIMO} caracteres.",
                )

    def aplicar(datos: dict[str, Any]) -> None:
        todos = datos.get("conectores")
        if not isinstance(todos, dict):
            todos = {}
        actual = _limpiar_conector(todos.get(cid)) or {"ajustes": {}}
        if activo is not None:
            actual["activo"] = activo
        if quitar_lectura:
            actual.pop("lectura", None)
        if lectura is not None:
            actual["lectura"] = lectura
        if ajustes is not None:
            actual["ajustes"] = dict(ajustes)
        todos[cid] = actual
        datos["conectores"] = todos

    _actualizar_json(aplicar)
    return cargar_conectores().get(cid, {"ajustes": {}})


def borrar_conector(cid: str) -> None:
    """Olvida el estado de un conector (al quitar un servidor MCP)."""

    def aplicar(datos: dict[str, Any]) -> None:
        todos = datos.get("conectores")
        if isinstance(todos, dict):
            todos.pop(cid, None)

    _actualizar_json(aplicar)


# --- salud (la escribe proveedores.py) ---------------------------------------------------

VENTANA_SALUD = 20


def _leer_salud() -> dict[str, list[dict[str, Any]]]:
    crudo = _leer_json_crudo().get("salud")
    salida: dict[str, list[dict[str, Any]]] = {}
    if not isinstance(crudo, dict):
        return salida
    for prov, entradas in crudo.items():
        if prov not in PROVEEDORES or not isinstance(entradas, list):
            continue
        validas = []
        for e in entradas:
            if (
                isinstance(e, dict)
                and isinstance(e.get("t"), int | float)
                and isinstance(e.get("ok"), bool)
            ):
                s = e.get("s")
                k = e.get("k")
                validas.append(
                    {
                        "t": float(e["t"]),
                        "ok": e["ok"],
                        "s": float(s) if isinstance(s, int | float) else None,
                        "k": k if isinstance(k, str) else None,
                    }
                )
        salida[prov] = validas[-VENTANA_SALUD:]
    return salida


def _escribir_salud(salud: dict[str, list[dict[str, Any]]]) -> None:
    def aplicar(datos: dict[str, Any]) -> None:
        datos["salud"] = salud

    # Sin fsync: perder la última lectura de salud en un corte de luz no importa.
    _actualizar_json(aplicar, sincronizar=False)
