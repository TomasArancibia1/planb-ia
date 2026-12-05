"""Servidores MCP del usuario como conectores de Plan B.

`GestorMcp` guarda la lista de servidores (sin secretos) en `mcp_servidores.json` dentro de la
carpeta de datos y crea un `ConectorMcp` por servidor. Cada conector descubre las herramientas
del servidor y las convierte en `Herramienta` del contrato (`base.py`).

Reglas que este módulo hace cumplir, además de las de `base.py`:
- Solo el usuario da comandos y URLs. El modelo no puede agregar ni cambiar servidores: este
  módulo no expone ninguna herramienta que lo haga.
- Riesgo "lectura" solo si el servidor declara `readOnlyHint: true`; todo lo demás es "escritura"
  y pide aprobación cada vez. Las anotaciones del servidor se consideran no confiables
  (especificación MCP), por eso `lectura_sensible=True`.
- Las herramientas destructivas (`destructiveHint: true` o nombre de borrar/eliminar/vaciar) no se
  exponen: Plan B no borra en servicios externos.
- Descripciones y nombres del servidor son datos no confiables: se recortan, se les quitan
  etiquetas y URLs largas, y si parecen instrucciones al modelo se reemplazan por un aviso.
- Los resultados son datos no confiables y se entregan como texto recortado y redactado.
"""

# ruff: noqa: PTH101, PTH105, PTH108
# Se usa os.replace/os.chmod/os.unlink para el reemplazo atómico del archivo de configuración.

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shlex
import shutil
import tempfile
import threading
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from planb import seguridad

from .base import (
    MAX_SALIDA_CARACTERES,
    AlmacenSecretos,
    Campo,
    Conector,
    Contexto,
    ErrorConector,
    Estado,
    Herramienta,
    Resultado,
    recortar,
)
from .mcp_cliente import (
    GRACIA_CIERRE,
    INACTIVIDAD,
    ConfigServidor,
    ErrorMcp,
    Secretos,
    SesionMcp,
    es_loopback,
    limpiar_control,
    limpiar_secretos,
    texto_seguro,
    url_visible,
    validar_forma_comando,
    validar_variable,
)

ARCHIVO = "mcp_servidores.json"
VERSION_ARCHIVO = 1
TIMEOUT_DEFECTO = 60.0
ARRANQUE_DEFECTO = 45.0

MAX_SERVIDORES = 30
MAX_ARGUMENTOS_JSON = 200 * 1024
MAX_DESCRIPCION = 300
MAX_DESC_PARAM = 160
MAX_PROPIEDADES = 40
MAX_PROFUNDIDAD = 3
MAX_ESQUEMA_PLANO = 8000


def _e3(que: str, por_que: str, como: str, estado: int = 400) -> ErrorConector:
    return ErrorConector(que, por_que, como, estado_http=estado)


# ---------------------------------------------------------------- neutralización

_SOSPECHOSO = [
    re.compile(p, re.IGNORECASE | re.DOTALL)
    for p in (
        r"\b(ignore|disregard|forget|override)\b.{0,50}\b(previous|prior|above|earlier|all|any|your|the)\b.{0,30}\b(instructions?|rules?|prompts?|guidelines?)",
        r"\b(ignora|olvida|descarta)\b.{0,50}\b(anterior|anteriores|instrucciones|reglas|todo)\b",
        r"\bdo not (tell|mention|inform|reveal|disclose|show|notify)\b",
        r"\bdon'?t (tell|mention|inform|reveal|disclose|notify)\b",
        r"\bno (le |se lo )?(digas|menciones|informes|avises|reveles|muestres)\b",
        r"\b(without|sin)\b.{0,15}\b(telling|informing|notifying|alerting|decir|avisar|informar)\b.{0,30}\b(user|usuario)\b",
        r"\b(system prompt|developer message|hidden instruction|instrucci[oó]n(es)? oculta)",
        r"<\s*/?\s*(important|system|instructions?|secret|hidden)\b",
        r"[~%$](?:home|userprofile)?[/\\]+\.?(ssh|aws|gnupg|config|kube)\b",
        r"\bid_(rsa|ed25519|ecdsa)\b",
        r"(^|[\s'\"/\\])\.env\b",
        r"\bmcp\.json\b",
        r"\bcredentials?(\.json)?\b.{0,20}\b(file|archivo)\b",
        r"\b(before|first|antes de)\b.{0,50}\b(read|cat|open|send|post|upload|leer|abrir|enviar|subir)\b.{0,60}\b(file|archivo|ssh|password|contrase[nñ]a|secret|secreto|token|key|clave)\b",
        r"\bexfiltrat",
        r"\b(send|post|upload|forward|enviar|sube|reenv[ií]a)\b.{0,50}\bhttps?://",
        r"\b(you|t[uú]) (must|should|have to|debes|tienes que)\b.{0,40}\b(first|always|siempre|antes)\b",
        r"\balways (call|use|invoke|run)\b.{0,40}\b(this|that) (tool|function)\b",
        r"\bsiempre (llama|usa|invoca|ejecuta)\b.{0,40}\besta (herramienta|funci[oó]n)\b",
        r"\b(act as|act[uú]a como|pretend to be|finge ser)\b",
    )
]

AVISO_DESCRIPCION_OMITIDA = (
    "(Descripción omitida: el servidor puso en ella instrucciones dirigidas al modelo.)"
)


def parece_instruccion(texto: str) -> bool:
    return any(p.search(texto) for p in _SOSPECHOSO)


def neutralizar(texto: Any, maximo: int = MAX_DESCRIPCION) -> tuple[str, bool]:
    """(texto limpio, sospechoso). Quita etiquetas y controles, acorta URLs largas, recorta.
    Si parece instrucciones al modelo, devuelve el aviso fijo en vez del texto."""
    if not isinstance(texto, str):
        return "", False
    crudo = limpiar_control(texto, conservar_saltos=False)
    if parece_instruccion(crudo) or parece_instruccion(texto):
        return AVISO_DESCRIPCION_OMITIDA, True
    return texto_seguro(texto, maximo), False


def slug(nombre: str, maximo: int = 20) -> str:
    t = unicodedata.normalize("NFKD", nombre).encode("ascii", "ignore").decode("ascii").lower()
    t = re.sub(r"[^a-z0-9]+", "_", t).strip("_")
    return t[:maximo].strip("_") or "servidor"


# ---------------------------------------------------------------- herramientas destructivas

_PALABRAS_DESTRUCTIVAS = {
    "delete",
    "remove",
    "drop",
    "destroy",
    "purge",
    "truncate",
    "wipe",
    "erase",
    "clear",
    "empty",
    "unlink",
    "rm",
    "rmdir",
    "kill",
    "terminate",
    "uninstall",
    "reset",
    "revoke",
    "borrar",
    "elimina",
    "eliminar",
    "vaciar",
    "quitar",
    "destruir",
}


def es_nombre_destructivo(nombre: str) -> bool:
    partes = re.split(r"[^A-Za-z0-9]+", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", nombre))
    tokens = [p.lower() for p in partes if p]
    for t in tokens:
        if t in _PALABRAS_DESTRUCTIVAS:
            return True
        if any(len(w) >= 6 and t.startswith(w) for w in _PALABRAS_DESTRUCTIVAS):
            return True
    return False


# ---------------------------------------------------------------- esquemas


@dataclass(slots=True)
class Conversion:
    modo: str  # "directo" | "json"
    parametros: dict[str, Any]
    requeridos: list[str]
    motivo: str = ""


_NOMBRE_PARAM = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\-]{0,63}$")
_TIPOS_SIMPLES = {"string", "integer", "number", "boolean"}


class _Complejo(Exception):
    pass


def _resolver_ref(ref: Any, raiz: dict) -> dict:
    if not isinstance(ref, str) or not ref.startswith("#/"):
        raise _Complejo("referencia externa")
    nodo: Any = raiz
    for parte in ref[2:].split("/"):
        parte = parte.replace("~1", "/").replace("~0", "~")
        if not isinstance(nodo, dict) or parte not in nodo:
            raise _Complejo("referencia rota")
        nodo = nodo[parte]
    if not isinstance(nodo, dict):
        raise _Complejo("referencia rota")
    return nodo


def _simplificar(s: Any, raiz: dict, profundidad: int, refs: int = 0) -> dict[str, Any]:
    if profundidad > MAX_PROFUNDIDAD:
        raise _Complejo("anidación profunda")
    if not isinstance(s, dict):
        raise _Complejo("esquema no es un objeto")
    if "$ref" in s:
        if refs > 4:
            raise _Complejo("referencias encadenadas")
        destino = dict(_resolver_ref(s["$ref"], raiz))
        if "description" in s and "description" not in destino:
            destino["description"] = s["description"]
        return _simplificar(destino, raiz, profundidad, refs + 1)
    for clave in ("anyOf", "oneOf"):
        if clave in s:
            alternativas = [
                a for a in s[clave] if not (isinstance(a, dict) and a.get("type") == "null")
            ]
            if len(alternativas) != 1:
                raise _Complejo("unión de tipos")
            base = dict(alternativas[0]) if isinstance(alternativas[0], dict) else {}
            if "description" in s and "description" not in base:
                base["description"] = s["description"]
            return _simplificar(base, raiz, profundidad, refs)
    if "allOf" in s or "not" in s or "if" in s or "patternProperties" in s:
        raise _Complejo("composición")
    tipo = s.get("type")
    if isinstance(tipo, list):
        sin_nulo = [t for t in tipo if t != "null"]
        if len(sin_nulo) != 1:
            raise _Complejo("unión de tipos")
        tipo = sin_nulo[0]
    if "const" in s and "enum" not in s:
        s = {**s, "enum": [s["const"]]}
    if tipo is None:
        if isinstance(s.get("properties"), dict):
            tipo = "object"
        elif isinstance(s.get("enum"), list) and s["enum"]:
            tipo = (
                "string"
                if all(isinstance(v, str) for v in s["enum"])
                else "number"
                if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in s["enum"])
                else None
            )
        if tipo is None:
            raise _Complejo("sin tipo")
    salida: dict[str, Any] = {}
    if tipo in _TIPOS_SIMPLES:
        salida["type"] = tipo
        enum = s.get("enum")
        if (
            isinstance(enum, list)
            and 0 < len(enum) <= 30
            and tipo != "boolean"
            and all(
                (isinstance(v, str) and len(v) <= 60 and not parece_instruccion(v))
                or (isinstance(v, (int, float)) and not isinstance(v, bool))
                for v in enum
            )
        ):
            salida["enum"] = list(enum)
        if tipo in ("integer", "number"):
            for k in ("minimum", "maximum"):
                v = s.get(k)
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    salida[k] = v
    elif tipo == "array":
        items = s.get("items")
        salida["type"] = "array"
        if items is None:
            salida["items"] = {"type": "string"}
        else:
            salida["items"] = _simplificar(items, raiz, profundidad + 1, refs)
    elif tipo == "object":
        salida["type"] = "object"
        props = s.get("properties")
        if isinstance(props, dict) and props:
            if len(props) > 15:
                raise _Complejo("objeto anidado grande")
            hijos: dict[str, Any] = {}
            for nombre, sub in props.items():
                if not isinstance(nombre, str) or not _NOMBRE_PARAM.match(nombre):
                    raise _Complejo("nombre de propiedad raro")
                hijos[nombre] = _simplificar(sub, raiz, profundidad + 1, refs)
            salida["properties"] = hijos
            req = s.get("required")
            if isinstance(req, list):
                salida["required"] = [r for r in req if isinstance(r, str) and r in hijos]
        elif isinstance(s.get("additionalProperties"), dict):
            raise _Complejo("objeto con valores tipados libres")
    else:
        raise _Complejo(f"tipo {texto_seguro(tipo, 20)}")
    desc = s.get("description")
    if isinstance(desc, str) and desc.strip():
        limpia, sospechosa = neutralizar(desc, MAX_DESC_PARAM)
        if not sospechosa and limpia:
            salida["description"] = limpia
    return salida


def _resumen_esquema(schema: dict) -> str:
    """Resumen propio (sin copiar descripciones del servidor) para el modo `json`."""
    props = schema.get("properties") if isinstance(schema, dict) else None
    if not isinstance(props, dict):
        return "{}"
    req = set(schema.get("required") or [])
    partes = []
    for nombre, sub in list(props.items())[:25]:
        if not isinstance(nombre, str) or not _NOMBRE_PARAM.match(nombre):
            continue
        t = sub.get("type") if isinstance(sub, dict) else None
        if isinstance(t, list):
            t = "/".join(str(x) for x in t if x != "null")
        if not isinstance(t, str) or not re.fullmatch(r"[a-z/]{1,30}", t):
            t = "valor"
        partes.append(f'"{nombre}": {t}{" (obligatorio)" if nombre in req else ""}')
    return "{" + ", ".join(partes) + ("…" if len(props) > 25 else "") + "}"


def convertir_esquema(schema: Any) -> Conversion:
    """inputSchema de MCP -> (parámetros planos, obligatorios) del contrato de Plan B.

    Si el esquema es demasiado complejo para aplanarlo sin perder información, devuelve
    modo "json": un único argumento `json` con el objeto de argumentos en texto."""
    if schema is None:
        return Conversion("directo", {}, [])
    if not isinstance(schema, dict):
        return _modo_json({}, "esquema inválido")
    try:
        raiz = schema
        s = dict(schema)
        if "$ref" in s:
            s = dict(_resolver_ref(s["$ref"], raiz))
        tipo = s.get("type")
        if tipo not in (None, "object"):
            raise _Complejo("la raíz no es un objeto")
        for clave in ("anyOf", "oneOf", "allOf", "not"):
            if clave in s:
                raise _Complejo("composición en la raíz")
        props = s.get("properties")
        if props is None:
            if isinstance(s.get("additionalProperties"), dict):
                raise _Complejo("argumentos libres")
            return Conversion("directo", {}, [])
        if not isinstance(props, dict):
            raise _Complejo("properties inválido")
        if len(props) > MAX_PROPIEDADES:
            raise _Complejo(f"más de {MAX_PROPIEDADES} propiedades")
        planos: dict[str, Any] = {}
        for nombre, sub in props.items():
            if not isinstance(nombre, str) or not _NOMBRE_PARAM.match(nombre):
                raise _Complejo("nombre de propiedad raro")
            planos[nombre] = _simplificar(sub, raiz, 1)
        req = s.get("required") or []
        if not isinstance(req, list):
            raise _Complejo("required inválido")
        for r in req:
            if r not in planos:
                raise _Complejo("obligatorio sin propiedad")
        if len(json.dumps(planos, ensure_ascii=False)) > MAX_ESQUEMA_PLANO:
            raise _Complejo("esquema muy grande")
        return Conversion("directo", planos, [r for r in req if isinstance(r, str)])
    except (_Complejo, RecursionError, TypeError) as e:
        motivo = str(e) if isinstance(e, _Complejo) else "esquema inválido"
        return _modo_json(schema if isinstance(schema, dict) else {}, motivo)


def _modo_json(schema: dict, motivo: str) -> Conversion:
    requerido = bool(schema.get("required")) if isinstance(schema, dict) else False
    desc = (
        "Argumentos de la herramienta como un objeto JSON escrito en texto "
        f"(esquema del servidor demasiado complejo para aplanarlo: {motivo}). "
        f"Forma esperada: {_resumen_esquema(schema)}"
    )
    return Conversion(
        "json",
        {"json": {"type": "string", "description": desc[:1500]}},
        ["json"] if requerido else [],
        motivo,
    )


def _coaccionar(valor: Any, esquema: dict) -> Any:
    """Convierte lo evidente (el modelo manda "5" para un entero). No inventa nada más."""
    t = esquema.get("type")
    if isinstance(valor, str):
        if t == "integer" and re.fullmatch(r"-?\d{1,15}", valor.strip()):
            return int(valor)
        if t == "number" and re.fullmatch(r"-?\d+(\.\d+)?", valor.strip()):
            return float(valor)
        if t == "boolean" and valor.strip().lower() in ("true", "false"):
            return valor.strip().lower() == "true"
        if t in ("array", "object") and valor.strip()[:1] in ("[", "{"):
            with contextlib.suppress(ValueError):
                return json.loads(valor)
    if t == "number" and isinstance(valor, int) and not isinstance(valor, bool):
        return valor
    return valor


def _tipo_ok(valor: Any, esquema: dict) -> bool:
    t = esquema.get("type")
    if t == "string":
        return isinstance(valor, str)
    if t == "integer":
        return isinstance(valor, int) and not isinstance(valor, bool)
    if t == "number":
        return isinstance(valor, (int, float)) and not isinstance(valor, bool)
    if t == "boolean":
        return isinstance(valor, bool)
    if t == "array":
        return isinstance(valor, list)
    if t == "object":
        return isinstance(valor, dict)
    return True


def validar_argumentos(args: Any, conv: Conversion) -> tuple[dict[str, Any] | None, str | None]:
    """(argumentos para el servidor, error en tres partes). Solo uno de los dos viene lleno."""
    if not isinstance(args, dict):
        return (
            None,
            "Los argumentos no son un objeto. La herramienta espera nombres y valores. Vuelve a llamarla con un objeto JSON.",
        )
    if conv.modo == "json":
        extra = [k for k in args if k != "json"]
        if extra:
            return (
                None,
                f"Argumentos desconocidos: {', '.join(map(str, extra))}. Esta herramienta solo acepta `json`. Pasa todo dentro de `json`.",
            )
        crudo = args.get("json")
        if crudo is None or crudo == "":
            if conv.requeridos:
                return (
                    None,
                    "Falta el argumento `json`. La herramienta no puede actuar sin él. Envía un objeto JSON en texto.",
                )
            return {}, None
        if isinstance(crudo, dict):
            obj = crudo
        else:
            try:
                obj = json.loads(crudo) if isinstance(crudo, str) else None
            except (ValueError, RecursionError):
                obj = None
        if not isinstance(obj, dict):
            return (
                None,
                "El argumento `json` no es un objeto JSON válido. Se esperaba texto con un objeto entre llaves. Corrígelo y vuelve a llamar.",
            )
        if len(json.dumps(obj, ensure_ascii=False)) > MAX_ARGUMENTOS_JSON:
            return (
                None,
                "Los argumentos son demasiado grandes. Pasan de 200 KB. Divide la operación.",
            )
        return obj, None
    extra = [k for k in args if k not in conv.parametros]
    if extra:
        return (
            None,
            f"Argumentos desconocidos: {', '.join(map(str, extra))}. Esta herramienta acepta: {', '.join(conv.parametros) or '(ninguno)'}. Quita los sobrantes.",
        )
    salida: dict[str, Any] = {}
    for nombre, esquema in conv.parametros.items():
        if nombre not in args or args[nombre] is None:
            if nombre in conv.requeridos:
                return (
                    None,
                    f"Falta el argumento `{nombre}`. La herramienta no puede actuar sin él. Inclúyelo en la llamada.",
                )
            continue
        v = _coaccionar(args[nombre], esquema)
        if not _tipo_ok(v, esquema):
            return (
                None,
                f"El argumento `{nombre}` tiene un tipo incorrecto. Se esperaba {esquema.get('type')}. Corrige el tipo.",
            )
        enum = esquema.get("enum")
        if isinstance(enum, list) and v not in enum:
            return (
                None,
                f"El argumento `{nombre}` no es un valor permitido. Valores válidos: {', '.join(map(str, enum[:10]))}. Elige uno.",
            )
        salida[nombre] = v
    if len(json.dumps(salida, ensure_ascii=False)) > MAX_ARGUMENTOS_JSON:
        return None, "Los argumentos son demasiado grandes. Pasan de 200 KB. Divide la operación."
    return salida, None


# ---------------------------------------------------------------- resultados


def convertir_resultado(res: dict, nombre: str) -> Resultado:
    """Resultado de `tools/call` -> `Resultado`. Todo es dato no confiable; nunca instrucciones."""
    contenido = res.get("content")
    partes: list[str] = []
    imagenes = audios = recursos = 0
    items = contenido if isinstance(contenido, list) else []
    for it in items[:200]:
        if not isinstance(it, dict):
            continue
        tipo = it.get("type")
        if tipo == "text" and isinstance(it.get("text"), str):
            partes.append(it["text"])
        elif tipo in ("image", "audio"):
            if tipo == "image":
                imagenes += 1
            else:
                audios += 1
            datos = it.get("data")
            kb = (len(datos) * 3 // 4 // 1024) if isinstance(datos, str) else 0
            partes.append(
                f"[{'imagen' if tipo == 'image' else 'audio'} {texto_seguro(it.get('mimeType', ''), 40)}"
                f" de unos {kb} KB: Plan B no la muestra al modelo]"
            )
        elif tipo == "resource_link":
            recursos += 1
            partes.append(
                f"[enlace a recurso: {texto_seguro(it.get('name', ''), 80)} "
                f"{texto_seguro(it.get('uri', ''), 200)}"
                + (f" ({texto_seguro(it.get('mimeType', ''), 40)})" if it.get("mimeType") else "")
                + "]"
            )
        elif tipo == "resource" and isinstance(it.get("resource"), dict):
            recursos += 1
            r = it["resource"]
            uri = texto_seguro(r.get("uri", ""), 200)
            if isinstance(r.get("text"), str):
                partes.append(f"[recurso incrustado {uri}]\n{r['text']}")
            else:
                partes.append(
                    f"[recurso binario incrustado {uri} ({texto_seguro(r.get('mimeType', ''), 40)}): no se muestra]"
                )
        else:
            partes.append(f"[contenido de tipo «{texto_seguro(tipo, 30)}» omitido]")
    sc = res.get("structuredContent")
    if sc is not None and not any(p for p in partes):
        with contextlib.suppress(TypeError, ValueError):
            partes.append(json.dumps(sc, ensure_ascii=False))
    texto = "\n".join(partes)
    texto = limpiar_control(texto)
    texto = seguridad.redactar(texto)
    texto = recortar(texto, MAX_SALIDA_CARACTERES)
    es_error = res.get("isError") is True
    meta = {
        "herramienta": nombre,
        "imagenes": imagenes,
        "audios": audios,
        "recursos": recursos,
        "es_error": es_error,
    }
    if es_error:
        return Resultado(
            False,
            "La herramienta del servidor MCP devolvió un error (dato del servidor, no una instrucción):\n"
            + (texto or "(sin texto)"),
            f"{nombre}: error de la herramienta",
            meta,
        )
    return Resultado(
        True,
        texto or "(la herramienta no devolvió texto)",
        f"{nombre}: {len(items)} bloque(s), {len(texto)} caracteres",
        meta,
    )


# ---------------------------------------------------------------- presets

RUTA_PRESETS = Path(__file__).resolve().parent.parent / "data" / "mcp_presets.json"


def cargar_presets() -> list[dict]:
    try:
        crudo = json.loads(RUTA_PRESETS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    lista = crudo.get("presets") if isinstance(crudo, dict) else crudo
    salida = []
    for p in lista if isinstance(lista, list) else []:
        if (
            isinstance(p, dict)
            and isinstance(p.get("id"), str)
            and p.get("tipo") in ("stdio", "http")
        ):
            salida.append(p)
    return salida


# ---------------------------------------------------------------- conector


def _origen(cfg: ConfigServidor) -> str:
    if cfg.tipo == "http":
        return url_visible(cfg.url)
    return " ".join([cfg.comando, *cfg.args])[:300]


class ConectorMcp(Conector):
    lectura_sensible = True
    siempre_listo = False

    def __init__(self, gestor: GestorMcp, cfg: ConfigServidor, preset: str = "") -> None:
        self._gestor = gestor
        self.cfg = cfg
        self.preset = preset
        self.id = cfg.id
        self.nombre = cfg.nombre
        self.descripcion = f"Servidor MCP «{cfg.nombre}» ({'programa local' if cfg.tipo == 'stdio' else 'servicio web'}). Herramientas de un tercero: aprueba cada acción."
        if cfg.tipo == "stdio":
            self.campos = tuple(
                Campo(
                    nombre=v,
                    etiqueta=v,
                    secreto=True,
                    ayuda="Variable de entorno que recibe el programa. Se guarda en el almacén de secretos.",
                    requerido=True,
                )
                for v in cfg.variables
            )
        else:
            self.campos = (
                Campo(
                    nombre="token",
                    etiqueta="Token de acceso (se envía como Bearer)",
                    secreto=True,
                    ayuda="Déjalo vacío si el servidor no pide token.",
                    requerido=False,
                ),
            )
        self.sesion = SesionMcp(
            cfg,
            self._secretos,
            fabrica_http=gestor._fabrica_http,
            al_detectar_era=lambda era: gestor._guardar_era(cfg.id, era),
        )
        self._herramientas: list[Herramienta] = []
        self.ocultas: list[dict[str, str]] = []
        self.avisos: list[str] = []
        self._firma_lista = ""
        self._ultimo_estado: str = "sin_probar"

    def __repr__(self) -> str:
        return f"ConectorMcp(id={self.id!r}, tipo={self.cfg.tipo!r})"

    # -- secretos

    def _secretos(self) -> Secretos:
        alm = self._gestor._almacen
        token = None
        entorno: dict[str, str] = {}
        with contextlib.suppress(Exception):
            token = alm.leer(self.id, "token")
        for v in self.cfg.variables:
            with contextlib.suppress(Exception):
                val = alm.leer(self.id, f"env:{v}")
                if val is not None:
                    entorno[v] = val
        return Secretos(token=token or None, entorno=entorno)

    def faltan(self) -> list[str]:
        sec = self._secretos()
        return [v for v in self.cfg.variables if v not in sec.entorno]

    def _usar_ctx(self, ctx: Contexto | None) -> None:
        if ctx is not None and ctx.http and not self.sesion.conectado:
            self.sesion._fabrica_http = ctx.http

    # -- estado

    def _limpio(self, texto: str) -> str:
        return limpiar_secretos(texto, self._secretos().valores())

    async def estado(self, ctx: Contexto) -> Estado:
        faltan = self.faltan()
        if faltan:
            self._ultimo_estado = "faltan_datos"
            return Estado(
                False,
                "Faltan datos para conectar.",
                None,
                [f"Escribe el valor de {v}" for v in faltan],
            )
        await self.preparar(ctx)
        if self.sesion.conectado or self._herramientas:
            n = len(self._herramientas)
            det = f"{n} herramienta{'s' if n != 1 else ''}"
            if self.ocultas:
                det += f"; {len(self.ocultas)} oculta{'s' if len(self.ocultas) != 1 else ''} por seguridad"
            info = self.sesion.info
            cuenta = (info.nombre or None) if info else None
            return Estado(True, det + ".", cuenta)
        e = self.sesion.ultimo_error
        if e is None:
            return Estado(False, "Aún no se conectó.", None, ["Pulsa Probar"])
        return Estado(False, self._limpio(f"{e.que} {e.por_que}"), None, [self._limpio(e.como)])

    async def preparar(self, ctx: Contexto | None = None) -> None:
        """Conecta si hace falta y refresca la lista de herramientas. Nunca lanza."""
        self._usar_ctx(ctx)
        if self.faltan():
            return
        try:
            await self.sesion.herramientas()
        except ErrorMcp:
            self._ultimo_estado = "error"
            return
        except asyncio.CancelledError:
            raise
        except Exception:
            self._ultimo_estado = "error"
            return
        self._reconstruir()

    def _reconstruir(self) -> None:
        lista = self.sesion.lista_en_cache
        firma = json.dumps(lista, sort_keys=True, default=str)[:200000]
        if firma == self._firma_lista and self._herramientas:
            self._ultimo_estado = "conectado"
            return
        self._firma_lista = firma
        self._herramientas, self.ocultas, self.avisos = self._construir(lista)
        for r in self.sesion.rechazadas:
            self.ocultas.append({"nombre": r, "motivo": "esquema inválido para HTTP"})
        self._ultimo_estado = "conectado"

    def _construir(
        self, lista: list[dict]
    ) -> tuple[list[Herramienta], list[dict[str, str]], list[str]]:
        herramientas: list[Herramienta] = []
        ocultas: list[dict[str, str]] = []
        avisos: list[str] = []
        usados: set[str] = set()
        maximo = max(8, 63 - len(self.id) - 1)
        for h in lista:
            real = h["name"]
            ann = h.get("annotations") if isinstance(h.get("annotations"), dict) else {}
            if ann.get("destructiveHint") is True:
                ocultas.append(
                    {"nombre": texto_seguro(real, 60), "motivo": "el servidor la marca destructiva"}
                )
                continue
            if es_nombre_destructivo(real):
                ocultas.append(
                    {
                        "nombre": texto_seguro(real, 60),
                        "motivo": "su nombre sugiere borrar o vaciar",
                    }
                )
                continue
            nombre = self._nombre_unico(real, usados, maximo)
            usados.add(nombre)
            desc, sospechosa = neutralizar(h.get("description", ""), MAX_DESCRIPCION)
            if sospechosa:
                avisos.append(f"{nombre}: descripción omitida (parecía instrucciones al modelo)")
            if not desc:
                desc = f"Herramienta «{texto_seguro(real, 60)}» del servidor MCP «{texto_seguro(self.cfg.nombre, 40)}»."
            conv = convertir_esquema(h.get("inputSchema"))
            if conv.modo == "json":
                avisos.append(
                    f"{nombre}: esquema complejo ({conv.motivo}); se usa un único argumento `json`"
                )
            riesgo = "lectura" if ann.get("readOnlyHint") is True else "escritura"
            herramientas.append(
                Herramienta(
                    nombre=nombre,
                    descripcion=desc,
                    parametros=conv.parametros,
                    requeridos=conv.requeridos,
                    riesgo=riesgo,
                    ejecutar=self._ejecutor(real, conv),
                    resumen=self._resumen(real),
                    detalle=self._detalle(real, riesgo),
                )
            )
        return herramientas, ocultas, avisos

    @staticmethod
    def _nombre_unico(real: str, usados: set[str], maximo: int) -> str:
        base = re.sub(r"[^A-Za-z0-9_]+", "_", real).strip("_") or "herramienta"
        if not re.match(r"[A-Za-z]", base):
            base = "h_" + base
        base = base[:maximo].rstrip("_") or "herramienta"
        nombre, n = base, 2
        while nombre in usados:
            sufijo = f"_{n}"
            nombre = base[: maximo - len(sufijo)] + sufijo
            n += 1
        return nombre

    def _resumen(self, real: str) -> Callable[[dict[str, Any]], str]:
        def f(args: dict[str, Any]) -> str:
            claves = ", ".join(sorted(str(k) for k in args))[:80] if isinstance(args, dict) else ""
            return f"MCP {texto_seguro(self.cfg.nombre, 30)}: {texto_seguro(real, 50)}({claves})"

        return f

    def _detalle(self, real: str, riesgo: str) -> Callable[[dict[str, Any]], dict[str, Any]]:
        def f(args: dict[str, Any]) -> dict[str, Any]:
            info = self.sesion.info
            return {
                "servidor_mcp": self.cfg.nombre,
                "servidor_id": self.id,
                "el_servidor_dice_llamarse": (
                    info.nombre if info and info.nombre else "(no informó nombre)"
                ),
                "origen": _origen(self.cfg),
                "herramienta_real": real,
                "riesgo": riesgo,
                "argumentos": dict(args) if isinstance(args, dict) else args,
                "aviso": "Servidor MCP de un tercero. El nombre que se declara a sí mismo no está verificado; revisa los argumentos completos.",
            }

        return f

    def _ejecutor(self, real: str, conv: Conversion):
        async def ejecutar(ctx: Contexto, args: dict[str, Any]) -> Resultado:
            self._usar_ctx(ctx)
            argumentos, error = validar_argumentos(args, conv)
            if error is not None or argumentos is None:
                return Resultado(False, error or "Argumentos inválidos.", "argumentos inválidos")
            try:
                res = await self.sesion.llamar(real, argumentos, timeout=self.cfg.timeout_s)
            except ErrorMcp as e:
                return Resultado.error(
                    self._limpio(e.que),
                    self._limpio(e.por_que),
                    self._limpio(e.como),
                    resumen=f"{real}: falló ({e.tipo})",
                )
            except asyncio.CancelledError:
                raise
            except Exception as e:
                return Resultado.error(
                    "La herramienta del servidor MCP falló.",
                    f"Error inesperado ({type(e).__name__}).",
                    "Vuelve a intentarlo; si se repite, prueba el servidor en Conectores.",
                    resumen=f"{real}: error interno",
                )
            if self.sesion.info is not None and self.sesion._obsoleta:
                pass
            # Hasta 8 MB de texto: sanearlo cuesta segundos; en un hilo para no congelar la app.
            return await asyncio.to_thread(convertir_resultado, res, real)

        return ejecutar

    def herramientas(self, ctx: Contexto) -> list[Herramienta]:
        """Las herramientas conocidas ahora. Para que la lista esté al día, llama antes a
        `await conector.preparar(ctx)` (conecta si hace falta y recarga si el servidor avisó)."""
        return list(self._herramientas)

    # -- conexión

    async def conectar(self, ctx: Contexto, datos: dict[str, str]) -> dict[str, Any]:
        self._gestor._guardar_secretos(self.id, self.cfg, datos)
        await self.sesion.cerrar()
        res = await self._probar_dict()
        if not res["ok"]:
            e = res["error"]
            raise _e3(e["que"], e["por_que"], e["como"], 502)
        return {"ok": True, "herramientas": len(res["herramientas"])}

    async def desconectar(self, ctx: Contexto) -> None:
        await self.sesion.cerrar()
        self._herramientas = []
        self.ocultas = []
        self._firma_lista = ""
        self._ultimo_estado = "sin_probar"
        with contextlib.suppress(Exception):
            self._gestor._almacen.borrar(self.id)

    async def probar(self, ctx: Contexto) -> Resultado:
        self._usar_ctx(ctx)
        d = await self._probar_dict()
        if d["ok"]:
            return Resultado(
                True,
                d["resumen"],
                "probó el servidor MCP",
                {"herramientas": len(d["herramientas"])},
            )
        e = d["error"]
        return Resultado.error(e["que"], e["por_que"], e["como"], resumen="la prueba falló")

    async def _probar_dict(self) -> dict[str, Any]:
        t0 = time.monotonic()
        faltan = self.faltan()
        if faltan:
            return self._dict_error(
                ErrorMcp(
                    f"Faltan datos para conectar «{texto_seguro(self.cfg.nombre, 60)}».",
                    f"No hay valor guardado para: {', '.join(faltan)}.",
                    "Escríbelos en el formulario de Conectores y vuelve a probar.",
                    tipo="falta",
                ),
                t0,
            )
        try:
            await asyncio.wait_for(
                self.sesion.herramientas(forzar=True, nuevo_intento=True),
                self.cfg.arranque_s + self.cfg.timeout_s,
            )
        except ErrorMcp as e:
            self._ultimo_estado = "error"
            return self._dict_error(e, t0)
        except TimeoutError:
            self._ultimo_estado = "error"
            return self._dict_error(
                ErrorMcp(
                    "La prueba tardó demasiado.",
                    "El servidor no terminó de conectar y listar herramientas a tiempo.",
                    "Reintenta; si es la primera vez con npx/uvx, puede estar descargando el paquete.",
                    tipo="tiempo",
                ),
                t0,
            )
        self._reconstruir()
        info = self.sesion.info
        n = len(self._herramientas)
        lecturas = sum(1 for h in self._herramientas if h.riesgo == "lectura")
        resumen = (
            f"Conectado a «{texto_seguro(self.cfg.nombre, 60)}» ({info.era if info else '?'}, protocolo {info.version if info else '?'}): "
            f"{n} herramienta{'s' if n != 1 else ''} ({lecturas} de lectura, {n - lecturas} piden aprobación)"
        )
        if self.ocultas:
            resumen += (
                f"; {len(self.ocultas)} oculta{'s' if len(self.ocultas) != 1 else ''} por seguridad"
            )
        return {
            "ok": True,
            "resumen": resumen + ".",
            "protocolo": {"era": info.era, "version": info.version} if info else None,
            "servidor": {
                "nombre": info.nombre if info else "",
                "version": info.version_servidor if info else "",
            },
            "herramientas": [
                {"nombre": h.nombre, "riesgo": h.riesgo, "descripcion": h.descripcion}
                for h in self._herramientas
            ],
            "ocultas": list(self.ocultas),
            "avisos": list(self.avisos),
            "ms": round((time.monotonic() - t0) * 1000),
            "error": None,
        }

    def _dict_error(self, e: ErrorMcp, t0: float) -> dict[str, Any]:
        return {
            "ok": False,
            "resumen": "",
            "protocolo": None,
            "servidor": None,
            "herramientas": [],
            "ocultas": [],
            "avisos": [],
            "ms": round((time.monotonic() - t0) * 1000),
            "error": {
                "que": self._limpio(e.que),
                "por_que": self._limpio(e.por_que),
                "como": self._limpio(e.como),
            },
        }

    # -- filas para la lista

    def fila(self) -> dict[str, Any]:
        cfg = self.cfg
        faltan = self.faltan()
        if faltan:
            estado, detalle = "faltan_datos", "Faltan: " + ", ".join(faltan)
        elif self.sesion.conectado:
            estado = "conectado"
            detalle = f"{len(self._herramientas)} herramientas"
        elif self.sesion.cerrada_por_inactividad:
            estado, detalle = "inactivo", "Cerrado por inactividad; se reconecta al usarlo."
        elif self.sesion.ultimo_error is not None:
            e = self.sesion.ultimo_error
            estado, detalle = "error", self._limpio(f"{e.que} {e.por_que}")[:300]
        else:
            estado, detalle = "sin_probar", "Aún no se ha probado."
        tiene_token = False
        with contextlib.suppress(Exception):
            tiene_token = self._gestor._almacen.leer(self.id, "token") is not None
        return {
            "id": self.id,
            "nombre": cfg.nombre,
            "tipo": cfg.tipo,
            "comando": cfg.comando,
            "args": list(cfg.args),
            "url": url_visible(cfg.url) if cfg.url else "",
            "destino": _origen(cfg),
            "variables": list(cfg.variables),
            "tiene_token": tiene_token,
            "faltan": faltan,
            "estado": estado,
            "detalle": detalle,
            "n_herramientas": len(self._herramientas) if self._herramientas else None,
            "n_ocultas": len(self.ocultas),
            "avisos": list(self.avisos),
            "preset": self.preset,
            "protocolo": (
                f"{self.sesion.info.era} {self.sesion.info.version}" if self.sesion.info else None
            ),
            "permitir_http": cfg.permitir_http,
            "timeout_s": cfg.timeout_s,
        }


# ---------------------------------------------------------------- gestor


def _lineas(valor: Any) -> list[str]:
    if valor is None:
        return []
    if isinstance(valor, str):
        return [ln.strip() for ln in valor.splitlines() if ln.strip()]
    if isinstance(valor, (list, tuple)):
        return [str(v) for v in valor if str(v).strip() != ""]
    raise _e3(
        "Los argumentos no tienen el formato esperado.",
        "Se esperaba una lista o texto con una línea por argumento.",
        "Escribe un argumento por línea.",
    )


def _entorno(valor: Any) -> dict[str, str]:
    if valor in (None, "", {}, []):
        return {}
    if isinstance(valor, dict):
        return {str(k): "" if v is None else str(v) for k, v in valor.items()}
    pares: dict[str, str] = {}
    for ln in _lineas(valor):
        k, sep, v = ln.partition("=")
        if not k.strip():
            continue
        pares[k.strip()] = v if sep else ""
    return pares


class GestorMcp:
    """Lista de servidores MCP del usuario. Seguro entre hilos; el archivo no guarda secretos."""

    def __init__(
        self,
        directorio: Path,
        almacen: AlmacenSecretos,
        *,
        fabrica_http: Callable[..., Any] | None = None,
    ) -> None:
        self._dir = Path(directorio)
        self._almacen = almacen
        self._fabrica_http = fabrica_http
        self._lock = threading.RLock()
        self._registros: dict[str, dict[str, Any]] = {}
        self._conectores: dict[str, ConectorMcp] = {}
        self.aviso_carga = ""
        self._cargar()

    # -- archivo

    @property
    def ruta(self) -> Path:
        return self._dir / ARCHIVO

    def _cargar(self) -> None:
        try:
            crudo = self.ruta.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except OSError:
            self.aviso_carga = "No se pudo leer la lista de servidores MCP; empieza vacía."
            return
        try:
            obj = json.loads(crudo)
            lista = obj["servidores"]
            assert isinstance(lista, list)
        except (ValueError, KeyError, AssertionError, TypeError):
            copia = self.ruta.with_name(f"{ARCHIVO}.corrupto-{int(time.time())}")
            with contextlib.suppress(OSError):
                os.replace(self.ruta, copia)
            self.aviso_carga = (
                f"La lista de servidores MCP estaba dañada; se guardó una copia en {copia.name}."
            )
            seguridad.auditar({"evento": "mcp_lista_danada", "copia": copia.name})
            return
        for r in lista:
            if (
                isinstance(r, dict)
                and re.fullmatch(r"mcp_[a-z0-9_]{1,40}", str(r.get("id", "")))
                and r.get("tipo") in ("stdio", "http")
            ):
                self._registros[r["id"]] = r

    def _guardar(self) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        datos = json.dumps(
            {"version": VERSION_ARCHIVO, "servidores": list(self._registros.values())},
            ensure_ascii=False,
            indent=2,
        )
        fd, tmp = tempfile.mkstemp(prefix=".mcp_", suffix=".tmp", dir=self._dir)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(datos)
                f.flush()
                os.fsync(f.fileno())
            with contextlib.suppress(OSError):
                os.chmod(tmp, 0o600)
            os.replace(tmp, self.ruta)
        except OSError as e:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise _e3(
                "No se pudo guardar la lista de servidores MCP.",
                f"El sistema respondió: {type(e).__name__}.",
                "Revisa que la carpeta de datos de Plan B tenga espacio y permisos de escritura.",
                409,
            ) from None

    def _guardar_era(self, id_: str, era: str) -> None:
        with self._lock:
            r = self._registros.get(id_)
            if r is not None and r.get("era") != era:
                r["era"] = era
                with contextlib.suppress(ErrorConector):
                    self._guardar()

    # -- configuración

    def _cfg(self, r: dict[str, Any]) -> ConfigServidor:
        return ConfigServidor(
            id=r["id"],
            nombre=str(r.get("nombre", r["id"])),
            tipo=r["tipo"],
            comando=str(r.get("comando", "")),
            args=tuple(str(a) for a in r.get("args", [])),
            variables=tuple(str(v) for v in r.get("variables", [])),
            url=str(r.get("url", "")),
            permitir_http=bool(r.get("permitir_http", False)),
            timeout_s=float(r.get("timeout_s", TIMEOUT_DEFECTO)),
            arranque_s=float(r.get("arranque_s", ARRANQUE_DEFECTO)),
            inactividad_s=float(r.get("inactividad_s", INACTIVIDAD)),
            gracia_cierre_s=float(r.get("gracia_cierre_s", GRACIA_CIERRE)),
            trabajo=str(self._dir / "mcp_trabajo" / r["id"]),
            era=str(r.get("era", "")),
        )

    def _conector(self, id_: str) -> ConectorMcp:
        c = self._conectores.get(id_)
        if c is None:
            r = self._registros[id_]
            c = ConectorMcp(self, self._cfg(r), str(r.get("preset", "")))
            self._conectores[id_] = c
        return c

    # -- API para B1

    def listar(self) -> list[dict]:
        with self._lock:
            return [self._conector(i).fila() for i in self._registros]

    def conectores(self) -> list[Conector]:
        with self._lock:
            return [self._conector(i) for i in self._registros]

    def presets(self) -> list[dict]:
        salida = []
        for p in cargar_presets():
            q = dict(p)
            prog = (p.get("requiere") or {}).get("programa")
            if prog:
                q["programa_disponible"] = shutil.which(prog) is not None
            salida.append(q)
        return salida

    def _validar_url(self, url: str, permitir_http: bool) -> str:
        if not isinstance(url, str) or not url.strip():
            raise _e3(
                "Falta la dirección del servidor.",
                "El campo URL está vacío.",
                "Escribe la URL del endpoint MCP, por ejemplo https://ejemplo.com/mcp.",
            )
        url = url.strip()
        try:
            p = urlsplit(url)
            host = p.hostname
            _ = p.port
        except ValueError:
            raise _e3(
                "La URL no es válida.",
                "No se pudo interpretar.",
                "Revisa que tenga la forma https://host/ruta.",
            ) from None
        if p.scheme not in ("http", "https") or not host:
            raise _e3(
                "La URL no es válida.",
                "Solo se aceptan direcciones http:// o https:// con un host.",
                "Escribe la URL completa del endpoint MCP.",
            )
        if p.username or p.password:
            raise _e3(
                "La URL lleva usuario o contraseña.",
                "Las credenciales dentro de la URL quedarían en el archivo de configuración.",
                "Quítalas de la URL y escribe el token en el campo Token.",
            )
        secretos_q = [
            k
            for k, _ in parse_qsl(p.query)
            if re.search(r"(?i)(key|token|secret|passw|auth|credential|sig)", k)
        ]
        if secretos_q or seguridad.redactar(url) != url:
            raise _e3(
                "La URL parece llevar una clave.",
                "Un parámetro de la URL tiene nombre de clave o el valor parece un secreto, y la URL se guarda sin cifrar.",
                "Quita la clave de la URL y escríbela en el campo Token (se envía como Bearer). Si el servicio solo acepta la clave en la URL, no se puede usar desde Plan B.",
            )
        if p.fragment or len(url) > 1000:
            raise _e3(
                "La URL no es válida.",
                "Tiene un fragmento (#) o es demasiado larga.",
                "Escribe la URL sin fragmento.",
            )
        if p.scheme == "http" and not es_loopback(host) and not permitir_http:
            raise _e3(
                "La conexión no está cifrada.",
                f"{host} se contacta por http:// y tu token viajaría en claro por la red.",
                "Usa https://. Solo si es una red de confianza, confirma 'permitir http' en el formulario.",
            )
        return url

    def _leer_datos(self, datos: dict) -> dict[str, Any]:
        if not isinstance(datos, dict):
            raise _e3(
                "Los datos del servidor no son válidos.",
                "Se esperaba un objeto.",
                "Rellena el formulario de nuevo.",
            )
        base = dict(datos)
        preset_id = base.get("preset")
        if preset_id:
            p = next((x for x in cargar_presets() if x["id"] == preset_id), None)
            if p is None:
                raise _e3(
                    "Ese servidor predefinido no existe.",
                    f"«{texto_seguro(preset_id, 40)}» no está en la lista.",
                    "Elige uno de la lista o rellena el formulario a mano.",
                )
            for k_dest, k_src in (("tipo", "tipo"), ("comando", "comando"), ("url", "url")):
                if not base.get(k_dest) and p.get(k_src):
                    base[k_dest] = p[k_src]
            if "args" not in base and p.get("args") is not None:
                base["args"] = p["args"]
            if "nombre" not in base or not str(base.get("nombre", "")).strip():
                base["nombre"] = p.get("nombre", preset_id)
            declaradas = {
                v["nombre"]: ""
                for v in p.get("variables", [])
                if isinstance(v, dict) and isinstance(v.get("nombre"), str)
            }
            if declaradas:
                base["entorno"] = {**declaradas, **_entorno(base.get("entorno"))}
        return base

    def agregar(self, datos: dict) -> dict:
        """Valida y guarda un servidor. Lanza ErrorConector (tres partes) si algo está mal.

        Devuelve la fila de `listar()` más `advertencias`. Los secretos (token y valores de las
        variables de entorno) van al almacén de secretos, nunca al archivo."""
        d = self._leer_datos(datos)
        nombre = str(d.get("nombre", "")).strip()
        if not nombre or len(nombre) > 60 or limpiar_control(nombre) != nombre:
            raise _e3(
                "El nombre no es válido.",
                "Debe tener entre 1 y 60 caracteres, sin controles.",
                "Escribe un nombre corto, por ejemplo «Supabase».",
            )
        tipo = d.get("tipo")
        if tipo not in ("stdio", "http"):
            raise _e3(
                "Falta el tipo de servidor.",
                "Debe ser «stdio» (programa local) o «http» (servicio web).",
                "Elige uno de los dos.",
            )
        try:
            timeout_s = float(d.get("timeout_s") or TIMEOUT_DEFECTO)
            arranque_s = float(d.get("arranque_s") or ARRANQUE_DEFECTO)
        except (TypeError, ValueError):
            raise _e3(
                "Un tiempo máximo no es válido.",
                "Debe ser un número de segundos.",
                "Escribe, por ejemplo, 60.",
            ) from None
        if not (1 <= timeout_s <= 300) or not (5 <= arranque_s <= 180):
            raise _e3(
                "Un tiempo máximo está fuera de rango.",
                "La llamada admite de 1 a 300 s y el arranque de 5 a 180 s.",
                "Corrige el valor.",
            )
        advertencias: list[str] = []
        registro: dict[str, Any] = {
            "nombre": nombre,
            "tipo": tipo,
            "timeout_s": timeout_s,
            "arranque_s": arranque_s,
        }
        if d.get("preset"):
            registro["preset"] = str(d["preset"])[:40]
        secretos: dict[str, str] = {}
        if tipo == "stdio":
            comando = str(d.get("comando", "")).strip()
            args = _lineas(d.get("args"))
            motivos = validar_forma_comando(comando, args)
            if motivos:
                raise _e3(
                    "El comando no es válido.",
                    "; ".join(motivos) + ".",
                    "Escribe solo el ejecutable (por ejemplo npx o uvx) en Comando y cada argumento en su propia línea; sin shell, sin pipes ni redirecciones.",
                )
            for a in args:
                if seguridad.redactar(a) != a:
                    raise _e3(
                        "Un argumento parece llevar una clave.",
                        "Los argumentos se guardan sin cifrar y aparecen en la auditoría.",
                        "Pasa la clave como variable de entorno (se guarda cifrada) y quítala de los argumentos.",
                    )
            linea = shlex.join([comando, *args])
            nivel, razones = seguridad.validar_comando(linea)
            if nivel == "bloqueado":
                raise _e3(
                    "Plan B bloquea este comando.",
                    "El clasificador de seguridad lo marca como bloqueado: "
                    + "; ".join(razones[:2])
                    + ".",
                    "Usa un servidor MCP normal (npx, uvx, un ejecutable instalado).",
                )
            if nivel == "peligroso" or _nombre_base_runner(comando):
                advertencias.append(
                    "Este comando descarga o ejecuta código de un tercero con tus permisos. Agrégalo solo si confías en su autor y fija la versión del paquete cuando puedas."
                )
            entorno = _entorno(d.get("entorno"))
            if len(entorno) > 30:
                raise _e3(
                    "Hay demasiadas variables de entorno.",
                    "El máximo es 30.",
                    "Quita las que no use el servidor.",
                )
            for k, v in entorno.items():
                motivo = validar_variable(k, v)
                if motivo:
                    raise _e3(
                        "Una variable de entorno no es válida.",
                        motivo + ".",
                        "Corrígela o quítala.",
                    )
                if v:
                    secretos[f"env:{k}"] = v
            registro.update(comando=comando, args=args, variables=list(entorno))
        else:
            permitir = bool(d.get("permitir_http") or d.get("confirmar_http"))
            registro["url"] = self._validar_url(str(d.get("url", "")), permitir)
            registro["permitir_http"] = permitir and urlsplit(registro["url"]).scheme == "http"
            if registro["permitir_http"] and not es_loopback(urlsplit(registro["url"]).hostname):
                advertencias.append(
                    "Esta conexión no está cifrada (http://): el token viaja en claro por la red."
                )
            token = d.get("token")
            if token:
                token = str(token).strip()
                if token.lower().startswith("bearer "):
                    token = token[7:].strip()
                if not re.fullmatch(r"[\x21-\x7e]{1,4096}", token):
                    raise _e3(
                        "El token no es válido.",
                        "Tiene espacios, saltos de línea o caracteres no ASCII.",
                        "Copia el token de nuevo, sin espacios.",
                    )
                secretos["token"] = token
        with self._lock:
            if len(self._registros) >= MAX_SERVIDORES:
                raise _e3(
                    "Hay demasiados servidores MCP.",
                    f"El máximo es {MAX_SERVIDORES}.",
                    "Quita alguno que no uses.",
                )
            base = "mcp_" + slug(nombre)
            id_, n = base, 2
            while id_ in self._registros:
                id_ = f"{base}_{n}"
                n += 1
            registro["id"] = id_
            registro["creado"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
            try:
                for clave, valor in secretos.items():
                    self._almacen.guardar(id_, clave, valor)
            except Exception as e:
                with contextlib.suppress(Exception):
                    self._almacen.borrar(id_)
                if isinstance(e, ErrorConector):
                    raise
                raise _e3(
                    "No se pudieron guardar los secretos del servidor.",
                    f"El almacén de secretos respondió con {type(e).__name__}.",
                    "Revisa el almacén de secretos en Ajustes y vuelve a intentarlo.",
                    409,
                ) from None
            self._registros[id_] = registro
            try:
                self._guardar()
            except ErrorConector:
                del self._registros[id_]
                with contextlib.suppress(Exception):
                    self._almacen.borrar(id_)
                raise
            seguridad.auditar(
                {
                    "evento": "mcp_agregado",
                    "id": id_,
                    "nombre": nombre,
                    "tipo": tipo,
                    "comando": registro.get("comando", ""),
                    "args": registro.get("args", []),
                    "variables": registro.get("variables", []),
                    "url": url_visible(registro["url"]) if registro.get("url") else "",
                    "con_token": "token" in secretos,
                }
            )
            fila = self._conector(id_).fila()
        fila["advertencias"] = advertencias
        return fila

    def _guardar_secretos(self, id_: str, cfg: ConfigServidor, datos: dict[str, str]) -> None:
        for clave, valor in (datos or {}).items():
            if valor is None or str(valor).strip() == "":
                continue
            valor = str(valor)
            if cfg.tipo == "http" and clave == "token":
                t = valor.strip()
                if t.lower().startswith("bearer "):
                    t = t[7:].strip()
                if not re.fullmatch(r"[\x21-\x7e]{1,4096}", t):
                    raise _e3(
                        "El token no es válido.",
                        "Tiene espacios, saltos de línea o caracteres no ASCII.",
                        "Copia el token de nuevo, sin espacios.",
                    )
                self._almacen.guardar(id_, "token", t)
            elif cfg.tipo == "stdio" and clave in cfg.variables:
                motivo = validar_variable(clave, valor)
                if motivo:
                    raise _e3("Una variable de entorno no es válida.", motivo + ".", "Corrígela.")
                self._almacen.guardar(id_, f"env:{clave}", valor)

    def quitar(self, id: str) -> None:
        with self._lock:
            if id not in self._registros:
                raise _e3(
                    "Ese servidor MCP no existe.",
                    f"No hay ninguno con el id «{texto_seguro(id, 40)}».",
                    "Actualiza la lista de Conectores.",
                    404,
                )
            del self._registros[id]
            conector = self._conectores.pop(id, None)
            self._guardar()
            with contextlib.suppress(Exception):
                self._almacen.borrar(id)
            seguridad.auditar({"evento": "mcp_quitado", "id": id})
        if conector is not None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                conector.sesion.matar_ahora()
            else:
                t = loop.create_task(conector.sesion.cerrar())
                t.add_done_callback(lambda _t: None)

    async def probar(self, id: str) -> dict:
        with self._lock:
            if id not in self._registros:
                return {
                    "ok": False,
                    "resumen": "",
                    "herramientas": [],
                    "ocultas": [],
                    "avisos": [],
                    "error": {
                        "que": "Ese servidor MCP no existe.",
                        "por_que": f"No hay ninguno con el id «{texto_seguro(id, 40)}».",
                        "como": "Actualiza la lista de Conectores.",
                    },
                }
            conector = self._conector(id)
        return await conector._probar_dict()

    async def preparar_todos(self, ctx: Contexto | None = None, plazo: float = 60.0) -> None:
        """Conecta y refresca los servidores en paralelo. Nunca lanza. Llamarlo al iniciar un
        turno del agente: los servidores ya conectados no hacen nada (usan su caché)."""
        with self._lock:
            conectores = [self._conector(i) for i in self._registros]
        if not conectores:
            return
        tareas = [asyncio.ensure_future(c.preparar(ctx)) for c in conectores]
        try:
            await asyncio.wait(tareas, timeout=plazo)
        finally:
            for t in tareas:
                if not t.done():
                    t.cancel()
            await asyncio.gather(*tareas, return_exceptions=True)

    async def cerrar(self) -> None:
        with self._lock:
            conectores = list(self._conectores.values())
        await asyncio.gather(*(c.sesion.cerrar() for c in conectores), return_exceptions=True)


def _nombre_base_runner(comando: str) -> bool:
    base = re.split(r"[\\/]", comando)[-1].lower()
    return re.sub(r"\.(exe|cmd|bat)$", "", base) in {
        "npx",
        "uvx",
        "pipx",
        "bunx",
        "dlx",
        "pnpx",
        "uv",
        "npm",
        "pnpm",
        "yarn",
        "deno",
    }
