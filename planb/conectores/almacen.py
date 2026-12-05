"""Almacén de secretos de Plan B: tokens y claves de los conectores, cifrados con DPAPI en Windows.

Cumple el Protocolo `AlmacenSecretos` de base.py. Un solo archivo JSON (`secretos.json`) en la
carpeta que se le da; cada valor se guarda cifrado por separado:

- Windows: DPAPI (CryptProtectData) en el ámbito del usuario actual. Solo ese usuario de Windows
  puede descifrar, en ese equipo. Cada valor lleva como entropía el conector y la clave, así que
  un valor copiado a otra entrada no se descifra.
- Otros sistemas, o si DPAPI falla: texto con permisos 0600 y un aviso en el registro. El
  atributo `modo` dice cuál se usa ("dpapi" | "archivo").

Reglas que este módulo cumple: ningún valor sale por repr, str, excepciones ni registro; la
escritura es atómica; un archivo ilegible se aparta como `.corrupto` y el almacén arranca vacío.
"""

# ruff: noqa: PTH101, PTH105, PTH108
# Mismo motivo que en seguridad.py: os.replace/os.chmod/os.unlink sobre el temporal ya creado.

from __future__ import annotations

import base64
import contextlib
import ctypes
import json
import logging
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from planb.conectores.base import ErrorConector

log = logging.getLogger("planb.almacen")

NOMBRE_ARCHIVO = "secretos.json"
VERSION = 1
MAX_VALOR = 64 * 1024
MAX_NOMBRE = 200
MAX_ARCHIVO = 8 * 1024 * 1024
_PREFIJO_DPAPI = "d1:"
_PREFIJO_PLANO = "p1:"
_ENTROPIA_BASE = b"planb-ia/almacen/v1"
_CRYPTPROTECT_UI_FORBIDDEN = 0x1


# ---------------------------------------------------------------- DPAPI vía ctypes


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _es_windows() -> bool:
    return sys.platform == "win32"


def _api_windows() -> Any:
    """Devuelve (crypt32, kernel32). Las pruebas lo sustituyen por un doble. (verificar en Windows)"""
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    return crypt32, kernel32


def _blob_de(datos: bytes) -> tuple[_Blob, Any]:
    buf = ctypes.create_string_buffer(datos, max(len(datos), 1))
    blob = _Blob(len(datos), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    return blob, buf


def _llamar_dpapi(nombre: str, datos: bytes, entropia: bytes) -> bytes:
    """Llama a CryptProtectData / CryptUnprotectData. (verificar en Windows)"""
    crypt32, kernel32 = _api_windows()
    entrada, _buf_entrada = _blob_de(datos)
    extra, _buf_extra = _blob_de(entropia)
    salida = _Blob()
    # Ambas funciones tienen los mismos siete parámetros en el mismo orden.
    ok = getattr(crypt32, nombre)(
        ctypes.byref(entrada),
        None,
        ctypes.byref(extra),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(salida),
    )
    if not ok:
        raise OSError("DPAPI rechazó la operación")
    try:
        return ctypes.string_at(salida.pbData, salida.cbData)
    finally:
        with contextlib.suppress(Exception):
            kernel32.LocalFree(ctypes.cast(salida.pbData, ctypes.c_void_p))


def _entropia(conector: str, clave: str) -> bytes:
    return _ENTROPIA_BASE + b"|" + conector.encode("utf-8") + b"|" + clave.encode("utf-8")


def _proteger(valor: str, conector: str, clave: str) -> str:
    cifrado = _llamar_dpapi("CryptProtectData", valor.encode("utf-8"), _entropia(conector, clave))
    return _PREFIJO_DPAPI + base64.b64encode(cifrado).decode("ascii")


def _desproteger(texto: str, conector: str, clave: str) -> str:
    cifrado = base64.b64decode(texto.removeprefix(_PREFIJO_DPAPI), validate=True)
    claro = _llamar_dpapi("CryptUnprotectData", cifrado, _entropia(conector, clave))
    return claro.decode("utf-8")


# ---------------------------------------------------------------- almacén


def _nombre_valido(nombre: Any, que: str) -> str:
    if not isinstance(nombre, str) or not nombre or len(nombre) > MAX_NOMBRE or "\x00" in nombre:
        raise ErrorConector(
            f"El nombre de {que} no es válido.",
            f"Debe ser un texto de 1 a {MAX_NOMBRE} caracteres, sin bytes nulos.",
            "Usa un nombre corto como `google` o `access_token`.",
        )
    return nombre


class AlmacenArchivo:
    """Guarda secretos de conectores en `directorio/secretos.json`. Seguro entre hilos."""

    def __init__(self, directorio: Path) -> None:
        self._dir = Path(directorio)
        self._ruta = self._dir / NOMBRE_ARCHIVO
        self._lock = threading.RLock()
        self._cache: dict[str, dict[str, str]] | None = None
        self._firma_cache: tuple[int, int] | None = None
        self.modo = self._elegir_modo()

    # --- identidad

    def __repr__(self) -> str:
        return f"AlmacenArchivo(modo={self.modo!r})"

    __str__ = __repr__

    def __reduce__(self) -> Any:
        raise TypeError("Un almacén de secretos no se serializa.")

    # --- modo

    def _elegir_modo(self) -> str:
        if _es_windows():
            try:
                prueba = _proteger("planb", "_prueba", "_prueba")
                if _desproteger(prueba, "_prueba", "_prueba") == "planb":
                    return "dpapi"
                log.warning("DPAPI no devolvió el valor de prueba; los secretos irán en archivo.")
            except Exception as e:
                log.warning(
                    "DPAPI no está disponible (%s); los secretos irán en archivo con permisos 0600.",
                    type(e).__name__,
                )
            return "archivo"
        log.warning(
            "Este sistema no es Windows: los secretos se guardan sin cifrar en %s, "
            "con permisos 0600. Solo tu usuario debería poder leerlo.",
            self._ruta,
        )
        return "archivo"

    # --- disco

    def _firma(self) -> tuple[int, int] | None:
        try:
            st = self._ruta.stat()
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

    def _apartar_corrupto(self) -> None:
        destino = self._ruta.with_name(NOMBRE_ARCHIVO + ".corrupto")
        n = 1
        while destino.exists():
            destino = self._ruta.with_name(f"{NOMBRE_ARCHIVO}.corrupto.{n}")
            n += 1
        try:
            os.replace(self._ruta, destino)
            log.warning(
                "El archivo de secretos estaba dañado; se apartó como %s y se empieza vacío. "
                "Hay que volver a conectar los servicios.",
                destino.name,
            )
        except OSError:
            log.warning("El archivo de secretos está dañado y no se pudo apartar.")

    def _cargar(self) -> dict[str, dict[str, str]]:
        firma = self._firma()
        if self._cache is not None and firma == self._firma_cache:
            return self._cache
        datos: dict[str, dict[str, str]] = {}
        if firma is not None:
            try:
                if firma[1] > MAX_ARCHIVO:
                    raise ValueError("demasiado grande")
                bruto = self._ruta.read_bytes()
            except OSError as e:
                raise ErrorConector(
                    "No se pudo leer el archivo de secretos.",
                    f"El sistema no dejó abrirlo ({type(e).__name__}); puede estar en uso.",
                    "Espera unos segundos y vuelve a intentarlo.",
                    estado_http=500,
                ) from None
            except ValueError:
                bruto = None
            try:
                if bruto is None:
                    raise ValueError("demasiado grande")
                datos = self._validar(json.loads(bruto.decode("utf-8")))
            except (ValueError, UnicodeError, RecursionError):
                self._apartar_corrupto()
                datos = {}
                firma = None
        self._cache, self._firma_cache = datos, firma
        return datos

    @staticmethod
    def _validar(crudo: Any) -> dict[str, dict[str, str]]:
        if not isinstance(crudo, dict) or crudo.get("version") != VERSION:
            raise ValueError("estructura")
        ent = crudo.get("entradas")
        if not isinstance(ent, dict):
            raise ValueError("estructura")
        limpio: dict[str, dict[str, str]] = {}
        for conector, claves in ent.items():
            if not isinstance(claves, dict):
                raise ValueError("estructura")
            for valor in claves.values():
                if not isinstance(valor, str) or not valor.startswith(
                    (_PREFIJO_DPAPI, _PREFIJO_PLANO)
                ):
                    raise ValueError("estructura")
            limpio[str(conector)] = {str(k): v for k, v in claves.items()}
        return limpio

    def _escribir(self, datos: dict[str, dict[str, str]]) -> None:
        cuerpo = json.dumps(
            {"version": VERSION, "modo": self.modo, "entradas": datos},
            ensure_ascii=True,
            sort_keys=True,
            indent=1,
        ).encode("ascii")
        tmp = ""
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
            if os.name != "nt":
                with contextlib.suppress(OSError):
                    self._dir.chmod(0o700)
            fd, tmp = tempfile.mkstemp(dir=self._dir, prefix=".secretos.", suffix=".tmp")
            with os.fdopen(fd, "wb") as f:
                f.write(cuerpo)
                f.flush()
                os.fsync(f.fileno())
            if os.name != "nt":
                os.chmod(tmp, 0o600)
            for intento in range(6):
                try:
                    os.replace(tmp, self._ruta)
                    tmp = ""
                    break
                except PermissionError:
                    if intento == 5:
                        raise
                    time.sleep(0.05 * (intento + 1))
        except OSError as e:
            raise ErrorConector(
                "No se pudo guardar el secreto.",
                f"El sistema no dejó escribir en la carpeta de datos ({type(e).__name__}).",
                "Revisa que la carpeta de datos de Plan B exista y que tengas permiso para escribir.",
                estado_http=500,
            ) from None
        finally:
            if tmp:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
        self._cache = datos
        self._firma_cache = self._firma()

    # --- Protocolo AlmacenSecretos

    def leer(self, conector: str, clave: str) -> str | None:
        _nombre_valido(conector, "el conector")
        _nombre_valido(clave, "la clave")
        with self._lock:
            try:
                almacenado = self._cargar().get(conector, {}).get(clave)
            except ErrorConector:
                log.warning("No se pudo leer el archivo de secretos; se devuelve vacío.")
                return None
            if almacenado is None:
                return None
            if almacenado.startswith(_PREFIJO_PLANO):
                return almacenado[len(_PREFIJO_PLANO) :]
            if self.modo != "dpapi":
                log.warning(
                    "El secreto %s/%s está cifrado con DPAPI y aquí no se puede abrir.",
                    conector,
                    clave,
                )
                return None
            try:
                return _desproteger(almacenado, conector, clave)
            except Exception as e:
                log.warning(
                    "No se pudo descifrar el secreto %s/%s (%s). Vuelve a conectar el servicio.",
                    conector,
                    clave,
                    type(e).__name__,
                )
                return None

    def guardar(self, conector: str, clave: str, valor: str) -> None:
        _nombre_valido(conector, "el conector")
        _nombre_valido(clave, "la clave")
        if not isinstance(valor, str) or len(valor) > MAX_VALOR:
            raise ErrorConector(
                "El valor del secreto no es válido.",
                f"Debe ser un texto de hasta {MAX_VALOR} caracteres.",
                "Guarda solo tokens o claves, no archivos.",
            )
        with self._lock:
            if self.modo == "dpapi":
                try:
                    almacenado = _proteger(valor, conector, clave)
                except Exception as e:
                    log.warning(
                        "DPAPI falló al cifrar %s/%s (%s); se guarda en archivo con permisos 0600.",
                        conector,
                        clave,
                        type(e).__name__,
                    )
                    self.modo = "archivo"
                    almacenado = _PREFIJO_PLANO + valor
            else:
                almacenado = _PREFIJO_PLANO + valor
            datos = {c: dict(v) for c, v in self._cargar().items()}
            datos.setdefault(conector, {})[clave] = almacenado
            self._escribir(datos)

    def borrar(self, conector: str, clave: str | None = None) -> None:
        _nombre_valido(conector, "el conector")
        if clave is not None:
            _nombre_valido(clave, "la clave")
        with self._lock:
            actual = self._cargar()
            if conector not in actual or (clave is not None and clave not in actual[conector]):
                return
            datos = {c: dict(v) for c, v in actual.items()}
            if clave is None:
                del datos[conector]
            else:
                del datos[conector][clave]
                if not datos[conector]:
                    del datos[conector]
            self._escribir(datos)
