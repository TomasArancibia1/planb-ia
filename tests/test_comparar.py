"""Pruebas de comparar.py: varias columnas en paralelo, una caída no tumba a las demás."""

from __future__ import annotations

import asyncio
import time

import pytest
from proveedor_falso import corte, error_http, ok

from planb import comparar as modulo
from planb import proveedores
from planb.comparar import comparar
from planb.proveedores import ErrorProveedor


class Recolector:
    def __init__(self) -> None:
        self.eventos: list[dict] = []
        self.activos = 0
        self.max_activos = 0

    async def __call__(self, ev: dict) -> None:
        self.activos += 1
        self.max_activos = max(self.max_activos, self.activos)
        await asyncio.sleep(0)
        self.eventos.append(ev)
        self.activos -= 1

    def de(self, columna: int) -> list[dict]:
        return [e for e in self.eventos if e["columna"] == columna]


async def test_dos_columnas_en_paralelo_con_eventos_etiquetados(falso):
    falso.programar("groq", ok("uno dos tres cuatro cinco seis", demora_chunk_s=0.15, uso=True))
    falso.programar("gemini", ok("a b c d e f", demora_chunk_s=0.15))
    rec = Recolector()
    t0 = time.monotonic()
    res = await comparar("¿Qué tal?", [("groq", "m1"), ("gemini", "m2")], rec)
    dur = time.monotonic() - t0

    assert [r["columna"] for r in res] == [0, 1]
    assert (res[0]["provider"], res[0]["model"], res[0]["texto"]) == (
        "groq",
        "m1",
        "uno dos tres cuatro cinco seis",
    )
    assert (res[1]["provider"], res[1]["model"], res[1]["texto"]) == ("gemini", "m2", "a b c d e f")
    assert all(r["error"] is None and r["razon"] == "stop" and r["segundos"] > 0 for r in res)
    assert (res[0]["entrada"], res[0]["salida"]) == (11, 7) and res[1]["entrada"] is None
    assert dur < 0.75 * sum(r["segundos"] for r in res)  # en serie sería la suma completa
    assert {e["columna"] for e in rec.eventos} == {0, 1}
    assert [e["tipo"] for e in rec.de(0)][-1] == "fin" and [e["tipo"] for e in rec.de(1)][
        -1
    ] == "fin"
    assert "".join(e["texto"] for e in rec.de(0) if e["tipo"] == "delta") == res[0]["texto"]
    # se entrelazan: hay eventos de la columna 1 antes de que termine la 0
    idx_fin0 = next(
        i for i, e in enumerate(rec.eventos) if e["columna"] == 0 and e["tipo"] == "fin"
    )
    assert any(e["columna"] == 1 for e in rec.eventos[:idx_fin0])
    assert rec.max_activos == 1  # emitir nunca se llama dos veces a la vez


async def test_tres_columnas_y_la_pregunta_llega_igual_a_todas(falso):
    modelos = [("groq", "a"), ("gemini", "b"), ("mistral", "c")]
    res = await comparar("Pregunta única", modelos, Recolector(), temperature=0.9)
    assert [r["texto"] for r in res] == [f"Respuesta falsa de {p}/{m}." for p, m in modelos]
    for p, m in modelos:
        (req,) = falso.peticiones(p)
        assert req["cuerpo"]["messages"] == [{"role": "user", "content": "Pregunta única"}]
        assert (req["cuerpo"]["model"], req["cuerpo"]["temperature"]) == (m, 0.9)
        assert "tools" not in req["cuerpo"]


async def test_acepta_una_lista_de_mensajes(falso):
    mensajes = [
        {"role": "system", "content": "Eres breve."},
        {"role": "user", "content": "Hola"},
        {"role": "assistant", "content": "Hola, ¿en qué te ayudo?"},
        {"role": "user", "content": "Cuéntame un chiste"},
    ]
    await comparar(mensajes, [("groq", "a"), ("gemini", "b")], Recolector())
    assert falso.peticiones("groq")[0]["cuerpo"]["messages"] == mensajes
    assert falso.peticiones("gemini")[0]["cuerpo"]["messages"] == mensajes


@pytest.mark.parametrize("cantidad", [0, 4, 5])
async def test_maximo_tres_columnas(falso, cantidad):
    modelos = [("groq", f"m{i}") for i in range(cantidad)]
    with pytest.raises(ErrorProveedor) as e:
        await comparar("hola", modelos, Recolector())
    assert e.value.kind == "config" and "3" in e.value.por_que
    assert falso.peticiones() == []


@pytest.mark.parametrize("entrada", ["", "   ", [], None, 5])
async def test_pregunta_vacia_o_de_otro_tipo(falso, entrada):
    with pytest.raises(ErrorProveedor) as e:
        await comparar(entrada, [("groq", "a"), ("gemini", "b")], Recolector())  # type: ignore[arg-type]
    assert e.value.kind == "config"
    assert falso.peticiones() == []


async def test_modelos_mal_formados(falso):
    with pytest.raises(ErrorProveedor):
        await comparar("hola", ["groq"], Recolector())  # type: ignore[list-item]


async def test_una_columna_caida_no_tumba_a_las_otras(falso):
    falso.programar("groq", error_http(401))
    falso.programar("gemini", ok("sigo en pie"))
    falso.programar("mistral", ok("yo también"))
    rec = Recolector()
    res = await comparar("hola", [("groq", "a"), ("gemini", "b"), ("mistral", "c")], rec)

    assert res[0]["error"]["kind"] == "auth" and res[0]["texto"] == ""
    assert res[0]["error"]["que"] and res[0]["error"]["por_que"] and res[0]["error"]["como"]
    assert (res[1]["error"], res[1]["texto"]) == (None, "sigo en pie")
    assert (res[2]["error"], res[2]["texto"]) == (None, "yo también")
    errores = [e for e in rec.eventos if e["tipo"] == "error"]
    assert len(errores) == 1 and errores[0]["columna"] == 0 and errores[0]["kind"] == "auth"
    assert {"que", "por_que", "como"} <= set(errores[0])
    assert [e["tipo"] for e in rec.de(1)][-1] == "fin" and [e["tipo"] for e in rec.de(2)][
        -1
    ] == "fin"
    assert not [e for e in rec.de(0) if e["tipo"] == "fin"]


async def test_una_columna_que_se_corta_conserva_lo_escrito(falso):
    falso.programar("groq", corte("uno dos tres cuatro cinco", despues_de=3))
    falso.programar("gemini", ok("completa"))
    res = await comparar("hola", [("groq", "a"), ("gemini", "b")], Recolector())
    assert res[0]["error"]["kind"] == "network" and res[0]["texto"] == "uno dos "
    assert res[1]["texto"] == "completa" and res[1]["error"] is None


async def test_si_todas_fallan_devuelve_la_lista_sin_lanzar(falso, esperas):
    falso.programar("groq", error_http(500, veces=None))
    falso.programar("gemini", error_http(429, retry_after="3600"))
    res = await comparar("hola", [("groq", "a"), ("gemini", "b")], Recolector())
    assert [r["error"]["kind"] for r in res] == ["server", "rate_limit"]
    assert all(r["texto"] == "" for r in res)


async def test_no_hay_salto_entre_columnas(falso):
    falso.programar("groq", error_http(401))
    await comparar("hola", [("groq", "a")], Recolector())
    assert len(falso.peticiones()) == 1


async def test_la_misma_nube_con_dos_modelos(falso):
    res = await comparar("hola", [("groq", "uno"), ("groq", "dos")], Recolector())
    assert [r["model"] for r in res] == ["uno", "dos"]
    assert sorted(r["cuerpo"]["model"] for r in falso.peticiones("groq")) == ["dos", "uno"]


async def test_cancelar_corta_todas_las_columnas_y_devuelve_lo_parcial(falso):
    falso.programar("groq", ok("uno dos tres cuatro cinco seis siete ocho", demora_chunk_s=0.12))
    falso.programar("gemini", ok("a b c d e f g h i j k l", demora_chunk_s=0.12))
    ev = asyncio.Event()
    rec = Recolector()

    async def cancelar_con_texto_en_ambas():
        # espera a que las dos columnas hayan emitido algo (no un reloj fijo: un runner lento no lo rompe)
        for _ in range(400):
            if {e["columna"] for e in rec.eventos if e["tipo"] == "delta"} >= {0, 1}:
                break
            await asyncio.sleep(0.025)
        ev.set()

    tarea = asyncio.get_running_loop().create_task(cancelar_con_texto_en_ambas())
    t0 = time.monotonic()
    res = await comparar("hola", [("groq", "a"), ("gemini", "b")], rec, cancelar=ev)
    assert time.monotonic() - t0 < 4.0
    assert [r["error"]["kind"] for r in res] == ["cancelado", "cancelado"]
    assert (
        all(r["texto"] for r in res)
        and res[0]["texto"] != "uno dos tres cuatro cinco seis siete ocho"
    )
    assert sum(e["tipo"] == "error" and e["kind"] == "cancelado" for e in rec.eventos) == 2
    await tarea


async def test_cancelar_antes_de_empezar(falso):
    ev = asyncio.Event()
    ev.set()
    res = await comparar("hola", [("groq", "a"), ("gemini", "b")], Recolector(), cancelar=ev)
    assert [r["error"]["kind"] for r in res] == ["cancelado", "cancelado"]
    assert falso.peticiones() == []


async def test_si_el_receptor_falla_las_respuestas_igual_se_completan(falso):
    llamadas = 0

    async def emitir_roto(ev: dict) -> None:
        nonlocal llamadas
        llamadas += 1
        raise ConnectionResetError("el navegador se fue")

    res = await comparar("hola", [("groq", "a"), ("gemini", "b")], emitir_roto)
    assert llamadas == 1  # después del primer fallo no se vuelve a intentar
    assert all(r["error"] is None and r["texto"] and r["razon"] == "stop" for r in res)


async def test_un_error_inesperado_en_una_columna_no_tumba_a_las_demas(falso, monkeypatch):
    real = proveedores.stream_chat

    async def stream_roto(provider, *a, **k):
        if provider == "groq":
            raise RuntimeError("bug simulado")
            yield  # pragma: no cover
        async for ev in real(provider, *a, **k):
            yield ev

    monkeypatch.setattr(modulo, "stream_chat", stream_roto)
    res = await comparar("hola", [("groq", "a"), ("gemini", "b")], Recolector())
    assert res[0]["error"]["kind"] == "server" and "RuntimeError" in res[0]["error"]["por_que"]
    assert res[1]["error"] is None and res[1]["texto"]


async def test_cada_columna_deja_su_huella_en_la_salud(falso, esperas):
    falso.programar("groq", error_http(500, veces=None))
    await comparar("hola", [("groq", "a"), ("gemini", "b")], Recolector())
    assert proveedores._resumen_salud("groq")["fallos_seguidos"] == 1
    assert proveedores._resumen_salud("gemini")["ok_recientes"] == 1
