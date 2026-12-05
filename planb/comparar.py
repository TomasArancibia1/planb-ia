"""Modo comparar: la misma pregunta a 2 o 3 modelos a la vez, cada uno en su columna."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from .proveedores import ErrorProveedor, _error_config, _par, stream_chat

__all__ = ["MAX_COLUMNAS", "comparar"]

log = logging.getLogger("planb.comparar")

MAX_COLUMNAS = 3


def _mensajes(pregunta_o_messages: str | list[dict]) -> list[dict]:
    if isinstance(pregunta_o_messages, str):
        if not pregunta_o_messages.strip():
            raise _error_config(
                "",
                "La pregunta está vacía.",
                "Comparar necesita un texto que enviar a los modelos.",
                "Escribe la pregunta y vuelve a comparar.",
            )
        return [{"role": "user", "content": pregunta_o_messages}]
    if isinstance(pregunta_o_messages, list) and pregunta_o_messages:
        return list(pregunta_o_messages)
    raise _error_config(
        "",
        "No hay mensajes que comparar.",
        "Llegó una lista vacía o un tipo de dato que no es texto ni lista de mensajes.",
        "Envía la pregunta como texto o como lista de mensajes.",
    )


class _Emisor:
    """Entrega los eventos de a uno. Si el receptor falla (se fue el navegador), deja de emitir."""

    def __init__(self, emitir: Callable[[dict], Awaitable[None]]) -> None:
        self._emitir = emitir
        self._cerrojo = asyncio.Lock()
        self._roto = False

    async def __call__(self, evento: dict) -> None:
        if self._roto:
            return
        async with self._cerrojo:
            try:
                await self._emitir(evento)
            except Exception as e:
                # El turno sigue y las respuestas se guardan aunque nadie las esté mirando.
                log.warning(
                    "El receptor de eventos falló (%s); se deja de emitir.", type(e).__name__
                )
                self._roto = True


async def comparar(
    pregunta_o_messages: str | list[dict],
    modelos: list[tuple[str, str]],
    emitir: Callable[[dict], Awaitable[None]],
    *,
    cancelar: asyncio.Event | None = None,
    temperature: float = 0.3,
    timeout: float = 60.0,
) -> list[dict[str, Any]]:
    """Lanza los modelos en paralelo y emite `{"columna": i, **evento}` por cada evento.

    Devuelve una respuesta completa por columna:
    {"columna","provider","model","texto","error","entrada","salida","razon","segundos"}.
    `error` es None o el diccionario de tres partes (ErrorProveedor.a_dict()). Una columna que
    falla emite su evento `error` y no afecta a las demás. Al cancelar, cada columna termina con
    error de tipo "cancelado" y lo que alcanzó a escribir. Aquí no hay salto automático: se
    comparan justo los modelos pedidos.
    """
    pares = [_par(m) for m in modelos]
    if not 1 <= len(pares) <= MAX_COLUMNAS:
        raise _error_config(
            "",
            f"No se puede comparar con {len(pares)} modelos.",
            f"El modo comparar admite de 1 a {MAX_COLUMNAS} modelos a la vez.",
            f"Elige hasta {MAX_COLUMNAS} modelos en el selector.",
        )
    mensajes = _mensajes(pregunta_o_messages)
    emision = _Emisor(emitir)

    async def columna(i: int, provider: str, model: str) -> dict[str, Any]:
        r: dict[str, Any] = {
            "columna": i,
            "provider": provider,
            "model": model,
            "texto": "",
            "error": None,
            "entrada": None,
            "salida": None,
            "razon": None,
            "segundos": None,
        }
        t0 = time.perf_counter()
        try:
            async for ev in stream_chat(
                provider,
                model,
                mensajes,
                temperature=temperature,
                timeout=timeout,
                cancelar=cancelar,
            ):
                if ev["tipo"] == "delta":
                    r["texto"] += ev["texto"]
                elif ev["tipo"] == "uso":
                    r["entrada"], r["salida"] = ev["entrada"], ev["salida"]
                elif ev["tipo"] == "fin":
                    r["razon"] = ev["razon"]
                await emision({"columna": i, **ev})
        except ErrorProveedor as e:
            r["texto"] = e.texto_parcial or r["texto"]
            r["error"] = e.a_dict()
            await emision({"columna": i, "tipo": "error", **r["error"]})
        except Exception as e:
            # Un fallo inesperado en una columna nunca debe tumbar a las otras.
            log.warning("%s/%s: error inesperado %s", provider, model, type(e).__name__)
            r["error"] = {
                "kind": "server",
                "que": "La columna falló de forma inesperada.",
                "por_que": f"Error interno al leer la respuesta ({type(e).__name__}).",
                "como": "Repite la comparación; si vuelve a pasar, revisa el registro de Plan B.",
                "provider": provider,
                "status": None,
                "reintentable": True,
                "espera_s": None,
            }
            await emision({"columna": i, "tipo": "error", **r["error"]})
        r["segundos"] = round(time.perf_counter() - t0, 2)
        return r

    return list(await asyncio.gather(*(columna(i, p, m) for i, (p, m) in enumerate(pares))))
