"""Doble de modelo para probar el agente sin red: reemplaza `agente._stream` con guiones.

Cada paso del guion es una lista de eventos (formato de proveedores.stream_chat) o una función
que recibe los mensajes recibidos y devuelve esa lista; así un modelo falso puede "obedecer" lo
que lee en un archivo. Si el guion se acaba, responde "fin".
"""

from __future__ import annotations

import asyncio
import copy
from collections.abc import Callable
from typing import Any


class ErrorFalso(Exception):
    """Imita proveedores.ErrorProveedor: tres partes, tipo y texto parcial."""

    def __init__(
        self,
        kind="server",
        que="El proveedor falló.",
        por_que="Devolvió un error 500.",
        como="Prueba con otro modelo.",
        parcial="",
    ):
        super().__init__(que)
        self.kind, self.que, self.por_que, self.como, self.texto_parcial = (
            kind,
            que,
            por_que,
            como,
            parcial,
        )


def texto(t: str, trozos: int = 3) -> list[dict]:
    n = max(1, len(t) // trozos)
    return [{"tipo": "delta", "texto": t[i : i + n]} for i in range(0, len(t), n)] + [
        {"tipo": "fin", "razon": "stop"}
    ]


def llama(nombre: str, args: dict, id_: str = "call_1", previo: str = "") -> list[dict]:
    ev: list[dict] = [{"tipo": "delta", "texto": previo}] if previo else []
    return [
        *ev,
        {"tipo": "llamadas", "llamadas": [{"id": id_, "nombre": nombre, "args": args}]},
        {"tipo": "fin", "razon": "tool_calls"},
    ]


def llamas(*lista: tuple[str, dict], previo: str = "") -> list[dict]:
    ev: list[dict] = [{"tipo": "delta", "texto": previo}] if previo else []
    return [
        *ev,
        {
            "tipo": "llamadas",
            "llamadas": [
                {"id": f"call_{i}", "nombre": n, "args": a} for i, (n, a) in enumerate(lista)
            ],
        },
        {"tipo": "fin", "razon": "tool_calls"},
    ]


def texto_con_llamada(nombre: str, args: dict, previo: str = "", trozos: int = 7) -> list[dict]:
    import json

    bruto = (
        previo
        + f"<llamada_herramienta>{json.dumps({'nombre': nombre, 'args': args}, ensure_ascii=False)}</llamada_herramienta>"
    )
    n = max(1, len(bruto) // trozos)
    return [{"tipo": "delta", "texto": bruto[i : i + n]} for i in range(0, len(bruto), n)] + [
        {"tipo": "fin", "razon": "stop"}
    ]


def falla(error: Exception) -> Callable[[list[dict]], Any]:
    def paso(_mensajes):
        raise error

    return paso


def colgado(segundos: float = 30.0) -> Callable[[list[dict]], Any]:
    async def paso(_mensajes):
        await asyncio.sleep(segundos)
        return texto("tarde")

    return paso


class ModeloGuion:
    """Se usa como `monkeypatch.setattr(agente, "_stream", ModeloGuion(...))`."""

    def __init__(self, *pasos: Any) -> None:
        self.pasos = list(pasos)
        self.vistos: list[dict] = []

    def __call__(self, cadena, messages, **kw):
        self.vistos.append({"cadena": list(cadena), "messages": copy.deepcopy(messages), **kw})
        paso = self.pasos.pop(0) if self.pasos else texto("fin")
        return self._generar(paso, messages)

    async def _generar(self, paso, messages):
        eventos = paso(messages) if callable(paso) else paso
        if asyncio.iscoroutine(eventos):
            eventos = await eventos
        for ev in eventos:
            await asyncio.sleep(0)
            yield ev
