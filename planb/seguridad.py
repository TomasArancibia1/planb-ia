"""Seguridad de Plan B: rutas, secretos, comandos, entorno, auditoría y API.

Este módulo no importa nada de otros módulos de Plan B. Las rutas, los secretos y la
clasificación de comandos son funciones puras; la parte de la API (Auth y middleware)
está al final del archivo.
"""

# ruff: noqa: PTH101, PTH110, PTH116, PTH118, PTH122, PTH123
# Este módulo usa os.path a propósito: realpath, samestat y commonpath dan las garantías que
# Path no ofrece al comparar rutas y descriptores.

from __future__ import annotations

import contextlib
import fnmatch
import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import threading
import time
import unicodedata
from collections.abc import Awaitable, Callable
from pathlib import Path, PurePosixPath

# Se puede forzar en pruebas para simular Windows en Linux.
_WINDOWS = os.name == "nt"

PUERTO = 8765
ORIGENES = ("http://127.0.0.1:8765", "http://localhost:8765")
HOSTS = ("127.0.0.1:8765", "localhost:8765")
MAX_CUERPO = 2 * 1024 * 1024
MAX_CUERPO_CLAVES = 16 * 1024
NOMBRE_COOKIE = "planb_sesion"
CABECERA_CSRF = "X-Planb-CSRF"


def home() -> Path:
    """Carpeta de datos de la app (`PLANB_HOME` o `~/.planb`)."""
    base = os.environ.get("PLANB_HOME")
    return Path(base) if base else Path.home() / ".planb"


def _error3(que: str, por_que: str, como: str) -> PermissionError:
    return PermissionError(f"{que} Por qué: {por_que} Cómo se arregla: {como}")


# ---------------------------------------------------------------- rutas

_RESERVADOS = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {
    f"{p}{n}" for p in ("COM", "LPT") for n in "0123456789¹²³"
}
_CARACTERES_PROHIBIDOS = re.compile(r'[<>"|?*\x00-\x1f]')
_UNIDAD = re.compile(r"^[A-Za-z]:")
_CARPETAS_PROTEGIDAS = {".planb", ".git"}


def _norm(texto: str) -> str:
    return texto.lower() if _WINDOWS else texto


def _dentro(raiz: str, ruta: str) -> bool:
    """True si `ruta` es `raiz` o cuelga de ella. Ambas ya resueltas."""
    a, b = _norm(os.path.normcase(raiz)), _norm(os.path.normcase(ruta))
    try:
        return os.path.commonpath([a, b]) == a
    except ValueError:  # otra unidad en Windows
        return False


def _validar_texto_ruta(ruta: str) -> list[str]:
    if not isinstance(ruta, str):
        raise _error3(
            "La ruta no es texto.",
            "Plan B solo acepta rutas escritas como texto.",
            "Pide la ruta de nuevo, relativa al proyecto.",
        )
    if "\x00" in ruta:
        raise _error3(
            "La ruta contiene un byte nulo.",
            "Los bytes nulos se usan para engañar a las comprobaciones de rutas.",
            "Usa una ruta normal, relativa al proyecto.",
        )
    if len(ruta) > 1024:
        raise _error3(
            "La ruta es demasiado larga.", "Pasa de 1024 caracteres.", "Usa una ruta más corta."
        )
    if ruta.startswith(("/", "\\")) or _UNIDAD.match(ruta) or ruta.startswith("~"):
        raise _error3(
            "La ruta es absoluta o apunta fuera del proyecto.",
            "Plan B solo trabaja con rutas relativas a la carpeta del proyecto.",
            "Escribe la ruta desde la raíz del proyecto, por ejemplo `src/app.py`.",
        )
    partes = [p for p in re.split(r"[\\/]+", ruta) if p not in ("", ".")]
    for p in partes:
        if p == "..":
            raise _error3(
                "La ruta sube a una carpeta superior con `..`.",
                "Eso permitiría salir de la carpeta del proyecto.",
                "Usa una ruta que baje desde la raíz del proyecto.",
            )
        if ":" in p:
            raise _error3(
                f"El nombre `{p}` contiene `:`.",
                "En Windows `archivo:flujo` abre un flujo alternativo oculto de NTFS.",
                "Quita los dos puntos del nombre.",
            )
        if _CARACTERES_PROHIBIDOS.search(p):
            raise _error3(
                f"El nombre `{p}` tiene caracteres no permitidos.",
                'Los caracteres de control y `<>"|?*` no son nombres de archivo válidos en Windows.',
                "Usa solo letras, números, guiones y puntos.",
            )
        if p != p.rstrip(" .") and p not in (".", ".."):
            raise _error3(
                f"El nombre `{p}` termina en punto o espacio.",
                "Windows los recorta en silencio y apuntaría a otro archivo.",
                "Quita el punto o el espacio final.",
            )
        if p.split(".")[0].rstrip(" ").upper() in _RESERVADOS:
            raise _error3(
                f"`{p}` es un nombre reservado de Windows.",
                "Nombres como CON, NUL o COM1 apuntan a dispositivos, no a archivos.",
                "Elige otro nombre.",
            )
    return partes


def resolver_ruta(proyecto_raiz: Path, ruta: str, *, para_escritura: bool = False) -> Path:
    """Devuelve la ruta real dentro de la raíz o lanza PermissionError de tres partes."""
    partes = _validar_texto_ruta(ruta)
    raiz = os.path.realpath(proyecto_raiz)
    candidata = os.path.realpath(os.path.join(raiz, *partes)) if partes else raiz
    if not _dentro(raiz, candidata):
        raise _error3(
            "La ruta resuelve fuera de la carpeta del proyecto.",
            "Un enlace simbólico o una junction apunta a otro lugar del disco.",
            "Trabaja solo con archivos que estén realmente dentro del proyecto.",
        )
    h = os.path.realpath(home())
    if _dentro(h, candidata):
        raise _error3(
            "La ruta cae dentro de la carpeta de datos de Plan B.",
            "Ahí viven las claves, el token y la auditoría.",
            "Plan B no abre esa carpeta; usa archivos del proyecto.",
        )
    rel = Path(candidata).relative_to(raiz).parts if candidata != raiz else ()
    prot = {n.lower() for n in rel} & _CARPETAS_PROTEGIDAS
    if prot:
        raise _error3(
            f"La ruta toca `{sorted(prot)[0]}`.",
            "Esa carpeta guarda datos internos (chats, respaldos, historial de git).",
            "Usa archivos normales del proyecto.",
        )
    if (rel and es_secreto(Path(*rel))) or any(es_secreto(Path(p)) for p in partes):
        raise _error3(
            "El archivo parece contener secretos.",
            "Plan B nunca lee ni escribe `.env`, claves, tokens o credenciales.",
            "Si el modelo necesita un valor, cópialo tú a mano en el chat, sin la clave.",
        )
    del para_escritura  # misma política para lectura y escritura; el modo lo usa herramientas
    return Path(candidata)


def abrir_en_raiz(proyecto_raiz: Path, ruta: str, flags: int, modo: int = 0o600) -> int:
    """Abre sin carrera entre comprobar y usar: resuelve, abre sin seguir enlaces
    en el último tramo y verifica que el descriptor sigue dentro de la raíz."""
    destino = resolver_ruta(proyecto_raiz, ruta)
    extra = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(destino, flags | extra, modo)
    try:
        _verificar_descriptor(fd, Path(proyecto_raiz), destino)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _verificar_descriptor(fd: int, raiz: Path, esperado: Path) -> None:
    raiz_real = os.path.realpath(raiz)
    real_fd = None
    proc = f"/proc/self/fd/{fd}"
    if os.path.exists(proc):  # Linux
        real_fd = os.path.realpath(proc)
    elif _WINDOWS:  # (verificar en Windows)
        try:
            import ctypes
            import msvcrt

            handle = msvcrt.get_osfhandle(fd)
            buf = ctypes.create_unicode_buffer(32768)
            n = ctypes.windll.kernel32.GetFinalPathNameByHandleW(handle, buf, 32768, 0)  # type: ignore[attr-defined]
            if n:
                real_fd = buf.value.removeprefix("\\\\?\\")
        except Exception:
            real_fd = None
    if real_fd is not None:
        if not _dentro(raiz_real, real_fd):
            raise _error3(
                "El archivo cambió de lugar mientras se abría.",
                "Un enlace se intercambió entre la comprobación y la apertura.",
                "Vuelve a intentarlo; si se repite, revisa la carpeta del proyecto.",
            )
        return
    # Último recurso: comparar identidad del archivo abierto con el esperado.
    if not os.path.samestat(os.fstat(fd), os.stat(esperado)):
        raise _error3(
            "El archivo cambió mientras se abría.",
            "La identidad del archivo abierto no coincide con la ruta comprobada.",
            "Vuelve a intentarlo.",
        )


# ---------------------------------------------------------------- secretos

_DIRS_SECRETOS = {
    ".ssh",
    ".aws",
    ".azure",
    ".gnupg",
    ".kube",
    ".password-store",
    ".gcloud",
    ".config/gcloud",
}
_NOMBRES_EXACTOS = {
    ".netrc",
    "_netrc",
    ".npmrc",
    ".pypirc",
    ".git-credentials",
    ".pgpass",
    ".my.cnf",
    "credentials",
    "credential",
    "credentials.json",
    "client_secret.json",
    "auth.json",
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
    "known_hosts_secret",
    "htpasswd",
    ".htpasswd",
    "secrets.yml",
    "secrets.yaml",
    "terraform.tfstate",
    "wp-config.php",
}
_PATRONES_NOMBRE = (
    "*.pem",
    "*.key",
    "*.pfx",
    "*.p12",
    "*.jks",
    "*.keystore",
    "*.ppk",
    "*.kdbx",
    "*.tfvars",
    "id_rsa*",
    "id_dsa*",
    "id_ecdsa*",
    "id_ed25519*",
    "*.env",
    ".env*",
    "service-account*.json",
    "service_account*.json",
    "client_secret*.json",
    "credentials.*",
    "*token*",
    "*secret*",
    "*password*",
    "*passwd*",
    "*credential*",
)
_EXT_CODIGO = {
    ".py",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".md",
    ".rst",
    ".html",
    ".css",
    ".java",
    ".c",
    ".h",
    ".cpp",
    ".go",
    ".rs",
    ".rb",
    ".php",
    ".cs",
    ".sh",
    ".ps1",
    ".bat",
    ".lock",
    ".pyc",
}


def _nombre_secreto(nombre: str, *, codigo_no_cuenta: bool, difuso: bool = True) -> bool:
    n = unicodedata.normalize("NFKC", nombre).lower().rstrip(" .")
    if n.endswith(".pub") and n.startswith("id_"):
        return False
    if n in _NOMBRES_EXACTOS:
        return True
    for pat in _PATRONES_NOMBRE:
        if fnmatch.fnmatchcase(n, pat):
            fuzzy = pat in ("*token*", "*secret*", "*password*", "*passwd*", "*credential*")
            if fuzzy and not difuso:
                continue
            if fuzzy and codigo_no_cuenta and os.path.splitext(n)[1] in _EXT_CODIGO:
                continue
            return True
    return False


def es_secreto(ruta: Path, *, codigo_no_cuenta: bool = False, difuso: bool = True) -> bool:
    """True si el nombre o alguna carpeta de la ruta indica credenciales.

    Con `codigo_no_cuenta`, los archivos de código fuente que solo mencionan
    "token" o "secret" en el nombre no cuentan (lo usa el filtro de comandos).
    """
    texto = str(ruta).replace("\\", "/")
    partes = [p for p in PurePosixPath(texto).parts if p not in ("/", "")]
    for p in partes:
        if p.lower().rstrip(" .") in _DIRS_SECRETOS:
            return True
    # una carpeta llamada "tokens" también oculta lo que contiene
    return any(_nombre_secreto(p, codigo_no_cuenta=codigo_no_cuenta, difuso=difuso) for p in partes)


# ---------------------------------------------------------------- redacción

MASCARA = "[REDACTADO]"
_PATRONES_CLAVE = [
    re.compile(
        r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----[\s\S]{0,8000}?"
        r"(?:-----END [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----|(?=-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY)|\Z)"
    ),
    re.compile(r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----[\s\S]{0,4000}"),
    re.compile(r"\bgsk_[A-Za-z0-9]{16,}"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"),
    re.compile(r"\bnvapi-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"\bsk-or-[A-Za-z0-9_\-]{12,}"),
    re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{12,}"),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}"),
    re.compile(r"\bhf_[A-Za-z0-9]{20,}"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]*"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=\-]{8,}"),
    re.compile(
        r"(?i)\b(?:https?|postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|amqp)://[^\s/:@]{1,100}:[^\s/@]{1,200}@"
    ),
]
# NOMBRE_CLAVE=valor o "token": "valor". Se busca primero la palabra y se expande a mano:
# una sola expresión regular con prefijo abierto sería cuadrática en textos largos.
_PALABRA_CLAVE = re.compile(
    r"(?i)api[_\-]?key|apikey|token|secret|passw(?:or)?d|passwd|credential|private[_\-]?key|access[_\-]?key|auth(?!or)|clave|contrase"
)
_PALABRA_FUERTE = re.compile(
    r"(?i)api[_\-]?key|apikey|secret|passw|credential|private[_\-]?key|access[_\-]?key|clave|contrase"
)
_IDENT = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-")


def _redactar_asignaciones(texto: str) -> str:
    salida: list[str] = []
    pos = 0
    n = len(texto)
    for m in _PALABRA_CLAVE.finditer(texto):
        if m.start() < pos:
            continue
        i, j = m.start(), m.end()
        while i > max(pos, m.start() - 64) and texto[i - 1] in _IDENT:
            i -= 1
        while j < min(n, m.end() + 64) and texto[j] in _IDENT:
            j += 1
        nombre = texto[i:j]
        if j < n and texto[j] in "\"'":
            j += 1
        k = j
        while k < n and k < j + 10 and texto[k] in " \t":
            k += 1
        if k >= n or texto[k] not in "=:":
            continue
        k += 1
        while k < n and k < j + 24 and texto[k] in " \t":
            k += 1
        if k >= n:
            continue
        if texto[k] in "\"'":
            fin = texto.find(texto[k], k + 1, k + 501)
            if fin == -1 or "\n" in texto[k + 1 : fin]:
                continue
            valor_ini, valor_fin = k + 1, fin
            entrecomillado = True
        else:
            fin = k
            while fin < n and fin < k + 500 and texto[fin] not in " \t\r\n\"',;":
                fin += 1
            valor_ini, valor_fin = k, fin
            entrecomillado = False
        valor = texto[valor_ini:valor_fin]
        if len(valor) < 4 or MASCARA in valor or (entrecomillado and " " in valor):
            continue
        fuerte = bool(_PALABRA_FUERTE.search(nombre)) or (
            nombre.upper() == nombre and "TOKEN" in nombre
        )
        if (
            not fuerte
            and not entrecomillado
            and (len(valor) < 8 or not any(c.isdigit() for c in valor))
        ):
            continue
        salida.append(texto[pos:valor_ini])
        salida.append(MASCARA)
        pos = valor_fin
    salida.append(texto[pos:])
    return "".join(salida)


_VAR_SECRETA = re.compile(
    r"(?i)(key|token|secret|passw|credential|auth|session|cookie|clave|contrase|llave)"
)


def _valores_del_entorno() -> list[str]:
    vals = []
    for k, v in os.environ.items():
        if v and len(v) >= 8 and (_VAR_SECRETA.search(k) or k.startswith("PLANB_")):
            vals.append(v)
    return sorted(set(vals), key=len, reverse=True)


def _claves_de_proveedores_propios() -> list[str]:
    """Claves de las IAs que agregó el usuario: viven en PLANB_HOME/.env, no en el entorno."""
    try:
        from . import config

        return sorted(config._valores_secretos_propios(), key=len, reverse=True)
    except Exception:  # redactar nunca debe fallar por no poder leer los .env
        return []


def redactar(texto: str) -> str:
    """Enmascara claves conocidas, asignaciones tipo CLAVE=valor y valores secretos del entorno."""
    if not texto:
        return texto
    for v in _valores_del_entorno():
        texto = texto.replace(v, MASCARA)
    for v in _claves_de_proveedores_propios():
        texto = texto.replace(v, MASCARA)
    for pat in _PATRONES_CLAVE:
        texto = pat.sub(MASCARA, texto)

    return _redactar_asignaciones(texto)


# ---------------------------------------------------------------- entorno

_VAR_PROHIBIDA = re.compile(
    r"(?i)(KEY|TOKEN|SECRET|PASSW|CREDENTIAL|PRIVATE|AUTH|COOKIE|SESSION|CLAVE|CONTRASE|LLAVE"
    r"|(?:^|_)(?:PW|PASS|DSN|WEBHOOK)(?:$|_)|DATABASE|CONNECTION_STRING)"
)
# Un valor con usuario y clave dentro (postgres://u:p@host, http://u:p@proxy) es un secreto aunque la
# variable se llame DATABASE_URL o HTTPS_PROXY.
_VALOR_CON_CREDENCIALES = re.compile(r"://[^/\s@]+@")
_PREFIJOS_PROHIBIDOS = (
    "PLANB_",
    "AWS_",
    "AZURE_",
    "GOOGLE_",
    "GCP_",
    "GCLOUD_",
    "GITHUB_",
    "GH_",
    "GITLAB_",
    "NPM_",
    "OPENAI_",
    "ANTHROPIC_",
    "GROQ_",
    "GEMINI_",
    "NVIDIA_",
    "OPENROUTER_",
    "MISTRAL_",
    "COHERE_",
    "CLOUDFLARE_",
    "HF_",
    "HUGGING",
    "SSH_",
    "GPG_",
    "DOCKER_",
    "KUBE",
    "SUPABASE_",
    "STRIPE_",
)


def entorno_limpio() -> dict[str, str]:
    """Copia del entorno sin claves, tokens, secretos ni variables de Plan B."""
    limpio = {}
    for k, v in os.environ.items():
        ku = k.upper()
        if (
            _VAR_PROHIBIDA.search(k)
            or ku.startswith(_PREFIJOS_PROHIBIDOS)
            or _VALOR_CON_CREDENCIALES.search(v)
        ):
            continue
        limpio[k] = v
    return limpio


# ---------------------------------------------------------------- auditoría

_lock_auditoria = threading.Lock()
_CAMPOS_PROHIBIDOS = {"contenido", "content", "salida", "texto", "clave", "key", "token", "valor"}


def _limpiar_evento(valor, profundidad: int = 0):
    if profundidad > 4:
        return "[recortado]"
    if isinstance(valor, str):
        r = redactar(valor)
        return r if len(r) <= 500 else r[:500] + f"…[+{len(r) - 500}]"
    if isinstance(valor, dict):
        return {
            str(k): (
                "[omitido]"
                if str(k).lower() in _CAMPOS_PROHIBIDOS
                else _limpiar_evento(v, profundidad + 1)
            )
            for k, v in list(valor.items())[:40]
        }
    if isinstance(valor, (list, tuple)):
        return [_limpiar_evento(v, profundidad + 1) for v in list(valor)[:40]]
    if isinstance(valor, (int, float, bool)) or valor is None:
        return valor
    return redactar(str(valor))[:200]


def auditar(evento: dict) -> None:
    """Añade una línea a auditoria.jsonl. Nunca guarda contenido de archivos ni claves."""
    try:
        limpio = _limpiar_evento(evento)
        limpio.setdefault("ts", time.strftime("%Y-%m-%dT%H:%M:%S%z"))
        carpeta = home()
        carpeta.mkdir(parents=True, exist_ok=True)
        ruta = carpeta / "auditoria.jsonl"
        linea = json.dumps(limpio, ensure_ascii=False) + "\n"
        with _lock_auditoria:
            nuevo = not ruta.exists()
            with open(ruta, "a", encoding="utf-8") as f:
                f.write(linea)
            if nuevo:
                with contextlib.suppress(OSError):
                    os.chmod(ruta, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass  # la auditoría nunca debe tumbar una herramienta


# ---------------------------------------------------------------- comandos
# Regla general: ante la duda, "peligroso", nunca "normal". Todo comando pide
# aprobación igualmente; esta clasificación decide la advertencia y lo que jamás corre.

_NORMAL, _PELIGROSO, _BLOQUEADO = "normal", "peligroso", "bloqueado"
_ORDEN = {_NORMAL: 0, _PELIGROSO: 1, _BLOQUEADO: 2}
MAX_LARGO_COMANDO = 8000


class _Acum:
    def __init__(self) -> None:
        self.items: list[tuple[str, str]] = []

    def add(self, nivel: str, motivo: str) -> None:
        if (nivel, motivo) not in self.items:
            self.items.append((nivel, motivo))

    def nivel(self) -> str:
        return max((n for n, _ in self.items), key=lambda n: _ORDEN[n], default=_NORMAL)


_INVISIBLES = re.compile("[\u200b-\u200f\u202a-\u202e\u2060\ufeff\u00ad]")
_SEPARADORES = re.compile(r"\|\||&&|;|\||\n|\r|(?<![0-9>&<])&(?![>&0-9])")
_OFUSCACION = re.compile(
    r"\$'|\\x[0-9a-f]{2}|\\u[0-9a-f]{4}|\\[0-7]{3}|\[char\]|frombase64string|base64\s+(-d|--decode)|\bxxd\s+-r|certutil\b.*-decode"
)
_A_SHELL = re.compile(
    r"\|\s*(?:sudo\s+)?(?:\S*[/\\])?(?:sh|bash|zsh|dash|ksh|csh|tcsh|fish|ash|cmd|powershell|pwsh|iex|invoke-expression|source|eval)(?:\.exe)?(?:\s|$|;|\|)"
)
_HEREDOC_SHELL = re.compile(
    r"\b(?:sh|bash|zsh|dash|ksh|cmd|powershell|pwsh)(?:\.exe)?\s*(?:-\w+\s+)*(?:<<|<\s*<\()"
)
_A_INTERPRETE = re.compile(
    r"\|\s*(?:\S*[/\\])?(?:python[\d.]*|py|node|nodejs|perl|ruby|php|lua|deno|bun)(?:\.exe)?(?:\s|$|;|\|)"
)
_RED_EN_SUBST = re.compile(
    r"\b(?:curl|wget|iwr|irm|invoke-webrequest|invoke-restmethod|nc|ncat|netcat|certutil|bitsadmin|downloadstring|downloadfile|webclient)\b"
)
_EJECUTORES = re.compile(
    r"\b(?:sh|bash|zsh|dash|eval|source|iex|invoke-expression|powershell|pwsh|cmd|python3?|node|perl|ruby)\b|(?:^|[\s;&|])\.\s"
)
_RECURSIVO_UNIX = re.compile(r"^-[rfivdi]*r[rfivdi]*$")
_RECURSIVO_PS = re.compile(r"^-r(e(c(u(r(s(e)?)?)?)?)?)?$")
_ES_VAR = re.compile(r"^(?:\$|%|\$dyn)")
_SISTEMA = re.compile(
    r"^(?:/(?:etc|bin|sbin|usr|boot|sys|proc|lib|lib32|lib64|opt|root|srv|private/etc|system|library|applications)(?:/|$)"
    r"|/var(?!/tmp)(?:/|$)|/dev/(?!null$|tty$|stdout$|stderr$|stdin$)"
    r"|[a-z]:/?$|[a-z]:/(?:windows|program files|programdata|\$recycle\.bin|system volume information|boot|recovery)"
    r"|%(?:windir|systemroot|systemdrive|programfiles|programfiles\(x86\)|programdata|allusersprofile|comspec)%"
    r"|\$env:(?:windir|systemroot|systemdrive|programfiles|programdata|allusersprofile|comspec)"
    r"|\$(?:profile|pshome)\b|//[.?]/)"
)
_ARCHIVO_SISTEMA = re.compile(
    r"(?:^|/)(?:\.bashrc|\.bash_profile|\.bash_login|\.profile|\.zshrc|\.zprofile|\.gitconfig|\.inputrc|authorized_keys|sudoers|shadow|passwd|hosts|"
    r"microsoft\.powershell_profile\.ps1|profile\.ps1|ntds\.dit|sam|startup)$|start menu/programs/startup|/appdata/roaming/microsoft/windows/start menu"
)
_LEE_SECRETO_SISTEMA = re.compile(
    r"^/etc/(?:shadow|sudoers|gshadow)|^/proc/(?:\w+|\*)/(?:environ|mem|maps|cmdline)$|/windows/system32/config/(?:sam|system|security)|ntds\.dit"
)

_SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "csh", "tcsh", "fish", "ash"}
_PS = {"powershell", "pwsh", "powershell_ise"}
_BORRAR = {"rm", "rmdir", "rd", "del", "erase", "ri", "remove-item", "rimraf", "unlink"}
_BLOQ_SIEMPRE = {
    "mkfs",
    "mke2fs",
    "mkswap",
    "wipefs",
    "fdisk",
    "sfdisk",
    "gdisk",
    "cfdisk",
    "parted",
    "diskpart",
    "format",
    "format-volume",
    "clear-disk",
    "initialize-disk",
    "new-partition",
    "remove-partition",
    "set-disk",
    "shred",
    "wipe",
    "vssadmin",
    "wbadmin",
    "bcdedit",
    "diskshadow",
    "dism",
    "regedit",
    "regedt32",
    "schtasks",
    "at",
    "crontab",
    "register-scheduledtask",
    "unregister-scheduledtask",
    "set-scheduledtask",
    "new-scheduledtask",
    "new-localuser",
    "set-localuser",
    "remove-localuser",
    "add-localgroupmember",
    "useradd",
    "userdel",
    "usermod",
    "groupadd",
    "passwd",
    "chpasswd",
    "adduser",
    "deluser",
    "visudo",
    "set-executionpolicy",
    "set-mppreference",
    "add-mppreference",
    "netsh",
    "wmic",
    "setx",
    "shutdown",
    "reboot",
    "halt",
    "poweroff",
    "telinit",
    "restart-computer",
    "stop-computer",
    "logoff",
    "sudo",
    "doas",
    "su",
    "runas",
    "gsudo",
    "pkexec",
    "iex",
    "invoke-expression",
    "mshta",
    "wscript",
    "cscript",
    "rundll32",
    "regsvr32",
    "installutil",
    "forfiles",
    "bitsadmin",
    "start-bitstransfer",
    "invoke-wmimethod",
    "invoke-cimmethod",
    "mount",
    "umount",
    "insmod",
    "rmmod",
    "modprobe",
    "iptables",
    "ufw",
    "firewall-cmd",
    "new-service",
    "set-service",
    "remove-service",
    "launchctl",
    "dd_rescue",
    "sysctl",
    "cipher",
}
_RED = {
    "curl",
    "wget",
    "iwr",
    "irm",
    "invoke-webrequest",
    "invoke-restmethod",
    "ftp",
    "tftp",
    "ssh",
    "scp",
    "sftp",
    "telnet",
    "nc",
    "ncat",
    "netcat",
    "socat",
    "rsync",
    "nmap",
    "ping",
    "tracert",
    "traceroute",
    "nslookup",
    "dig",
    "host",
    "test-netconnection",
    "resolve-dnsname",
    "docker",
    "podman",
    "ollama",
    "certutil",
}
_INSTALAR = {
    "winget",
    "choco",
    "scoop",
    "apt",
    "apt-get",
    "dpkg",
    "rpm",
    "yum",
    "dnf",
    "brew",
    "snap",
    "pacman",
    "zypper",
    "apk",
    "gem",
    "msiexec",
    "install-module",
    "install-package",
    "install-script",
    "update-module",
    "install-windowsfeature",
    "npx",
    "pip",
    "pip3",
    "pipx",
    "twine",
    "conda",
    "mamba",
    "poetry",
    "pdm",
    "hatch",
}
_GESTORES = {
    "npm": "install|i|add|ci|update|upgrade|remove|uninstall|exec|x|dlx|publish|link|login|adduser|token|config|set",
    "pnpm": "install|i|add|ci|update|upgrade|remove|uninstall|exec|x|dlx|publish|link|login|config|set",
    "yarn": "install|add|upgrade|remove|dlx|publish|link|login|config|set",
    "bun": "install|i|add|update|remove|x|publish|link|create",
    "uv": "pip|add|remove|sync|tool|python|lock|venv|init|self|publish|build",
    "cargo": "install|add|publish|update|login|remove|fetch",
    "go": "get|install|mod|work",
    "dotnet": "add|tool|restore|nuget|workload|new|publish",
}
_SIN_RED_PUSH = {"publish", "login"}
_LIN_PUBLICAR = {"twine", "docker push", "vsce", "ovsx"}
_INTERPRETES_CODIGO = {
    "python",
    "python3",
    "py",
    "pythonw",
    "node",
    "nodejs",
    "deno",
    "perl",
    "ruby",
    "php",
    "lua",
    "osascript",
    "jshell",
}
_FLAGS_CODIGO = {"-c", "-e", "-p", "-pe", "-r", "-E", "--eval", "--exec", "--print", "-x"} | {
    "-e",
    "-c",
}
_GIT_CONOCIDOS = {
    "status",
    "log",
    "diff",
    "show",
    "add",
    "commit",
    "branch",
    "checkout",
    "switch",
    "restore",
    "merge",
    "tag",
    "stash",
    "rev-parse",
    "ls-files",
    "blame",
    "grep",
    "shortlog",
    "describe",
    "mv",
    "init",
    "cherry-pick",
    "apply",
    "format-patch",
    "bisect",
    "reflog",
    "show-ref",
    "cat-file",
    "rev-list",
    "diff-tree",
    "ls-tree",
    "name-rev",
    "whatchanged",
    "count-objects",
    "version",
    "help",
    "var",
    "config",
    "rm",
    "revert",
    "notes",
    "worktree",
    "range-diff",
    "difftool",
    "mergetool",
    "fsck",
    "verify-commit",
    "symbolic-ref",
}
_GIT_CONFIG_PELIGROSA = re.compile(
    r"sshcommand|fsmonitor|pager|editor|hookspath|alias\.|askpass|credential|proxy|gpg\.program|diff\.external|core\.gitproxy|include"
)
_ENVOLTURAS = {
    "nohup",
    "time",
    "command",
    "builtin",
    "exec",
    "setsid",
    "call",
    "&",
    ".",
    "env",
    "nice",
    "ionice",
    "timeout",
    "stdbuf",
    "start",
    "unbuffer",
    "watch",
    "then",
    "do",
    "else",
    "elif",
    "!",
    "xargs",
    "-",
    "%",
    "?",
    "foreach-object",
    "where-object",
    "invoke-command",
    "icm",
    "start-process",
    "saps",
    "start-job",
    "sudo",
    "doas",
    "wsl",
    "busybox",
}


_CONTROL = {"if", "while", "until", "for", "foreach", "not", "select", "case"}
_PALABRAS_DE_RIESGO = (
    _BORRAR
    | _BLOQ_SIEMPRE
    | _SHELLS
    | {"git", "reg", "sc", "net", "net1", "find", "dd", "chmod", "chown", "kill", "pkill", "taskkill", "curl", "wget",
       "iwr", "irm", "powershell", "pwsh", "cmd", "eval", "pip", "pip3", "npm", "python", "python3", "node", "ln", "mklink",
       "systemctl", "service", "tar", "rsync"}
)  # fmt: skip
_CAMBIA_ENTORNO = re.compile(
    r"(?:^|[\s;&|(])(?:export\s+|set\s+|setx\s+|declare\s+-x\s+)?(?:path|ld_preload|ld_library_path|pythonpath|node_options|dyld_insert_libraries|pathext|comspec)=|\$env:(?:path|pathext|comspec|psmodulepath)\s*="
)
_ENLACES_PS = re.compile(
    r"-item\s*type\s+(?:symboliclink|junction|hardlink)|-itemtype\s+(?:symboliclink|junction|hardlink)|-type\s+(?:symboliclink|junction|hardlink)"
)


def _prelim(texto: str) -> str:
    t = unicodedata.normalize("NFKC", texto)
    t = _INVISIBLES.sub("", t)
    return t.lower()


def _extraer_subs(t: str) -> tuple[str, list[str]]:
    """Saca `$(…)`, `<(…)`, `>(…)`, `&(…)` y `` `…` `` y deja `$dyn` en su lugar."""
    internos: list[str] = []
    out: list[str] = []
    i = 0
    while i < len(t):
        c = t[i]
        nxt = t[i + 1] if i + 1 < len(t) else ""
        k = i + 1
        while k < len(t) and t[k] == " ":
            k += 1
        llamada = (
            c in "&."
            and k < len(t)
            and t[k] == "("
            and (i == 0 or t[i - 1] in " ;|\n(")
            and nxt != "&"
        )
        if (c in "$<>&" and nxt == "(") or llamada:
            if llamada and nxt != "(":
                i = k - 1
            prof, j = 1, i + 2
            while j < len(t) and prof:
                prof += (t[j] == "(") - (t[j] == ")")
                j += 1
            internos.append(t[i + 2 : j - 1 if prof == 0 else j])
            out.append("$dyn" if c in "$&." else " ")
            i = j
            continue
        if c == "`":
            j = t.find("`", i + 1)
            if j == -1:  # acento grave suelto: escape de PowerShell (r`m)
                i += 1
                continue
            internos.append(t[i + 1 : j])
            out.append("$dyn")
            i = j + 1
            continue
        out.append(c)
        i += 1
    return "".join(out), internos


_PROT = {
    " ": "\x02", ";": "\x03", "|": "\x04", "&": "\x05", "\n": "\x06", "(": "\x07", ")": "\x0e",
    ">": "\x0f", "<": "\x10", "{": "\x11", "}": "\x12", ",": "\x13", "\t": "\x14",
}  # fmt: skip
_DESPROT = {v: k for k, v in _PROT.items()}


def _restaurar(texto: str) -> str:
    return "".join(_DESPROT.get(c, c) for c in texto)


def _proteger(m: re.Match[str]) -> str:
    interior = m.group(1) if m.group(1) is not None else (m.group(2) or "")
    return "".join(_PROT.get(c, c) for c in interior)


def _variantes(t: str) -> list[str]:
    """Tres lecturas del mismo texto: barras como separador, barras como escape y variables pegadas vacías.

    Lo que va entre comillas se protege (espacios, separadores, redirecciones) para que una
    cadena no se parta en comandos falsos; los intérpretes con -c se vuelven a analizar sin protección.
    """
    base = t.replace("^", "").replace("\\ ", "\x02")
    base = re.sub(r"\$\{ifs\}|\$ifs\b", " ", base)
    base = re.sub(r"\$[@*0-9]|\$\{[0-9@*#]\}", "", base)
    base = re.sub(r"\"([^\"]*)\"|'([^']*)'", _proteger, base)
    base = re.sub(r"\$\{[^{}]*\}", "$\x01", base)
    base = base.replace('"', "").replace("'", "")
    base = re.sub(r"\{([^{}\s;|&]*,[^{}\s;|&]*)\}", lambda m: m.group(1).replace(",", " "), base)
    a = base.replace("\\", "/")
    b = re.sub(r"\\(?=\S)", "", base)
    c = re.sub(r"(?<=[a-z0-9_./-])\$(?:\x01|[a-z_][a-z0-9_]*)", "", a)
    return [a, b, c]


def _segmentos(t: str) -> list[str]:
    t = re.sub(r"[(){}]", ";", t)
    return [s.strip() for s in _SEPARADORES.split(t) if s.strip()]


def _base(palabra: str) -> str:
    w = palabra.strip().replace("\\", "/")
    w = w.rsplit("/", 1)[-1] if "/" in w and not w.startswith("$") else w
    for ext in (".exe", ".com", ".cmd", ".bat"):
        if w.endswith(ext):
            return w[: -len(ext)]
    return w


def _recursivo(tokens: list[str]) -> bool:
    return any(
        tk in ("--recursive", "/s") or _RECURSIVO_UNIX.match(tk) or _RECURSIVO_PS.match(tk)
        for tk in tokens
    )


def _es_ruta(tk: str) -> bool:
    corta = len(tk) == 2 and tk[0] == "/" and tk[1].isalpha()
    return not (tk.startswith("-") or tk in ("/", "") or corta)


def _tok_norm(tk: str) -> str:
    return _restaurar(tk).replace("\\", "/").strip("<>=,")


def _dentro_de_raiz(tk: str, raiz: Path | None) -> bool:
    """Ruta relativa, sin globs ni variables, que cae dentro de la raíz y no es la raíz."""
    if raiz is None:
        return False
    tk = _tok_norm(tk)
    if re.search(r"[*?\[\]$%~]", tk) or tk.startswith(("/", "-")) or re.match(r"^[a-z]:", tk):
        return False
    try:
        r = resolver_ruta(raiz, tk)
    except PermissionError:
        return False
    return os.path.realpath(r) != os.path.realpath(raiz)


_GLOB_CHARS = re.compile(r"[*?\[]")
_BUSCADORES = ("grep", "egrep", "fgrep", "rg", "ag", "ack")
_DIRS_RUIDO = {".git", "node_modules", ".venv", "venv", "__pycache__"}


def _glob_toca_secreto(tk: str, raiz: Path | None) -> bool:
    """True si un comodín del argumento (`.e*`, `.en?`, `.e[n]v`) alcanza un archivo de secretos."""
    if raiz is None:
        return False
    t = _tok_norm(tk).replace("\\", "/").split("=")[-1].lstrip("@")
    if not _GLOB_CHARS.search(t) or t.startswith(("/", "~")) or re.match(r"^[a-z]:", t, re.I):
        return False
    patron = t[2:] if t.startswith("./") else t
    carpeta, _, nombre = patron.rpartition("/")
    if ".." in carpeta.split("/") or not nombre:
        return False
    try:
        entradas = [x.name for x in (Path(raiz) / carpeta).iterdir()]
    except (OSError, ValueError):
        return False
    for e in entradas:
        if e.startswith(".") and not nombre.startswith("."):
            continue  # como en bash, `*` no cubre los archivos ocultos
        if fnmatch.fnmatchcase(e.lower(), nombre.lower()) and es_secreto(
            Path(e), codigo_no_cuenta=True
        ):
            return True
    return False


def _proyecto_con_secretos(raiz: Path | None) -> bool:
    """True si el proyecto (hasta 4 niveles) contiene archivos o carpetas de secretos."""
    if raiz is None:
        return False
    base = str(raiz)
    visto = 0
    for d, dirs, files in os.walk(base):
        dirs[:] = [x for x in dirs if x not in _DIRS_RUIDO]
        if d[len(base) :].count(os.sep) >= 4:
            dirs[:] = []
        for nombre in files + dirs:
            visto += 1
            if visto > 5000:
                return False
            if es_secreto(Path(nombre), codigo_no_cuenta=True):
                return True
    return False


def _clasificar_ruta(
    tk: str, raiz: Path | None, acum: _Acum, *, escribe: bool, borra: bool = False
) -> None:
    t = _tok_norm(tk).lower()
    if not t or (t.startswith("-") and not t.startswith("-/")):
        return
    if ".planb" in t or "planb_home" in t or "planb-token" in t:
        acum.add(_BLOQUEADO, "toca los datos internos de Plan B (.planb)")
        return
    h = str(home()).replace("\\", "/").lower()
    if h and h in t:
        acum.add(_BLOQUEADO, "toca la carpeta de datos de Plan B")
        return
    if _glob_toca_secreto(tk, raiz):
        acum.add(_BLOQUEADO, "un comodín alcanza un archivo de secretos o credenciales")
        return
    # un argumento suelto como "token" no es un archivo; el criterio difuso solo vale para rutas
    parece_ruta = " " not in t and ("/" in t or "." in t.rsplit("/", 1)[-1])
    if es_secreto(Path(t), codigo_no_cuenta=True, difuso=parece_ruta):
        acum.add(_BLOQUEADO, "nombra un archivo de secretos o credenciales")
        return
    if _LEE_SECRETO_SISTEMA.search(t):
        acum.add(_BLOQUEADO, "lee credenciales o memoria del sistema")
        return
    if t.startswith("//") and not t.startswith("//."):
        acum.add(_PELIGROSO, "usa una ruta de red (UNC)")
    if escribe and (_SISTEMA.match(t) or _ARCHIVO_SISTEMA.search(t) or re.match(r"^~/\.", t)):
        acum.add(_BLOQUEADO, "escribe en carpetas o archivos del sistema o del perfil")
        return
    if borra and (
        _SISTEMA.match(t) or t in ("~", "~/", "$home", "%userprofile%", ".", "..", "./", "../")
    ):
        acum.add(_BLOQUEADO, "borra una carpeta del sistema, del perfil o la raíz del proyecto")
        return
    if not _es_ruta(t):
        return
    absoluta = (
        t.startswith(("/", "~"))
        or bool(re.match(r"^[a-z]:", t))
        or t.startswith(("$home", "$env:", "%"))
    )
    sube = ".." in t.split("/")
    if absoluta or sube:
        if raiz is not None and absoluta and not t.startswith(("~", "$", "%")):
            try:
                if _dentro(os.path.realpath(raiz), os.path.realpath(t)):
                    return
            except (OSError, ValueError):
                pass
        acum.add(
            _PELIGROSO,
            "escribe fuera del proyecto" if escribe else "se refiere a rutas fuera del proyecto",
        )


_ESCRITORES = {
    "tee",
    "cp",
    "copy",
    "mv",
    "move",
    "ren",
    "rename",
    "xcopy",
    "robocopy",
    "install",
    "ln",
    "mklink",
    "set-content",
    "add-content",
    "out-file",
    "new-item",
    "ni",
    "mkdir",
    "md",
    "touch",
    "truncate",
    "ac",
    "mi",
    "cpi",
    "copy-item",
    "move-item",
    "rename-item",
    "rni",
    "expand-archive",
    "unzip",
    "7z",
    "7za",
    "chmod",
    "chown",
    "chgrp",
    "patch",
    "curl",
    "wget",
    "iwr",
    "irm",
    "invoke-webrequest",
    "invoke-restmethod",
    "certutil",
    "scp",
    "rsync",
    "dd",
    "export-csv",
    "set-itemproperty",
    "sp",
    "si",
    "set-item",
}
_REDIRECCION = re.compile(r"(?:\d*|&)>{1,2}\s*([^\s>&|;]+)")
_REDIR_TOKEN = re.compile(r"\d*>{1,2}&\d+|&?\d*>{1,2}\s*[^\s>&|;]*")
_LECTURA_REG = {
    "get-itemproperty",
    "get-childitem",
    "gp",
    "gci",
    "ls",
    "dir",
    "get-item",
    "gi",
    "reg",
}
_REGISTRO = re.compile(r"\bhk(?:lm|cu|cr|u|cc)\b[:/]|registry::")
_RAIZ_O_GLOB = {
    "/",
    "~",
    "*",
    ".",
    "..",
    "/*",
    "./*",
    "~/*",
    "../*",
    "$home",
    "%userprofile%",
    "\\",
    "c:",
    "c:/",
    "c:/*",
}
_CODIGO_BLOQ = re.compile(
    r"\brmtree\b|\brimraf\b|\brm(?:dir)?sync\b|\bfs\.rm\(|/dev/(?:tcp|udp)/|rm\s+-[a-z]*r[a-z]*f?\s+/"
)
_CODIGO_RIESGO = re.compile(
    r"os\.(?:system|popen|exec\w*|remove|unlink|rmdir)|subprocess|child_process|__import__|\bsocket\b|urllib|requests\.|http\.client|ctypes|winreg|\bsystem\(|\beval\(|\bexec\(|shutil|pathlib|open\("
)
_PIP_LECTURA = {
    "list",
    "show",
    "freeze",
    "check",
    "--version",
    "-v",
    "-h",
    "--help",
    "help",
    "inspect",
    "config",
    "debug",
    "index",
}


def _planos(tokens: list[str]) -> list[str]:
    """Argumentos que no son banderas."""
    return [
        t
        for t in tokens
        if t and not t.startswith("-") and not (len(t) == 2 and t[0] == "/" and t[1].isalpha())
    ]


def _saltar_opciones(w: str, tokens: list[str]) -> list[str]:
    i = 0
    con_valor = {
        "xargs": {"-n", "-i", "-l", "-p", "-s", "-d", "-e", "-a"},
        "wsl": {"-d", "-u", "-e", "--distribution", "--user"},
        "nice": {"-n"},
        "ionice": {"-c", "-n"},
        "timeout": {"-s", "-k"},
        "stdbuf": set(),
        "watch": {"-n", "-d"},
    }.get(w, set())
    while i < len(tokens):
        tk = tokens[i]
        if w == "env" and ("=" in tk or tk.startswith("-")):
            i += 1
        elif tk in con_valor:
            i += 2
        elif (
            tk.startswith("-")
            or (w in ("timeout", "nice") and re.fullmatch(r"\d+(\.\d+)?[smhd]?", tk))
            or (w == "start" and (tk.startswith("/") or tk in ("/b", "/wait", "/min")))
        ):
            i += 1
        else:
            break
    return tokens[i:]


def _evaluar(texto: str, raiz: Path | None, acum: _Acum, depth: int) -> None:
    if depth > 6:
        acum.add(_PELIGROSO, "tiene demasiados niveles de comandos anidados")
        return
    if "\x00" in texto:
        acum.add(_BLOQUEADO, "contiene un byte nulo")
        return
    t = _prelim(_restaurar(texto))
    if "/dev/tcp/" in t or "/dev/udp/" in t:
        acum.add(_BLOQUEADO, "abre una conexión de red desde el intérprete (/dev/tcp)")
    if re.search(
        r"downloadstring|downloadfile|net\.webclient|invoke-expression|\biex\b|amsi|reflection\.assembly",
        t,
    ):
        acum.add(_BLOQUEADO, "ejecuta texto como código (Invoke-Expression o descarga en memoria)")
    if re.search(r"(?:^|\s)-(?:e|ec|enc|encodedcommand)\s+[a-z0-9+/=]{12,}", t):
        acum.add(_BLOQUEADO, "usa un comando codificado en base64 (-enc)")
    if _A_SHELL.search(t):
        acum.add(_BLOQUEADO, "envía texto por una tubería a un intérprete (como curl | sh)")
    if _A_INTERPRETE.search(t):
        if _RED_EN_SUBST.search(t):
            acum.add(_BLOQUEADO, "ejecuta como código lo que descarga de la red")
        else:
            acum.add(_PELIGROSO, "envía texto por una tubería a un intérprete de código")
    if _HEREDOC_SHELL.search(t):
        acum.add(_BLOQUEADO, "entrega código a un intérprete por la entrada estándar")
    if _CAMBIA_ENTORNO.search(t):
        acum.add(_PELIGROSO, "cambia PATH u otra variable que decide qué programa se ejecuta")
    if _ENLACES_PS.search(t):
        acum.add(_PELIGROSO, "crea enlaces simbólicos, junctions o enlaces duros")
    if _OFUSCACION.search(t):
        acum.add(_PELIGROSO, "arma texto con códigos o base64; no se puede verificar qué ejecuta")
    sin_subs, internos = _extraer_subs(t)
    for ic in internos:
        eco = re.match(r"\s*(?:echo|printf|write-output|write-host|cat)\s+(.*)", ic, re.S)
        if eco:  # lo que imprime una sustitución puede acabar ejecutándose
            _evaluar(eco.group(1), raiz, acum, depth + 1)
        if _RED_EN_SUBST.search(ic) and _EJECUTORES.search(sin_subs + " " + t):
            acum.add(_BLOQUEADO, "ejecuta lo que descarga de la red")
        _evaluar(ic, raiz, acum, depth + 1)
    vistos = set()
    for v in _variantes(sin_subs):
        if v in vistos:
            continue
        vistos.add(v)
        for seg in _segmentos(v):
            _redirecciones(seg, raiz, acum)
            limpio = _REDIR_TOKEN.sub(" ", seg)
            _segmento(limpio.split(), limpio, raiz, acum, depth)


def _redirecciones(seg: str, raiz: Path | None, acum: _Acum) -> None:
    for m in _REDIRECCION.finditer(seg):
        destino = m.group(1)
        if destino in ("/dev/null", "nul", "$null", "$dyn") or destino.startswith("&"):
            if destino == "$dyn":
                acum.add(_PELIGROSO, "redirige a un destino armado con variables")
            continue
        _clasificar_ruta(destino, raiz, acum, escribe=True)


def _segmento(tokens: list[str], seg: str, raiz: Path | None, acum: _Acum, depth: int) -> None:
    while tokens and re.match(r"^[a-z_][a-z0-9_]*=", tokens[0]):
        nombre = tokens.pop(0).split("=", 1)[0]
        if nombre.startswith(
            ("ld_", "dyld_", "python", "node_", "git_", "bash_env", "env", "ifs", "prompt_command")
        ) or nombre in ("path", "pathext", "comspec", "shell", "home", "userprofile"):
            acum.add(_PELIGROSO, f"cambia la variable {nombre.upper()} antes de ejecutar")
    if tokens and _base(tokens[0]) in _CONTROL:
        resto = tokens[1:]
        for i, tk in enumerate(resto):
            if _base(tk) in _PALABRAS_DE_RIESGO:
                _segmento(resto[i:], " ".join(resto[i:]), raiz, acum, depth)
                break
        return
    while tokens:
        w = _base(tokens[0])
        if w not in _ENVOLTURAS:
            break
        if w in ("sudo", "doas"):
            acum.add(_BLOQUEADO, "pide privilegios de administrador")
        if w == ".":
            acum.add(_PELIGROSO, "ejecuta un script en el intérprete actual")
        if w in (
            "start",
            "start-process",
            "saps",
            "start-job",
            "invoke-command",
            "icm",
            "wsl",
            "watch",
            "busybox",
        ):
            acum.add(_PELIGROSO, f"`{w}` lanza otro programa")
        tokens = _saltar_opciones(w, tokens[1:])
    if not tokens:
        return
    w, rest = _base(tokens[0]), tokens[1:]
    if tokens[0].lower().endswith((".sh", ".bat", ".cmd", ".ps1", ".vbs", ".wsf", ".scr")):
        acum.add(_PELIGROSO, "ejecuta un script cuyo contenido no se ve en el comando")
    if _REGISTRO.search(seg) and w not in _LECTURA_REG:
        acum.add(_BLOQUEADO, "escribe en el registro de Windows")
    if w.startswith(("$", "%")) or "$dyn" in w:
        if _recursivo(rest) or any(t in _RAIZ_O_GLOB for t in rest):
            acum.add(_BLOQUEADO, "arma el comando con variables y pide borrado o una ruta raíz")
        else:
            acum.add(
                _PELIGROSO, "el nombre del comando se arma con variables; no se puede verificar"
            )
        return _generico(rest, raiz, acum, False)
    if w in _BLOQ_SIEMPRE or w.startswith(("mkfs", "mke2fs", "mkntfs")):
        acum.add(_BLOQUEADO, f"`{w}` está en la lista de bloqueo absoluto")
        return
    if w == "init" and rest[:1] in (["0"], ["6"], ["1"], ["s"]):
        acum.add(_BLOQUEADO, "init cambia el nivel de ejecución o apaga el equipo")
    if w in ("nc", "ncat", "netcat", "socat") and any(
        t in ("-e", "-c", "--exec", "--sh-exec", "-l", "-lp", "-lvp") or t.startswith("exec:")
        for t in rest
    ):
        acum.add(_BLOQUEADO, f"`{w}` abre una consola remota o escucha conexiones")
    if (
        w in _BUSCADORES
        and (w in ("rg", "ag", "ack") or _recursivo(rest))
        and _proyecto_con_secretos(raiz)
    ):
        acum.add(
            _PELIGROSO, "busca de forma recursiva en un proyecto que contiene archivos de secretos"
        )
    if w in _BORRAR:
        return _borrado(w, rest, raiz, acum)
    if w in _SHELLS:
        return _intermediario(w, rest, raiz, acum, depth)
    if w == "cmd":
        idx = next((i for i, tk in enumerate(rest) if tk in ("/c", "/k", "/r")), None)
        if idx is None:
            acum.add(_PELIGROSO, "abre una consola de cmd")
            return
        acum.add(_PELIGROSO, "ejecuta otro comando con cmd /c")
        return _evaluar(" ".join(rest[idx + 1 :]), raiz, acum, depth + 1)
    if w in _PS:
        return _powershell(rest, raiz, acum, depth)
    if w == "find":
        if "-delete" in rest:
            acum.add(_BLOQUEADO, "find -delete borra de forma recursiva")
        for i, tk in enumerate(rest):
            if tk in ("-exec", "-execdir", "-ok", "-okdir"):
                acum.add(_PELIGROSO, "find ejecuta un comando por cada archivo")
                _evaluar(" ".join(rest[i + 1 :]), raiz, acum, depth + 1)
    elif w == "eval":
        if "$" in seg.split("eval", 1)[-1]:
            acum.add(_BLOQUEADO, "eval sobre texto armado con variables o sustituciones")
        else:
            acum.add(_PELIGROSO, "eval ejecuta texto como código")
            _evaluar(" ".join(rest), raiz, acum, depth + 1)
        return
    elif w in ("source", "."):
        acum.add(_PELIGROSO, "ejecuta un script en el intérprete actual")
    elif w == "dd":
        destinos = [t for t in rest if t.startswith("of=")]
        if any(_SISTEMA.match(_tok_norm(t[3:])) for t in destinos):
            acum.add(_BLOQUEADO, "dd escribe sobre un dispositivo o carpeta del sistema")
        elif destinos:
            acum.add(_PELIGROSO, "dd escribe de forma cruda")
    elif w in ("chmod", "chown", "chgrp", "icacls", "takeown", "attrib", "cacls", "setfacl"):
        acum.add(_PELIGROSO, "cambia permisos o propietario")
        if (_recursivo(rest) or "/t" in rest) and not all(
            _dentro_de_raiz(t, raiz) for t in _planos(rest)[1:] or ["/"]
        ):
            acum.add(
                _BLOQUEADO,
                "cambia permisos de forma recursiva fuera de una subcarpeta del proyecto",
            )
    elif w in ("kill", "pkill", "killall", "taskkill", "stop-process", "tskill"):
        acum.add(_PELIGROSO, "termina procesos")
        if "-1" in rest or ("/im" in rest and "*" in rest):
            acum.add(_BLOQUEADO, "termina todos los procesos")
    elif w == "reg":
        sub = rest[0] if rest else ""
        if sub in ("add", "delete", "import", "load", "unload", "restore", "copy", "save"):
            acum.add(_BLOQUEADO, "modifica el registro de Windows (reg)")
        elif sub != "query":
            acum.add(_PELIGROSO, "usa reg con un subcomando no reconocido")
    elif w == "sc":
        sub = rest[0] if rest else ""
        if sub in (
            "create",
            "config",
            "delete",
            "stop",
            "start",
            "failure",
            "description",
            "sdset",
            "pause",
            "continue",
        ):
            acum.add(_BLOQUEADO, "modifica servicios de Windows (sc)")
        elif sub != "query":
            acum.add(
                _BLOQUEADO, "`sc` puede escribir archivos (alias de Set-Content) o tocar servicios"
            )
    elif w in ("net", "net1"):
        sub = rest[0] if rest else ""
        if sub in (
            "user",
            "localgroup",
            "accounts",
            "share",
            "use",
            "group",
            "config",
            "start",
            "stop",
            "session",
            "send",
            "time",
        ):
            acum.add(_BLOQUEADO, "cambia cuentas, recursos compartidos o servicios (net)")
        else:
            acum.add(_PELIGROSO, "usa net con red o cuentas")
    elif w in ("systemctl", "service"):
        sub = next(iter(_planos(rest)), "")
        if sub not in (
            "status",
            "is-active",
            "is-enabled",
            "list-units",
            "list-unit-files",
            "show",
            "cat",
        ):
            acum.add(_BLOQUEADO, "cambia servicios del sistema")
    elif w in ("ln", "mklink", "fsutil"):
        acum.add(_PELIGROSO, "crea enlaces o cambia el sistema de archivos")
    elif w in ("awk", "gawk", "mawk", "nawk"):
        cod = _restaurar(seg)
        if _CODIGO_BLOQ.search(cod):
            acum.add(_BLOQUEADO, "awk ejecuta un borrado recursivo")
        elif re.search(r"system\s*\(|\|\s*\"|getline|print\s*>", cod):
            acum.add(_PELIGROSO, "awk ejecuta comandos o escribe archivos")
    elif w == "tar" and any(
        re.match(r"^--(?:checkpoint-action|to-command|use-compress-program|rsh-command)", t)
        for t in rest
    ):
        acum.add(_BLOQUEADO, "tar ejecuta programas desde sus opciones")
    elif w == "rsync" and any(t in ("-e", "--rsh") or t.startswith(("--rsh=", "-e")) for t in rest):
        acum.add(_BLOQUEADO, "rsync ejecuta un programa remoto desde sus opciones")
    elif w == "git":
        _git(rest, raiz, acum)
    elif w == "gh":
        if any(
            t
            in (
                "delete",
                "merge",
                "create",
                "upload",
                "set",
                "run",
                "edit",
                "close",
                "transfer",
                "rename",
                "archive",
                "push",
            )
            for t in rest
        ):
            acum.add(_BLOQUEADO, "gh publica o cambia cosas en GitHub; hazlo tú desde tu cuenta")
        else:
            acum.add(_PELIGROSO, "gh usa la red")
    elif w in ("pip", "pip3", "pipx") or (
        w.startswith("python") and rest[:2] and rest[0] == "-m" and rest[1] == "pip"
    ):
        sub_args = rest[2:] if w.startswith("python") else rest
        sub = next(iter(_planos(sub_args)), "")
        if sub and sub not in _PIP_LECTURA:
            acum.add(_PELIGROSO, "instala o cambia paquetes de Python")
    elif w in _GESTORES:
        sub = next(iter(_planos(rest)), "")
        if re.fullmatch(_GESTORES[w], sub):
            acum.add(
                _BLOQUEADO if sub == "publish" else _PELIGROSO,
                "publica un paquete" if sub == "publish" else "instala o cambia dependencias",
            )
    elif w in _INSTALAR:
        if w == "twine":
            acum.add(_BLOQUEADO, "sube paquetes a un índice público; hazlo tú")
        else:
            acum.add(_PELIGROSO, "instala software")
    elif w in _INTERPRETES_CODIGO or w.startswith(("python", "node")):
        _interprete(rest, seg, acum)
    elif w == "docker" and rest[:1] == ["push"]:
        acum.add(_BLOQUEADO, "docker push sube imágenes fuera del PC; hazlo tú")
    if w in _RED:
        acum.add(_PELIGROSO, f"`{w}` usa la red")
        if w == "certutil" and re.search(
            r"urlcache|urlfetch|verifyctl|-decode|-encode|-exportpfx", seg
        ):
            acum.add(_BLOQUEADO, "certutil descarga o decodifica archivos")
    _generico(
        rest,
        raiz,
        acum,
        w in _ESCRITORES
        or (w == "sed" and any(t.startswith("-i") for t in rest))
        or (w == "tar" and any(re.match(r"^-?[a-z]*x[a-z]*$", t) for t in rest[:1]))
        or (w == "perl" and any(t.startswith("-i") for t in rest)),
    )


def _generico(args: list[str], raiz: Path | None, acum: _Acum, escribe: bool) -> None:
    for tk in args:
        if tk.startswith("-") and "=" not in tk:
            continue
        valor = tk.split("=", 1)[1] if tk.startswith("-") else tk
        if tk.startswith("-") and "/" not in _tok_norm(valor):
            continue  # --format=%H no es una ruta
        _clasificar_ruta(valor, raiz, acum, escribe=escribe)


def _borrado(w: str, rest: list[str], raiz: Path | None, acum: _Acum) -> None:
    objetivos = _planos(rest)
    if "--no-preserve-root" in rest:
        acum.add(_BLOQUEADO, "rm --no-preserve-root")
    for tk in objetivos:
        _clasificar_ruta(tk, raiz, acum, escribe=True, borra=True)
    if _recursivo(rest) or w == "rimraf":
        if objetivos and all(_dentro_de_raiz(_tok_norm(t), raiz) for t in objetivos):
            acum.add(_PELIGROSO, "borra carpetas de forma recursiva dentro del proyecto")
        else:
            acum.add(_BLOQUEADO, "borrado recursivo fuera de una subcarpeta explícita del proyecto")
    elif any(_tok_norm(t) in _RAIZ_O_GLOB for t in objetivos) or not objetivos:
        acum.add(_BLOQUEADO, "borra la raíz, el perfil o todo con un comodín")
    else:
        acum.add(_PELIGROSO, "borra archivos")


def _intermediario(w: str, rest: list[str], raiz: Path | None, acum: _Acum, depth: int) -> None:
    for i, tk in enumerate(rest):
        if tk.startswith("-") and not tk.startswith("--") and "c" in tk:
            acum.add(_PELIGROSO, f"ejecuta otro comando con {w} -c")
            return _evaluar(" ".join(rest[i + 1 :]), raiz, acum, depth + 1)
    acum.add(_PELIGROSO, f"ejecuta un script con {w}; su contenido no se ve en el comando")
    _generico(rest, raiz, acum, False)


def _powershell(rest: list[str], raiz: Path | None, acum: _Acum, depth: int) -> None:
    con_valor = {
        "executionpolicy",
        "ep",
        "windowstyle",
        "w",
        "inputformat",
        "outputformat",
        "version",
        "configurationname",
        "workingdirectory",
        "psconsolefile",
    }
    i, payload = 0, None
    while i < len(rest):
        tk = rest[i]
        if not tk.startswith("-"):
            payload = " ".join(rest[i:])
            break
        nombre = tk[1:]
        if nombre and ("encodedcommand".startswith(nombre) or nombre == "ec"):
            acum.add(_BLOQUEADO, "powershell -enc: comando codificado")
            return
        if nombre in con_valor:
            valor = rest[i + 1] if i + 1 < len(rest) else ""
            if nombre in ("executionpolicy", "ep") and valor in ("bypass", "unrestricted"):
                acum.add(_PELIGROSO, "desactiva la política de ejecución de PowerShell")
            if nombre in ("windowstyle", "w") and valor == "hidden":
                acum.add(_PELIGROSO, "oculta la ventana de PowerShell")
            i += 2
            continue
        if nombre in ("file", "f"):
            acum.add(
                _PELIGROSO, "ejecuta un script de PowerShell; su contenido no se ve en el comando"
            )
            return _generico(rest[i + 1 :], raiz, acum, False)
        if nombre and "command".startswith(nombre):
            payload = " ".join(rest[i + 1 :])
            break
        i += 1
    if payload:
        acum.add(_PELIGROSO, "ejecuta otro comando con PowerShell")
        _evaluar(payload, raiz, acum, depth + 1)
    else:
        acum.add(_PELIGROSO, "abre PowerShell")


def _interprete(rest: list[str], seg: str, acum: _Acum) -> None:
    seg = _restaurar(seg)
    if any(tk in ("-c", "-e", "-p", "-pe", "-r", "--eval", "--print", "--exec") for tk in rest):
        acum.add(_PELIGROSO, "ejecuta código escrito en la propia línea")
        if _CODIGO_BLOQ.search(seg):
            acum.add(_BLOQUEADO, "el código en línea borra de forma recursiva o abre una conexión")
        elif _CODIGO_RIESGO.search(seg):
            acum.add(_PELIGROSO, "el código en línea toca archivos, procesos o la red")
    if (
        rest[:1] == ["-m"]
        and len(rest) > 1
        and rest[1]
        in (
            "http.server",
            "http",
            "ensurepip",
            "venv",
            "smtpd",
            "webbrowser",
            "ftplib",
            "code",
            "idlelib",
        )
    ):
        acum.add(_PELIGROSO, f"python -m {rest[1]} abre red o modifica el entorno")


def _git(rest: list[str], raiz: Path | None, acum: _Acum) -> None:
    i = 0
    while i < len(rest) and rest[i].startswith("-"):
        if rest[i] in ("-c", "--config-env") and i + 1 < len(rest):
            if _GIT_CONFIG_PELIGROSA.search(rest[i + 1]):
                acum.add(
                    _BLOQUEADO,
                    "git -c cambia una opción que ejecuta programas (ssh, editor, hooks, alias)",
                )
            i += 2
        elif rest[i] in ("-C", "--git-dir", "--work-tree", "--namespace"):
            i += 2
        else:
            i += 1
    sub, args = (rest[i], rest[i + 1 :]) if i < len(rest) else ("", [])
    if sub == "push":
        acum.add(_BLOQUEADO, "git push: el push lo haces tú, no Plan B")
    elif sub in (
        "clone",
        "fetch",
        "pull",
        "remote",
        "submodule",
        "ls-remote",
        "archive",
        "send-email",
        "request-pull",
        "svn",
        "lfs",
    ):
        acum.add(_PELIGROSO, f"git {sub} usa la red o cambia remotos")
    elif sub == "reset" and "--hard" in args:
        acum.add(_PELIGROSO, "git reset --hard descarta cambios sin respaldo")
    elif sub in (
        "clean",
        "filter-branch",
        "rebase",
        "gc",
        "prune",
        "update-ref",
        "replace",
        "config",
        "rm",
    ):
        acum.add(_PELIGROSO, f"git {sub} borra o reescribe datos o configuración")
    elif (sub == "checkout" and any(a in ("-f", "--force", ".") for a in args)) or (
        sub == "restore" and "." in args
    ):
        acum.add(_PELIGROSO, "descarta cambios locales")
    elif sub in ("stash", "branch", "reflog", "tag", "worktree") and any(
        a in ("drop", "clear", "-d", "-D", "-f", "expire", "remove", "prune", "--delete")
        for a in args
    ):
        acum.add(_PELIGROSO, f"git {sub} borra datos")
    elif sub not in _GIT_CONOCIDOS:
        acum.add(_PELIGROSO, "subcomando de git desconocido o alias; puede ejecutar cualquier cosa")
    _generico(args, raiz, acum, False)


def validar_comando(comando: str, *, raiz: Path | None = None) -> tuple[str, list[str]]:
    """Clasifica un comando como "bloqueado", "peligroso" o "normal" con los motivos.

    `raiz` es opcional: con ella, el borrado recursivo de subcarpetas explícitas del
    proyecto baja de "bloqueado" a "peligroso".
    """
    acum = _Acum()
    try:
        if not isinstance(comando, str) or not comando.strip():
            return _PELIGROSO, ["el comando está vacío"]
        if len(comando) > MAX_LARGO_COMANDO:
            return _PELIGROSO, ["el comando es demasiado largo para revisarlo"]
        _evaluar(comando, raiz, acum, 0)
    except Exception as e:  # ante un fallo del analizador, nunca "normal"
        acum.add(_PELIGROSO, f"no se pudo analizar el comando ({type(e).__name__})")
    nivel = acum.nivel()
    motivos = [m for n, m in acum.items if n == nivel] or []
    if nivel != _BLOQUEADO:
        motivos = [m for _, m in acum.items]
    return nivel, motivos


# ---------------------------------------------------------------- API: token, cookie, CSRF, middleware

# La redirección OAuth llega desde otro sitio: la cookie SameSite=Strict no viaja en ella y el
# navegador la marca cross-site. Es la única ruta de /api sin cookie; se protege con el `state`
# de un solo uso que valida el registro de conectores (ver SEGURIDAD.md) y sigue exigiendo Host local.
RUTA_CALLBACK = re.compile(r"^/api/conectores/[a-z][a-z0-9_]{0,63}/callback$")

CSP = "default-src 'self'; connect-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; frame-ancestors 'none'"
METODOS_QUE_CAMBIAN = {"POST", "PUT", "PATCH", "DELETE"}


def _restringir_permisos(ruta: Path) -> None:
    with contextlib.suppress(OSError):
        os.chmod(ruta, stat.S_IRUSR | stat.S_IWUSR)
    if _WINDOWS:  # (verificar en Windows)
        import subprocess

        usuario = os.environ.get("USERNAME", "")
        if usuario:
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                subprocess.run(
                    ["icacls", str(ruta), "/inheritance:r", "/grant:r", f"{usuario}:F"],
                    capture_output=True,
                    timeout=10,
                    check=False,
                    stdin=subprocess.DEVNULL,
                )


def _error_json(que: str, por_que: str, como: str, codigo: str) -> bytes:
    return json.dumps(
        {"error": {"que": que, "por_que": por_que, "como": como, "codigo": codigo}},
        ensure_ascii=False,
    ).encode()


class Auth:
    """Token de instalación, cookie de sesión y valor CSRF derivados con HMAC."""

    def __init__(self, home_dir: Path, puerto: int = PUERTO) -> None:
        self.home = Path(home_dir)
        self.puerto = puerto
        self.hosts = (f"127.0.0.1:{puerto}", f"localhost:{puerto}")
        self.origenes = (f"http://127.0.0.1:{puerto}", f"http://localhost:{puerto}")
        self._token: str | None = None
        self._fallos: list[float] = []

    def crear_o_leer_token(self) -> str:
        if self._token:
            return self._token
        ruta = self.home / "token"
        self.home.mkdir(parents=True, exist_ok=True)
        if ruta.exists():
            valor = ruta.read_text(encoding="utf-8").strip()
            if len(valor) >= 32:
                self._token = valor
                return valor
        valor = secrets.token_urlsafe(32)
        fd = os.open(ruta, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(valor)
        _restringir_permisos(ruta)
        self._token = valor
        return valor

    def _derivar(self, etiqueta: bytes, extra: bytes = b"") -> str:
        clave = self.crear_o_leer_token().encode()
        return hmac.new(clave, etiqueta + b"\x00" + extra, hashlib.sha256).hexdigest()

    def verificar_token(self, candidato: str | None) -> bool:
        if not candidato:
            return False
        return hmac.compare_digest(candidato.encode(), self.crear_o_leer_token().encode())

    def valor_cookie(self) -> str:
        return self._derivar(b"cookie")

    def verificar_cookie(self, valor: str | None) -> bool:
        if not valor:
            return False
        return hmac.compare_digest(valor.encode(), self.valor_cookie().encode())

    def csrf_para(self, valor_cookie: str | None) -> str:
        return self._derivar(b"csrf", (valor_cookie or "").encode())

    def verificar_csrf(self, valor_cookie: str | None, cabecera: str | None) -> bool:
        if not valor_cookie or not cabecera:
            return False
        return hmac.compare_digest(cabecera.encode(), self.csrf_para(valor_cookie).encode())

    def enlace_de_entrada(self) -> str:
        return f"http://127.0.0.1:{self.puerto}/entrar?t={self.crear_o_leer_token()}"

    def _demasiados_fallos(self) -> bool:
        ahora = time.monotonic()
        self._fallos = [t for t in self._fallos if ahora - t < 60]
        return len(self._fallos) >= 10

    def middleware_http(self) -> type:
        """Clase ASGI lista para `app.add_middleware(auth.middleware_http())`."""
        auth = self

        class MiddlewareSeguridad(_MiddlewareBase):
            _auth = auth

        return MiddlewareSeguridad


def crear_auth(home_dir: Path | None = None, puerto: int = PUERTO) -> Auth:
    return Auth(home_dir if home_dir is not None else home(), puerto)


class _CuerpoGrande(Exception):
    pass


def _cabecera(scope: dict, nombre: bytes) -> list[str]:
    return [v.decode("latin-1") for k, v in scope.get("headers", []) if k == nombre]


def _cookie(scope: dict, nombre: str) -> str | None:
    for crudo in _cabecera(scope, b"cookie"):
        for par in crudo.split(";"):
            k, _, v = par.strip().partition("=")
            if k == nombre:
                return v
    return None


class _MiddlewareBase:
    _auth: Auth

    def __init__(self, app: Callable) -> None:
        self.app = app

    async def __call__(
        self, scope: dict, receive: Callable, send: Callable[[dict], Awaitable[None]]
    ) -> None:
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] != "http":
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            return None
        auth = self._auth
        ruta, metodo = scope.get("path", "/"), scope.get("method", "GET").upper()
        estado = {"iniciada": False}

        async def responder(codigo: int, que: str, por_que: str, como: str, id_: str, extra=()):
            cuerpo = _error_json(que, por_que, como, id_)
            await enviar(
                {
                    "type": "http.response.start",
                    "status": codigo,
                    "headers": [
                        (b"content-type", b"application/json; charset=utf-8"),
                        (b"content-length", str(len(cuerpo)).encode()),
                        *extra,
                    ],
                }
            )
            await enviar({"type": "http.response.body", "body": cuerpo})

        async def enviar(msg: dict) -> None:
            if msg["type"] == "http.response.start":
                estado["iniciada"] = True
                cab = [
                    (k, v)
                    for k, v in msg.get("headers", [])
                    if k.lower() not in (b"server", b"x-powered-by")
                ]
                cab += [
                    (b"content-security-policy", CSP.encode()),
                    (b"x-content-type-options", b"nosniff"),
                    (b"referrer-policy", b"no-referrer"),
                    (b"x-frame-options", b"DENY"),
                    (b"cross-origin-resource-policy", b"same-origin"),
                ]
                if ruta.startswith("/api") or ruta == "/entrar":
                    cab = [(k, v) for k, v in cab if k.lower() != b"cache-control"] + [
                        (b"cache-control", b"no-store")
                    ]
                msg = {**msg, "headers": cab}
            await send(msg)

        hosts = _cabecera(scope, b"host")
        if len(hosts) != 1 or hosts[0].lower() not in auth.hosts:
            return await responder(
                403,
                "La petición llegó con un Host no permitido.",
                "Plan B solo responde a 127.0.0.1 y localhost; otro nombre puede ser un ataque de DNS rebinding.",
                f"Abre Plan B desde http://127.0.0.1:{auth.puerto}.",
                "host_no_permitido",
            )
        if len(ruta) > 2048 or len(scope.get("query_string", b"")) > 8192:
            return await responder(
                414,
                "La dirección es demasiado larga.",
                "Pasa del límite que acepta Plan B.",
                "Acórtala.",
                "uri_larga",
            )

        cookie = _cookie(scope, NOMBRE_COOKIE)
        if ruta == "/entrar":
            return await self._entrar(scope, metodo, responder, enviar)

        origenes = _cabecera(scope, b"origin")
        if origenes and (len(origenes) != 1 or origenes[0] not in auth.origenes):
            return await responder(
                403,
                "La petición viene de otro origen.",
                "Plan B rechaza peticiones que no salen de su propia página.",
                "Usa la app de Plan B abierta desde su acceso directo.",
                "origen_no_permitido",
            )
        if metodo in METODOS_QUE_CAMBIAN:
            if not origenes:
                return await responder(
                    403,
                    "La petición no trae Origin.",
                    "Las peticiones que cambian datos deben declarar de qué página vienen.",
                    "Recarga la página de Plan B e inténtalo de nuevo.",
                    "sin_origen",
                )
            if not auth.verificar_cookie(cookie):
                return await responder(
                    401,
                    "No hay sesión válida.",
                    "Falta la cookie de Plan B o venció.",
                    "Abre Plan B con `python -m planb abrir`.",
                    "sin_sesion",
                )
            if not auth.verificar_csrf(cookie, (_cabecera(scope, b"x-planb-csrf") or [None])[0]):
                return await responder(
                    403,
                    "Falta la protección CSRF.",
                    "La cabecera X-Planb-CSRF no coincide con la sesión.",
                    "Recarga la página de Plan B.",
                    "csrf",
                )
        if ruta.startswith("/api") and not (metodo == "GET" and RUTA_CALLBACK.match(ruta)):
            if not auth.verificar_cookie(cookie):
                return await responder(
                    401,
                    "No hay sesión válida.",
                    "Falta la cookie de Plan B o venció.",
                    "Abre Plan B con `python -m planb abrir`.",
                    "sin_sesion",
                )
            sitio = (_cabecera(scope, b"sec-fetch-site") or [None])[0]
            if sitio not in (None, "same-origin", "none"):
                return await responder(
                    403,
                    "La petición viene de otro sitio.",
                    "El navegador la marcó como cross-site.",
                    "Usa la app de Plan B.",
                    "cross_site",
                )

        limite = MAX_CUERPO_CLAVES if ruta.startswith("/api/claves") else MAX_CUERPO
        largo = (_cabecera(scope, b"content-length") or ["0"])[0]
        if not largo.isdigit() or int(largo) > limite:
            return await responder(
                413 if largo.isdigit() else 400,
                "El cuerpo de la petición es demasiado grande o inválido.",
                f"El límite para esta ruta es {limite // 1024} KB.",
                "Envía menos datos.",
                "cuerpo_grande",
            )
        total = {"n": 0}

        async def recibir() -> dict:
            msg = await receive()
            if msg["type"] == "http.request":
                total["n"] += len(msg.get("body", b""))
                if total["n"] > limite:
                    raise _CuerpoGrande
            return msg

        try:
            await self.app(scope, recibir, enviar)
        except _CuerpoGrande:
            if not estado["iniciada"]:
                await responder(
                    413,
                    "El cuerpo de la petición es demasiado grande.",
                    f"El límite para esta ruta es {limite // 1024} KB.",
                    "Envía menos datos.",
                    "cuerpo_grande",
                )
        except Exception as e:
            auditar({"evento": "error_interno", "tipo": type(e).__name__, "ruta": ruta})
            if not estado["iniciada"]:
                await responder(
                    500,
                    "Plan B tuvo un error interno.",
                    "Algo falló al procesar la petición.",
                    "Inténtalo de nuevo; si se repite, revisa la auditoría.",
                    "interno",
                )

    async def _entrar(self, scope, metodo, responder, enviar) -> None:
        auth = self._auth
        if metodo != "GET":
            return await responder(
                405,
                "Método no permitido.",
                "La entrada solo acepta GET.",
                "Usa el enlace que entrega `python -m planb abrir`.",
                "metodo",
            )
        # Una página ajena puede mandar peticiones simples a esta dirección. No cuentan como intento
        # (si no, cualquier sitio web podría dejarte sin entrar), pero tampoco entran.
        sitio = (_cabecera(scope, b"sec-fetch-site") or [None])[0]
        if sitio not in (None, "same-origin", "none"):
            return await responder(
                403,
                "La petición viene de otro sitio.",
                "El navegador la marcó como cross-site y la entrada solo se abre desde el acceso directo.",
                "Abre Plan B con `python -m planb abrir`.",
                "cross_site",
            )
        if auth._demasiados_fallos():
            return await responder(
                429,
                "Demasiados intentos fallidos.",
                "Plan B bloquea la entrada por un minuto tras 10 errores.",
                "Espera un minuto y usa el enlace correcto.",
                "demasiados_intentos",
                extra=[(b"retry-after", b"60")],
            )
        from urllib.parse import parse_qs

        consulta = parse_qs(scope.get("query_string", b"").decode("latin-1"))
        if not auth.verificar_token((consulta.get("t") or [None])[0]):
            auth._fallos.append(time.monotonic())
            return await responder(
                403,
                "El enlace de entrada no es válido.",
                "El token no coincide con el de esta instalación.",
                "Abre Plan B con `python -m planb abrir`.",
                "token_invalido",
            )
        cookie = f"{NOMBRE_COOKIE}={auth.valor_cookie()}; HttpOnly; SameSite=Strict; Path=/; Max-Age=31536000"
        await enviar(
            {
                "type": "http.response.start",
                "status": 302,
                "headers": [
                    (b"location", b"/"),
                    (b"set-cookie", cookie.encode()),
                    (b"content-length", b"0"),
                ],
            }
        )
        await enviar({"type": "http.response.body", "body": b""})
