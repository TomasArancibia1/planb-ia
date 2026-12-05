"""Catálogo de modelos de Plan B: para qué sirve cada modelo, documentado y medido.

Dos fuentes, que nunca se mezclan sin decirlo:
- `data/catalogo_modelos.json`: lo que dicen la documentación y las fichas oficiales
  (investigado el 2026-10-08). `verificado` indica si lo esencial salió de una fuente oficial.
- `PLANB_HOME/medidas.json`: lo que Plan B midió en esta instalación con una batería pequeña
  (`medir()`, `python -m planb medir`). Solo las mediciones dan insignias como «agente ✓».

Etiquetas del catálogo (reglas que `validar_catalogo` hace cumplir):
- agente: solo si la documentación confirma llamadas a herramientas.
- visión: solo si el modelo acepta imágenes. español: solo si la ficha lista el español.
- contexto largo: contexto documentado de 500.000 tokens o más.
- rápido: la documentación lo posiciona por velocidad o tiene pocos parámetros activos.
Es una orientación: dentro de una misma etiqueta, el orden por defecto es una heurística
(vigencia y tamaño activo), no una clasificación de calidad. Las mediciones la reordenan.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import copy
import json
import logging
import math
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse

from . import config, proveedores
from .config import PROVEEDORES, ErrorTresPartes

__all__ = [
    "AYUDA_MEDIR",
    "ETIQUETAS",
    "TAREAS_UI",
    "ErrorCatalogo",
    "cancelar_medicion",
    "cargar_catalogo",
    "cli_medir",
    "combinar",
    "estado_medicion",
    "etiqueta",
    "info",
    "insignias",
    "leer_medidas",
    "listar",
    "medir",
    "recomendados",
    "registrar",
    "validar_catalogo",
]

log = logging.getLogger("planb.catalogo")

ETIQUETAS: tuple[str, ...] = (
    "código",
    "razonamiento",
    "agente",
    "español",
    "rápido",
    "contexto largo",
    "visión",
    "texto creativo",
    "resumen y extracción",
    "traducción",
    "general",
)
# Lo que ve el usuario en «Elegir por tarea». La clave es la etiqueta del catálogo.
TAREAS_UI: tuple[tuple[str, str], ...] = (
    ("código", "Código"),
    ("razonamiento", "Razonamiento"),
    ("español", "Español"),
    ("rápido", "Rápido"),
    ("agente", "Agente"),
    ("texto creativo", "Texto creativo"),
    ("resumen y extracción", "Resumen"),
)
ESTADOS = ("vigente", "preview", "por_retirar", "legado", "descontinuado")
UMBRAL_CONTEXTO_LARGO = 500_000
RUTA_CATALOGO = Path(__file__).resolve().parent / "data" / "catalogo_modelos.json"

MEDIDA_VIGENTE_DIAS = 30
MEDIDA_FRESCA_DIAS = 7
# Primer token en segundos: hasta RAPIDO es «rápido»; hasta MEDIO, «medio»; más, «lento».
UMBRAL_RAPIDO_S = 1.5
UMBRAL_MEDIO_S = 5.0

_ahora = time.time


class ErrorCatalogo(ErrorTresPartes):
    """Problema con el catálogo o con una medición, explicado en tres partes."""

    kind = "config"


def _error(que: str, por_que: str, como: str) -> ErrorCatalogo:
    return ErrorCatalogo(que, por_que, como)


# ---------------------------------------------------------------- catálogo

_REQ: dict[str, tuple[type, ...]] = {
    "provider": (str,),
    "id": (str,),
    "nombre": (str,),
    "familia": (str,),
    "abierto": (bool, type(None)),
    "licencia": (str,),
    "params_b": (int, float, type(None)),
    "activos_b": (int, float, type(None)),
    "contexto": (int, type(None)),
    "herramientas": (bool, type(None)),
    "espanol": (bool, type(None)),
    "entrada": (list,),
    "etiquetas": (list,),
    "bueno_para": (str,),
    "fuente": (str,),
    "verificado": (bool,),
    "estado": (str,),
}
_OPC: dict[str, tuple[type, ...]] = {
    "alias_de": (str,),
    "retiro": (str,),
    "gratis": (bool,),
    "nota": (str,),
    "tps": (int, float),
    "neuronas_m": (list,),
}


def validar_catalogo(doc: Any) -> list[str]:
    """Lista de problemas del catálogo; vacía si es válido. No lanza."""
    if not isinstance(doc, dict):
        return ["el catálogo no es un objeto JSON"]
    errores: list[str] = []
    etiquetas = doc.get("etiquetas")
    if not isinstance(etiquetas, list) or set(etiquetas) != set(ETIQUETAS):
        errores.append("la lista de etiquetas no coincide con las etiquetas válidas")
    modelos = doc.get("modelos")
    if not isinstance(modelos, list) or not modelos:
        return [*errores, "falta la lista de modelos"]
    vistos: set[tuple[str, str]] = set()
    for n, m in enumerate(modelos):
        if not isinstance(m, dict):
            errores.append(f"modelos[{n}] no es un objeto")
            continue
        clave = (m.get("provider"), m.get("id"))
        nombre = f"{clave[0]}/{clave[1]}"
        for campo, tipos in _REQ.items():
            if campo not in m:
                errores.append(f"{nombre}: falta «{campo}»")
            elif not isinstance(m[campo], tipos) or (
                isinstance(m[campo], bool) and bool not in tipos
            ):
                errores.append(f"{nombre}: «{campo}» tiene un tipo inválido")
        for campo, tipos in _OPC.items():
            if campo in m and not isinstance(m[campo], tipos):
                errores.append(f"{nombre}: «{campo}» tiene un tipo inválido")
        if any(c not in _REQ and c not in _OPC for c in m):
            errores.append(f"{nombre}: campos desconocidos")
        if errores and any(e.startswith(nombre) for e in errores[-3:]):
            continue
        if m["provider"] not in PROVEEDORES:
            errores.append(f"{nombre}: proveedor desconocido")
        if clave in vistos:
            errores.append(f"{nombre}: id repetido")
        vistos.add(clave)  # type: ignore[arg-type]
        if m["estado"] not in ESTADOS:
            errores.append(f"{nombre}: estado inválido")
        fuera = [t for t in m["etiquetas"] if t not in ETIQUETAS]
        if fuera or len(set(m["etiquetas"])) != len(m["etiquetas"]):
            errores.append(f"{nombre}: etiquetas inválidas o repetidas {fuera}")
        palabras = len(m["bueno_para"].split())
        if not 2 <= palabras <= 5:
            errores.append(
                f"{nombre}: «bueno_para» debe tener de 2 a 5 palabras (tiene {palabras})"
            )
        if not m["fuente"].startswith("https://"):
            errores.append(f"{nombre}: la fuente debe ser una URL https")
        et = set(m["etiquetas"])
        if "agente" in et and m["herramientas"] is not True:
            errores.append(f"{nombre}: «agente» exige herramientas confirmadas")
        if "español" in et and m["espanol"] is not True:
            errores.append(f"{nombre}: «español» exige el español confirmado")
        if ("visión" in et) != ("imagen" in m["entrada"]):
            errores.append(f"{nombre}: «visión» debe coincidir con aceptar imágenes")
        largo = m["contexto"] is not None and m["contexto"] >= UMBRAL_CONTEXTO_LARGO
        if largo != ("contexto largo" in et):
            errores.append(f"{nombre}: «contexto largo» debe coincidir con el contexto documentado")
        if m["estado"] == "por_retirar" and "retiro" not in m:
            errores.append(f"{nombre}: «por_retirar» exige la fecha de retiro")
        if "neuronas_m" in m and (len(m["neuronas_m"]) != 2):
            errores.append(f"{nombre}: «neuronas_m» debe tener entrada y salida")
    for m in modelos:
        if (
            isinstance(m, dict)
            and m.get("alias_de")
            and (m.get("provider"), m["alias_de"]) not in vistos
        ):
            errores.append(
                f"{m.get('provider')}/{m.get('id')}: alias_de apunta a un id que no existe"
            )
    excluidos = doc.get("excluidos", [])
    if not isinstance(excluidos, list):
        errores.append("«excluidos» debe ser una lista")
    else:
        for x in excluidos:
            if not (isinstance(x, dict) and {"provider", "id", "motivo"} <= set(x)):
                errores.append(f"excluido mal formado: {x!r}"[:120])
            elif (x["provider"], x["id"]) in vistos:
                errores.append(
                    f"{x['provider']}/{x['id']}: está a la vez en modelos y en excluidos"
                )
    return errores


_cache_catalogo: dict[str, Any] | None = None
_cerrojo = threading.Lock()


def _catalogo() -> dict[str, Any]:
    global _cache_catalogo
    with _cerrojo:
        if _cache_catalogo is None:
            try:
                doc = json.loads(RUTA_CATALOGO.read_text(encoding="utf-8"))
            except (OSError, ValueError) as e:
                raise _error(
                    "No se pudo leer el catálogo de modelos.",
                    f"El archivo planb/data/catalogo_modelos.json falta o está dañado ({type(e).__name__}).",
                    "Vuelve a descomprimir Plan B o reinstálalo; tus datos y claves no se tocan.",
                ) from None
            errores = validar_catalogo(doc)
            if errores:
                raise _error(
                    "El catálogo de modelos tiene errores.",
                    "; ".join(errores[:3])
                    + (f" (y {len(errores) - 3} más)" if len(errores) > 3 else ""),
                    "Reinstala Plan B para recuperar el catálogo original.",
                )
            doc["_indice"] = {(m["provider"], m["id"]): m for m in doc["modelos"]}
            doc["_excluidos"] = {
                (x["provider"], x["id"]): x["motivo"] for x in doc.get("excluidos", [])
            }
            _cache_catalogo = doc
        return _cache_catalogo


def cargar_catalogo() -> dict[str, Any]:
    """El catálogo completo (copia): {version, revisado, etiquetas, modelos, excluidos, ...}."""
    doc = _catalogo()
    return copy.deepcopy({k: v for k, v in doc.items() if not k.startswith("_")})


def _entrada(provider: str, model: str) -> dict[str, Any] | None:
    return _catalogo()["_indice"].get((provider, model))


def _excluido(provider: str, model: str) -> str | None:
    return _catalogo()["_excluidos"].get((provider, model))


# ---------------------------------------------------------------- medidas (lectura)


def _ruta_medidas() -> Path:
    return config.home() / "medidas.json"


def leer_medidas() -> dict[str, Any]:
    """Las mediciones guardadas: {"proveedor|modelo": {...}}. Un archivo ausente o dañado es {}."""
    try:
        datos = json.loads(_ruta_medidas().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    modelos = datos.get("modelos") if isinstance(datos, dict) else None
    return modelos if isinstance(modelos, dict) else {}


def _guardar_medidas(modelos: dict[str, Any]) -> None:
    """Escritura atómica: archivo temporal en la misma carpeta y reemplazo."""
    ruta = _ruta_medidas()
    ruta.parent.mkdir(parents=True, exist_ok=True)
    cuerpo = json.dumps({"version": 1, "modelos": modelos}, ensure_ascii=False, indent=1).encode()
    fd, tmp = tempfile.mkstemp(prefix=".medidas-", suffix=".tmp", dir=ruta.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(cuerpo)
            f.flush()
            with contextlib.suppress(OSError):
                os.fsync(f.fileno())
        with contextlib.suppress(OSError):
            Path(tmp).chmod(0o600)
        Path(tmp).replace(ruta)
    except BaseException:
        with contextlib.suppress(OSError):
            Path(tmp).unlink()
        raise


def _clave(provider: str, model: str) -> str:
    return f"{provider}|{model}"


def _edad_dias(fecha: Any) -> float | None:
    if not isinstance(fecha, str):
        return None
    try:
        t = datetime.fromisoformat(fecha)
    except ValueError:
        return None
    return (_ahora() - t.timestamp()) / 86400


def clase_velocidad(primer_token_s: float | None) -> str | None:
    if primer_token_s is None:
        return None
    if primer_token_s <= UMBRAL_RAPIDO_S:
        return "rápido"
    return "medio" if primer_token_s <= UMBRAL_MEDIO_S else "lento"


def _resumen_medida(
    provider: str, model: str, medidas: dict[str, Any] | None
) -> dict[str, Any] | None:
    """Resumen de la medición vigente de un modelo, o None si no hay o está vencida."""
    ent = (medidas if medidas is not None else leer_medidas()).get(_clave(provider, model))
    if not isinstance(ent, dict):
        return None
    edad = _edad_dias(ent.get("fecha"))
    if edad is None or edad > MEDIDA_VIGENTE_DIAS:
        return None
    pruebas = ent.get("pruebas") if isinstance(ent.get("pruebas"), dict) else {}

    def ok(nombre: str) -> bool | None:
        p = pruebas.get(nombre)
        return p.get("ok") if isinstance(p, dict) and isinstance(p.get("ok"), bool) else None

    def definitivo_malo(nombre: str) -> bool:
        p = pruebas.get(nombre)
        return isinstance(p, dict) and p.get("ok") is False and not p.get("transitorio")

    lat = pruebas.get("latencia") if isinstance(pruebas.get("latencia"), dict) else {}
    primer = lat.get("primer_token_s") if lat.get("ok") else None
    return {
        "fecha": ent.get("fecha"),
        "estado": ent.get("estado"),
        "retirado": ent.get("estado") == "retirado",
        "agente": ok("herramientas"),
        "agente_descartado": definitivo_malo("herramientas"),
        "codigo": ok("codigo"),
        "razonamiento": ok("razonamiento"),
        "formato": ok("formato"),
        "primer_token_s": primer,
        "total_s": lat.get("total_s") if lat.get("ok") else None,
        "velocidad": clase_velocidad(primer),
        "razones": {
            n: p.get("razon")
            for n, p in pruebas.items()
            if isinstance(p, dict) and p.get("ok") is False
        },
    }


# ---------------------------------------------------------------- etiqueta, insignias, info

_RE_PARENTESIS = re.compile(r"\s*\(([^)]*)\)")


def _plano(texto: str) -> str:
    """Quita paréntesis anidados: «traducción (23 idiomas)» -> «traducción, 23 idiomas»."""
    return _RE_PARENTESIS.sub(r", \1", texto).strip(" ,")


def insignias(
    provider: str, model: str, medidas: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """Insignias medidas (nunca del catálogo): [{clave, texto, ok}]. Vacía si no hay medición."""
    m = _resumen_medida(provider, model, medidas)
    if m is None:
        return []
    out: list[dict[str, Any]] = []
    if m["retirado"]:
        return [{"clave": "retirado", "texto": "retirado", "ok": False}]
    if m["agente"]:
        out.append({"clave": "agente", "texto": "agente ✓", "ok": True})
    elif m["agente_descartado"]:
        out.append({"clave": "agente", "texto": "agente ✗", "ok": False})
    if m["codigo"]:
        out.append({"clave": "codigo", "texto": "código ✓", "ok": True})
    if m["razonamiento"]:
        out.append({"clave": "razonamiento", "texto": "razonamiento ✓", "ok": True})
    if m["formato"]:
        out.append({"clave": "formato", "texto": "formato ✓", "ok": True})
    if m["velocidad"]:
        out.append({"clave": "velocidad", "texto": m["velocidad"], "ok": m["velocidad"] != "lento"})
    return out


def etiqueta(provider: str, model: str, medidas: dict[str, Any] | None = None) -> str:
    """Texto para el paréntesis: «código y agentes · agente ✓ · rápido».

    Sin medición solo sale lo que dice el catálogo; un modelo desconocido sale «sin evaluar».
    """
    ent = _entrada(provider, model)
    base = _plano(ent["bueno_para"]) if ent else "sin evaluar"
    partes = [base, *(i["texto"] for i in insignias(provider, model, medidas))]
    return " · ".join(partes)


def info(provider: str, model: str, medidas: dict[str, Any] | None = None) -> dict[str, Any]:
    """Ficha de un modelo: catálogo + medición + etiqueta. Los no catalogados salen «sin evaluar»."""
    ent = _entrada(provider, model)
    if ent is not None:
        ficha = copy.deepcopy(ent)
        ficha["en_catalogo"] = True
    else:
        ficha = {
            "provider": provider,
            "id": model,
            "nombre": model,
            "familia": None,
            "abierto": None,
            "licencia": None,
            "params_b": None,
            "activos_b": None,
            "contexto": None,
            "herramientas": None,
            "espanol": None,
            "entrada": ["texto"],
            "etiquetas": [],
            "bueno_para": "sin evaluar",
            "fuente": None,
            "verificado": False,
            "estado": "sin_evaluar",
            "en_catalogo": False,
        }
    ficha["excluido"] = _excluido(provider, model)
    med = _resumen_medida(provider, model, medidas)
    ficha["medido"] = med
    ficha["insignias"] = insignias(provider, model, medidas)
    ficha["etiqueta"] = etiqueta(provider, model, medidas)
    return ficha


# ---------------------------------------------------------------- recomendados

PRUEBA_DE_TAREA = {
    "código": "codigo",
    "razonamiento": "razonamiento",
    "español": "formato",
    "agente": "herramientas",
    "rápido": "latencia",
}
_PENAL_ESTADO = {
    "vigente": 0.0,
    "preview": 3.0,
    "por_retirar": 8.0,
    "legado": 15.0,
    "descontinuado": 1000.0,
}
POR_TAREA = 5
MAX_POR_PROVEEDOR = 2


def _tam(ent: dict[str, Any]) -> float:
    return float(ent["activos_b"] or ent["params_b"] or 0)


def _puntaje(
    ent: dict[str, Any], tarea: str, med: dict[str, Any] | None
) -> tuple[float, str] | None:
    """Puntaje de un modelo para una tarea y el motivo en español, o None si no entra."""
    if tarea not in ent["etiquetas"]:
        return None
    if ent.get("gratis") is False or ent["estado"] == "descontinuado":
        return None
    if med and med["retirado"]:
        return None
    prueba = PRUEBA_DE_TAREA.get(tarea)
    pts = 0.0
    aprobadas: list[str] = []
    if med:
        for nombre, clave in (
            ("herramientas", "agente"),
            ("código", "codigo"),
            ("razonamiento", "razonamiento"),
            ("formato", "formato"),
        ):
            if med.get(clave):
                aprobadas.append(nombre)
        pts += 5.0 * len(aprobadas)
        propia = {
            "herramientas": "agente",
            "codigo": "codigo",
            "razonamiento": "razonamiento",
            "formato": "formato",
        }.get(prueba or "")
        if propia:
            if med.get(propia):
                pts += 100.0
            elif propia == "agente" and med.get("agente_descartado"):
                return None
            elif med.get(propia) is False and propia != "agente":
                pts -= 40.0
    if tarea == "rápido":
        if med and med.get("primer_token_s") is not None:
            pts += 100.0 - 8.0 * min(med["primer_token_s"], 12.0)
        elif ent.get("tps"):
            pts += 30.0 + ent["tps"] / 50.0
        else:
            pts += 20.0 - 3.0 * math.log10(1 + _tam(ent))
    else:
        pts += 6.0 * math.log10(1 + _tam(ent))
        if med and med.get("velocidad") == "lento":
            pts -= 5.0
    if tarea == "agente" and ent["herramientas"] is True:
        pts += 10.0
    pts -= _PENAL_ESTADO[ent["estado"]]
    if ent.get("alias_de"):
        pts -= 2.0
    if ent.get("retiro"):
        dias = (
            datetime.fromisoformat(ent["retiro"]).replace(tzinfo=UTC).timestamp() - _ahora()
        ) / 86400
        if dias < 0:
            return None
        if dias < 30:
            pts -= 50.0
    if med and aprobadas and (prueba is None or any(a for a in aprobadas)):
        motivo = "Medido aquí: " + ", ".join(aprobadas)
        if med.get("primer_token_s") is not None:
            motivo += f"; primer token en {med['primer_token_s']:.1f} s".replace(".", ",")
        motivo += f". {_plano(ent['bueno_para']).capitalize()}."
    else:
        motivo = f"Según la documentación: {_plano(ent['bueno_para'])} (sin medir)."
    if ent.get("retiro"):
        motivo += f" Sale de OpenRouter el {ent['retiro']}."
    return pts, motivo


def _proveedores_sanos() -> set[str]:
    """Proveedores con clave y que no están en pausa por fallos seguidos."""
    sanos = set()
    for ficha in proveedores.estado_proveedores():
        if ficha["configurado"] and not ficha["local"] and ficha["punto"] != "rojo":
            sanos.add(ficha["id"])
    return sanos


def recomendados(
    vivos: dict[str, tuple[list[str], str]] | None = None,
    proveedores_ok: set[str] | None = None,
    medidas: dict[str, Any] | None = None,
    por_tarea: int = POR_TAREA,
) -> dict[str, list[dict[str, Any]]]:
    """Mejores modelos por tarea: [{provider, model, motivo, ...}] ordenados.

    Con mediciones vigentes mandan ellas; sin medir, manda la heurística del catálogo. Solo
    entran proveedores configurados y sanos (`proveedores_ok` los fija a mano). `vivos` es
    {proveedor: (ids, origen)}: si el origen es «vivo», el modelo debe estar en la lista.
    """
    cat = _catalogo()
    ok = _proveedores_sanos() if proveedores_ok is None else proveedores_ok
    meds = medidas if medidas is not None else leer_medidas()
    orden = {p: i for i, p in enumerate(PROVEEDORES)}
    resultado: dict[str, list[dict[str, Any]]] = {}
    for tarea in ETIQUETAS:
        if tarea == "general":
            continue
        filas: list[tuple[float, int, str, dict[str, Any], str]] = []
        for ent in cat["modelos"]:
            pid = ent["provider"]
            if pid not in ok:
                continue
            if (
                vivos
                and pid in vivos
                and vivos[pid][1] == "vivo"
                and ent["id"] not in vivos[pid][0]
            ):
                continue
            r = _puntaje(ent, tarea, _resumen_medida(pid, ent["id"], meds))
            if r:
                filas.append((-r[0], orden.get(pid, 99), ent["id"], ent, r[1]))
        filas.sort(key=lambda f: f[:3])
        elegidos: list[dict[str, Any]] = []
        por_prov: dict[str, int] = {}
        for _, _, _, ent, motivo in filas:
            if por_prov.get(ent["provider"], 0) >= MAX_POR_PROVEEDOR:
                continue
            por_prov[ent["provider"]] = por_prov.get(ent["provider"], 0) + 1
            elegidos.append(
                {
                    "provider": ent["provider"],
                    "model": ent["id"],
                    "nombre": ent["nombre"],
                    "motivo": motivo,
                    "medido": _resumen_medida(ent["provider"], ent["id"], meds) is not None,
                    "etiqueta": etiqueta(ent["provider"], ent["id"], meds),
                }
            )
            if len(elegidos) >= por_tarea:
                break
        resultado[tarea] = elegidos
    return resultado


# ---------------------------------------------------------------- listar


def combinar(
    provider: str,
    ids: list[str],
    origen: str,
    medidas: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Cruza los ids que devolvió el proveedor con el catálogo.

    Con origen «vivo» salen exactamente esos ids (menos los excluidos: voz, imagen, seguridad);
    con cualquier otro origen (lista de partida o sin red) salen también los del catálogo.
    """
    meds = medidas if medidas is not None else leer_medidas()
    cat = _catalogo()
    lista = [i for i in dict.fromkeys(ids) if _excluido(provider, i) is None]
    if origen != "vivo":
        extra = [
            m["id"]
            for m in cat["modelos"]
            if m["provider"] == provider and m["estado"] != "descontinuado" and m["id"] not in lista
        ]
        lista += extra
    rec = recomendados(
        vivos={provider: (ids, origen)}, proveedores_ok={provider}, medidas=meds, por_tarea=3
    )
    top = {(r["provider"], r["model"]) for rs in rec.values() for r in rs}
    filas = []
    for pos, mid in enumerate(lista):
        f = info(provider, mid, meds)
        med = f["medido"]
        grupo = 3
        if f["estado"] == "descontinuado" or f.get("gratis") is False or (med and med["retirado"]):
            grupo = 5
        elif not f["en_catalogo"]:
            grupo = 4
        elif f["estado"] == "legado":
            grupo = 3
        elif f["estado"] == "por_retirar":
            grupo = 2
        elif (provider, mid) in top:
            grupo = 0
        else:
            grupo = 1
        filas.append(
            (
                grupo,
                -_tam(f) if f["en_catalogo"] else 0.0,
                pos,
                {
                    "id": mid,
                    "nombre": f["nombre"],
                    "etiqueta": f["etiqueta"],
                    "bueno_para": f["bueno_para"],
                    "etiquetas": f["etiquetas"],
                    "insignias": f["insignias"],
                    "medido": med,
                    "en_catalogo": f["en_catalogo"],
                    "estado": f["estado"],
                    "gratis": f.get("gratis", True),
                    "retiro": f.get("retiro"),
                    "nota": f.get("nota"),
                    "licencia": f["licencia"],
                    "abierto": f["abierto"],
                    "contexto": f["contexto"],
                    "verificado": f["verificado"],
                    "origen": origen,
                    "recomendado": (provider, mid) in top,
                    "retirado": bool(med and med["retirado"]),
                },
            )
        )
    filas.sort(key=lambda t: t[:3])
    return [t[3] for t in filas]


async def listar(provider: str) -> list[dict[str, Any]]:
    """Los modelos vivos del proveedor cruzados con el catálogo (los no catalogados: «sin evaluar»)."""
    ids, origen = await proveedores.listar_modelos_con_origen(provider)
    return combinar(provider, ids, origen)


# ---------------------------------------------------------------- batería de pruebas

PROMPT_LATENCIA = "Responde únicamente con la palabra: listo"
PROMPT_FORMATO = (
    "Responde únicamente con un objeto JSON válido, sin explicaciones ni bloques de código. "
    'Debe tener exactamente tres claves: "saludo" con el texto hola mundo, "cantidad" con el '
    'número 3 (sin comillas) y "colores" con una lista que contenga, en este orden, los textos '
    "rojo, verde y azul."
)
FORMATO_ESPERADO = {"saludo": "hola mundo", "cantidad": 3, "colores": ["rojo", "verde", "azul"]}
PROMPT_RAZONAMIENTO = (
    "En una librería cada cuaderno cuesta $1.250. Ana compra 7 cuadernos, le hacen un descuento "
    "de $500 sobre el total de la compra y paga con un billete de $10.000. ¿Cuánto vuelto recibe? "
    "Puedes razonar, pero termina con una última línea que diga exactamente "
    "«RESPUESTA: » seguido solo del número entero."
)
RAZONAMIENTO_ESPERADO = 1750
PROMPT_CODIGO = (
    "Escribe en Python la función `def es_palindromo(texto: str) -> bool:` que devuelva True si el "
    "texto es un palíndromo ignorando mayúsculas, espacios y signos de puntuación (solo cuentan "
    "letras y dígitos). No uses importaciones. Responde únicamente con el código, en un solo "
    "bloque de código."
)
PRUEBAS_CODIGO = (
    ('es_palindromo("Anita lava la tina")', True),
    ('es_palindromo("A man, a plan, a canal: Panama")', True),
    ('es_palindromo("hola")', False),
    ('es_palindromo("")', True),
    ('es_palindromo("12321")', True),
    ('es_palindromo("12345")', False),
)
PROMPT_HERRAMIENTA = (
    "Necesito saber el clima actual de Valparaíso, en grados celsius. Usa la herramienta "
    "obtener_clima para averiguarlo."
)
HERRAMIENTA = {
    "type": "function",
    "function": {
        "name": "obtener_clima",
        "description": "Obtiene el clima actual de una ciudad.",
        "parameters": {
            "type": "object",
            "properties": {
                "ciudad": {"type": "string", "description": "Nombre de la ciudad."},
                "unidad": {"type": "string", "enum": ["celsius", "fahrenheit"]},
            },
            "required": ["ciudad", "unidad"],
        },
    },
}

# Segundos máximos de pared por prueba (los modelos que piensan en silencio necesitan más).
LIMITE_PRUEBA_S = {
    "latencia": 40.0,
    "herramientas": 60.0,
    "formato": 60.0,
    "codigo": 90.0,
    "razonamiento": 120.0,
}
ORDEN_PRUEBAS = ("latencia", "herramientas", "formato", "codigo", "razonamiento")


def _sin_acentos(t: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFD", t) if unicodedata.category(c) != "Mn"
    ).lower()


def _quitar_cercas(texto: str) -> str:
    m = re.search(r"```[a-zA-Z0-9_+-]*\s*\n(.*?)```", texto, re.S)
    return m.group(1) if m else texto


def verificar_formato(texto: str) -> tuple[bool, str | None]:
    """El JSON de la prueba en español: ok si es exactamente el objeto pedido."""
    cuerpo = _quitar_cercas(texto).strip()
    i, j = cuerpo.find("{"), cuerpo.rfind("}")
    if i < 0 or j <= i:
        return False, "no devolvió un objeto JSON"
    try:
        dato = json.loads(cuerpo[i : j + 1])
    except ValueError:
        return False, "el JSON no es válido"
    if (
        not isinstance(dato, dict)
        or dato != FORMATO_ESPERADO
        or type(dato.get("cantidad")) is not int
    ):
        return False, "el JSON no tiene las claves y valores pedidos"
    return True, None


def _numero(token: str) -> int | None:
    s = token.strip().rstrip(".,")
    if re.fullmatch(r"\d{1,3}([.,]\d{3})+", s):
        return int(re.sub(r"[.,]", "", s))
    if re.fullmatch(r"\d+([.,]0+)?", s):
        return int(re.split(r"[.,]", s)[0])
    return None


def verificar_razonamiento(texto: str) -> tuple[bool, str | None]:
    """Ok si la respuesta final es 1750 (línea «RESPUESTA: n» o, si falta, el último número)."""
    marcas = re.findall(r"RESPUESTA:\s*\$?\s*([\d.,]+)", texto, re.I)
    candidato = marcas[-1] if marcas else None
    if candidato is None:
        numeros = re.findall(r"\d[\d.,]*", texto)
        candidato = numeros[-1] if numeros else None
    if candidato is None:
        return False, "no dio una respuesta numérica"
    valor = _numero(candidato)
    if valor == RAZONAMIENTO_ESPERADO:
        return True, None
    return False, "la respuesta numérica es incorrecta"


def extraer_codigo(texto: str) -> str:
    m = re.search(r"```(?:python|py)?\s*\n(.*?)```", texto, re.S | re.I)
    return (m.group(1) if m else texto).strip("\n")


_IMPORTS_OK = frozenset(
    {
        "re",
        "string",
        "unicodedata",
        "math",
        "itertools",
        "functools",
        "collections",
        "typing",
        "operator",
        "__future__",
    }
)
_NOMBRES_PROHIBIDOS = frozenset(
    {
        "open",
        "exec",
        "eval",
        "compile",
        "__import__",
        "getattr",
        "setattr",
        "delattr",
        "globals",
        "locals",
        "vars",
        "input",
        "breakpoint",
        "memoryview",
        "help",
        "exit",
        "quit",
        "dir",
    }
)


def _codigo_seguro(codigo: str) -> str | None:
    """Motivo de rechazo del código o None. Defensa en capas: no es una frontera de seguridad."""
    if len(codigo) > 8000:
        return "el código es demasiado largo"
    try:
        arbol = ast.parse(codigo)
    except (SyntaxError, ValueError, RecursionError):
        return "el código no es Python válido"
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.Import):
            if any(a.name.split(".")[0] not in _IMPORTS_OK for a in nodo.names):
                return "importa módulos no permitidos"
        elif isinstance(nodo, ast.ImportFrom):
            if (nodo.module or "").split(".")[0] not in _IMPORTS_OK or nodo.level:
                return "importa módulos no permitidos"
        elif isinstance(nodo, ast.Attribute) and nodo.attr.startswith("__"):
            return "accede a atributos internos"
        elif isinstance(nodo, ast.Name) and (
            nodo.id in _NOMBRES_PROHIBIDOS or (nodo.id.startswith("__") and nodo.id != "__name__")
        ):
            return "usa funciones no permitidas"
    return None


_RUNNER = r"""
import builtins, json, sys
datos = json.loads(sys.stdin.read())
try:
    import resource
    for r, v in ((resource.RLIMIT_CPU, 4), (resource.RLIMIT_AS, 768 * 1024 * 1024), (resource.RLIMIT_FSIZE, 0)):
        resource.setrlimit(r, (v, v))
except Exception:
    pass
PERMITIDOS = set(datos["imports"])
real_import = builtins.__import__
def importar(nombre, *a, **k):
    if nombre.split(".")[0] not in PERMITIDOS:
        raise ImportError("módulo no permitido")
    return real_import(nombre, *a, **k)
seguros = {n: getattr(builtins, n) for n in (
    "abs all any bool chr dict enumerate filter float frozenset int isinstance iter len list map max min next "
    "ord print range repr reversed round set slice sorted str sum tuple zip Exception ValueError TypeError "
    "IndexError KeyError StopIteration ZeroDivisionError ArithmeticError True False None").split() if hasattr(builtins, n)}
seguros["__import__"] = importar
seguros["__build_class__"] = builtins.__build_class__
ambito = {"__name__": "modelo", "__builtins__": seguros}
exec(compile(datos["codigo"], "<modelo>", "exec"), ambito)
f = ambito.get("es_palindromo")
if not callable(f):
    print("FALTA")
    sys.exit(0)
for expr, esperado in datos["pruebas"]:
    if eval(expr, {"__builtins__": {}}, {"es_palindromo": f}) is not esperado:
        print("MAL " + expr)
        sys.exit(0)
print("OK")
"""


def ejecutar_codigo(codigo: str, *, limite_s: float = 6.0) -> tuple[bool, str | None]:
    """Corre el código del modelo contra las pruebas en un subproceso aislado.

    Capas: lista blanca de importaciones y nombres (AST), builtins reducidos, carpeta temporal vacía,
    entorno vacío, sin escritura de archivos y límites de CPU y memoria donde el sistema los admite
    (no en Windows), y un tiempo máximo. No es una frontera de seguridad contra código hostil: es
    para una función trivial pedida a un modelo.
    """
    rechazo = _codigo_seguro(codigo)
    if rechazo:
        return False, rechazo
    entorno = {"PYTHONIOENCODING": "utf-8"}
    if os.name == "nt":
        entorno["SYSTEMROOT"] = os.environ.get("SYSTEMROOT", "")
    carga = json.dumps(
        {
            "codigo": codigo,
            "pruebas": [list(p) for p in PRUEBAS_CODIGO],
            "imports": sorted(_IMPORTS_OK),
        }
    )
    with tempfile.TemporaryDirectory(prefix="planb-codigo-") as carpeta:
        try:
            r = subprocess.run(
                [sys.executable, "-I", "-c", _RUNNER],
                input=carga,
                capture_output=True,
                text=True,
                timeout=limite_s,
                cwd=carpeta,
                env=entorno,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return False, "el código tardó demasiado (posible bucle infinito)"
        except OSError:
            return False, "no se pudo ejecutar la prueba de código en este equipo"
    salida = r.stdout.strip()
    if salida == "OK":
        return True, None
    if salida == "FALTA":
        return False, "no definió la función es_palindromo"
    if salida.startswith("MAL"):
        return False, "la función da un resultado incorrecto"
    return False, "el código falló al ejecutarse"


def verificar_herramienta(llamadas: list[dict[str, Any]]) -> tuple[bool, str | None]:
    if not llamadas:
        return False, "no llamó a la herramienta"
    ll = llamadas[0]
    if ll.get("nombre") != "obtener_clima":
        return False, "llamó a otra herramienta"
    if "args_invalidos" in ll:
        return False, "los argumentos no son JSON válido"
    args = ll.get("args")
    if not isinstance(args, dict):
        return False, "los argumentos no son un objeto"
    ciudad = args.get("ciudad")
    if not isinstance(ciudad, str) or "valparaiso" not in _sin_acentos(ciudad):
        return False, "el argumento «ciudad» es incorrecto"
    if args.get("unidad") != "celsius":
        return False, "el argumento «unidad» es incorrecto"
    return True, None


# ---------------------------------------------------------------- medición

# Intervalo mínimo entre peticiones a un mismo proveedor, en segundos. Groq y OpenRouter salen de
# sus límites documentados (30 y 20 por minuto); el resto son valores conservadores, no límites
# oficiales verificados.
INTERVALO_S = {
    "groq": 2.2,
    "openrouter": 3.2,
    "gemini": 4.0,
    "cohere": 3.2,
    "mistral": 1.5,
    "nvidia": 1.5,
    "cloudflare": 1.0,
}
INTERVALO_DEFECTO_S = 2.0
# Máximo de peticiones de una corrida por proveedor. OpenRouter documenta 50 por día con menos de
# 10 créditos; Cohere con clave de prueba tiene un tope mensual bajo (verificar); el resto, prudencia.
TOPE_PETICIONES = {"openrouter": 40, "cohere": 40, "gemini": 60}
TOPE_DEFECTO = 100
PARALELO_POR_PROVEEDOR = 2
TIMEOUT_LECTURA_S = 30.0


class _Cancelado(Exception):
    pass


def _fallo(e: Exception) -> dict[str, Any]:
    """Convierte un error del proveedor en el resultado de una prueba, sin texto del servidor."""
    kind = getattr(e, "kind", "server")
    status = getattr(e, "status", None)
    http = f" (HTTP {status})" if status else ""
    r: dict[str, Any] = {"ok": False, "kind": kind, "status": status, "transitorio": False}
    if kind == "rate_limit":
        r.update(razon=f"límite de peticiones{http or ' (429)'}", transitorio=True, estado="limite")
    elif kind == "model" or status in (404, 410):
        r.update(razon=f"retirado o sin acceso{http}", estado="retirado")
    elif kind == "auth":
        r.update(razon=f"clave rechazada o sin permiso{http}", estado="auth")
    elif kind == "url":
        r.update(razon="dirección del servicio incorrecta", estado="url")
    elif kind == "server":
        r.update(razon=f"error del proveedor{http}", transitorio=True, estado="error")
    elif kind == "timeout":
        r.update(razon="no respondió a tiempo", transitorio=True, estado="error")
    elif kind == "network":
        r.update(razon="sin conexión con el proveedor", transitorio=True, estado="error")
    else:
        r.update(razon=f"el proveedor rechazó la petición{http}", estado="error")
    return r


async def _pedir(
    provider: str,
    model: str,
    mensajes: list[dict],
    *,
    tools: list[dict] | None,
    limite_s: float,
    cancelar: asyncio.Event,
) -> dict[str, Any]:
    """Una petición con stream: texto, llamadas y tiempos, o un fallo clasificado."""
    t0 = time.perf_counter()
    primero: float | None = None
    texto = ""
    llamadas: list[dict[str, Any]] = []
    try:
        async with asyncio.timeout(limite_s):
            gen = proveedores.stream_chat(
                provider,
                model,
                mensajes,
                tools=tools,
                temperature=0.2,
                timeout=TIMEOUT_LECTURA_S,
                cancelar=cancelar,
                reintentos=0,
            )
            try:
                async for ev in gen:
                    if ev["tipo"] == "delta":
                        if primero is None:
                            primero = time.perf_counter() - t0
                        texto += ev["texto"]
                    elif ev["tipo"] == "llamadas":
                        if primero is None:
                            primero = time.perf_counter() - t0
                        llamadas = ev["llamadas"]
            finally:
                await gen.aclose()
    except TimeoutError:
        return {
            **_fallo(_Sintetico("timeout")),
            "razon": f"tardó más de {limite_s:g} s",
            "s": round(time.perf_counter() - t0, 2),
        }
    except proveedores.ErrorProveedor as e:
        if e.kind == "cancelado":
            raise _Cancelado from None
        return {**_fallo(e), "s": round(time.perf_counter() - t0, 2)}
    return {
        "ok": True,
        "texto": texto,
        "llamadas": llamadas,
        "primer_token_s": round(primero, 3) if primero is not None else None,
        "total_s": round(time.perf_counter() - t0, 3),
    }


class _Sintetico(Exception):
    def __init__(self, kind: str):
        super().__init__(kind)
        self.kind = kind
        self.status = None


async def _a_hilo(fn: Callable[..., Any], *a: Any) -> Any:
    return await asyncio.to_thread(fn, *a)


async def _evaluar(nombre: str, crudo: dict[str, Any]) -> dict[str, Any]:
    """Aplica la verificación automática de la prueba al resultado crudo de la petición."""
    if not crudo["ok"]:
        return {k: v for k, v in crudo.items() if k not in ("texto", "llamadas")}
    base = {"s": crudo["total_s"], "primer_token_s": crudo["primer_token_s"]}
    texto = crudo["texto"]
    if nombre == "latencia":
        ok, razon = (bool(texto.strip()), None if texto.strip() else "no devolvió texto visible")
        base["total_s"] = crudo["total_s"]
    elif nombre == "herramientas":
        ok, razon = verificar_herramienta(crudo["llamadas"])
    elif nombre == "formato":
        ok, razon = (
            verificar_formato(texto) if texto.strip() else (False, "no devolvió texto visible")
        )
    elif nombre == "razonamiento":
        ok, razon = (
            verificar_razonamiento(texto) if texto.strip() else (False, "no devolvió texto visible")
        )
    else:
        codigo = extraer_codigo(texto)
        ok, razon = (
            await _a_hilo(ejecutar_codigo, codigo)
            if texto.strip()
            else (False, "no devolvió texto visible")
        )
    return {"ok": ok, "razon": razon, "transitorio": False, **base}


_PEDIDOS: dict[str, tuple[str, list[dict] | None]] = {
    "latencia": (PROMPT_LATENCIA, None),
    "herramientas": (PROMPT_HERRAMIENTA, [HERRAMIENTA]),
    "formato": (PROMPT_FORMATO, None),
    "codigo": (PROMPT_CODIGO, None),
    "razonamiento": (PROMPT_RAZONAMIENTO, None),
}


class _Ritmo:
    """Garantiza un intervalo mínimo entre inicios de petición a un proveedor."""

    def __init__(self, intervalo_s: float) -> None:
        self.intervalo = intervalo_s
        self._lock = asyncio.Lock()
        self._ultimo = 0.0

    async def esperar(self) -> None:
        async with self._lock:
            falta = self._ultimo + self.intervalo - time.monotonic()
            if falta > 0:
                await _dormir(falta)
            self._ultimo = time.monotonic()


_dormir = asyncio.sleep  # las pruebas lo sustituyen para no esperar de verdad

Progreso = Callable[[dict[str, Any]], Awaitable[None] | None]


async def _avisar(progreso: Progreso | None, ev: dict[str, Any]) -> None:
    if progreso is None:
        return
    try:
        r = progreso(ev)
        if asyncio.iscoroutine(r):
            await r
    except Exception as e:  # un fallo del que escucha no debe frenar la medición
        log.info("El callback de progreso falló (%s).", type(e).__name__)


class _Corrida:
    """Estado compartido de una corrida de `medir`."""

    def __init__(
        self,
        medidas: dict[str, Any],
        progreso: Progreso | None,
        cancelar: asyncio.Event,
        total: int,
        pausa: bool,
    ):
        self.medidas = medidas
        self.progreso = progreso
        self.cancelar = cancelar
        self.total = total
        self.hecho = 0
        self.peticiones = 0
        self.pausa = pausa
        self.guardar = asyncio.Lock()
        self.por_proveedor: dict[str, dict[str, Any]] = {}
        self.resumen_modelos: dict[str, str] = {}

    async def volcar(self) -> None:
        async with self.guardar:
            await _a_hilo(_guardar_medidas, self.medidas)


def _estado_modelo(pruebas: dict[str, dict[str, Any]]) -> str:
    if any(p.get("estado") == "retirado" for p in pruebas.values()):
        return "retirado"
    lat = pruebas.get("latencia")
    if lat and not lat["ok"]:
        return "limite" if lat.get("estado") == "limite" else "error"
    if pruebas and all(p["ok"] for p in pruebas.values()):
        return "ok"
    return "parcial"


async def _medir_modelo(
    pid: str, model: str, c: _Corrida, ritmo: _Ritmo, prov: dict[str, Any]
) -> None:
    tope = TOPE_PETICIONES.get(pid, TOPE_DEFECTO)
    pruebas: dict[str, dict[str, Any]] = {}
    await _avisar(
        c.progreso,
        {"tipo": "modelo", "provider": pid, "model": model, "hecho": c.hecho, "total": c.total},
    )
    for nombre in ORDEN_PRUEBAS:
        if c.cancelar.is_set():
            raise _Cancelado
        if prov["parado"]:
            break
        if prov["peticiones"] >= tope:
            prov["parado"] = f"tope de {tope} peticiones por corrida"
            break
        prompt, tools = _PEDIDOS[nombre]
        await ritmo.esperar()
        if c.cancelar.is_set():
            raise _Cancelado
        prov["peticiones"] += 1
        c.peticiones += 1
        crudo = await _pedir(
            pid,
            model,
            [{"role": "user", "content": prompt}],
            tools=tools,
            limite_s=LIMITE_PRUEBA_S[nombre],
            cancelar=c.cancelar,
        )
        res = await _evaluar(nombre, crudo)
        pruebas[nombre] = res
        await _avisar(
            c.progreso,
            {
                "tipo": "prueba",
                "provider": pid,
                "model": model,
                "prueba": nombre,
                "ok": res["ok"],
                "razon": res.get("razon"),
            },
        )
        if not res["ok"]:
            estado = res.get("estado")
            if estado in ("auth", "url"):
                prov["parado"] = res["razon"]
                break
            if estado == "retirado":
                break
            if estado == "limite":
                prov["limites"] += 1
                if prov["limites"] >= 2:
                    prov["parado"] = "el proveedor sigue limitando las peticiones"
                break
            if nombre == "latencia":
                break  # sin una respuesta básica no tiene sentido seguir
    if pruebas:
        _fundir(c.medidas, pid, model, pruebas)
        c.resumen_modelos[_clave(pid, model)] = c.medidas[_clave(pid, model)]["estado"]
        if pruebas.get("latencia", {}).get("ok"):
            prov["limites"] = 0
            prov["malos_seguidos"] = 0
        else:
            prov["malos_seguidos"] += 1
            if prov["malos_seguidos"] >= 3 and not prov["parado"]:
                prov["parado"] = "tres modelos seguidos sin responder"
    c.hecho += 1
    await c.volcar()
    await _avisar(
        c.progreso,
        {
            "tipo": "modelo_fin",
            "provider": pid,
            "model": model,
            "hecho": c.hecho,
            "total": c.total,
            "estado": c.resumen_modelos.get(_clave(pid, model)),
        },
    )


def _fundir(
    medidas: dict[str, Any], pid: str, model: str, nuevas: dict[str, dict[str, Any]]
) -> None:
    """Guarda las pruebas nuevas; un fallo transitorio no borra un resultado bueno anterior."""
    k = _clave(pid, model)
    previo = medidas.get(k) if isinstance(medidas.get(k), dict) else {}
    pruebas = dict(previo.get("pruebas") or {})
    for nombre, p in nuevas.items():
        limpia = {kk: vv for kk, vv in p.items() if kk != "estado"}
        if (
            not p["ok"]
            and p.get("transitorio")
            and isinstance(pruebas.get(nombre), dict)
            and pruebas[nombre].get("ok")
        ):
            continue
        pruebas[nombre] = limpia
    medidas[k] = {
        "fecha": datetime.fromtimestamp(_ahora(), UTC).isoformat(timespec="seconds"),
        "estado": _estado_modelo(
            {n: {**p, "estado": nuevas.get(n, {}).get("estado")} for n, p in pruebas.items()}
        ),
        "pruebas": pruebas,
    }


async def _trabajador(
    pid: str, cola: asyncio.Queue, c: _Corrida, ritmo: _Ritmo, prov: dict[str, Any]
) -> None:
    while not c.cancelar.is_set() and not prov["parado"]:
        try:
            model = cola.get_nowait()
        except asyncio.QueueEmpty:
            return
        await _medir_modelo(pid, model, c, ritmo, prov)


async def _reponer_salud(pid: str, prov: dict[str, Any], c: _Corrida) -> None:
    """Si la corrida terminó con fallos seguidos, una petición corta al modelo elegido por el usuario.

    stream_chat registra cada fallo en la salud del proveedor (3 seguidos lo ponen en pausa de 5
    minutos); sin esto, medir modelos retirados dejaría el proveedor en rojo para el chat normal.
    """
    if prov["malos_seguidos"] < 2 or prov["parado"] or c.cancelar.is_set():
        return
    with contextlib.suppress(Exception):
        await _pedir(
            pid,
            config.modelo_elegido(pid),
            [{"role": "user", "content": PROMPT_LATENCIA}],
            tools=None,
            limite_s=30.0,
            cancelar=c.cancelar,
        )


async def _correr_proveedor(pid: str, modelos: list[str], c: _Corrida) -> None:
    cola: asyncio.Queue = asyncio.Queue()
    for m in modelos:
        cola.put_nowait(m)
    prov = {"peticiones": 0, "parado": None, "limites": 0, "malos_seguidos": 0}
    c.por_proveedor[pid] = prov
    ritmo = _Ritmo(INTERVALO_S.get(pid, INTERVALO_DEFECTO_S) if c.pausa else 0.0)
    obreros = [
        asyncio.create_task(_trabajador(pid, cola, c, ritmo, prov))
        for _ in range(min(PARALELO_POR_PROVEEDOR, len(modelos)))
    ]
    try:
        await asyncio.gather(*obreros)
    except BaseException:
        for t in obreros:
            t.cancel()
        await asyncio.gather(*obreros, return_exceptions=True)
        raise
    if prov["parado"]:
        await _avisar(
            c.progreso, {"tipo": "proveedor_parado", "provider": pid, "motivo": prov["parado"]}
        )
    await _reponer_salud(pid, prov, c)


def _fresca(medidas: dict[str, Any], pid: str, model: str) -> bool:
    ent = medidas.get(_clave(pid, model))
    if not isinstance(ent, dict):
        return False
    edad = _edad_dias(ent.get("fecha"))
    return (
        edad is not None
        and edad <= MEDIDA_FRESCA_DIAS
        and ent.get("estado") in ("ok", "parcial", "retirado")
    )


async def _plan(
    proveedores_ids: list[str] | None,
    modelos: list[tuple[str, str]] | None,
    medidas: dict[str, Any],
    repetir: bool,
    incluir_legado: bool,
) -> dict[str, list[str]]:
    plan: dict[str, list[str]] = {}
    if modelos:
        for par in modelos:
            pid, mid = par
            _exigir_proveedor(pid)
            plan.setdefault(pid, []).append(mid)
        return plan
    ids = proveedores_ids or [
        p for p, v in PROVEEDORES.items() if not v.local and config.configurada(p)
    ]
    estados = {"vigente", "preview", "por_retirar"} | ({"legado"} if incluir_legado else set())
    for pid in ids:
        _exigir_proveedor(pid)
        vivos, origen = await proveedores.listar_modelos_con_origen(pid)
        elegibles = []
        for m in _catalogo()["modelos"]:
            if m["provider"] != pid or m["estado"] not in estados or m.get("gratis") is False:
                continue
            if m.get("alias_de") or not m["etiquetas"]:
                continue
            if origen == "vivo" and m["id"] not in vivos:
                continue
            if not repetir and _fresca(medidas, pid, m["id"]):
                continue
            elegibles.append(m["id"])
        if elegibles:
            plan[pid] = elegibles
    return plan


def _exigir_proveedor(pid: str) -> None:
    if pid not in PROVEEDORES or PROVEEDORES[pid].local:
        raise _error(
            f"Plan B no puede medir «{str(pid)[:40]}».",
            "No es un proveedor en la nube conocido: "
            + ", ".join(p for p, v in PROVEEDORES.items() if not v.local)
            + ".",
            "Elige uno de esos.",
        )
    if not config.configurada(pid):
        raise _error(
            f"{PROVEEDORES[pid].nombre} no tiene clave configurada.",
            "Sin clave no se puede medir ningún modelo de ese proveedor.",
            "Pega la clave en Ajustes > Claves y repite la medición.",
        )


async def medir(
    proveedores_ids: list[str] | None = None,
    modelos: list[tuple[str, str]] | None = None,
    progreso: Progreso | None = None,
    *,
    cancelar: asyncio.Event | None = None,
    repetir: bool = False,
    incluir_legado: bool = False,
    con_pausas: bool = True,
) -> dict[str, Any]:
    """Corre la batería en los modelos elegidos y guarda PLANB_HOME/medidas.json.

    Sin `modelos`, mide los modelos catalogados de los proveedores con clave (o `proveedores_ids`),
    saltando los alias, los de pago, los legados (salvo `incluir_legado`) y los medidos hace menos de
    7 días (salvo `repetir`). Cinco peticiones por modelo como máximo; hasta 2 modelos a la vez por
    proveedor, con un intervalo mínimo entre peticiones y un tope por proveedor. Se detiene sola si
    el proveedor rechaza la clave o limita dos veces seguidas. `cancelar` (Event) o cancelar la
    tarea la interrumpen y lo medido hasta ahí queda guardado. `progreso(evento)` recibe dicts.
    Devuelve un resumen sin claves ni texto de los servidores.
    """
    cancelar = cancelar or asyncio.Event()
    t0 = time.perf_counter()
    medidas = leer_medidas()
    plan = await _plan(proveedores_ids, modelos, medidas, repetir, incluir_legado)
    total = sum(len(v) for v in plan.values())
    c = _Corrida(medidas, progreso, cancelar, total, con_pausas)
    await _avisar(
        progreso,
        {"tipo": "inicio", "total": total, "proveedores": {p: len(v) for p, v in plan.items()}},
    )
    tareas = [asyncio.create_task(_correr_proveedor(pid, lista, c)) for pid, lista in plan.items()]
    cancelada = False
    try:
        resultados = await asyncio.gather(*tareas, return_exceptions=True)
        for r in resultados:
            if isinstance(r, _Cancelado):
                cancelada = True
            elif isinstance(r, BaseException):
                raise r
    except asyncio.CancelledError:
        for t in tareas:
            t.cancel()
        await asyncio.gather(*tareas, return_exceptions=True)
        if c.medidas:
            with contextlib.suppress(Exception):
                _guardar_medidas(c.medidas)
        raise
    cancelada = cancelada or cancelar.is_set()
    if c.medidas:
        await _a_hilo(_guardar_medidas, c.medidas)
    estados: dict[str, int] = {}
    for e in c.resumen_modelos.values():
        estados[e] = estados.get(e, 0) + 1
    resumen = {
        "modelos": total,
        "medidos": c.hecho,
        "estados": estados,
        "retirados": sorted(k for k, e in c.resumen_modelos.items() if e == "retirado"),
        "peticiones": c.peticiones,
        "cancelada": cancelada,
        "proveedores": {
            p: {"peticiones": v["peticiones"], "parado": v["parado"]}
            for p, v in c.por_proveedor.items()
        },
        "duracion_s": round(time.perf_counter() - t0, 1),
    }
    await _avisar(progreso, {"tipo": "fin", **resumen})
    return resumen


# ---------------------------------------------------------------- estado de la medición en el servidor

_MED: dict[str, Any] = {
    "corriendo": False,
    "tarea": None,
    "cancelar": None,
    "hecho": 0,
    "total": 0,
    "actual": None,
    "resumen": None,
    "error": None,
}


def estado_medicion() -> dict[str, Any]:
    return {k: v for k, v in _MED.items() if k not in ("tarea", "cancelar")}


def cancelar_medicion() -> bool:
    """Pide cancelar la medición en curso. Devuelve si había una. Llamar al apagar el servidor."""
    ev = _MED.get("cancelar")
    if _MED["corriendo"] and ev is not None:
        ev.set()
        return True
    return False


async def _correr_en_servidor(
    proveedores_ids: list[str] | None, modelos: list[tuple[str, str]] | None, repetir: bool
) -> None:
    def progreso(ev: dict[str, Any]) -> None:
        if ev["tipo"] in ("inicio", "modelo", "modelo_fin"):
            _MED["hecho"] = ev.get("hecho", 0)
            _MED["total"] = ev.get("total", _MED["total"])
        if ev["tipo"] == "modelo":
            _MED["actual"] = f"{ev['provider']}/{ev['model']}"

    try:
        _MED["resumen"] = await medir(
            proveedores_ids, modelos, progreso, cancelar=_MED["cancelar"], repetir=repetir
        )
    except asyncio.CancelledError:
        _MED["error"] = {
            "que": "La medición se interrumpió.",
            "por_que": "Plan B se estaba cerrando.",
            "como": "Lánzala de nuevo cuando quieras; lo medido quedó guardado.",
        }
        raise
    except ErrorTresPartes as e:
        _MED["error"] = e.a_dict()
    except Exception as e:  # nunca dejar la medición «corriendo» para siempre
        log.warning("La medición falló (%s).", type(e).__name__)
        _MED["error"] = {
            "que": "La medición falló.",
            "por_que": f"Error interno ({type(e).__name__}).",
            "como": "Inténtalo de nuevo; si se repite, revisa planb.log.",
        }
    finally:
        _MED["corriendo"] = False
        _MED["actual"] = None


# ---------------------------------------------------------------- rutas HTTP


def registrar(app: Any, est: Any = None) -> None:
    """Agrega las rutas del catálogo a la app de FastAPI.

    GET  /api/catalogo?proveedor=ID        modelos por proveedor, ya cruzados con el catálogo
    GET  /api/catalogo/recomendados        mejores modelos por tarea (solo proveedores con clave y sanos)
    POST /api/catalogo/medir               {proveedores?, modelos?, repetir?, cancelar?}; 202 y corre en segundo plano

    La seguridad (Host, Origin, cookie, CSRF, límite de cuerpo) la aplica el middleware global de
    seguridad.py a todo /api: aquí no se repite. `est` queda para uso futuro.
    """

    def json_error(status: int, que: str, por_que: str, como: str, codigo: str) -> JSONResponse:
        return JSONResponse(
            {"error": {"que": que, "por_que": por_que, "como": como, "codigo": codigo}},
            status_code=status,
        )

    def mala_peticion(campo: str, motivo: str) -> JSONResponse:
        return json_error(
            400,
            f"El dato «{campo}» no sirve.",
            f"{motivo[:1].upper()}{motivo[1:]}.",
            "Corrígelo y repite la acción.",
            "validacion",
        )

    async def vivos_de(ids: list[str]) -> dict[str, tuple[list[str], str]]:
        async def uno(pid: str) -> tuple[str, tuple[list[str], str]]:
            return pid, await proveedores.listar_modelos_con_origen(pid)

        return dict(await asyncio.gather(*(uno(p) for p in ids)))

    @app.get("/api/catalogo")
    async def api_catalogo(request: Request) -> Any:
        pid = request.query_params.get("proveedor")
        if pid is not None and (pid not in PROVEEDORES or PROVEEDORES[pid].local):
            return json_error(
                404,
                f"Plan B no conoce el proveedor «{pid[:40]}».",
                "Solo existen: "
                + ", ".join(p for p, v in PROVEEDORES.items() if not v.local)
                + ".",
                "Elige uno de esos.",
                "proveedor",
            )
        ids = [pid] if pid else [p for p, v in PROVEEDORES.items() if not v.local]
        try:
            _catalogo()
        except ErrorCatalogo as e:
            return json_error(500, e.que, e.por_que, e.como, "catalogo")
        meds = await asyncio.to_thread(leer_medidas)
        pares = await vivos_de(ids)
        return {
            "revisado": _catalogo()["revisado"],
            "etiquetas": list(ETIQUETAS),
            "tareas": [{"clave": k, "titulo": t} for k, t in TAREAS_UI],
            "proveedores": {
                p: {"origen": pares[p][1], "modelos": combinar(p, pares[p][0], pares[p][1], meds)}
                for p in ids
            },
            "medicion": estado_medicion(),
        }

    @app.get("/api/catalogo/recomendados")
    async def api_recomendados() -> Any:
        try:
            _catalogo()
        except ErrorCatalogo as e:
            return json_error(500, e.que, e.por_que, e.como, "catalogo")
        sanos = _proveedores_sanos()
        pares = await vivos_de(sorted(sanos)) if sanos else {}
        meds = await asyncio.to_thread(leer_medidas)
        rec = recomendados(pares, sanos, meds)
        return {
            "generado": datetime.fromtimestamp(_ahora(), UTC).isoformat(timespec="seconds"),
            "proveedores": sorted(sanos),
            "tareas": rec,
        }

    @app.post("/api/catalogo/medir")
    async def api_medir(request: Request) -> Any:
        crudo = await request.body()
        cuerpo: Any = {}
        if crudo.strip():
            try:
                cuerpo = json.loads(crudo)
            except (ValueError, RecursionError):
                cuerpo = None
        if not isinstance(cuerpo, dict):
            return json_error(
                400,
                "Los datos de la petición no se entienden.",
                "El cuerpo no es un objeto JSON.",
                "Recarga la página de Plan B y repite la acción.",
                "validacion",
            )
        if cuerpo.get("cancelar") is True:
            if cancelar_medicion():
                return JSONResponse({"cancelando": True}, status_code=202)
            return json_error(
                409,
                "No hay una medición en curso.",
                "Nada que cancelar.",
                "Lanza una medición primero.",
                "sin_medicion",
            )
        if _MED["corriendo"]:
            return json_error(
                409,
                "Ya hay una medición en curso.",
                "Plan B mide de a una corrida para no gastar de más los cupos gratuitos.",
                "Espera a que termine o cancélala.",
                "medicion_en_curso",
            )
        ids = cuerpo.get("proveedores")
        if ids is not None and (
            not isinstance(ids, list) or len(ids) > 20 or not all(isinstance(i, str) for i in ids)
        ):
            return mala_peticion("proveedores", "debe ser una lista de identificadores")
        pares_modelos = cuerpo.get("modelos")
        modelos: list[tuple[str, str]] | None = None
        if pares_modelos is not None:
            if (
                not isinstance(pares_modelos, list)
                or len(pares_modelos) > 50
                or not all(
                    isinstance(m, dict)
                    and isinstance(m.get("proveedor"), str)
                    and isinstance(m.get("modelo"), str)
                    and 0 < len(m["modelo"]) < 200
                    for m in pares_modelos
                )
            ):
                return mala_peticion("modelos", "debe ser una lista de {proveedor, modelo}")
            modelos = [(m["proveedor"], m["modelo"]) for m in pares_modelos]
        repetir = cuerpo.get("repetir")
        if repetir is not None and not isinstance(repetir, bool):
            return mala_peticion("repetir", "debe ser verdadero o falso")
        try:
            plan = await _plan(ids, modelos, leer_medidas(), bool(repetir), False)
        except ErrorCatalogo as e:
            return json_error(400, e.que, e.por_que, e.como, "validacion")
        total = sum(len(v) for v in plan.values())
        if total == 0:
            return json_error(
                409,
                "No hay modelos por medir.",
                "Los modelos de los proveedores con clave ya se midieron hace menos de 7 días, o ninguno tiene clave.",
                "Usa «repetir» para volver a medir o agrega una clave en Ajustes.",
                "nada_que_medir",
            )
        _MED.update(
            corriendo=True,
            cancelar=asyncio.Event(),
            hecho=0,
            total=total,
            actual=None,
            resumen=None,
            error=None,
        )
        _MED["tarea"] = asyncio.create_task(_correr_en_servidor(ids, modelos, bool(repetir)))
        try:
            from . import seguridad

            seguridad.auditar(
                {
                    "evento": "catalogo_medicion_iniciada",
                    "modelos": total,
                    "proveedores": sorted(plan),
                }
            )
        except Exception as e:
            log.info("No se pudo auditar la medición (%s).", type(e).__name__)
        return JSONResponse(
            {"iniciada": True, "total": total, "proveedores": {p: len(v) for p, v in plan.items()}},
            status_code=202,
        )

    # Las rutas de estáticos de servidor.py son un comodín «/{ruta:path}»: si se registraron antes
    # que estas, las taparían. Se manda el comodín al final para que el orden de llamada no importe.
    rutas = app.router.routes
    for r in [r for r in rutas if getattr(r, "path", "") == "/{ruta:path}"]:
        rutas.remove(r)
        rutas.append(r)


# ---------------------------------------------------------------- línea de comandos

AYUDA_MEDIR = """\
  python -m planb medir [proveedor...] [--repetir] [--legado] [--modelo PROVEEDOR MODELO]
                                        mide la batería (latencia, JSON en español, razonamiento,
                                        código y herramientas) en los modelos catalogados y guarda
                                        medidas.json; Ctrl+C la detiene y conserva lo medido"""


def _decir(texto: str = "") -> None:
    if sys.stdout is not None:
        with contextlib.suppress(OSError, ValueError):
            print(texto)


def cli_medir(argv: list[str]) -> int:
    """`python -m planb medir ...`. Devuelve el código de salida. Nunca imprime claves."""
    repetir = "--repetir" in argv
    legado = "--legado" in argv
    resto = [a for a in argv if a not in ("--repetir", "--legado")]
    modelos: list[tuple[str, str]] | None = None
    if "--modelo" in resto:
        i = resto.index("--modelo")
        if len(resto) < i + 3:
            raise _error(
                "Falta el modelo.",
                "`--modelo` necesita el proveedor y el id del modelo.",
                "Ejemplo: python -m planb medir --modelo groq openai/gpt-oss-20b",
            )
        modelos = [(resto[i + 1], resto[i + 2])]
        resto = resto[:i] + resto[i + 3 :]
    ids = [a for a in resto if not a.startswith("--")] or None

    def progreso(ev: dict[str, Any]) -> None:
        if ev["tipo"] == "inicio":
            _decir(
                f"Midiendo {ev['total']} modelos en {', '.join(ev['proveedores']) or 'ningún proveedor'}..."
            )
        elif ev["tipo"] == "modelo_fin":
            _decir(
                f"[{ev['hecho']}/{ev['total']}] {ev['provider']}/{ev['model']}: {ev.get('estado') or 'sin resultado'}"
            )
        elif ev["tipo"] == "proveedor_parado":
            _decir(f"{ev['provider']}: se detuvo ({ev['motivo']}).")

    try:
        r = asyncio.run(medir(ids, modelos, progreso, repetir=repetir, incluir_legado=legado))
    except KeyboardInterrupt:
        _decir("Cancelado. Lo medido hasta aquí quedó guardado.")
        return 130
    _decir(
        f"Listo en {r['duracion_s']} s: {r['medidos']} de {r['modelos']} modelos, {r['peticiones']} peticiones."
        + (" Cancelada." if r["cancelada"] else "")
    )
    for k, e in sorted(r["estados"].items()):
        _decir(f"  {k}: {e}")
    if r["retirados"]:
        _decir("Retirados: " + ", ".join(r["retirados"]))
    _decir(f"Resultados en {_ruta_medidas()}")
    return 0
