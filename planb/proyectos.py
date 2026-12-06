"""Proyectos de Plan B: una carpeta real del usuario más un registro central.

Los archivos del usuario no se copian ni se mueven. Plan B solo escribe dentro
de ``.planb/`` (o, si la carpeta no admite escritura, en
``PLANB_HOME/proyectos/<id>/``). El registro id -> ruta vive en
``PLANB_HOME/proyectos.json``.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import stat
import sys
import threading
import time
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath

GENERAL = "general"
FORMATO = 1
MAX_ARCHIVO_INDEXABLE = 1_000_000
MAX_INSTRUCCIONES = 100_000
ESTADO_DISPONIBLE = "disponible"
ESTADO_NO_DISPONIBLE = "no disponible"

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_RESERVADOS_WINDOWS = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}

# Carpetas que nunca se recorren ni se indexan, en cualquier profundidad.
DIRS_EXCLUIDOS = frozenset(
    {
        ".planb",
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        ".venv",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
    }
)
# Carpetas con credenciales: se ocultan aunque no estén en ningún .gitignore.
DIRS_SECRETOS = frozenset({".ssh", ".aws", ".gnupg", ".kube"})
EXT_BINARIAS = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".bmp",
        ".ico",
        ".webp",
        ".tif",
        ".tiff",
        ".heic",
        ".mp3",
        ".wav",
        ".flac",
        ".ogg",
        ".m4a",
        ".mp4",
        ".mkv",
        ".avi",
        ".mov",
        ".webm",
        ".zip",
        ".7z",
        ".rar",
        ".gz",
        ".bz2",
        ".xz",
        ".tar",
        ".tgz",
        ".iso",
        ".whl",
        ".exe",
        ".dll",
        ".so",
        ".dylib",
        ".bin",
        ".o",
        ".obj",
        ".a",
        ".lib",
        ".class",
        ".jar",
        ".pyc",
        ".pyd",
        ".pyo",
        ".wasm",
        ".msi",
        ".dmg",
        ".apk",
        ".pdf",
        ".doc",
        ".docx",
        ".xls",
        ".xlsx",
        ".ppt",
        ".pptx",
        ".odt",
        ".ods",
        ".odp",
        ".ttf",
        ".otf",
        ".woff",
        ".woff2",
        ".eot",
        ".db",
        ".sqlite",
        ".sqlite3",
        ".mdb",
        ".pkl",
        ".npy",
        ".npz",
        ".parquet",
        ".pt",
        ".onnx",
        ".gguf",
        ".safetensors",
        ".psd",
        ".ai",
        ".blend",
        ".dat",
    }
)

_SECRETO_EXACTO = frozenset(
    {
        ".env",
        ".npmrc",
        ".pypirc",
        ".netrc",
        ".git-credentials",
        ".htpasswd",
        "token",
        ".token",
        "credentials",
        "credentials.json",
        "secrets.json",
        "secret.json",
    }
)
_SECRETO_EXT = frozenset(
    {
        ".pem",
        ".key",
        ".pfx",
        ".p12",
        ".jks",
        ".keystore",
        ".kdbx",
        ".ppk",
        ".gpg",
        ".asc",
    }
)
_SECRETO_PREFIJO = ("id_rsa", "id_dsa", "id_ecdsa", "id_ed25519")
_ENV_PUBLICOS = (".env.example", ".env.sample", ".env.template", ".env.dist")


# ---------------------------------------------------------------- errores


class ErrorPlanB(Exception):
    """Error en tres partes: qué pasó, por qué y cómo se arregla."""

    codigo = "error"

    def __init__(self, que: str, por_que: str, como: str):
        self.que, self.por_que, self.como = que, por_que, como
        super().__init__(que, por_que, como)

    def __str__(self) -> str:
        return f"{self.que} {self.por_que} {self.como}"

    def como_dict(self) -> dict:
        return {"que": self.que, "por_que": self.por_que, "como": self.como, "codigo": self.codigo}


class ErrorValidacion(ErrorPlanB, ValueError):
    codigo = "validacion"


class ErrorRuta(ErrorPlanB, PermissionError):
    codigo = "ruta"


class ErrorAlmacen(ErrorPlanB, RuntimeError):
    codigo = "almacen"


class NoEncontrado(ErrorPlanB, KeyError):
    codigo = "no_encontrado"


# ---------------------------------------------------------------- modelo


@dataclass
class Proyecto:
    id: str
    nombre: str
    raiz: Path
    instrucciones: str
    sensible: bool
    creado: str
    # Campos añadidos con valor por defecto: no rompen quien construya Proyecto con los seis del contrato.
    estado: str = ESTADO_DISPONIBLE
    dir_planb: Path | None = None
    aviso: str | None = None

    @property
    def disponible(self) -> bool:
        return self.estado == ESTADO_DISPONIBLE


# ---------------------------------------------------------------- utilidades de plataforma


def _es_windows() -> bool:
    return sys.platform == "win32"


def planb_home() -> Path:
    valor = os.environ.get("PLANB_HOME")
    base = Path(valor).expanduser() if valor else Path.home() / ".planb"
    return base


def _ahora() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _puro(ruta: str | PurePath, windows: bool) -> PurePath:
    texto = str(ruta)
    if windows:
        # \\?\C:\x y \\?\UNC\x son la misma ruta que C:\x y \\x para comparar.
        if texto.startswith("\\\\?\\UNC\\"):
            texto = "\\\\" + texto[8:]
        elif texto.startswith("\\\\?\\"):
            texto = texto[4:]
        return PureWindowsPath(texto)
    return PurePosixPath(texto)


def _partes(ruta: str | PurePath, windows: bool) -> tuple[str, ...]:
    partes = _puro(ruta, windows).parts
    # Windows ignora mayúsculas y espacios o puntos finales en cada componente.
    if windows:
        return tuple(
            p.casefold() if i == 0 or set(p) <= {"."} else p.casefold().rstrip(" .")
            for i, p in enumerate(partes)
        )
    return tuple(partes)


def _es_subruta(hijo: str | PurePath, padre: str | PurePath, windows: bool | None = None) -> bool:
    """True si hijo es padre o está dentro de padre (insensible a mayúsculas en Windows)."""
    w = _es_windows() if windows is None else windows
    ph, pp = _partes(hijo, w), _partes(padre, w)
    return len(ph) >= len(pp) and ph[: len(pp)] == pp


def _dentro_de_raiz(raiz: Path, objetivo: str | Path, windows: bool | None = None) -> bool:
    """Segunda capa de defensa: resuelve enlaces y compara sin depender de seguridad.py."""
    try:
        r = Path(raiz).resolve()
        o = Path(objetivo).resolve()
    except (OSError, RuntimeError, ValueError):
        return False
    return _es_subruta(o, r, windows)


def _clave_raiz(ruta: str | PurePath, windows: bool | None = None) -> tuple[str, ...]:
    w = _es_windows() if windows is None else windows
    return _partes(ruta, w)


def _es_enlace(entrada: os.DirEntry) -> bool:
    """Enlace simbólico o junction de Windows (punto de reanálisis)."""
    try:
        if entrada.is_symlink():
            return True
        es_junction = getattr(entrada, "is_junction", None)
        if es_junction is not None and es_junction():
            return True
        attrs = getattr(entrada.stat(follow_symlinks=False), "st_file_attributes", 0)
        return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
    except OSError:
        return True


def es_secreto_nombre(nombre: str) -> bool:
    """Heurística por nombre de archivo; seguridad.py aplica la suya a las herramientas."""
    n = nombre.casefold()
    if n in _ENV_PUBLICOS:
        return False
    if n in _SECRETO_EXACTO or n == ".env" or n.startswith(".env."):
        return True
    if n.startswith(_SECRETO_PREFIJO):
        return not n.endswith(".pub")
    if Path(n).suffix in _SECRETO_EXT:
        return True
    return bool(
        re.fullmatch(r"(secrets?|credentials?|passwords?)([._-].*)?", n)
        and Path(n).suffix in {".json", ".yaml", ".yml", ".toml", ".txt", ".ini", ".env", ""}
    )


# ---------------------------------------------------------------- escritura atómica y bloqueo

_candados_proceso: dict[str, threading.RLock] = {}
_candados_guarda = threading.Lock()


def _candado_proceso(clave: str) -> threading.RLock:
    with _candados_guarda:
        return _candados_proceso.setdefault(clave, threading.RLock())


def _proceso_vivo(pid: int) -> bool:
    if pid == os.getpid():
        return True
    if _es_windows():  # pragma: no cover - solo en Windows (verificar en Windows)
        import ctypes

        kernel = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return kernel.GetLastError() == 5  # acceso denegado: existe pero es de otro usuario
        try:
            codigo = ctypes.c_ulong()
            return (
                bool(kernel.GetExitCodeProcess(handle, ctypes.byref(codigo)))
                and codigo.value == 259
            )
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def _error_bloqueo(nombre: str, espera_s: float) -> ErrorAlmacen:
    return ErrorAlmacen(
        "No se pudo escribir porque el archivo está en uso.",
        f"Otro proceso mantiene el bloqueo {nombre} desde hace más de {espera_s:.0f} s.",
        "Cierra otras ventanas de Plan B y reintenta.",
    )


@contextlib.contextmanager
def _tomar_candado_local(candado: threading.RLock, espera_s: float, nombre: str) -> Iterator[None]:
    if not candado.acquire(timeout=max(espera_s, 0)):
        raise _error_bloqueo(nombre, espera_s)
    try:
        yield
    finally:
        candado.release()


def _lock_os(fd: int) -> None:
    """Toma el bloqueo del sistema operativo sobre ``fd`` sin esperar (OSError si otro lo tiene)."""
    if sys.platform == "win32":  # pragma: no cover - solo en Windows (verificar en Windows)
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)  # type: ignore[attr-defined]
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_os(fd: int) -> None:
    if sys.platform == "win32":  # pragma: no cover - solo en Windows (verificar en Windows)
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)  # type: ignore[attr-defined]


@contextlib.contextmanager
def bloqueo(
    ruta_lock: Path, *, espera_s: float = 15.0, caduca_s: float | None = None
) -> Iterator[None]:
    """Bloqueo entre hilos y procesos con un bloqueo del sistema operativo sobre ``ruta_lock``.

    El sistema lo libera solo cuando el dueño cierra el archivo o termina (aunque sea de golpe), así
    que no hay bloqueos huérfanos ni hace falta adivinar si el dueño murió. ``caduca_s`` se acepta por
    compatibilidad y ya no se usa. Alcanza para un usuario con un par de pestañas; no es una base de datos.
    """
    del caduca_s
    ruta_lock = Path(ruta_lock)
    candado = _candado_proceso(str(ruta_lock))
    limite = (
        time.monotonic() + espera_s
    )  # el plazo cubre también la espera entre hilos de este proceso
    with _tomar_candado_local(candado, espera_s, ruta_lock.name):
        ruta_lock.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_BINARY", 0)
        while True:
            try:
                fd = os.open(ruta_lock, flags)
            except PermissionError:
                # Windows: otro proceso acaba de borrar el .lock y el archivo sigue "pendiente de borrado".
                if time.monotonic() > limite:
                    raise _error_bloqueo(ruta_lock.name, espera_s) from None
                time.sleep(0.01 + secrets.randbelow(30) / 1000)
                continue
            try:
                _lock_os(fd)
                if sys.platform != "win32":
                    # Otro proceso pudo borrar y recrear el archivo entre el open y el flock: el bloqueo
                    # tomado sería sobre un archivo que ya no está en la ruta. Se reintenta.
                    actual = ruta_lock.stat()
                    mio = os.fstat(fd)
                    if (actual.st_ino, actual.st_dev) != (mio.st_ino, mio.st_dev):
                        raise OSError("el archivo de bloqueo cambió")
                break
            except (
                OSError
            ):  # incluye FileNotFoundError: se cierra, se espera un instante y se respeta el plazo
                os.close(fd)
                if time.monotonic() > limite:
                    raise _error_bloqueo(ruta_lock.name, espera_s) from None
                time.sleep(0.01 + secrets.randbelow(30) / 1000)
        try:
            yield
        finally:
            try:
                if sys.platform != "win32":
                    # Se borra con el bloqueo tomado: quien ya abrió este archivo lo detecta al comparar.
                    with contextlib.suppress(OSError):
                        ruta_lock.unlink()
                _unlock_os(fd)
            finally:
                os.close(fd)
                if sys.platform == "win32":  # pragma: no cover - solo en Windows
                    with contextlib.suppress(OSError):
                        ruta_lock.unlink()  # falla si otro proceso lo tiene abierto: es lo que se quiere


def escribir_atomico(ruta: Path, datos: str | bytes) -> None:
    """Escribe en un temporal del mismo directorio y lo reemplaza: nunca queda un archivo a medias."""
    ruta = Path(ruta)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    binario = datos.encode("utf-8") if isinstance(datos, str) else datos
    tmp = ruta.with_name(f".{ruta.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    try:
        with tmp.open("wb") as f:
            f.write(binario)
            f.flush()
            os.fsync(f.fileno())
        for intento in range(20):
            try:
                tmp.replace(ruta)
                break
            except PermissionError:
                # Windows: antivirus o lector con el destino abierto; se reintenta un momento.
                if intento == 19:
                    raise
                time.sleep(0.05)
        _fsync_directorio(ruta.parent)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def _fsync_directorio(directorio: Path) -> None:
    if _es_windows():
        return
    with contextlib.suppress(OSError):
        fd = os.open(directorio, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def escribir_json_atomico(ruta: Path, objeto: object) -> None:
    escribir_atomico(ruta, json.dumps(objeto, ensure_ascii=False, indent=2) + "\n")


def leer_json(ruta: Path) -> object:
    """Lee JSON con reintentos cortos: en Windows un reemplazo en curso puede negar el acceso."""
    ultimo: Exception | None = None
    for _ in range(10):
        try:
            return json.loads(Path(ruta).read_text(encoding="utf-8-sig"))
        except PermissionError as e:
            ultimo = e
            time.sleep(0.03)
    raise ultimo  # type: ignore[misc]


# ---------------------------------------------------------------- registro central


def _ruta_registro() -> Path:
    return planb_home() / "proyectos.json"


def _leer_registro() -> dict[str, dict]:
    ruta = _ruta_registro()
    if not ruta.exists():
        return {}
    try:
        datos = leer_json(ruta)
        if isinstance(datos, dict) and isinstance(datos.get("proyectos"), dict):
            return {
                k: v for k, v in datos["proyectos"].items() if isinstance(v, dict) and "raiz" in v
            }
    except (OSError, ValueError):
        pass
    # Registro ilegible: se aparta y se parte de cero antes que bloquear toda la app.
    with contextlib.suppress(OSError):
        ruta.replace(ruta.with_name(f"proyectos.corrupto-{int(time.time())}.json"))
    return {}


def _escribir_registro(reg: dict[str, dict]) -> None:
    escribir_json_atomico(_ruta_registro(), {"version": FORMATO, "proyectos": reg})


@contextlib.contextmanager
def _bloqueo_registro() -> Iterator[None]:
    home = planb_home()
    home.mkdir(parents=True, exist_ok=True)
    with bloqueo(home / "proyectos.json.lock"):
        yield


# ---------------------------------------------------------------- validaciones de carpeta


def _carpetas_sistema(windows: bool, home_usuario: str) -> tuple[list[str], list[str]]:
    """Devuelve (prohibidas con todo su contenido, prohibidas solo ellas mismas)."""
    if windows:
        env = os.environ
        raiz_sis = env.get("SystemRoot") or env.get("windir") or "C:\\Windows"
        arbol = [
            raiz_sis,
            "C:\\Windows",
            env.get("ProgramFiles", "C:\\Program Files"),
            "C:\\Program Files",
            env.get("ProgramFiles(x86)", "C:\\Program Files (x86)"),
            "C:\\Program Files (x86)",
            env.get("ProgramData", "C:\\ProgramData"),
            "C:\\ProgramData",
            "C:\\$Recycle.Bin",
            "C:\\System Volume Information",
            home_usuario + "\\.ssh",
            home_usuario + "\\.aws",
            home_usuario + "\\.gnupg",
            home_usuario + "\\AppData\\Roaming\\Microsoft",
        ]
        exactas = [home_usuario, "C:\\Users", str(PureWindowsPath(home_usuario).parent)]
    else:
        arbol = [
            "/etc",
            "/usr",
            "/bin",
            "/sbin",
            "/lib",
            "/lib32",
            "/lib64",
            "/boot",
            "/dev",
            "/proc",
            "/sys",
            "/var",
            "/run",
            "/snap",
            "/System",
            "/Library",
            "/Applications",
            home_usuario + "/.ssh",
            home_usuario + "/.aws",
            home_usuario + "/.gnupg",
        ]
        exactas = [home_usuario, "/home", "/root", "/Users", "/opt", "/mnt", "/media", "/tmp"]
    return arbol, exactas


def _motivo_sistema(
    ruta: str | PurePath, *, windows: bool | None = None, home_usuario: str | None = None
) -> str | None:
    w = _es_windows() if windows is None else windows
    p = _puro(ruta, w)
    if p.parent == p:
        return "es la raíz de una unidad"
    h = home_usuario if home_usuario is not None else str(Path.home().resolve())
    arbol, exactas = _carpetas_sistema(w, h)
    for sistema in arbol:
        # /dev/shm es un disco en memoria para datos del usuario, no un dispositivo.
        if _es_subruta(p, sistema, w) and not (sistema == "/dev" and _es_subruta(p, "/dev/shm", w)):
            return f"es una carpeta del sistema o de credenciales ({sistema})"
    pk = _partes(p, w)
    for exacta in exactas:
        if pk == _partes(exacta, w):
            return f"es una carpeta demasiado amplia ({exacta})"
    return None


def _tres(que: str, por_que: str, como: str) -> ErrorValidacion:
    return ErrorValidacion(que, por_que, como)


def _validar_nombre(nombre: str) -> str:
    if not isinstance(nombre, str) or not nombre.strip():
        raise _tres(
            "El proyecto necesita un nombre.",
            "El nombre llegó vacío.",
            "Escribe un nombre de hasta 80 caracteres.",
        )
    limpio = " ".join(nombre.split())
    if len(limpio) > 80 or any(unicodedata.category(c) == "Cc" for c in limpio):
        raise _tres(
            "El nombre del proyecto no es válido.",
            "Supera los 80 caracteres o tiene caracteres de control.",
            "Usa un nombre corto y sin caracteres especiales de control.",
        )
    return limpio


def _nombre_de_carpeta(nombre: str) -> str:
    limpio = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", nombre)
    limpio = " ".join(limpio.split()).strip(" .")[:60]
    if not limpio or limpio.casefold() in _RESERVADOS_WINDOWS:
        limpio = "proyecto"
    return limpio


def _carpeta_nueva(nombre: str) -> Path:
    base = os.environ.get("PLANB_PROYECTOS")
    base_p = Path(base).expanduser() if base else Path.home() / "PlanB"
    destino = base_p / _nombre_de_carpeta(nombre)
    n = 2
    while destino.exists():
        destino = base_p / f"{_nombre_de_carpeta(nombre)} {n}"
        n += 1
    return destino


def _normalizar_carpeta(carpeta: str | Path) -> Path:
    texto = str(carpeta).strip()
    if not texto or "\x00" in texto:
        raise _tres(
            "La carpeta del proyecto no es válida.",
            "La ruta llegó vacía o con caracteres nulos.",
            "Elige una carpeta de tu disco con una ruta completa.",
        )
    p = Path(texto).expanduser()
    if not p.is_absolute() and not (_es_windows() and PureWindowsPath(texto).is_absolute()):
        raise _tres(
            "La carpeta del proyecto no es válida.",
            f"«{texto}» es una ruta relativa y no sé respecto de qué carpeta leerla.",
            "Pega la ruta completa, por ejemplo C:\\Users\\tu-usuario\\Documentos\\mi-proyecto.",
        )
    try:
        return p.resolve()
    except (OSError, RuntimeError) as e:
        raise _tres(
            "La carpeta del proyecto no es válida.",
            f"No pude resolver la ruta ({e}).",
            "Revisa que la ruta exista y no tenga enlaces rotos.",
        ) from e


def _validar_raiz(raiz: Path, reg: dict[str, dict], ignorar_id: str | None = None) -> None:
    motivo = _motivo_sistema(raiz)
    if motivo:
        raise _tres(
            f"No puedo usar «{raiz}» como proyecto.",
            f"La carpeta {motivo}.",
            "Elige una subcarpeta tuya, por ejemplo dentro de Documentos.",
        )
    home = planb_home().resolve()
    if _es_subruta(raiz, home):
        raise _tres(
            f"No puedo usar «{raiz}» como proyecto.",
            "Está dentro de la carpeta de datos de Plan B, que guarda las claves y el índice.",
            "Elige una carpeta fuera de ella.",
        )
    if _es_subruta(home, raiz):
        raise _tres(
            f"No puedo usar «{raiz}» como proyecto.",
            "Contiene la carpeta de datos de Plan B, y con ella las claves.",
            "Elige una carpeta que no contenga a Plan B.",
        )
    clave = _clave_raiz(raiz)
    for otro_id, entrada in reg.items():
        if otro_id != ignorar_id and _clave_raiz(entrada["raiz"]) == clave:
            raise _tres(
                f"La carpeta «{raiz}» ya es un proyecto.",
                f"El proyecto «{entrada.get('nombre', otro_id)}» usa esa misma carpeta.",
                "Abre ese proyecto o elige otra carpeta.",
            )


def _probar_escritura(directorio: Path) -> None:
    """Crea y borra un archivo; falla con OSError si la carpeta es de solo lectura."""
    sonda = directorio / f".sonda-{secrets.token_hex(4)}.tmp"
    with sonda.open("wb") as f:
        f.write(b"x")
    sonda.unlink()


def _id_valido(valor: object) -> bool:
    return isinstance(valor, str) and bool(_ID_RE.match(valor)) and valor != GENERAL


def _nuevo_id(nombre: str, reg: dict[str, dict]) -> str:
    ascii_ = unicodedata.normalize("NFKD", nombre).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_.lower()).strip("-")[:30].strip("-") or "proyecto"
    while True:
        nuevo = f"{slug}-{secrets.token_hex(3)}"
        if nuevo not in reg:
            return nuevo


# ---------------------------------------------------------------- carga


def _dir_planb_de(id_: str, entrada: dict) -> Path:
    if entrada.get("planb_en_home"):
        return planb_home() / "proyectos" / id_
    return Path(entrada["raiz"]) / ".planb"


def _proyecto_general() -> Proyecto:
    base = planb_home() / GENERAL
    meta: dict = {}
    with contextlib.suppress(OSError, ValueError):
        leido = leer_json(base / "proyecto.json")
        if isinstance(leido, dict):
            meta = leido
    return Proyecto(
        id=GENERAL,
        nombre=str(meta.get("nombre") or "General"),
        raiz=base,
        instrucciones=_leer_instrucciones(base),
        sensible=bool(meta.get("sensible", False)),
        creado=str(meta.get("creado") or ""),
        estado=ESTADO_DISPONIBLE,
        dir_planb=base,
    )


def _leer_instrucciones(dir_planb: Path) -> str:
    try:
        return (dir_planb / "INSTRUCCIONES.md").read_text(encoding="utf-8-sig", errors="replace")[
            :MAX_INSTRUCCIONES
        ]
    except OSError:
        return ""


def _no_disponible(id_: str, entrada: dict, motivo: str) -> Proyecto:
    return Proyecto(
        id=id_,
        nombre=str(entrada.get("nombre") or Path(entrada["raiz"]).name or id_),
        raiz=Path(entrada["raiz"]),
        instrucciones="",
        sensible=bool(entrada.get("sensible", False)),
        creado=str(entrada.get("creado") or ""),
        estado=ESTADO_NO_DISPONIBLE,
        dir_planb=_dir_planb_de(id_, entrada),
        aviso=(
            f"La carpeta «{entrada['raiz']}» no está disponible: {motivo}. "
            "Conecta el disco o restaura la carpeta; el proyecto vuelve solo. "
            "Si ya no la quieres, olvida el proyecto (no se borra nada)."
        ),
    )


def _cargar(id_: str, entrada: dict) -> Proyecto:
    """Nunca lanza: cualquier problema con la carpeta deja el proyecto «no disponible»."""
    try:
        raiz = Path(entrada["raiz"])
        if not raiz.is_dir():
            return _no_disponible(id_, entrada, "no existe o no es una carpeta")
        if not os.access(raiz, os.R_OK | os.X_OK):
            return _no_disponible(id_, entrada, "no tengo permiso para leerla")
        dir_planb = _dir_planb_de(id_, entrada)
        if not entrada.get("planb_en_home") and dir_planb.is_symlink():
            return _no_disponible(id_, entrada, ".planb es un enlace simbólico y no lo sigo")
        meta: dict = {}
        with contextlib.suppress(OSError, ValueError):
            leido = leer_json(dir_planb / "proyecto.json")
            if isinstance(leido, dict):
                meta = leido
        nombre = str(meta.get("nombre") or entrada.get("nombre") or raiz.name or id_)
        creado = str(meta.get("creado") or entrada.get("creado") or "")
        sensible = bool(meta.get("sensible", entrada.get("sensible", False)))
        if not meta:
            # El usuario borró .planb a mano: se reconstruye lo mínimo si se puede escribir.
            with contextlib.suppress(OSError, ErrorPlanB):
                _escribir_meta(dir_planb, id_, nombre, sensible, creado or _ahora())
        return Proyecto(
            id=id_,
            nombre=nombre,
            raiz=raiz,
            instrucciones=_leer_instrucciones(dir_planb),
            sensible=sensible,
            creado=creado,
            estado=ESTADO_DISPONIBLE,
            dir_planb=dir_planb,
            aviso=(
                "La carpeta no admite escritura: los chats y las instrucciones se guardan en "
                f"{dir_planb}."
                if entrada.get("planb_en_home")
                else None
            ),
        )
    except Exception as e:
        return _no_disponible(id_, entrada, f"error inesperado al abrirla ({type(e).__name__})")


def _escribir_meta(dir_planb: Path, id_: str, nombre: str, sensible: bool, creado: str) -> None:
    dir_planb.mkdir(parents=True, exist_ok=True)
    escribir_json_atomico(
        dir_planb / "proyecto.json",
        {
            "version": FORMATO,
            "id": id_,
            "nombre": nombre,
            "sensible": sensible,
            "creado": creado,
        },
    )


def _preparar_planb(id_: str, raiz: Path) -> tuple[Path, bool, str | None]:
    """Decide dónde vive .planb. Devuelve (directorio, en_home, aviso)."""
    destino = raiz / ".planb"
    motivo = None
    if destino.is_symlink():
        motivo = ".planb es un enlace simbólico"
    else:
        existia = destino.exists()
        try:
            destino.mkdir(exist_ok=True)
            _probar_escritura(destino)
            # Con '*' git ignora toda la carpeta sin tocar el .gitignore del usuario.
            gi = destino / ".gitignore"
            if not gi.exists():
                gi.write_text("*\n", encoding="utf-8")
            return destino, False, None
        except OSError as e:
            motivo = f"no se puede escribir ({e.strerror or type(e).__name__})"
            if not existia:
                with contextlib.suppress(OSError):
                    destino.rmdir()
    alterno = planb_home() / "proyectos" / id_
    try:
        alterno.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise ErrorAlmacen(
            "No pude crear los datos del proyecto.",
            f"La carpeta del proyecto no admite escritura ({motivo}) y la carpeta de Plan B tampoco ({e.strerror}).",
            "Libera espacio o permisos en tu carpeta de usuario y reintenta.",
        ) from e
    aviso = (
        f"La carpeta «{raiz}» no admite escritura ({motivo}). Los chats y las instrucciones "
        f"quedan en {alterno}; tus archivos siguen donde estaban."
    )
    return alterno, True, aviso


# ---------------------------------------------------------------- API pública


def crear_proyecto(nombre: str, carpeta: str | None = None, sensible: bool = False) -> Proyecto:
    nombre = _validar_nombre(nombre)
    with _bloqueo_registro():
        reg = _leer_registro()
        creada = False
        raiz = (
            _carpeta_nueva(nombre)
            if carpeta is None or not str(carpeta).strip()
            else _normalizar_carpeta(carpeta)
        )
        _validar_raiz(raiz, reg)
        if raiz.exists() and not raiz.is_dir():
            raise _tres(f"«{raiz}» no es una carpeta.", "Es un archivo.", "Elige una carpeta.")
        if not raiz.exists():
            try:
                raiz.mkdir(parents=True)
                creada = True
            except OSError as e:
                raise _tres(
                    f"No pude crear la carpeta «{raiz}».",
                    f"El sistema respondió: {e.strerror}.",
                    "Elige otra ubicación o crea la carpeta tú y vuelve a intentarlo.",
                ) from e
        previo: dict = {}
        with contextlib.suppress(OSError, ValueError):
            leido = leer_json(raiz / ".planb" / "proyecto.json")
            if isinstance(leido, dict):
                previo = leido
        id_ = previo.get("id") if _id_valido(previo.get("id")) and previo["id"] not in reg else None
        id_ = id_ or _nuevo_id(nombre, reg)
        try:
            dir_planb, en_home, aviso = _preparar_planb(id_, raiz)
            creado = str(previo.get("creado") or _ahora())
            sens = bool(sensible or previo.get("sensible", False))
            _escribir_meta(dir_planb, id_, nombre, sens, creado)
            instr = dir_planb / "INSTRUCCIONES.md"
            if not instr.exists():
                escribir_atomico(instr, "")
        except BaseException:
            if creada:
                with contextlib.suppress(OSError):
                    _quitar_carpeta_vacia(raiz)
            raise
        reg[id_] = {
            "raiz": str(raiz),
            "planb_en_home": en_home,
            "nombre": nombre,
            "sensible": sens,
            "creado": creado,
        }
        _escribir_registro(reg)
    proyecto = _cargar(id_, reg[id_])
    if aviso:
        proyecto.aviso = aviso
    return proyecto


def _quitar_carpeta_vacia(carpeta: Path) -> None:
    """Quita la carpeta recién creada solo si quedó vacía o con nuestro .planb vacío."""
    interno = carpeta / ".planb"
    if interno.is_dir() and not interno.is_symlink():
        for hijo in interno.iterdir():
            hijo.unlink()
        interno.rmdir()
    carpeta.rmdir()


def listar_proyectos(incluir_general: bool = True) -> list[Proyecto]:
    reg = _leer_registro()
    proyectos = [_cargar(i, e) for i, e in reg.items()]
    proyectos.sort(key=lambda p: (p.nombre.casefold(), p.id))
    return ([_proyecto_general()] if incluir_general else []) + proyectos


def obtener_proyecto(id: str) -> Proyecto:
    if id == GENERAL:
        return _proyecto_general()
    reg = _leer_registro()
    if not isinstance(id, str) or id not in reg:
        raise NoEncontrado(
            f"No existe el proyecto «{id}».",
            "No está en el registro de Plan B.",
            "Actualiza la lista de proyectos o créalo de nuevo.",
        )
    return _cargar(id, reg[id])


def ids_no_disponibles() -> set[str]:
    """Proyectos registrados cuya carpeta no responde, sin cargar sus archivos .planb."""
    return {
        i
        for i, e in _leer_registro().items()
        if not Path(e["raiz"]).is_dir() or not os.access(e["raiz"], os.R_OK | os.X_OK)
    }


def _exigir_disponible(p: Proyecto) -> None:
    if not p.disponible:
        raise ErrorAlmacen(
            f"El proyecto «{p.nombre}» no está disponible.",
            p.aviso or "Su carpeta no responde.",
            "Conecta el disco o restaura la carpeta, o olvida el proyecto.",
        )


def actualizar_proyecto(
    id: str,
    *,
    nombre: str | None = None,
    instrucciones: str | None = None,
    sensible: bool | None = None,
) -> Proyecto:
    p = obtener_proyecto(id)
    _exigir_disponible(p)
    dir_planb = p.dir_planb
    assert dir_planb is not None
    nuevo_nombre = _validar_nombre(nombre) if nombre is not None else p.nombre
    if instrucciones is not None and len(instrucciones) > MAX_INSTRUCCIONES:
        raise _tres(
            "Las instrucciones son demasiado largas.",
            f"Tienen {len(instrucciones)} caracteres y el máximo es {MAX_INSTRUCCIONES}.",
            "Acórtalas o muévelas a un archivo del proyecto.",
        )
    nuevo_sensible = p.sensible if sensible is None else bool(sensible)
    with bloqueo(dir_planb / "proyecto.json.lock"):
        if (nombre, sensible) != (None, None):
            _escribir_meta(dir_planb, p.id, nuevo_nombre, nuevo_sensible, p.creado or _ahora())
        if instrucciones is not None:
            escribir_atomico(dir_planb / "INSTRUCCIONES.md", instrucciones)
    if id != GENERAL:
        with _bloqueo_registro():
            reg = _leer_registro()
            if id in reg:
                reg[id].update({"nombre": nuevo_nombre, "sensible": nuevo_sensible})
                _escribir_registro(reg)
    return obtener_proyecto(id)


def olvidar_proyecto(id: str) -> None:
    if id == GENERAL:
        raise _tres(
            "El proyecto «general» no se puede olvidar.",
            "Guarda los chats sin proyecto.",
            "Borra los chats que no quieras uno a uno.",
        )
    with _bloqueo_registro():
        reg = _leer_registro()
        if id not in reg:
            raise NoEncontrado(
                f"No existe el proyecto «{id}».",
                "No está en el registro de Plan B.",
                "Actualiza la lista de proyectos.",
            )
        del reg[id]
        _escribir_registro(reg)
    try:
        from . import indice  # import tardío: indice importa este módulo

        indice.olvidar_proyecto(id)
    except Exception:
        pass


# ---------------------------------------------------------------- .gitignore


class ReglasGitignore:
    """Parser de .gitignore: ``!``, ``/`` inicial y final, ``*``, ``?``, ``[...]``, ``**``, escapes."""

    def __init__(self, texto: str, ignorar_mayusculas: bool = False):
        flags = re.IGNORECASE if ignorar_mayusculas else 0
        self.reglas: list[tuple[re.Pattern[str], bool, bool, bool]] = []
        for linea in texto.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
            regla = self._compilar(linea, flags)
            if regla:
                self.reglas.append(regla)

    @staticmethod
    def _segmento(seg: str) -> str:
        out, i, n = [], 0, len(seg)
        while i < n:
            c = seg[i]
            if c == "\\" and i + 1 < n:
                out.append(re.escape(seg[i + 1]))
                i += 2
            elif c == "*":
                while i + 1 < n and seg[i + 1] == "*":
                    i += 1
                out.append("[^/]*")
                i += 1
            elif c == "?":
                out.append("[^/]")
                i += 1
            elif c == "[":
                j = i + 1
                if j < n and seg[j] in "!^":
                    j += 1
                if j < n and seg[j] == "]":
                    j += 1
                while j < n and seg[j] != "]":
                    j += 1
                if j >= n:
                    out.append(re.escape(c))
                    i += 1
                else:
                    cuerpo = seg[i + 1 : j]
                    if cuerpo[:1] in ("!", "^"):
                        cuerpo = "^" + cuerpo[1:]
                    cuerpo = cuerpo.replace("\\", "\\\\")
                    out.append(f"[{cuerpo}]")
                    i = j + 1
            else:
                out.append(re.escape(c))
                i += 1
        return "".join(out)

    @classmethod
    def _compilar(cls, linea: str, flags: int) -> tuple[re.Pattern[str], bool, bool, bool] | None:
        while linea.endswith(" ") and not linea.endswith("\\ "):
            linea = linea[:-1]
        if not linea or linea.startswith("#"):
            return None
        negada = False
        if linea.startswith("!"):
            negada, linea = True, linea[1:]
        elif linea.startswith(("\\#", "\\!")):
            linea = linea[1:]
        solo_dir = linea.endswith("/")
        linea = linea.rstrip("/")
        if not linea:
            return None
        anclada = "/" in linea
        linea = linea.lstrip("/")
        if not linea:
            return None
        segs = linea.split("/")
        out = ""
        for i, seg in enumerate(segs):
            ultimo = i == len(segs) - 1
            if seg == "**":
                if len(segs) == 1 or (ultimo and i > 0):
                    out += ".*"
                else:
                    out += "(?:.*/)?"
            else:
                out += cls._segmento(seg) + ("" if ultimo else "/")
        try:
            return re.compile(out, flags | re.DOTALL), negada, solo_dir, anclada
        except re.error:
            return None

    def decide(self, rel: str, nombre: str, es_dir: bool) -> bool | None:
        """True ignorado, False re-incluido por ``!``, None sin regla que aplique."""
        resultado: bool | None = None
        for patron, negada, solo_dir, anclada in self.reglas:
            if solo_dir and not es_dir:
                continue
            if patron.fullmatch(rel if anclada else nombre):
                resultado = not negada
        return resultado


def _cargar_gitignore(directorio: Path) -> ReglasGitignore | None:
    ruta = directorio / ".gitignore"
    try:
        if ruta.is_symlink() or not ruta.is_file() or ruta.stat().st_size > 256_000:
            return None
        texto = ruta.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return None
    return ReglasGitignore(texto, ignorar_mayusculas=_es_windows())


Cadena = tuple[tuple[str, ReglasGitignore], ...]


def _ignorado(cadena: Cadena, rel: str, nombre: str, es_dir: bool) -> bool:
    decision: bool | None = None
    for base, reglas in cadena:
        local = rel[len(base) + 1 :] if base else rel
        r = reglas.decide(local, nombre, es_dir)
        if r is not None:
            decision = r
    return bool(decision)


def _cadena_hija(cadena: Cadena, directorio: Path, rel: str) -> Cadena:
    reglas = _cargar_gitignore(directorio)
    return (*cadena, (rel, reglas)) if reglas else cadena


# ---------------------------------------------------------------- recorrido


def _oculto_en_arbol(nombre: str, es_dir: bool) -> bool:
    n = nombre.casefold()
    if es_dir:
        return n in DIRS_EXCLUIDOS or n in DIRS_SECRETOS
    return es_secreto_nombre(nombre)


def _ruta_visible(partes_rel: tuple[str, ...], es_dir: bool) -> bool:
    """False si algún componente de una ruta (ya resuelta) cae en una carpeta o archivo oculto."""
    if not partes_rel:
        return True
    return not (
        any(_oculto_en_arbol(p, True) for p in partes_rel[:-1])
        or _oculto_en_arbol(partes_rel[-1], es_dir)
    )


def _destino_permitido(raiz: Path, objetivo: str | Path, es_dir: bool) -> bool:
    """Un enlace solo vale si su destino real está dentro de la raíz y no es algo oculto (.git, .env...)."""
    try:
        real = Path(objetivo).resolve()
        base = raiz.resolve()
    except (OSError, RuntimeError, ValueError):
        return False
    if not _es_subruta(real, base):
        return False
    return _ruta_visible(tuple(real.parts[len(base.parts) :]), es_dir)


def _validar_ruta_relativa(ruta: str, windows: bool | None = None) -> list[str]:
    """Convierte la ruta del usuario en componentes seguros o lanza ErrorRuta."""
    w = _es_windows() if windows is None else windows

    def fuera(por_que: str) -> ErrorRuta:
        return ErrorRuta(
            f"No puedo abrir «{ruta}».",
            por_que,
            "Usa una ruta relativa a la carpeta del proyecto, como src/utils.",
        )

    if not isinstance(ruta, str) or "\x00" in ruta:
        raise fuera("La ruta no es texto válido.")
    texto = ruta.replace("\\", "/")
    if texto.startswith("/") or re.match(r"^[A-Za-z]:", texto):
        raise fuera("Es una ruta absoluta o de otra unidad.")
    partes = [p for p in texto.split("/") if p not in ("", ".")]
    for p in partes:
        if p == "..":
            raise fuera("Sale de la carpeta del proyecto con «..».")
        if ":" in p:
            raise fuera("Contiene «:», que en Windows abre flujos alternativos de datos.")
        if w and p.split(".")[0].rstrip(" ").casefold() in _RESERVADOS_WINDOWS:
            raise fuera("Es un nombre reservado de Windows.")
    return partes


def _entradas_ordenadas(directorio: Path) -> list[os.DirEntry]:
    try:
        with os.scandir(directorio) as it:
            return sorted(it, key=lambda e: e.name.casefold())
    except OSError:
        return []


def _cadena_hasta(raiz: Path, partes: list[str]) -> tuple[Cadena, bool]:
    """Cadena de .gitignore desde la raíz hasta la carpeta pedida; False si alguna está oculta."""
    cadena = _cadena_hija((), raiz, "")
    actual, rel = raiz, ""
    for parte in partes:
        rel = f"{rel}/{parte}" if rel else parte
        actual = actual / parte
        if _oculto_en_arbol(parte, True) or _ignorado(cadena, rel, parte, True):
            return cadena, False
        cadena = _cadena_hija(cadena, actual, rel)
    return cadena, True


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def arbol(proyecto: Proyecto, ruta: str = "") -> list[dict]:
    """Lista UNA carpeta: carpetas primero, sin .planb, .git, secretos ni lo ignorado por .gitignore."""
    if proyecto.id == GENERAL:
        return []
    _exigir_disponible(proyecto)
    partes = _validar_ruta_relativa(ruta)
    raiz = proyecto.raiz.resolve()
    destino = raiz.joinpath(*partes)
    real = destino.resolve()
    if not _dentro_de_raiz(raiz, real):
        raise ErrorRuta(
            f"No puedo abrir «{ruta}».",
            "Resuelve a un lugar fuera de la carpeta del proyecto (probablemente un enlace).",
            "Abre solo carpetas que estén dentro del proyecto.",
        )
    if not real.is_dir():
        raise NoEncontrado(
            f"No existe la carpeta «{ruta}».",
            "No está en el proyecto o es un archivo.",
            "Actualiza el árbol y elige una carpeta existente.",
        )
    cadena, visible = _cadena_hasta(raiz, partes)
    if visible:
        # La ruta pedida puede ser un enlace interno hacia .git, .planb o una carpeta de credenciales.
        visible = _ruta_visible(tuple(real.parts[len(raiz.parts) :]), True)
    if not visible:
        raise ErrorRuta(
            f"No puedo abrir «{ruta}».",
            "Es una carpeta interna, de credenciales o ignorada por .gitignore.",
            "Plan B la oculta a propósito; elige otra carpeta.",
        )
    rel_base = "/".join(partes)
    salida: list[dict] = []
    for e in _entradas_ordenadas(destino):
        try:
            es_dir = e.is_dir(follow_symlinks=True)
            es_arch = e.is_file(follow_symlinks=True)
        except OSError:
            continue
        if not (es_dir or es_arch) or _oculto_en_arbol(e.name, es_dir):
            continue
        rel = f"{rel_base}/{e.name}" if rel_base else e.name
        if _ignorado(cadena, rel, e.name, es_dir):
            continue
        if _es_enlace(e) and not _destino_permitido(raiz, e.path, es_dir):
            continue
        try:
            st = e.stat()
        except OSError:
            continue
        salida.append(
            {
                "nombre": e.name,
                "tipo": "dir" if es_dir else "file",
                "tamano": None if es_dir else st.st_size,
                "mtime": _iso(st.st_mtime),
            }
        )
    salida.sort(key=lambda d: (d["tipo"] != "dir", d["nombre"].casefold()))
    return salida


def recorrer_indexables(proyecto: Proyecto) -> Iterator[tuple[Path, os.stat_result]]:
    """Archivos candidatos a indexar (sin leer su contenido), en orden estable."""
    if proyecto.id == GENERAL or not proyecto.disponible:
        return
    raiz = proyecto.raiz.resolve()
    pila: list[tuple[Path, str, Cadena]] = [(raiz, "", _cadena_hija((), raiz, ""))]
    while pila:
        directorio, rel_dir, cadena = pila.pop()
        hijas: list[tuple[Path, str, Cadena]] = []
        for e in _entradas_ordenadas(directorio):
            rel = f"{rel_dir}/{e.name}" if rel_dir else e.name
            enlace = _es_enlace(e)
            try:
                es_dir = e.is_dir(follow_symlinks=False)
                es_arch = e.is_file(follow_symlinks=not es_dir)
            except OSError:
                continue
            if es_dir:
                # Nunca se desciende por enlaces ni junctions: ni fuera de la raíz ni dentro (evita ciclos).
                if enlace or _oculto_en_arbol(e.name, True) or _ignorado(cadena, rel, e.name, True):
                    continue
                if (Path(e.path) / "pyvenv.cfg").exists():
                    continue
                hijas.append((Path(e.path), rel, _cadena_hija(cadena, Path(e.path), rel)))
                continue
            if not es_arch or _oculto_en_arbol(e.name, False):
                continue
            if Path(e.name).suffix.casefold() in EXT_BINARIAS or _ignorado(
                cadena, rel, e.name, False
            ):
                continue
            if enlace and not _destino_permitido(raiz, e.path, False):
                continue
            try:
                st = e.stat()
            except OSError:
                continue
            if st.st_size == 0 or st.st_size > MAX_ARCHIVO_INDEXABLE:
                continue
            yield Path(e.path), st
        pila.extend(reversed(hijas))


def es_binario(muestra: bytes) -> bool:
    if muestra.startswith((b"\xff\xfe", b"\xfe\xff")):
        return False  # UTF-16 con BOM lleva bytes nulos y es texto
    return b"\x00" in muestra


def listar_archivos_indexables(proyecto: Proyecto) -> Iterator[Path]:
    for ruta, _ in recorrer_indexables(proyecto):
        try:
            with ruta.open("rb") as f:
                if es_binario(f.read(8192)):
                    continue
        except OSError:
            continue
        yield ruta
