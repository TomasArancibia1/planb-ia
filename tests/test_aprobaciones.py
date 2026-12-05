"""Pruebas de aprobaciones.py: id, vencimiento, idempotencia, aislamiento entre solicitudes y firma."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest

from planb import aprobaciones
from planb.aprobaciones import Aprobaciones, Solicitud, crear_solicitud, firma_detalle


def sol(chat="c1", herramienta="ejecutar_comando", detalle=None, riesgo="medio") -> Solicitud:
    return crear_solicitud(
        chat, herramienta, "ejecuta `ls`", detalle or {"comando": "ls"}, riesgo, "listar archivos"
    )


async def _esperar_pendiente(ap: Aprobaciones, n: int = 1):
    for _ in range(200):
        if len(ap.pendientes()) >= n:
            return
        await asyncio.sleep(0.005)
    raise AssertionError("la solicitud no quedó pendiente")


async def test_permitir_devuelve_true():
    ap = Aprobaciones()
    s = sol()
    tarea = asyncio.create_task(ap.pedir(s, plazo_s=5))
    await _esperar_pendiente(ap)
    assert ap.pendientes() == [s]
    assert ap.estado(s.id) == "pendiente"
    assert ap.decidir(s.id, True) is True
    assert await tarea is True
    assert ap.pendientes() == [] and ap.estado(s.id) == "permitida"


async def test_denegar_devuelve_false():
    ap = Aprobaciones()
    s = sol()
    tarea = asyncio.create_task(ap.pedir(s, plazo_s=5))
    await _esperar_pendiente(ap)
    assert ap.decidir(s.id, False) is True
    assert await tarea is False
    assert ap.estado(s.id) == "denegada"


async def test_vence_a_los_300_segundos_por_defecto_y_cuenta_como_denegado():
    assert aprobaciones.PLAZO_S == 300 and Aprobaciones().plazo_s == 300
    ap = Aprobaciones()
    s = sol()
    assert await ap.pedir(s, plazo_s=0.05) is False
    assert ap.estado(s.id) == "vencida"
    assert ap.pendientes() == []


async def test_decision_tardia_sobre_solicitud_vencida_no_hace_nada():
    ap = Aprobaciones()
    s = sol()
    assert await ap.pedir(s, plazo_s=0.02) is False
    assert ap.decidir(s.id, True) is False
    assert ap.estado(s.id) == "vencida"


async def test_doble_clic_en_permitir_es_idempotente():
    ap = Aprobaciones()
    s = sol()
    tarea = asyncio.create_task(ap.pedir(s, plazo_s=5))
    await _esperar_pendiente(ap)
    assert ap.decidir(s.id, True) is True
    assert ap.decidir(s.id, True) is False
    assert ap.decidir(s.id, False) is False  # un segundo clic contrario tampoco cambia lo decidido
    assert await tarea is True
    assert ap.estado(s.id) == "permitida"


async def test_denegar_despues_de_permitir_no_revierte_ni_al_reves():
    ap = Aprobaciones()
    s = sol()
    tarea = asyncio.create_task(ap.pedir(s, plazo_s=5))
    await _esperar_pendiente(ap)
    ap.decidir(s.id, False)
    ap.decidir(s.id, True)
    assert await tarea is False


async def test_decidir_dos_clics_concurrentes_desde_hilos():
    ap = Aprobaciones()
    s = sol()
    tarea = asyncio.create_task(ap.pedir(s, plazo_s=5))
    await _esperar_pendiente(ap)
    resultados = await asyncio.gather(
        *(asyncio.to_thread(ap.decidir, s.id, True) for _ in range(8))
    )
    assert resultados.count(True) == 1
    assert await tarea is True


async def test_una_decision_no_sirve_para_otra_solicitud():
    ap = Aprobaciones()
    a, b = sol(detalle={"comando": "ls"}), sol(detalle={"comando": "rm x"})
    ta = asyncio.create_task(ap.pedir(a, plazo_s=5))
    tb = asyncio.create_task(ap.pedir(b, plazo_s=0.2))
    await _esperar_pendiente(ap, 2)
    assert ap.decidir(a.id, True) is True
    assert await ta is True
    assert await tb is False  # b venció: la aprobación de a no la tocó
    assert ap.estado(b.id) == "vencida"


async def test_una_decision_no_sirve_para_otro_chat():
    ap = Aprobaciones()
    s = sol(chat="chat-A")
    tarea = asyncio.create_task(ap.pedir(s, plazo_s=0.2))
    await _esperar_pendiente(ap)
    assert ap.decidir(s.id, True, chat_id="chat-B") is False
    assert ap.estado(s.id) == "pendiente"
    assert await tarea is False


async def test_decidir_un_id_desconocido_no_deja_nada_guardado():
    ap = Aprobaciones()
    assert ap.decidir("id-que-no-existe-0123456789", True) is False
    assert ap.decidir(None, True) is False  # type: ignore[arg-type]
    s = sol()
    s.id = "id-que-no-existe-0123456789"
    s.firma = firma_detalle(s.chat_id, s.herramienta, s.detalle)
    assert await ap.pedir(s, plazo_s=0.05) is False  # la decisión previa no pre-autorizó nada


async def test_id_repetido_se_rechaza():
    ap = Aprobaciones()
    a = sol()
    ta = asyncio.create_task(ap.pedir(a, plazo_s=5))
    await _esperar_pendiente(ap)
    b = sol(detalle={"comando": "otra cosa"})
    b.id = a.id
    b.firma = firma_detalle(b.chat_id, b.herramienta, b.detalle)
    assert await ap.pedir(b, plazo_s=5) is False
    ap.decidir(a.id, True)
    assert await ta is True
    # tampoco se puede reusar el id de una solicitud ya resuelta
    c = sol()
    c.id = a.id
    c.firma = firma_detalle(c.chat_id, c.herramienta, c.detalle)
    assert await ap.pedir(c, plazo_s=5) is False


def test_ids_aleatorios_largos_y_sin_repetirse():
    ids = {sol().id for _ in range(500)}
    assert len(ids) == 500
    assert all(len(i) >= 21 for i in ids)  # 16 bytes en base64 url


async def test_detalle_modificado_mientras_se_espera_se_rechaza():
    ap = Aprobaciones()
    s = sol(detalle={"comando": "ls"})
    tarea = asyncio.create_task(ap.pedir(s, plazo_s=5))
    await _esperar_pendiente(ap)
    s.detalle["comando"] = "rm -rf ~"  # el modelo cambia el argumento tras mostrarse
    ap.decidir(s.id, True)
    assert await tarea is False


async def test_firma_que_no_corresponde_al_detalle_se_rechaza():
    ap = Aprobaciones()
    s = sol(detalle={"comando": "ls"})
    s.detalle = {"comando": "rm -rf ~"}  # cambiado después de firmar
    assert await ap.pedir(s, plazo_s=0.05) is False
    assert ap.pendientes() == []


def test_firma_cambia_con_cualquier_parte():
    base = firma_detalle("c", "ejecutar_comando", {"comando": "ls"})
    assert base == firma_detalle("c", "ejecutar_comando", {"comando": "ls"})
    assert base != firma_detalle("c2", "ejecutar_comando", {"comando": "ls"})
    assert base != firma_detalle("c", "escribir_archivo", {"comando": "ls"})
    assert base != firma_detalle("c", "ejecutar_comando", {"comando": "ls "})
    assert firma_detalle("c", "x", {"a": 1, "b": 2}) == firma_detalle("c", "x", {"b": 2, "a": 1})


async def test_riesgo_invalido_se_trata_como_alto():
    ap = Aprobaciones()
    s = sol(riesgo="cualquiera")
    await ap.pedir(s, plazo_s=0.01)
    assert s.riesgo == "alto"


async def test_cancelar_la_tarea_deniega():
    ap = Aprobaciones()
    s = sol()
    tarea = asyncio.create_task(ap.pedir(s, plazo_s=5))
    await _esperar_pendiente(ap)
    tarea.cancel()
    with pytest.raises(asyncio.CancelledError):
        await tarea
    assert ap.estado(s.id) == "cancelada" and ap.pendientes() == []


async def test_denegar_chat_solo_afecta_a_ese_chat():
    ap = Aprobaciones()
    a, b = sol(chat="A"), sol(chat="B", detalle={"comando": "dir"})
    ta = asyncio.create_task(ap.pedir(a, plazo_s=5))
    tb = asyncio.create_task(ap.pedir(b, plazo_s=5))
    await _esperar_pendiente(ap, 2)
    assert ap.denegar_chat("A") == 1
    assert await ta is False
    assert ap.pendientes() == [b]
    ap.decidir(b.id, True)
    assert await tb is True


async def test_limite_de_pendientes():
    ap = Aprobaciones()
    tareas = [
        asyncio.create_task(ap.pedir(sol(detalle={"n": i}), plazo_s=5))
        for i in range(aprobaciones.MAX_PENDIENTES)
    ]
    await _esperar_pendiente(ap, aprobaciones.MAX_PENDIENTES)
    assert await ap.pedir(sol(detalle={"n": "extra"}), plazo_s=5) is False
    assert ap.denegar_todo() == aprobaciones.MAX_PENDIENTES
    assert [await t for t in tareas] == [False] * aprobaciones.MAX_PENDIENTES


def test_publico_no_expone_la_firma():
    d = sol().publico()
    assert "firma" not in d and set(d) == {
        "id",
        "chat_id",
        "herramienta",
        "resumen",
        "detalle",
        "riesgo",
        "razon_del_modelo",
    }


async def test_las_decisiones_quedan_en_la_auditoria():
    ap = Aprobaciones()
    s = sol()
    t = asyncio.create_task(ap.pedir(s, plazo_s=5))
    await _esperar_pendiente(ap)
    ap.decidir(s.id, True)
    await t
    filas = [
        json.loads(x)
        for x in (Path(os.environ["PLANB_HOME"]) / "auditoria.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    eventos = [f["evento"] for f in filas]
    assert "aprobacion_pedida" in eventos and "aprobacion_permitida" in eventos
