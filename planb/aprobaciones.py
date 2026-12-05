"""Aprobaciones: el usuario decide, una por una, cada acción que toca archivos o corre comandos.

Reglas que este módulo hace cumplir:
- Cada solicitud tiene un id aleatorio de 128 bits; una decisión solo sirve para ese id.
- Vence a los 300 s y cuenta como "denegado". Vencer, cancelar o cerrar el servidor deniegan.
- La decisión es idempotente: el segundo clic en Permitir no cambia nada.
- La solicitud lleva una firma del detalle que ve el usuario; si el detalle cambia mientras
  se espera, o si quien ejecuta no coincide con lo firmado, no se ejecuta.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import hashlib
import json
import secrets
import threading
import time
from dataclasses import dataclass, field

from planb import seguridad

PLAZO_S = 300.0
MAX_PENDIENTES = 20
_RIESGOS = ("bajo", "medio", "alto")


def nuevo_id() -> str:
    return secrets.token_urlsafe(16)


def firma_detalle(chat_id: str, herramienta: str, detalle: dict) -> str:
    """Hash estable de lo que el usuario ve y de lo que se va a ejecutar."""
    canon = json.dumps(
        {"chat": chat_id, "herramienta": herramienta, "detalle": detalle},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


@dataclass
class Solicitud:
    id: str
    chat_id: str
    herramienta: str
    resumen: str
    detalle: dict
    riesgo: str
    razon_del_modelo: str
    firma: str = field(default="", compare=False)

    def publico(self) -> dict:
        """Lo que viaja al navegador (la firma se queda en el servidor)."""
        return {
            "id": self.id,
            "chat_id": self.chat_id,
            "herramienta": self.herramienta,
            "resumen": self.resumen,
            "detalle": self.detalle,
            "riesgo": self.riesgo,
            "razon_del_modelo": self.razon_del_modelo,
        }


def crear_solicitud(
    chat_id: str,
    herramienta: str,
    resumen: str,
    detalle: dict,
    riesgo: str,
    razon_del_modelo: str = "",
) -> Solicitud:
    return Solicitud(
        id=nuevo_id(),
        chat_id=chat_id,
        herramienta=herramienta,
        resumen=resumen,
        detalle=detalle,
        riesgo=riesgo,
        razon_del_modelo=razon_del_modelo,
        firma=firma_detalle(chat_id, herramienta, detalle),
    )


@dataclass
class _Entrada:
    solicitud: Solicitud
    firma: str
    snapshot: dict
    evento: asyncio.Event
    bucle: asyncio.AbstractEventLoop
    decision: bool | None = None
    estado: str = "pendiente"  # pendiente | permitida | denegada | vencida | cancelada
    creada: float = field(default_factory=time.monotonic)
    plazo_s: float = PLAZO_S


class Aprobaciones:
    def __init__(self, plazo_s: float = PLAZO_S, max_resueltas: int = 200) -> None:
        self.plazo_s = plazo_s
        self._pend: dict[str, _Entrada] = {}
        self._resueltas: dict[str, str] = {}
        self._max_resueltas = max_resueltas
        self._lock = threading.Lock()

    async def pedir(self, solicitud: Solicitud, *, plazo_s: float | None = None) -> bool:
        """Espera la decisión. Devuelve True solo si el usuario permitió y nada cambió."""
        plazo = self.plazo_s if plazo_s is None else plazo_s
        if solicitud.riesgo not in _RIESGOS:
            solicitud.riesgo = "alto"
        if not solicitud.id or len(solicitud.id) < 16:
            solicitud.id = nuevo_id()
        firma = firma_detalle(solicitud.chat_id, solicitud.herramienta, solicitud.detalle)
        if solicitud.firma and solicitud.firma != firma:
            seguridad.auditar(
                {
                    "evento": "aprobacion_firma_invalida",
                    "id": solicitud.id,
                    "herramienta": solicitud.herramienta,
                }
            )
            return False
        solicitud.firma = firma
        entrada = _Entrada(
            solicitud=solicitud,
            firma=firma,
            snapshot=copy.deepcopy(solicitud.detalle),
            evento=asyncio.Event(),
            bucle=asyncio.get_running_loop(),
            plazo_s=plazo,
        )
        with self._lock:
            if solicitud.id in self._pend or solicitud.id in self._resueltas:
                seguridad.auditar({"evento": "aprobacion_id_repetido", "id": solicitud.id})
                return False
            if len(self._pend) >= MAX_PENDIENTES:
                seguridad.auditar({"evento": "aprobacion_demasiadas_pendientes"})
                return False
            self._pend[solicitud.id] = entrada
        seguridad.auditar(
            {
                "evento": "aprobacion_pedida",
                "id": solicitud.id,
                "chat": solicitud.chat_id,
                "herramienta": solicitud.herramienta,
                "riesgo": solicitud.riesgo,
                "resumen": solicitud.resumen,
            }
        )
        try:
            await asyncio.wait_for(entrada.evento.wait(), timeout=plazo)
        except TimeoutError:
            self._cerrar(solicitud.id, False, "vencida")
        except asyncio.CancelledError:
            self._cerrar(solicitud.id, False, "cancelada")
            raise
        permitido = bool(entrada.decision) and entrada.estado == "permitida"
        if permitido and (
            solicitud.detalle != entrada.snapshot
            or firma_detalle(solicitud.chat_id, solicitud.herramienta, solicitud.detalle)
            != entrada.firma
        ):
            seguridad.auditar({"evento": "aprobacion_detalle_modificado", "id": solicitud.id})
            return False
        return permitido

    def _cerrar(self, id_: str, permitir: bool, estado: str) -> bool:
        """Registra la decisión una sola vez. False si ya estaba decidida o no existe."""
        with self._lock:
            entrada = self._pend.pop(id_, None)
            if entrada is None:
                return False
            entrada.decision = permitir
            entrada.estado = estado
            self._resueltas[id_] = estado
            while len(self._resueltas) > self._max_resueltas:
                self._resueltas.pop(next(iter(self._resueltas)))
        with contextlib.suppress(RuntimeError):  # el bucle ya se cerró
            entrada.bucle.call_soon_threadsafe(entrada.evento.set)
        seguridad.auditar(
            {"evento": f"aprobacion_{estado}", "id": id_, "chat": entrada.solicitud.chat_id}
        )
        return True

    def decidir(self, id: str, permitir: bool, *, chat_id: str | None = None) -> bool:
        """True si esta llamada registró la decisión. Un segundo clic, un id ajeno o uno vencido dan False."""
        if not isinstance(id, str):
            return False
        with self._lock:
            entrada = self._pend.get(id)
            if entrada is None or (chat_id is not None and entrada.solicitud.chat_id != chat_id):
                return False
        return self._cerrar(id, bool(permitir), "permitida" if permitir else "denegada")

    def estado(self, id: str) -> str | None:
        """ "pendiente", "permitida", "denegada", "vencida", "cancelada" o None si no se conoce."""
        with self._lock:
            if id in self._pend:
                return "pendiente"
            return self._resueltas.get(id)

    def restante_s(self, id: str) -> float | None:
        """Segundos que le quedan a una solicitud pendiente, o None si ya no lo está."""
        with self._lock:
            entrada = self._pend.get(id)
            if entrada is None:
                return None
            return max(0.0, round(entrada.plazo_s - (time.monotonic() - entrada.creada), 1))

    def pendientes(self, chat_id: str | None = None) -> list[Solicitud]:
        with self._lock:
            return [
                e.solicitud
                for e in self._pend.values()
                if chat_id is None or e.solicitud.chat_id == chat_id
            ]

    def denegar_chat(self, chat_id: str) -> int:
        """Niega todo lo pendiente de un chat (el usuario canceló o cerró el turno)."""
        ids = [s.id for s in self.pendientes(chat_id)]
        return sum(self._cerrar(i, False, "cancelada") for i in ids)

    def denegar_todo(self) -> int:
        ids = [s.id for s in self.pendientes()]
        return sum(self._cerrar(i, False, "cancelada") for i in ids)
