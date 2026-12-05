"""Proveedores propios: cualquier API compatible con OpenAI que la persona usuaria agrega sin tocar código.

- Los datos (sin clave) viven en PLANB_HOME/proveedores_propios.json: escritura atómica, 0600 donde
  aplica, máximo 20, validación estricta de tipos y largos.
- La clave NUNCA va en ese archivo: usa el mismo almacén de las demás (PLANB_HOME/.env), en la
  variable PLANB_KEY_<ID EN MAYÚSCULAS CON GUIONES BAJOS>.
- Se registran mutando el dict global config.PROVEEDORES, de modo que la salud, el estado, la cadena
  de salto, Comparar y la prueba funcionan igual que con los integrados. Los integrados conservan su
  orden: los propios se añaden al final.
- Un proveedor propio solo cuenta como «local» (y por tanto solo entra a proyectos sensibles) si la
  persona lo declara local Y su dirección es localhost, 127.0.0.1 o ::1. Nunca por otra razón.
"""

from __future__ import annotations

import contextlib
import ipaddress
import json
import logging
import re
import socket
from typing import Any
from urllib.parse import urlsplit

from . import config
from .config import PROVEEDORES, ErrorConfig, Proveedor

__all__ = [
    "MAXIMO",
    "PLANTILLAS",
    "agregar",
    "cargar",
    "cargar_si_cambio",
    "listar",
    "quitar",
    "reiniciar_registro",
    "validar_base",
    "variable_de",
]

log = logging.getLogger("planb.propios")

MAXIMO = 20
ARCHIVO = "proveedores_propios.json"
MAX_SUGERIDOS = 30
_RE_ID = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,22}[a-z0-9])")
_RE_RUTA = re.compile(r"[A-Za-z0-9._~/-]*")
_RE_HOST = re.compile(
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*"
)
_LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1"})
_HOSTS_METADATA = frozenset({"metadata", "metadata.google.internal", "instance-data"})
_CAMPOS = frozenset(
    {"id", "nombre", "base", "modelo", "modelos_sugeridos", "tools", "nota", "local", "sin_clave"}
)
# Direcciones de metadatos de nube que no son link-local: CGNAT (Alibaba), 192.0.0.0/24 (Oracle) y
# el metadata IPv6 de AWS.
_REDES_PROHIBIDAS = tuple(
    ipaddress.ip_network(n) for n in ("100.64.0.0/10", "192.0.0.0/24", "fd00:ec2::/32")
)

# Plantillas del botón «Agregar IA». Solo llevan URL las que se conocen con certeza; el resto pide
# que la persona la escriba. Ninguna trae modelo: se escribe o se elige con «Detectar modelos».
PLANTILLAS: tuple[dict[str, Any], ...] = (
    {
        "clave": "openai",
        "etiqueta": "OpenAI",
        "id": "openai",
        "nombre": "OpenAI",
        "base": "https://api.openai.com/v1",
        "escribir_url": False,
        "sin_clave": False,
        "local": False,
    },
    {
        "clave": "deepseek",
        "etiqueta": "DeepSeek",
        "id": "deepseek",
        "nombre": "DeepSeek",
        "base": "https://api.deepseek.com",
        "escribir_url": False,
        "sin_clave": False,
        "local": False,
    },
    {
        "clave": "together",
        "etiqueta": "Together AI",
        "id": "together",
        "nombre": "Together AI",
        "base": "https://api.together.xyz/v1",
        "escribir_url": False,
        "sin_clave": False,
        "local": False,
    },
    {
        "clave": "fireworks",
        "etiqueta": "Fireworks",
        "id": "fireworks",
        "nombre": "Fireworks",
        "base": "https://api.fireworks.ai/inference/v1",
        "escribir_url": False,
        "sin_clave": False,
        "local": False,
    },
    {
        "clave": "xai",
        "etiqueta": "xAI",
        "id": "xai",
        "nombre": "xAI",
        "base": "https://api.x.ai/v1",
        "escribir_url": False,
        "sin_clave": False,
        "local": False,
    },
    {
        "clave": "mistral-compat",
        "etiqueta": "Compatible tipo Mistral (escribe la URL)",
        "id": "mistral-compat",
        "nombre": "Compatible tipo Mistral",
        "base": "",
        "escribir_url": True,
        "sin_clave": False,
        "local": False,
    },
    {
        "clave": "lmstudio",
        "etiqueta": "LM Studio (en tu PC)",
        "id": "lmstudio",
        "nombre": "LM Studio",
        "base": "http://127.0.0.1:1234/v1",
        "escribir_url": False,
        "sin_clave": True,
        "local": True,
    },
    {
        "clave": "local-compatible",
        "etiqueta": "vLLM / LiteLLM local (escribe la URL)",
        "id": "vllm-local",
        "nombre": "vLLM / LiteLLM local",
        "base": "",
        "escribir_url": True,
        "sin_clave": True,
        "local": True,
    },
    {
        "clave": "otro",
        "etiqueta": "Otro compatible con OpenAI (escribe la URL)",
        "id": "",
        "nombre": "",
        "base": "",
        "escribir_url": True,
        "sin_clave": False,
        "local": False,
    },
)


def _error(que: str, por_que: str, como: str) -> ErrorConfig:
    return ErrorConfig(que, por_que, como)


def variable_de(pid: str) -> str:
    """Nombre de la variable donde vive la clave: PLANB_KEY_<ID en mayúsculas con _>."""
    return "PLANB_KEY_" + pid.upper().replace("-", "_")


def _integrados() -> set[str]:
    return {i for i, p in PROVEEDORES.items() if not p.propio}


# --- validación ---------------------------------------------------------------------------


def _validar_id(valor: Any) -> str:
    if not isinstance(valor, str) or not _RE_ID.fullmatch(valor):
        raise _error(
            "El identificador de la IA no sirve.",
            "Debe tener entre 2 y 24 caracteres: solo letras minúsculas, números y guiones, "
            "sin empezar ni terminar en guion.",
            "Escribe algo como «deepseek» o «mi-servidor».",
        )
    if valor in _integrados():
        raise _error(
            f"El identificador «{valor}» ya lo usa un proveedor de Plan B.",
            "Los proveedores integrados no se pueden reemplazar.",
            "Elige otro identificador, por ejemplo «" + valor + "-2».",
        )
    return valor


def _numero_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """La IP que representa el host, incluidas las formas raras (decimal, hex, octal), o None."""
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    ultimo = host.rsplit(".", 1)[-1]
    if ultimo.isdigit() or ultimo.startswith("0x"):
        try:
            return ipaddress.IPv4Address(socket.inet_aton(host))
        except OSError:
            return None
    return None


def _error_base(por_que: str, como: str) -> ErrorConfig:
    return _error("La dirección de la IA no sirve.", por_que, como)


def validar_base(valor: Any) -> str:
    """Devuelve la dirección normalizada (sin barra final) o lanza ErrorConfig en tres partes."""
    ejemplo = "Escribe la dirección base de la API, por ejemplo https://api.deepseek.com/v1."
    if not isinstance(valor, str) or not valor.strip():
        raise _error_base("Está vacía.", ejemplo)
    v = valor.strip()
    if len(v) > 200 or not v.isascii() or any(c.isspace() or ord(c) < 32 or c == "\x7f" for c in v):
        raise _error_base(
            "Es muy larga o tiene espacios, caracteres de control o letras que no son ASCII.",
            "Copia la dirección otra vez, sin espacios.",
        )
    if "\\" in v or "?" in v or "#" in v or ";" in v or "%" in v:
        raise _error_base(
            "Lleva parámetros, fragmento o caracteres que una dirección base no usa.",
            "Deja solo el servidor y la ruta, por ejemplo https://api.openai.com/v1.",
        )
    try:
        u = urlsplit(v)
        puerto = u.port
    except ValueError:
        raise _error_base(
            "No es una URL válida (el puerto o el formato están mal).", ejemplo
        ) from None
    esquema = u.scheme.lower()
    if esquema not in ("http", "https"):
        raise _error_base(
            f"El esquema «{u.scheme[:20]}» no está permitido; solo http (en tu PC) o https.",
            ejemplo,
        )
    if "@" in u.netloc or u.username is not None or u.password is not None:
        raise _error_base(
            "Lleva usuario y contraseña dentro de la dirección.",
            "Quita «usuario:clave@»: la clave se pega en su propio campo y nunca va en la URL.",
        )
    host = (u.hostname or "").lower()
    if not host:
        raise _error_base("Falta el servidor.", ejemplo)
    if puerto is not None and puerto < 1:
        raise _error_base("El puerto no es válido.", ejemplo)
    if host in _HOSTS_METADATA or host.endswith((".internal", ".localhost")):
        raise _error_base(
            "Apunta al servicio de metadatos de una nube o a un nombre interno.",
            "Usa la dirección pública de la API o localhost.",
        )
    ip = _numero_ip(host)
    if ip is not None:
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        if host not in _LOOPBACK and (
            ip.is_link_local
            or ip.is_unspecified
            or ip.is_multicast
            or ip.is_reserved
            or any(ip in red for red in _REDES_PROHIBIDAS if red.version == ip.version)
        ):
            raise _error_base(
                "Es una dirección de red especial (link-local, metadatos de nube, reservada o "
                "sin especificar).",
                "Usa el nombre público de la API, o 127.0.0.1 para algo que corre en tu PC.",
            )
        if host not in _LOOPBACK and (ip.is_loopback or str(ip) != host):
            raise _error_base(
                "Es una forma rara de escribir una IP o un loopback.",
                "Escribe localhost, 127.0.0.1 o ::1, o el nombre público de la API.",
            )
    elif not _RE_HOST.fullmatch(host) or len(host) > 253:
        raise _error_base("El nombre del servidor no es válido.", ejemplo)
    if esquema == "http" and host not in _LOOPBACK:
        raise _error_base(
            "Usa http fuera de tu PC: tus mensajes y tu clave viajarían sin cifrar.",
            "Usa https://, o http://localhost / http://127.0.0.1 si el servidor corre en tu PC.",
        )
    ruta = u.path
    if not _RE_RUTA.fullmatch(ruta) or "//" in ruta or ".." in ruta.split("/"):
        raise _error_base("La ruta tiene caracteres o tramos que no se aceptan.", ejemplo)
    ruta = ruta.rstrip("/")
    if ruta.endswith("/chat/completions") or ruta.endswith("/models"):
        raise _error_base(
            "Incluye el final de la ruta (/chat/completions o /models).",
            "Pon solo la base, por ejemplo https://api.openai.com/v1; Plan B añade el resto.",
        )
    mostrado = f"[{host}]" if ":" in host else host
    if puerto is not None:
        mostrado += f":{puerto}"
    return f"{esquema}://{mostrado}{ruta}"


def _texto(
    valor: Any, campo: str, *, maximo: int, minimo: int = 1, sin_espacios: bool = False
) -> str:
    if (
        not isinstance(valor, str)
        or not (minimo <= len(valor.strip()) <= maximo)
        or any(not c.isprintable() for c in valor.strip())
        or (sin_espacios and any(c.isspace() for c in valor.strip()))
    ):
        raise _error(
            f"El campo «{campo}» no sirve.",
            f"Debe ser un texto de {minimo} a {maximo} caracteres, de una sola línea"
            + (" y sin espacios." if sin_espacios else "."),
            "Corrígelo y repite.",
        )
    return valor.strip()


def validar(datos: Any) -> dict[str, Any]:
    """Valida y normaliza los datos de un proveedor (sin la clave). Lanza ErrorConfig."""
    if not isinstance(datos, dict):
        raise _error(
            "Los datos de la IA no se entienden.",
            "No son un objeto.",
            "Repite desde el formulario.",
        )
    sobran = sorted(set(datos) - _CAMPOS)
    if sobran:
        raise _error(
            "Hay datos que Plan B no conoce.",
            "Sobran estos campos: " + ", ".join(repr(str(s)[:30]) for s in sobran[:5]) + ".",
            "Usa solo: " + ", ".join(sorted(_CAMPOS)) + ".",
        )
    pid = _validar_id(datos.get("id"))
    nombre = _texto(datos.get("nombre"), "nombre", maximo=60)
    base = validar_base(datos.get("base"))
    modelo = _texto(datos.get("modelo"), "modelo", maximo=200, sin_espacios=True)
    sugeridos_crudo = datos.get("modelos_sugeridos", [])
    if not isinstance(sugeridos_crudo, list) or len(sugeridos_crudo) > MAX_SUGERIDOS:
        raise _error(
            "La lista de modelos sugeridos no sirve.",
            f"Debe ser una lista de hasta {MAX_SUGERIDOS} nombres de modelo.",
            "Déjala vacía o repite con menos modelos.",
        )
    sugeridos = list(
        dict.fromkeys(
            _texto(m, "modelos_sugeridos", maximo=200, sin_espacios=True) for m in sugeridos_crudo
        )
    )
    tools = datos.get("tools")
    if tools is not None and not isinstance(tools, bool):
        raise _error(
            "El campo «tools» no sirve.", "Debe ser verdadero, falso o vacío.", "Corrígelo."
        )
    nota_cruda = datos.get("nota", "")
    nota = "" if nota_cruda == "" else _texto(nota_cruda, "nota", maximo=300)
    out: dict[str, Any] = {"id": pid, "nombre": nombre, "base": base, "modelo": modelo}
    for campo in ("local", "sin_clave"):
        v = datos.get(campo, False)
        if not isinstance(v, bool):
            raise _error(
                f"El campo «{campo}» no sirve.", "Debe ser verdadero o falso.", "Corrígelo."
            )
        out[campo] = v
    out.update(modelos_sugeridos=sugeridos, tools=tools, nota=nota)
    return out


# --- archivo ------------------------------------------------------------------------------


def _ruta():
    return config.home() / ARCHIVO


def _leer_archivo() -> list[dict[str, Any]]:
    """Entradas válidas del archivo. Un archivo dañado se aparta como .corrupto y se parte de cero."""
    ruta = _ruta()
    try:
        texto = ruta.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError) as e:
        log.warning("No se pudo leer %s (%s).", ARCHIVO, type(e).__name__)
        return []
    try:
        crudo = json.loads(texto)
        lista = crudo["proveedores"] if isinstance(crudo, dict) else None
        if not isinstance(lista, list):
            raise ValueError("forma inesperada")
    except (ValueError, KeyError, RecursionError):
        with contextlib.suppress(OSError):
            ruta.replace(ruta.with_name(ARCHIVO + ".corrupto"))
        log.warning("%s estaba dañado; se guardó como %s.corrupto.", ARCHIVO, ARCHIVO)
        return []
    limpias: list[dict[str, Any]] = []
    vistos: set[str] = set()
    for entrada in lista[:MAXIMO]:
        try:
            v = validar(entrada)
        except ErrorConfig:
            log.warning("%s: una entrada no es válida y se ignora.", ARCHIVO)
            continue
        if v["id"] not in vistos:
            vistos.add(v["id"])
            limpias.append(v)
    return limpias


def _escribir_archivo(lista: list[dict[str, Any]]) -> None:
    global _firma
    config._asegurar_home()
    datos = json.dumps({"version": 1, "proveedores": lista}, indent=2, ensure_ascii=False)
    config._escribir_atomico(_ruta(), datos.encode("utf-8"))
    _firma = _firma_actual()


_firma: tuple[Any, ...] | None = None


def _firma_actual() -> tuple[Any, ...]:
    ruta = _ruta()
    try:
        st = ruta.stat()
    except OSError:
        return (str(ruta), None, None)
    return (str(ruta), st.st_mtime_ns, st.st_size)


# --- registro en PROVEEDORES --------------------------------------------------------------


def _es_local(d: dict[str, Any]) -> bool:
    return bool(d["local"]) and (urlsplit(d["base"]).hostname or "") in _LOOPBACK


def _construir(d: dict[str, Any]) -> Proveedor:
    host = urlsplit(d["base"]).netloc
    local = _es_local(d)
    if local:
        nota = (
            f"Dijiste que corre en tu PC ({host}): lo que envías no sale de tu computador. "
            "Plan B no puede comprobar qué hace ese programa con tus mensajes; si reenvía a "
            "la nube, no lo marques como local."
        )
    else:
        nota = (
            f"IA que agregaste tú: {host} recibe todo lo que envías y tu clave. Plan B no "
            "sabe qué hace con tus datos; revisa su política. No se usa en proyectos sensibles."
        )
    if d["nota"]:
        nota += f" Tu nota: {d['nota']}"
    return Proveedor(
        id=d["id"],
        nombre=d["nombre"],
        base=d["base"],
        variable_clave=None if d["sin_clave"] else variable_de(d["id"]),
        modelo=d["modelo"],
        local=local,
        tools=d["tools"],
        nota_datos=nota,
        datos_url=None,
        datos_revisado=None,
        limites=None,
        modelos_sugeridos=tuple(d["modelos_sugeridos"]) or (d["modelo"],),
        lectura_min_s=180.0 if local else 120.0,
        propio=True,
    )


def _sincronizar(lista: list[dict[str, Any]]) -> None:
    """Deja en PROVEEDORES exactamente los propios de `lista`, sin mover a los integrados."""
    with config._CERROJO:
        quedan = {d["id"] for d in lista}
        for pid in [i for i, p in PROVEEDORES.items() if p.propio and i not in quedan]:
            del PROVEEDORES[pid]
        for d in lista:
            PROVEEDORES[d["id"]] = _construir(d)


def cargar() -> list[dict[str, Any]]:
    """Lee el archivo y registra los proveedores propios. Se llama al arrancar."""
    global _firma
    with config._CERROJO:
        lista = _leer_archivo()
        _sincronizar(lista)
        _firma = _firma_actual()
        return lista


def cargar_si_cambio() -> None:
    """Vuelve a cargar si el archivo cambió desde fuera (por ejemplo con `python -m planb agregar-ia`)."""
    if _firma_actual() != _firma:
        cargar()


def reiniciar_registro() -> None:
    """Quita todos los propios de PROVEEDORES (lo usan las pruebas entre una carpeta y otra)."""
    global _firma
    _sincronizar([])
    _firma = None


# --- operaciones --------------------------------------------------------------------------


def _ficha(d: dict[str, Any]) -> dict[str, Any]:
    pid = d["id"]
    prov = PROVEEDORES.get(pid)
    return {
        **d,
        "variable": None if d["sin_clave"] else variable_de(pid),
        "local_efectivo": _es_local(d),
        "configurada": config.configurada(pid) if prov else False,
    }


def listar() -> list[dict[str, Any]]:
    """Los proveedores propios guardados. Nunca incluye claves."""
    with config._CERROJO:
        return [_ficha(d) for d in _leer_archivo()]


def agregar(datos: Any, clave: str | None = None) -> dict[str, Any]:
    """Crea o actualiza un proveedor propio; opcionalmente guarda su clave. Devuelve su ficha."""
    from . import proveedores

    d = validar(datos)
    if clave is not None:
        if d["sin_clave"]:
            raise _error(
                "Esta IA está marcada como «sin clave».",
                "No se guarda una clave para un proveedor que no la usa.",
                "Desmarca «no necesita clave» o deja el campo de clave vacío.",
            )
        clave = config._validar_valor(variable_de(d["id"]), clave)  # falla antes de escribir nada
    with config._CERROJO:
        lista = _leer_archivo()
        idx = next((i for i, x in enumerate(lista) if x["id"] == d["id"]), None)
        if idx is None:
            if len(lista) >= MAXIMO:
                raise _error(
                    f"Ya hay {MAXIMO} IAs propias, que es el máximo.",
                    "El tope evita un archivo de ajustes sin control.",
                    "Quita alguna que no uses y repite.",
                )
            lista.append(d)
        else:
            if d["sin_clave"] and not lista[idx]["sin_clave"]:
                config.borrar_variable(variable_de(d["id"]))  # ya no la usa: no se deja huérfana
            lista[idx] = d
        _escribir_archivo(lista)
        _sincronizar(lista)
        proveedores._cache_modelos.pop(d["id"], None)
        if clave is not None:
            proveedores.guardar_clave(d["id"], clave)
    return _ficha(d)


def quitar(pid: Any) -> dict[str, Any]:
    """Borra un proveedor propio, su clave y sus rastros en config.json y en la salud."""
    from . import proveedores

    if not isinstance(pid, str) or not (p := PROVEEDORES.get(pid)) or not p.propio:
        raise _error(
            f"«{str(pid)[:40]}» no es una IA propia.",
            "Solo se pueden quitar las que agregaste tú; los proveedores integrados no se borran.",
            "Elige una de la lista de IAs propias.",
        )
    with config._CERROJO:
        if p.variable_clave:
            config.borrar_variable(p.variable_clave)
        lista = [d for d in _leer_archivo() if d["id"] != pid]
        _escribir_archivo(lista)
        _sincronizar(lista)

        def limpiar(datos: dict[str, Any]) -> None:
            if isinstance(datos.get("prioridad"), list):
                datos["prioridad"] = [x for x in datos["prioridad"] if x != pid]
            if isinstance(datos.get("modelos"), dict):
                datos["modelos"].pop(pid, None)

        config._actualizar_json(limpiar)
        proveedores.olvidar(pid)
    return {"quitada": pid}
