"""Pruebas de proveedores.py contra el servidor falso (sin claves reales ni internet)."""

from __future__ import annotations

import asyncio
import json
import time
import traceback

import httpx
import pytest
from conftest import CUENTA_FALSA
from proveedor_falso import (
    basura,
    colgado,
    corte,
    error_en_stream,
    error_http,
    json_entero,
    lento,
    llamadas,
    ok,
    vacio,
)

from planb import config, proveedores
from planb.config import ErrorTresPartes
from planb.proveedores import ErrorProveedor

MSG = [{"role": "user", "content": "Hola"}]
CENTINELA = "gsk_CENTINELA_7c1d9e04b5a8f2336d10"


async def juntar(gen) -> list[dict]:
    return [ev async for ev in gen]


async def texto_de(gen) -> str:
    return "".join(ev["texto"] for ev in await juntar(gen) if ev["tipo"] == "delta")


def tres_partes(e: ErrorTresPartes) -> None:
    assert e.que.strip() and e.por_que.strip() and e.como.strip()
    assert str(e).count("\n") == 2
    assert e.que.endswith((".", "?")) or e.que.rstrip().endswith("»")


async def espera_hasta(condicion, segundos: float = 3.0) -> bool:
    limite = time.monotonic() + segundos
    while time.monotonic() < limite:
        if condicion():
            return True
        await asyncio.sleep(0.02)
    return condicion()


# --- stream básico ------------------------------------------------------------------------


async def test_stream_de_texto_y_forma_de_la_peticion(falso):
    falso.programar("groq", ok("Hola mundo desde Plan B"))
    eventos = await juntar(
        proveedores.stream_chat("groq", "openai/gpt-oss-120b", MSG, temperature=0.1)
    )
    assert "".join(e["texto"] for e in eventos if e["tipo"] == "delta") == "Hola mundo desde Plan B"
    assert eventos[-1] == {"tipo": "fin", "razon": "stop"}
    assert sum(e["tipo"] == "delta" for e in eventos) > 1  # llegó en trozos, no de golpe

    (req,) = falso.peticiones("groq")
    assert req["ruta"] == "/groq/v1/chat/completions"
    assert req["cabeceras"]["authorization"] == "Bearer clave-falsa-groq-0123456789"
    assert req["cabeceras"]["content-type"] == "application/json"
    assert req["cuerpo"]["model"] == "openai/gpt-oss-120b"
    assert req["cuerpo"]["stream"] is True
    assert req["cuerpo"]["temperature"] == 0.1
    assert req["cuerpo"]["messages"] == MSG
    assert "tools" not in req["cuerpo"]


async def test_groq_gpt_oss_pide_que_no_se_incluya_el_razonamiento(falso):
    await juntar(proveedores.stream_chat("groq", "openai/gpt-oss-120b", MSG))
    await juntar(proveedores.stream_chat("groq", "llama-3.3-70b-versatile", MSG))
    await juntar(proveedores.stream_chat("gemini", "openai/gpt-oss-120b", MSG))
    a, b = falso.peticiones("groq")
    (c,) = falso.peticiones("gemini")
    assert a["cuerpo"]["include_reasoning"] is False
    assert "include_reasoning" not in b["cuerpo"]
    assert "include_reasoning" not in c["cuerpo"]


async def test_stream_options_solo_donde_esta_verificado(falso):
    for pid in proveedores.PROVEEDORES:
        await juntar(proveedores.stream_chat(pid, "m", MSG))
    con = {
        pid
        for pid in proveedores.PROVEEDORES
        if "stream_options" in falso.peticiones(pid)[0]["cuerpo"]
    }
    assert con == {"ollama"}
    assert falso.peticiones("ollama")[0]["cuerpo"]["stream_options"] == {"include_usage": True}


async def test_ollama_usa_una_cabecera_fija_sin_clave(falso):
    await juntar(proveedores.stream_chat("ollama", "qwen3:4b", MSG))
    assert falso.peticiones("ollama")[0]["cabeceras"]["authorization"] == "Bearer ollama"


async def test_uso_en_las_tres_formas_en_que_llega(falso):
    falso.programar(
        "groq",
        ok("a", uso=True),
        ok("a", uso=True, uso_en="groq"),
        ok("a", uso=True, uso_en="ultimo"),
    )
    for _ in range(3):
        eventos = await juntar(proveedores.stream_chat("groq", "m", MSG))
        assert {"tipo": "uso", "entrada": 11, "salida": 7} in eventos
        assert eventos[-1]["tipo"] == "fin"
        assert [e["tipo"] for e in eventos].index("uso") < len(eventos) - 1


async def test_sin_uso_no_se_inventa(falso):
    eventos = await juntar(proveedores.stream_chat("groq", "m", MSG))
    assert not [e for e in eventos if e["tipo"] == "uso"]


@pytest.mark.parametrize(
    "opciones",
    [{"sse_extra": True}, {"crlf": True}, {"bytes_de": 1}, {"bytes_de": 3, "crlf": True}],
)
async def test_lector_sse_tolera_comentarios_crlf_y_utf8_partido(falso, opciones):
    texto = "Hola 😀 ñandú áéíóú — 漢字"
    falso.programar("groq", ok(texto, trozos=5, **opciones))
    assert await texto_de(proveedores.stream_chat("groq", "m", MSG)) == texto


async def test_sin_done_pero_con_razon_de_fin_es_valido(falso):
    falso.programar("groq", ok("completo", sin_done=True))
    eventos = await juntar(proveedores.stream_chat("groq", "m", MSG))
    assert eventos[-1] == {"tipo": "fin", "razon": "stop"}


async def test_razon_length_se_conserva(falso):
    falso.programar("groq", ok("cortado por largo", razon="length"))
    assert (await juntar(proveedores.stream_chat("groq", "m", MSG)))[-1]["razon"] == "length"


async def test_el_proveedor_que_responde_json_entero_tambien_funciona(falso):
    falso.programar("groq", json_entero("Todo de una vez"))
    eventos = await juntar(proveedores.stream_chat("groq", "m", MSG))
    assert [e["texto"] for e in eventos if e["tipo"] == "delta"] == ["Todo de una vez"]
    assert eventos[-1] == {"tipo": "fin", "razon": "stop"}
    assert any(e["tipo"] == "uso" for e in eventos)


async def test_respuesta_vacia_con_fin_normal_solo_trae_fin(falso):
    falso.programar("groq", ok(""))
    eventos = await juntar(proveedores.stream_chat("groq", "m", MSG))
    assert [e["tipo"] for e in eventos] == ["fin"]


async def test_contenido_en_lista_de_mistral_solo_deja_el_texto(falso):
    falso.programar("mistral", ok("Respuesta limpia", contenido_lista=True))
    assert await texto_de(proveedores.stream_chat("mistral", "m", MSG)) == "Respuesta limpia"


# --- razonamiento -------------------------------------------------------------------------


@pytest.mark.parametrize("campo", ["reasoning", "reasoning_content"])
async def test_el_razonamiento_no_se_mezcla_con_la_respuesta(falso, campo):
    falso.programar(
        "groq",
        ok("La respuesta final", razonamiento="Pienso paso a paso...", campo_razonamiento=campo),
    )
    eventos = await juntar(proveedores.stream_chat("groq", "m", MSG))
    todo = json.dumps(eventos, ensure_ascii=False)
    assert "Pienso" not in todo
    assert "".join(e["texto"] for e in eventos if e["tipo"] == "delta") == "La respuesta final"


@pytest.mark.parametrize("trozos", range(1, 34, 2))
async def test_think_inline_se_quita_aunque_las_etiquetas_lleguen_partidas(falso, trozos):
    falso.programar(
        "ollama", ok("Respuesta visible.", think_inline="razono aquí\ny allá", trozos=trozos)
    )
    assert (
        await texto_de(proveedores.stream_chat("ollama", "qwen3:4b", MSG)) == "Respuesta visible."
    )


def test_filtro_think_en_todos_los_cortes_posibles():
    entero = "<think>duda</think>\n\nTexto con <think> literal dentro"
    esperado = "Texto con <think> literal dentro"
    for corte_a in range(len(entero) + 1):
        for corte_b in range(corte_a, len(entero) + 1):
            f = proveedores._FiltroPensamiento()
            partes = [entero[:corte_a], entero[corte_a:corte_b], entero[corte_b:]]
            salida = "".join(f.alimentar(p) for p in partes if p) + f.terminar()
            assert salida == esperado, (corte_a, corte_b)


def test_filtro_think_no_toca_texto_que_no_empieza_con_la_etiqueta():
    for texto in ("Hola <think>x</think> chao", "<thin", "<", "  hola", ""):
        f = proveedores._FiltroPensamiento()
        assert f.alimentar(texto) + f.terminar() == texto


def test_filtro_think_sin_cierre_no_filtra_nada_visible():
    f = proveedores._FiltroPensamiento()
    assert f.alimentar("<think>nunca termina") + f.alimentar(" y sigue") + f.terminar() == ""


# --- herramientas -------------------------------------------------------------------------

HERRAMIENTA = {
    "type": "function",
    "function": {
        "name": "leer_archivo",
        "description": "Lee un archivo",
        "parameters": {"type": "object", "properties": {"ruta": {"type": "string"}}},
    },
}


async def test_llamadas_a_herramientas_llegan_completas(falso):
    falso.programar(
        "groq",
        llamadas(
            {"nombre": "leer_archivo", "args": {"ruta": "src/main.py"}, "id": "call_a"},
            {"nombre": "listar_directorio", "args": {"ruta": "."}, "id": "call_b"},
            fragmentos=5,
        ),
    )
    eventos = await juntar(proveedores.stream_chat("groq", "m", MSG, tools=[HERRAMIENTA]))
    ll = [e for e in eventos if e["tipo"] == "llamadas"]
    assert len(ll) == 1
    assert ll[0]["llamadas"] == [
        {"id": "call_a", "nombre": "leer_archivo", "args": {"ruta": "src/main.py"}},
        {"id": "call_b", "nombre": "listar_directorio", "args": {"ruta": "."}},
    ]
    assert eventos[-1] == {"tipo": "fin", "razon": "tool_calls"}
    assert not [e for e in eventos if e["tipo"] == "delta"]
    assert falso.peticiones("groq")[0]["cuerpo"]["tools"] == [HERRAMIENTA]


async def test_llamadas_al_estilo_gemini_sin_index(falso):
    falso.programar(
        "gemini",
        llamadas(
            {"nombre": "a", "args": {"x": 1}, "id": "g1"},
            {"nombre": "b", "args": {"y": [1, 2]}, "id": "g2"},
            estilo="gemini",
            razon="stop",
        ),
    )
    eventos = await juntar(proveedores.stream_chat("gemini", "m", MSG, tools=[HERRAMIENTA]))
    (ll,) = [e for e in eventos if e["tipo"] == "llamadas"]
    assert [(c["id"], c["nombre"], c["args"]) for c in ll["llamadas"]] == [
        ("g1", "a", {"x": 1}),
        ("g2", "b", {"y": [1, 2]}),
    ]
    assert eventos[-1]["razon"] == "tool_calls"  # Gemini dice "stop" aunque pida herramientas


async def test_texto_antes_de_la_llamada_se_emite_como_delta(falso):
    falso.programar("groq", llamadas({"nombre": "a", "args": {}}, texto="Voy a leerlo. "))
    eventos = await juntar(proveedores.stream_chat("groq", "m", MSG, tools=[HERRAMIENTA]))
    assert [e["tipo"] for e in eventos][:2] == ["delta", "llamadas"]


def test_acumulador_mismo_index_con_id_distinto_son_dos_llamadas():
    a = proveedores._Llamadas()
    a.alimentar([{"index": 0, "id": "x", "function": {"name": "f", "arguments": "{}"}}])
    a.alimentar([{"index": 0, "id": "y", "function": {"name": "g", "arguments": '{"k":1}'}}])
    assert [(c["id"], c["nombre"], c["args"]) for c in a.completas()] == [
        ("x", "f", {}),
        ("y", "g", {"k": 1}),
    ]


def test_acumulador_fragmentos_sin_id_van_a_la_ultima_llamada():
    a = proveedores._Llamadas()
    a.alimentar([{"function": {"name": "f", "arguments": '{"a'}}])
    a.alimentar([{"function": {"arguments": '":2}'}}])
    assert a.completas() == [{"id": "call_0", "nombre": "f", "args": {"a": 2}}]


def test_acumulador_argumentos_rotos_o_no_objeto_no_se_inventan():
    a = proveedores._Llamadas()
    a.alimentar([{"index": 0, "id": "1", "function": {"name": "f", "arguments": '{"a": '}}])
    a.alimentar([{"index": 1, "id": "2", "function": {"name": "g", "arguments": "[1,2]"}}])
    a.alimentar([{"index": 2, "id": "3", "function": {"name": "h", "arguments": ""}}])
    c = a.completas()
    assert c[0]["args"] == {} and c[0]["args_invalidos"] == '{"a":'
    assert c[1]["args"] == {} and c[1]["args_invalidos"] == "[1,2]"
    assert c[2] == {"id": "3", "nombre": "h", "args": {}}


def test_acumulador_acepta_argumentos_como_objeto_y_basura():
    a = proveedores._Llamadas()
    a.alimentar(
        [
            {"index": 0, "id": "1", "function": {"name": "f", "arguments": {"ya": "dict"}}},
            "basura",
            None,
        ]
    )
    a.alimentar("no es lista")
    assert a.completas() == [{"id": "1", "nombre": "f", "args": {"ya": "dict"}}]


# --- errores HTTP -------------------------------------------------------------------------

CASOS_HTTP = [
    (error_http(401), "auth", 401),
    (error_http(403), "auth", 403),
    (error_http(402, "Insufficient credits"), "auth", 402),
    (error_http(404), "model", 404),
    (error_http(404, "Not Found"), "url", 404),
    (error_http(404, "models/x is not found for API version v1beta"), "model", 404),
    (error_http(400, "model `x` has been decommissioned and is no longer supported"), "model", 400),
    (error_http(400, "No such model @cf/foo or task", formato="cloudflare"), "model", 400),
    (error_http(400, "x is not a valid model ID"), "model", 400),
    (error_http(400, "Unsupported parameter: tools"), "bad_request", 400),
    (error_http(400, "The model does not support tools"), "bad_request", 400),
    (error_http(422, "Unprocessable"), "bad_request", 422),
    (error_http(408), "timeout", 408),
    (error_http(429), "rate_limit", 429),
    (error_http(500), "server", 500),
    (error_http(502, "Bad gateway"), "server", 502),
    (error_http(503), "server", 503),
    (error_http(504, "Gateway timeout"), "server", 504),
]


@pytest.mark.parametrize(("paso", "kind", "status"), CASOS_HTTP)
async def test_cada_error_http_se_clasifica_y_se_explica_en_tres_partes(falso, paso, kind, status):
    falso.programar("groq", paso)
    with pytest.raises(ErrorProveedor) as e:
        await juntar(proveedores.stream_chat("groq", "mi-modelo", MSG, reintentos=0))
    err = e.value
    assert (err.kind, err.status, err.provider) == (kind, status, "groq")
    tres_partes(err)
    assert kind == "timeout" or f"HTTP {status}" in err.que
    assert err.texto_parcial == ""
    assert err.reintentable == (kind in ("rate_limit", "server", "timeout"))


@pytest.mark.parametrize("formato", ["openai", "lista", "cloudflare", "texto"])
async def test_el_mensaje_del_servidor_se_lee_de_todos_los_formatos(falso, formato):
    falso.programar("groq", error_http(401, "mensaje-especial-del-servidor", formato=formato))
    with pytest.raises(ErrorProveedor) as e:
        await juntar(proveedores.stream_chat("groq", "m", MSG, reintentos=0))
    assert "mensaje-especial-del-servidor" in e.value.por_que
    assert e.value.detalle == "mensaje-especial-del-servidor"


async def test_error_de_clave_nombra_la_variable_a_cambiar(falso):
    falso.programar("mistral", error_http(401))
    with pytest.raises(ErrorProveedor) as e:
        await juntar(proveedores.stream_chat("mistral", "m", MSG, reintentos=0))
    assert "MISTRAL_API_KEY" in e.value.por_que and "Ajustes" in e.value.como


async def test_modelo_inexistente_en_ollama_sugiere_ollama_pull(falso):
    falso.programar("ollama", error_http(404, "model 'qwen9' not found"))
    with pytest.raises(ErrorProveedor) as e:
        await juntar(proveedores.stream_chat("ollama", "qwen9", MSG))
    assert e.value.kind == "model" and "ollama pull qwen9" in e.value.como


async def test_429_trae_la_espera_que_pide_el_proveedor(falso):
    falso.programar("groq", error_http(429, retry_after="17"))
    with pytest.raises(ErrorProveedor) as e:
        await juntar(proveedores.stream_chat("groq", "m", MSG, reintentos=0))
    assert e.value.espera_s == 17.0 and "17" in e.value.como


def test_espera_pedida_lee_segundos_milisegundos_fecha_y_cuerpo(reloj):
    h = httpx.Headers
    assert proveedores._espera_pedida(h({"retry-after": "3"}), b"") == 3.0
    assert proveedores._espera_pedida(h({"retry-after-ms": "1500"}), b"") == 1.5
    assert proveedores._espera_pedida(h({"retry-after": "-5"}), b"") == 0.0
    assert proveedores._espera_pedida(h({"retry-after": "basura"}), b"") is None
    assert proveedores._espera_pedida(None, b'{"details":[{"retryDelay":"34s"}]}') == 34.0
    assert proveedores._espera_pedida(None, b"{}") is None
    from email.utils import formatdate

    assert proveedores._espera_pedida(
        h({"retry-after": formatdate(reloj.t + 20, usegmt=True)}), b""
    ) == pytest.approx(20, abs=1)


# --- reintentos ---------------------------------------------------------------------------


async def test_429_con_retry_after_espera_y_reintenta(falso, esperas):
    falso.programar("groq", error_http(429, retry_after="2"), ok("ya pasó"))
    assert await texto_de(proveedores.stream_chat("groq", "m", MSG)) == "ya pasó"
    assert esperas == [2.0]
    assert len(falso.peticiones("groq")) == 2


async def test_5xx_reintenta_con_espera_creciente(falso, esperas):
    falso.programar("groq", error_http(503), error_http(500), ok("listo"))
    assert await texto_de(proveedores.stream_chat("groq", "m", MSG)) == "listo"
    assert esperas == [1.0, 2.0]


async def test_reintentos_agotados_lanzan_el_ultimo_error(falso, esperas):
    falso.programar("groq", error_http(503, veces=None))
    with pytest.raises(ErrorProveedor) as e:
        await juntar(proveedores.stream_chat("groq", "m", MSG, reintentos=2))
    assert e.value.kind == "server" and len(falso.peticiones("groq")) == 3 and len(esperas) == 2


async def test_la_espera_tiene_tope_de_60_s_y_jitter(falso, monkeypatch):
    esperas: list[float] = []

    async def dormir(s):
        esperas.append(s)

    monkeypatch.setattr(proveedores, "_dormir", dormir)
    monkeypatch.setattr(proveedores, "_azar", lambda: 1.0)
    falso.programar(
        "groq", error_http(429, retry_after="60"), error_http(429, retry_after="60"), ok("x")
    )
    await juntar(proveedores.stream_chat("groq", "m", MSG))
    assert esperas and all(
        60 >= s > 60 * 0.99 for s in esperas
    )  # jitter máximo, pero nunca pasa de 60


async def test_si_el_proveedor_pide_mas_de_60_s_no_se_espera(falso, esperas):
    falso.programar("groq", error_http(429, retry_after="3600"))
    with pytest.raises(ErrorProveedor) as e:
        await juntar(proveedores.stream_chat("groq", "m", MSG))
    assert e.value.espera_s == 3600.0 and esperas == [] and len(falso.peticiones("groq")) == 1


@pytest.mark.parametrize(
    "paso", [error_http(401), error_http(404), error_http(400, "mala petición")]
)
async def test_no_se_reintenta_lo_que_esperar_no_arregla(falso, esperas, paso):
    falso.programar("groq", paso)
    with pytest.raises(ErrorProveedor):
        await juntar(proveedores.stream_chat("groq", "m", MSG))
    assert esperas == [] and len(falso.peticiones("groq")) == 1


async def test_no_se_reintenta_despues_del_primer_delta(falso, esperas):
    falso.programar("groq", corte("uno dos tres cuatro", despues_de=3), ok("no debería verse"))
    with pytest.raises(ErrorProveedor) as e:
        await juntar(proveedores.stream_chat("groq", "m", MSG))
    assert e.value.kind == "network" and esperas == [] and len(falso.peticiones("groq")) == 1


async def test_error_en_el_stream_antes_del_texto_si_se_reintenta(falso, esperas):
    falso.programar("openrouter", error_en_stream(503, "proveedor caído"), ok("recuperado"))
    assert await texto_de(proveedores.stream_chat("openrouter", "m:free", MSG)) == "recuperado"
    assert len(esperas) == 1


async def test_parametro_opcional_rechazado_se_reintenta_sin_el_sin_gastar_intentos(falso, esperas):
    falso.programar(
        "groq", error_http(400, "Unsupported parameter: include_reasoning"), ok("sin el parámetro")
    )
    assert (
        await texto_de(proveedores.stream_chat("groq", "openai/gpt-oss-120b", MSG, reintentos=0))
        == "sin el parámetro"
    )
    primera, segunda = falso.peticiones("groq")
    assert "include_reasoning" in primera["cuerpo"] and "include_reasoning" not in segunda["cuerpo"]
    assert esperas == []


# --- cortes, silencios y respuestas rotas -------------------------------------------------


async def test_corte_a_mitad_conserva_el_texto_parcial(falso):
    falso.programar("groq", corte("uno dos tres cuatro cinco", despues_de=3))
    eventos = []
    with pytest.raises(ErrorProveedor) as e:
        async for ev in proveedores.stream_chat("groq", "m", MSG):
            eventos.append(ev)
    assert e.value.kind == "network" and e.value.reintentable
    assert e.value.texto_parcial == "uno dos " == "".join(x["texto"] for x in eventos)
    assert "a mitad" in e.value.que
    tres_partes(e.value)
    assert not [x for x in eventos if x["tipo"] == "fin"]


async def test_corte_antes_del_primer_delta_es_error_de_red(falso):
    falso.programar("groq", corte("nada", despues_de=1))
    with pytest.raises(ErrorProveedor) as e:
        await juntar(proveedores.stream_chat("groq", "m", MSG))
    assert e.value.kind == "network" and e.value.texto_parcial == ""


async def test_stream_sin_fin_ni_done_se_trata_como_cortado(falso):
    falso.programar("groq", ok("a medias", sin_done=True, sin_razon=True))
    with pytest.raises(ErrorProveedor) as e:
        await juntar(proveedores.stream_chat("groq", "m", MSG))
    assert e.value.kind == "network" and e.value.texto_parcial == "a medias"


@pytest.mark.parametrize("paso", [basura(), vacio()])
async def test_respuesta_ilegible_o_vacia_es_error_de_servidor(falso, paso):
    falso.programar("groq", paso)
    with pytest.raises(ErrorProveedor) as e:
        await juntar(proveedores.stream_chat("groq", "m", MSG, reintentos=0))
    assert e.value.kind == "server"
    tres_partes(e.value)


async def test_error_dentro_del_stream_despues_del_texto_no_se_reintenta(falso, esperas):
    falso.programar("openrouter", error_en_stream(429, "límite", texto="parcial "))
    with pytest.raises(ErrorProveedor) as e:
        await juntar(proveedores.stream_chat("openrouter", "m:free", MSG))
    assert e.value.kind == "rate_limit" and e.value.texto_parcial == "parcial " and esperas == []


async def test_timeout_de_lectura_con_el_servidor_colgado(falso):
    falso.programar("groq", colgado("hola", despues_de=2))
    t0 = time.monotonic()
    with pytest.raises(ErrorProveedor) as e:
        await juntar(proveedores.stream_chat("groq", "m", MSG, timeout=0.4, reintentos=0))
    assert e.value.kind == "timeout" and time.monotonic() - t0 < 3
    tres_partes(e.value)
    assert await espera_hasta(lambda: falso.desconexiones >= 1)


async def test_timeout_esperando_la_primera_respuesta(falso):
    falso.programar("groq", lento(3.0))
    t0 = time.monotonic()
    with pytest.raises(ErrorProveedor) as e:
        await juntar(proveedores.stream_chat("groq", "m", MSG, timeout=0.3))
    assert e.value.kind == "timeout" and time.monotonic() - t0 < 2


async def test_conexion_rechazada_es_error_de_red(falso):
    falso.caer("groq")
    with pytest.raises(ErrorProveedor) as e:
        await juntar(proveedores.stream_chat("groq", "m", MSG))
    assert e.value.kind == "network" and not e.value.texto_parcial
    tres_partes(e.value)
    assert "Ollama" not in e.value.que


async def test_ollama_apagado_explica_como_encenderlo(falso):
    falso.caer("ollama")
    with pytest.raises(ErrorProveedor) as e:
        await juntar(proveedores.stream_chat("ollama", "qwen3:4b", MSG))
    assert e.value.kind == "network" and "ollama serve" in e.value.como


def test_timeouts_conexion_corta_y_lectura_larga():
    P = config.PROVEEDORES
    t = proveedores._timeouts(P["groq"], 60.0, "https://api.groq.com/openai/v1")
    assert (t.connect, t.read) == (10.0, 60.0)
    assert (
        proveedores._timeouts(P["openrouter"], 60.0, "https://openrouter.ai/api/v1").read == 120.0
    )
    assert proveedores._timeouts(P["nvidia"], 60.0, "https://x/v1").read == 120.0
    assert proveedores._timeouts(P["ollama"], 60.0, "http://localhost:11434/v1").read == 180.0
    assert proveedores._timeouts(P["ollama"], 60.0, "http://localhost:11434/v1").connect == 3.0
    assert proveedores._timeouts(P["openrouter"], 300.0, "https://x/v1").read == 300.0


# --- cancelación --------------------------------------------------------------------------


async def test_cancelar_antes_de_empezar_no_hace_ninguna_peticion(falso):
    ev = asyncio.Event()
    ev.set()
    with pytest.raises(ErrorProveedor) as e:
        await juntar(proveedores.stream_chat("groq", "m", MSG, cancelar=ev))
    assert e.value.kind == "cancelado" and falso.peticiones("groq") == []
    tres_partes(e.value)


async def test_cancelar_a_mitad_corta_la_conexion_y_conserva_lo_parcial(falso):
    falso.programar("groq", ok("uno dos tres cuatro cinco seis siete ocho", demora_chunk_s=0.15))
    ev = asyncio.Event()
    visto = ""
    with pytest.raises(ErrorProveedor) as e:
        async for x in proveedores.stream_chat("groq", "m", MSG, cancelar=ev, timeout=5):
            if x["tipo"] == "delta":
                visto += x["texto"]
                if len(visto) > 6:
                    ev.set()
    assert e.value.kind == "cancelado"
    assert (
        e.value.texto_parcial.startswith("uno dos")
        and e.value.texto_parcial != "uno dos tres cuatro cinco seis siete ocho"
    )
    assert await espera_hasta(lambda: falso.desconexiones >= 1 and falso.abiertas == 0)


async def test_cancelar_mientras_se_espera_la_respuesta_es_inmediato(falso):
    falso.programar("groq", lento(5.0))
    ev = asyncio.Event()
    asyncio.get_running_loop().call_later(0.2, ev.set)
    t0 = time.monotonic()
    with pytest.raises(ErrorProveedor) as e:
        await juntar(proveedores.stream_chat("groq", "m", MSG, cancelar=ev, timeout=30))
    assert e.value.kind == "cancelado" and time.monotonic() - t0 < 1.5


async def test_cancelar_durante_la_espera_de_un_reintento(falso):
    falso.programar("groq", error_http(429, retry_after="30"), ok("nunca"))
    ev = asyncio.Event()
    asyncio.get_running_loop().call_later(0.3, ev.set)
    t0 = time.monotonic()
    with pytest.raises(ErrorProveedor) as e:
        await juntar(proveedores.stream_chat("groq", "m", MSG, cancelar=ev))
    assert (
        e.value.kind == "cancelado"
        and time.monotonic() - t0 < 1.5
        and len(falso.peticiones("groq")) == 1
    )


async def test_cancelar_no_cuenta_como_fallo_de_salud(falso):
    ev = asyncio.Event()
    ev.set()
    for _ in range(4):
        with pytest.raises(ErrorProveedor):
            await juntar(proveedores.stream_chat("groq", "m", MSG, cancelar=ev))
    assert proveedores._resumen_salud("groq")["fallos_seguidos"] == 0


async def test_abandonar_el_generador_cierra_la_conexion(falso):
    falso.programar("groq", ok("a b c d e f g h i j k l m n o p", demora_chunk_s=0.1))
    gen = proveedores.stream_chat("groq", "m", MSG, timeout=5)
    async for ev in gen:
        if ev["tipo"] == "delta":
            break
    await gen.aclose()
    assert await espera_hasta(lambda: falso.abiertas == 0 and falso.desconexiones >= 1)


# --- configuración de cada proveedor ------------------------------------------------------


async def test_sin_clave_falla_antes_de_hacer_la_peticion(falso, monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY")
    with pytest.raises(ErrorProveedor) as e:
        await juntar(proveedores.stream_chat("groq", "m", MSG))
    assert e.value.kind == "config" and "GROQ_API_KEY" in e.value.por_que
    tres_partes(e.value)
    assert falso.peticiones("groq") == []


async def test_proveedor_desconocido(falso):
    with pytest.raises(ErrorProveedor) as e:
        await juntar(proveedores.stream_chat("openai", "m", MSG))
    assert e.value.kind == "config"


async def test_cloudflare_sustituye_el_id_de_cuenta_en_la_url(falso, monkeypatch):
    monkeypatch.setenv(
        "PLANB_BASE_CLOUDFLARE",
        f"{falso.url}/cloudflare/client/v4/accounts/{{CLOUDFLARE_ACCOUNT_ID}}/ai/v1",
    )
    await juntar(
        proveedores.stream_chat("cloudflare", "@cf/meta/llama-3.3-70b-instruct-fp8-fast", MSG)
    )
    (req,) = falso.peticiones("cloudflare")
    assert req["ruta"] == f"/cloudflare/client/v4/accounts/{CUENTA_FALSA}/ai/v1/chat/completions"
    assert req["cabeceras"]["authorization"] == "Bearer clave-falsa-cloudflare-0123456789"


async def test_cloudflare_sin_id_de_cuenta_falla_en_tres_partes(falso, monkeypatch):
    monkeypatch.setenv(
        "PLANB_BASE_CLOUDFLARE",
        "https://api.cloudflare.com/client/v4/accounts/{CLOUDFLARE_ACCOUNT_ID}/ai/v1",
    )
    monkeypatch.delenv("CLOUDFLARE_ACCOUNT_ID")
    with pytest.raises(ErrorProveedor) as e:
        await juntar(proveedores.stream_chat("cloudflare", "m", MSG))
    assert e.value.kind == "config" and "ID de cuenta" in e.value.que
    assert "CLOUDFLARE_ACCOUNT_ID" in e.value.por_que
    tres_partes(e.value)
    assert falso.peticiones("cloudflare") == []


@pytest.mark.parametrize(
    "cuenta", ["../../etc", "a/b" * 5, "corto", "con espacio 123456", "x" * 80, "ñandú-12345678"]
)
async def test_id_de_cuenta_malformado_no_entra_en_la_url(falso, monkeypatch, cuenta):
    monkeypatch.setenv(
        "PLANB_BASE_CLOUDFLARE",
        "https://api.cloudflare.com/client/v4/accounts/{CLOUDFLARE_ACCOUNT_ID}/ai/v1",
    )
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", cuenta)
    with pytest.raises(ErrorProveedor) as e:
        await juntar(proveedores.stream_chat("cloudflare", "m", MSG))
    assert e.value.kind == "config" and "formato" in e.value.que


async def test_direccion_base_invalida_por_variable_de_entorno(falso, monkeypatch):
    monkeypatch.setenv("PLANB_BASE_GROQ", "ftp://raro")
    with pytest.raises(ErrorProveedor) as e:
        await juntar(proveedores.stream_chat("groq", "m", MSG))
    assert e.value.kind == "config" and "PLANB_BASE_GROQ" in e.value.como


# --- salto automático ---------------------------------------------------------------------


async def test_salta_al_siguiente_si_falla_antes_del_primer_delta(falso, esperas):
    falso.programar("groq", error_http(401))
    falso.programar("gemini", ok("respuesta de gemini"))
    cadena = [("groq", "g-model"), ("gemini", "ge-model")]
    eventos = await juntar(proveedores.stream_con_salto(cadena, MSG))
    salto = [e for e in eventos if e["tipo"] == "salto"]
    assert salto == [
        {
            "tipo": "salto",
            "de": "groq/g-model",
            "a": "gemini/ge-model",
            "motivo": salto[0]["motivo"],
        }
    ]
    assert "clave" in salto[0]["motivo"] and len(salto[0]["motivo"]) <= 400
    assert eventos.index(salto[0]) < next(i for i, e in enumerate(eventos) if e["tipo"] == "delta")
    assert "".join(e["texto"] for e in eventos if e["tipo"] == "delta") == "respuesta de gemini"
    assert eventos[-1]["tipo"] == "fin"
    assert len(falso.peticiones("groq")) == 1 and esperas == []


async def test_salta_de_inmediato_con_429_sin_esperar_el_retry_after(falso, esperas):
    falso.programar("groq", error_http(429, retry_after="2"))
    falso.programar("gemini", ok("ok"))
    eventos = await juntar(proveedores.stream_con_salto([("groq", "a"), ("gemini", "b")], MSG))
    assert esperas == [] and [e["tipo"] for e in eventos if e["tipo"] == "salto"] == ["salto"]


async def test_el_ultimo_candidato_si_reintenta(falso, esperas):
    falso.programar("groq", error_http(503), ok("al segundo intento"))
    eventos = await juntar(proveedores.stream_con_salto([("groq", "a")], MSG))
    assert esperas == [1.0] and eventos[-1]["tipo"] == "fin"


async def test_nunca_salta_despues_de_emitir_texto(falso):
    falso.programar("groq", corte("uno dos tres cuatro", despues_de=3))
    falso.programar("gemini", ok("no debe llamarse"))
    vistos = []
    with pytest.raises(ErrorProveedor) as e:
        async for ev in proveedores.stream_con_salto([("groq", "a"), ("gemini", "b")], MSG):
            vistos.append(ev)
    assert e.value.kind == "network" and e.value.texto_parcial == "uno dos "
    assert not [v for v in vistos if v["tipo"] == "salto"]
    assert falso.peticiones("gemini") == []


async def test_salta_si_el_corte_llega_antes_de_cualquier_texto(falso):
    falso.programar("groq", corte("x", despues_de=1))
    falso.programar("gemini", ok("rescate"))
    eventos = await juntar(proveedores.stream_con_salto([("groq", "a"), ("gemini", "b")], MSG))
    assert any(e["tipo"] == "salto" for e in eventos) and "rescate" in "".join(
        e.get("texto", "") for e in eventos
    )


async def test_salta_con_error_dentro_del_stream_antes_del_texto(falso):
    falso.programar("openrouter", error_en_stream(429, "límite"))
    falso.programar("groq", ok("desde groq"))
    eventos = await juntar(
        proveedores.stream_con_salto([("openrouter", "m:free"), ("groq", "g")], MSG)
    )
    assert eventos[0]["tipo"] == "salto" and "desde groq" in "".join(
        e.get("texto", "") for e in eventos
    )


async def test_salto_apagado_usa_solo_el_primero(falso):
    falso.programar("groq", error_http(401))
    with pytest.raises(ErrorProveedor) as e:
        await juntar(
            proveedores.stream_con_salto([("groq", "a"), ("gemini", "b")], MSG, salto=False)
        )
    assert e.value.kind == "auth" and falso.peticiones("gemini") == []


async def test_si_todos_fallan_el_error_resume_los_intentos(falso, esperas):
    falso.programar("groq", error_http(401))
    falso.programar("gemini", error_http(429, veces=None))
    falso.programar("mistral", error_http(503, veces=None))
    with pytest.raises(ErrorProveedor) as e:
        await juntar(
            proveedores.stream_con_salto([("groq", "a"), ("gemini", "b"), ("mistral", "c")], MSG)
        )
    err = e.value
    assert err.kind == "server" and err.que == "Ningún modelo de la cadena respondió."
    # Gemini lleva dos modelos de respaldo: se prueban los tres antes de pasar a Mistral.
    assert [i["proveedor"] for i in err.intentos] == ["groq"] + ["gemini"] * 3 + ["mistral"]
    assert [i["kind"] for i in err.intentos] == ["auth"] + ["rate_limit"] * 3 + ["server"]
    assert "groq/a (auth)" in err.por_que
    tres_partes(err)


async def test_usa_el_modelo_de_respaldo_del_mismo_proveedor(falso):
    falso.programar("nvidia", error_http(503))
    falso.programar("nvidia", ok("desde el respaldo"))
    eventos = await juntar(
        proveedores.stream_con_salto([("nvidia", "nvidia/nemotron-3-super-120b-a12b")], MSG)
    )
    salto = next(e for e in eventos if e["tipo"] == "salto")
    assert salto["a"] == "nvidia/openai/gpt-oss-20b"
    assert "desde el respaldo" in "".join(e.get("texto", "") for e in eventos)


async def test_clave_mala_no_prueba_los_respaldos_del_proveedor(falso):
    falso.programar("gemini", error_http(401, veces=None))
    falso.programar("groq", ok("desde groq"))
    eventos = await juntar(
        proveedores.stream_con_salto([("gemini", "gemini-3.5-flash-lite"), ("groq", "g")], MSG)
    )
    assert len(falso.peticiones("gemini")) == 1
    assert [e["a"] for e in eventos if e["tipo"] == "salto"] == ["groq/g"]


async def test_probar_informa_el_modelo_de_respaldo_que_respondio(falso):
    falso.programar("nvidia", error_http(503))
    falso.programar("nvidia", ok("ok"))
    r = await proveedores.probar("nvidia")
    assert r["ok"] is True and "respaldo openai/gpt-oss-20b" in r["detalle"]


async def test_probar_con_modelo_explicito_no_usa_respaldos(falso):
    falso.programar("nvidia", error_http(503, veces=None))
    r = await proveedores.probar("nvidia", "uno-mio")
    assert r["ok"] is False and len(falso.peticiones("nvidia")) == 1


async def test_cadena_de_uno_lanza_el_error_original(falso):
    falso.programar("groq", error_http(401))
    with pytest.raises(ErrorProveedor) as e:
        await juntar(proveedores.stream_con_salto([("groq", "a")], MSG))
    assert e.value.que.startswith("Groq rechazó la clave") and e.value.intentos == []


async def test_cadena_vacia_o_mal_formada(falso):
    with pytest.raises(ErrorProveedor) as e:
        await juntar(proveedores.stream_con_salto([], MSG))
    assert e.value.kind == "config"
    with pytest.raises(ErrorProveedor) as e2:
        await juntar(proveedores.stream_con_salto(["groq/a"], MSG))  # type: ignore[list-item]
    assert e2.value.kind == "config"


async def test_proveedor_sin_clave_en_la_cadena_se_salta(falso, monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY")
    falso.programar("gemini", ok("sigo vivo"))
    eventos = await juntar(proveedores.stream_con_salto([("groq", "a"), ("gemini", "b")], MSG))
    salto = next(e for e in eventos if e["tipo"] == "salto")
    assert "GROQ" in salto["motivo"] or "Groq" in salto["motivo"]
    assert falso.peticiones("groq") == []


async def test_cancelar_en_la_cadena_no_salta(falso):
    falso.programar("groq", ok("a b c d e f g h", demora_chunk_s=0.1))
    falso.programar("gemini", ok("no"))
    ev = asyncio.Event()
    asyncio.get_running_loop().call_later(0.25, ev.set)
    with pytest.raises(ErrorProveedor) as e:
        await juntar(
            proveedores.stream_con_salto([("groq", "a"), ("gemini", "b")], MSG, cancelar=ev)
        )
    assert e.value.kind == "cancelado" and falso.peticiones("gemini") == []


async def test_llamadas_a_herramientas_pasan_por_la_cadena(falso):
    falso.programar("groq", error_http(500))
    falso.programar(
        "gemini", llamadas({"nombre": "leer_archivo", "args": {"ruta": "a.txt"}, "id": "c1"})
    )
    eventos = await juntar(
        proveedores.stream_con_salto([("groq", "a"), ("gemini", "b")], MSG, tools=[HERRAMIENTA])
    )
    assert [e["tipo"] for e in eventos] == ["salto", "llamadas", "fin"]
    assert falso.peticiones("gemini")[0]["cuerpo"]["tools"] == [HERRAMIENTA]


# --- salud y enfriamiento -----------------------------------------------------------------


async def fallar(falso, n: int, status: int = 500, prov: str = "groq") -> None:
    falso.programar(prov, error_http(status, veces=n))
    for _ in range(n):
        with pytest.raises(ErrorProveedor):
            await juntar(proveedores.stream_chat(prov, "m", MSG, reintentos=0))


async def test_tres_fallos_seguidos_enfrian_cinco_minutos(falso, reloj):
    await fallar(falso, 2)
    s = proveedores._resumen_salud("groq")
    assert s["fallos_seguidos"] == 2 and s["en_enfriamiento_hasta"] is None
    await fallar(falso, 1)
    s = proveedores._resumen_salud("groq")
    assert s["fallos_seguidos"] == 3 and s["en_enfriamiento_hasta"] == reloj.t + 300
    reloj.avanzar(299)
    assert proveedores._resumen_salud("groq")["en_enfriamiento_hasta"] is not None
    reloj.avanzar(2)
    assert proveedores._resumen_salud("groq")["en_enfriamiento_hasta"] is None


async def test_un_exito_corta_la_racha(falso, reloj):
    await fallar(falso, 2)
    await juntar(proveedores.stream_chat("groq", "m", MSG))
    await fallar(falso, 2)
    s = proveedores._resumen_salud("groq")
    assert (
        s["fallos_seguidos"] == 2 and s["en_enfriamiento_hasta"] is None and s["ok_recientes"] == 1
    )


async def test_la_cadena_baja_al_final_a_los_enfriados_y_los_recupera(falso, reloj):
    config.guardar_config({"prioridad": ["groq", "gemini", "mistral"]})
    assert [p for p, _ in proveedores.cadena_por_defecto()][:3] == ["groq", "gemini", "mistral"]
    await fallar(falso, 3)
    cadena = [p for p, _ in proveedores.cadena_por_defecto()]
    assert cadena.index("groq") == len(cadena) - 1 and cadena[:2] == ["gemini", "mistral"]
    reloj.avanzar(301)
    assert [p for p, _ in proveedores.cadena_por_defecto()][:3] == ["groq", "gemini", "mistral"]


async def test_si_todos_estan_enfriados_la_cadena_no_queda_vacia(falso, reloj):
    config.guardar_config({"prioridad": ["groq", "gemini"]})
    for pid in ("groq", "gemini"):
        await fallar(falso, 3, prov=pid)
    cadena = [p for p, _ in proveedores.cadena_por_defecto()]
    assert cadena[-2:] == ["groq", "gemini"] and len(cadena) == 9


async def test_probar_con_exito_levanta_el_enfriamiento(falso, reloj):
    await fallar(falso, 3)
    assert proveedores._resumen_salud("groq")["en_enfriamiento_hasta"]
    r = await proveedores.probar("groq")
    assert r["ok"] is True
    assert proveedores._resumen_salud("groq")["en_enfriamiento_hasta"] is None


async def test_solo_cuentan_los_fallos_que_hablan_de_la_salud(falso, reloj, monkeypatch):
    falso.programar("groq", error_http(400, "mala petición", veces=3))
    for _ in range(3):
        with pytest.raises(ErrorProveedor):
            await juntar(proveedores.stream_chat("groq", "m", MSG))
    s = proveedores._resumen_salud("groq")
    assert s["fallos_seguidos"] == 0 and s["total_recientes"] == 0
    # un error de configuración (sin clave) tampoco cuenta
    monkeypatch.delenv("MISTRAL_API_KEY")
    for _ in range(3):
        with pytest.raises(ErrorProveedor):
            await juntar(proveedores.stream_chat("mistral", "m", MSG))
    assert proveedores._resumen_salud("mistral")["total_recientes"] == 0


async def test_ventana_de_20_y_mediana_de_latencia(falso, reloj):
    for i in range(25):
        proveedores._registrar("gemini", True, float(i), None)
    s = proveedores._resumen_salud("gemini")
    assert s["total_recientes"] == 20 and s["ok_recientes"] == 20
    assert s["latencia_mediana_s"] == 14.5  # mediana de 5..24


async def test_la_salud_se_guarda_en_config_json_y_sobrevive_al_reinicio(falso, reloj):
    await fallar(falso, 3)
    await juntar(proveedores.stream_chat("gemini", "m", MSG))
    datos = json.loads((config.home() / "config.json").read_text())
    assert [e["ok"] for e in datos["salud"]["groq"]] == [False, False, False]
    assert datos["salud"]["groq"][0]["k"] == "server" and datos["salud"]["gemini"][0]["ok"] is True
    assert sorted(p.name for p in config.home().iterdir()) == ["config.json"]
    proveedores.reiniciar()
    s = proveedores._resumen_salud("groq")
    assert s["fallos_seguidos"] == 3 and s["en_enfriamiento_hasta"] == reloj.t + 300


async def test_guardar_ajustes_no_borra_la_salud_ni_al_reves(falso, reloj):
    config.guardar_config({"tema": "oscuro"})
    await fallar(falso, 1)
    assert config.cargar_config()["tema"] == "oscuro"
    config.guardar_config({"tema": "claro"})
    proveedores.reiniciar()
    assert proveedores._resumen_salud("groq")["fallos_seguidos"] == 1


async def test_un_fallo_al_guardar_la_salud_no_rompe_la_respuesta(falso, monkeypatch):
    def falla(_):
        raise OSError("sin espacio")

    monkeypatch.setattr(config, "_escribir_salud", falla)
    assert await texto_de(proveedores.stream_chat("groq", "m", MSG))


async def test_fallo_a_mitad_de_stream_tambien_cuenta(falso, reloj):
    falso.programar("groq", corte("uno dos tres", despues_de=3, veces=3))
    for _ in range(3):
        with pytest.raises(ErrorProveedor):
            await juntar(proveedores.stream_chat("groq", "m", MSG))
    assert proveedores._resumen_salud("groq")["en_enfriamiento_hasta"] == reloj.t + 300


# --- cadena por defecto -------------------------------------------------------------------


def test_cadena_sin_claves_solo_tiene_ollama():
    assert proveedores.cadena_por_defecto() == [("ollama", "qwen3:4b")]


def test_cadena_respeta_prioridad_modelos_y_claves(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "gem_clave_123456")
    monkeypatch.setenv("GROQ_API_KEY", "groq_clave_123456")
    assert proveedores.cadena_por_defecto() == [
        ("groq", "openai/gpt-oss-120b"),
        ("gemini", "gemini-3.5-flash-lite"),
        ("ollama", "qwen3:4b"),
    ]
    config.guardar_config(
        {"prioridad": ["gemini", "ollama", "groq"], "modelos": {"gemini": "gemini-2.5-flash"}}
    )
    assert proveedores.cadena_por_defecto() == [
        ("gemini", "gemini-2.5-flash"),
        ("ollama", "qwen3:4b"),
        ("groq", "openai/gpt-oss-120b"),
    ]


def test_cadena_sensible_solo_tiene_locales_aunque_haya_claves(monkeypatch):
    for var in config.VARIABLES_CONOCIDAS:
        monkeypatch.setenv(var, "clave_cualquiera_123456")
    cadena = proveedores.cadena_por_defecto(sensible=True)
    assert cadena == [("ollama", "qwen3:4b")]
    assert all(config.PROVEEDORES[p].local for p, _ in cadena)
    assert len(proveedores.cadena_por_defecto()) == 9


# --- probar -------------------------------------------------------------------------------


async def test_probar_exito(falso):
    falso.programar("groq", ok("ok"))
    r = await proveedores.probar("groq")
    assert r["provider"] == "groq" and r["ok"] is True and isinstance(r["segundos"], float)
    assert "ok" in r["detalle"] and r["kind"] is None
    cuerpo = falso.peticiones("groq")[0]["cuerpo"]
    assert cuerpo["model"] == "openai/gpt-oss-120b" and cuerpo["temperature"] == 0.0
    assert cuerpo["messages"] == [{"role": "user", "content": "Responde solo: ok"}]


async def test_probar_sin_texto_tambien_cuenta_como_vivo(falso):
    falso.programar("nvidia", ok("", razonamiento="solo pienso"))
    r = await proveedores.probar("nvidia", "otro-modelo")
    assert r["ok"] is True and "sin texto" in r["detalle"]
    assert falso.peticiones("nvidia")[0]["cuerpo"]["model"] == "otro-modelo"


async def test_probar_con_error_devuelve_el_detalle_en_tres_partes(falso):
    falso.programar("groq", error_http(401))
    r = await proveedores.probar("groq")
    assert r["ok"] is False and r["kind"] == "auth" and r["error"]["status"] == 401
    assert "rechazó la clave" in r["detalle"] and "GROQ_API_KEY" in r["detalle"]
    assert proveedores._resumen_salud("groq")["fallos_seguidos"] == 1


async def test_probar_sin_clave_y_proveedor_desconocido(falso, monkeypatch):
    monkeypatch.delenv("MISTRAL_API_KEY")
    r = await proveedores.probar("mistral")
    assert r["ok"] is False and r["kind"] == "config" and r["segundos"] < 1
    r2 = await proveedores.probar("openai")
    assert r2["ok"] is False and r2["kind"] == "config"


async def test_probar_con_herramientas_solo_responde(falso):
    falso.programar("groq", llamadas({"nombre": "x", "args": {}}))
    assert (await proveedores.probar("groq"))["ok"] is True


# --- modelos ------------------------------------------------------------------------------


async def test_listar_modelos_en_vivo_con_cache_de_10_minutos(falso, reloj):
    falso.modelos(
        "groq", ["zeta", "alfa", "openai/gpt-oss-120b", "whisper-large-v3", "playai-tts", "alfa"]
    )
    modelos, origen = await proveedores.listar_modelos_con_origen("groq")
    assert (modelos, origen) == (["openai/gpt-oss-120b", "alfa", "zeta"], "vivo")
    assert await proveedores.listar_modelos("groq") == modelos
    assert len(falso.peticiones("groq")) == 1
    reloj.avanzar(599)
    await proveedores.listar_modelos("groq")
    assert len(falso.peticiones("groq")) == 1
    reloj.avanzar(2)
    falso.modelos("groq", ["nuevo"])
    assert await proveedores.listar_modelos("groq") == ["nuevo"]
    assert len(falso.peticiones("groq")) == 2
    req = falso.peticiones("groq")[0]
    assert req["ruta"] == "/groq/v1/models" and req["cabeceras"]["authorization"].startswith(
        "Bearer "
    )


@pytest.mark.parametrize("fallo", [500, 401, 404])
async def test_listar_modelos_falla_en_silencio_a_la_lista_de_partida(falso, reloj, fallo):
    falso.modelos("groq", fallo)
    modelos, origen = await proveedores.listar_modelos_con_origen("groq")
    assert (modelos, origen) == (["openai/gpt-oss-120b"], "sugerido")
    await proveedores.listar_modelos("groq")
    assert len(falso.peticiones("groq")) == 1  # el fallo también se recuerda un minuto
    reloj.avanzar(61)
    falso.modelos("groq", ["ya-funciona"])
    assert (await proveedores.listar_modelos_con_origen("groq")) == (["ya-funciona"], "vivo")


async def test_listar_modelos_sin_conexion_o_sin_clave_no_lanza(falso, monkeypatch):
    falso.caer("gemini")
    assert await proveedores.listar_modelos("gemini") == [
        "gemini-3.5-flash-lite",
        "gemini-flash-lite-latest",
        "gemini-3.1-flash-lite",
        "gemini-3.5-flash",
    ]
    monkeypatch.delenv("MISTRAL_API_KEY")
    assert await proveedores.listar_modelos("mistral") == ["ministral-8b-2512"]
    assert falso.peticiones("mistral") == []


async def test_listar_modelos_gemini_quita_el_prefijo_models(falso):
    falso.modelos(
        "gemini",
        ["models/gemini-2.5-flash", "models/text-embedding-004", "models/gemini-3.5-flash-lite"],
    )
    assert await proveedores.listar_modelos("gemini") == [
        "gemini-3.5-flash-lite",
        "gemini-2.5-flash",
    ]


async def test_listar_modelos_openrouter_solo_ofrece_los_gratuitos(falso):
    falso.modelos("openrouter", ["b/uno:free", "c/pago", "a/dos:free"])
    assert await proveedores.listar_modelos("openrouter") == ["a/dos:free", "b/uno:free"]
    proveedores.reiniciar()
    falso.modelos("openrouter", ["solo/de-pago"])
    assert await proveedores.listar_modelos("openrouter") == ["apodex/apodex-1.1-mini:free"]


async def test_listar_modelos_acepta_otras_formas_de_respuesta(falso):
    falso.modelos("cohere", ["command-a-03-2025", "command-r"])
    assert "command-r" in await proveedores.listar_modelos("cohere")
    assert proveedores._extraer_ids({"models": [{"name": "x"}, {"id": "y"}, 5, None]}) == ["x", "y"]
    assert proveedores._extraer_ids(["a", "b"]) == ["a", "b"]
    assert proveedores._extraer_ids("nada") == []


async def test_el_modelo_elegido_va_primero_en_los_sugeridos(falso, monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY")
    config.guardar_config({"modelos": {"groq": "mi-modelo"}})
    assert await proveedores.listar_modelos("groq") == ["mi-modelo", "openai/gpt-oss-120b"]


# --- estado de los proveedores ------------------------------------------------------------


def test_estado_proveedores_trae_la_ficha_completa(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", CENTINELA)
    fichas = proveedores.estado_proveedores()
    assert [f["id"] for f in fichas] == list(config.PROVEEDORES)
    groq = fichas[0]
    assert groq["configurado"] is True and groq["modelo"] == "openai/gpt-oss-120b"
    assert groq["tools"] is True and groq["local"] is False and groq["clave_origen"] == "entorno"
    assert set(groq["salud"]) >= {
        "ok_recientes",
        "fallos_seguidos",
        "latencia_mediana_s",
        "en_enfriamiento_hasta",
    }
    assert groq["modelos_sugeridos"] == ["openai/gpt-oss-120b"] and groq["punto"] == "gris"
    assert groq["nota_datos"] and groq["host"] == "api.groq.com" and groq["faltan"] == []
    por_id = {f["id"]: f for f in fichas}
    assert por_id["ollama"]["configurado"] is True and por_id["ollama"]["local"] is True
    assert por_id["gemini"]["configurado"] is False and por_id["gemini"]["faltan"] == [
        "GEMINI_API_KEY"
    ]
    assert por_id["cloudflare"]["faltan"] == ["CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID"]
    assert por_id["cloudflare"]["host"] == "api.cloudflare.com"
    assert por_id["cloudflare"]["limites"] and por_id["groq"]["limites"] is None
    json.dumps(fichas)  # tiene que ser serializable tal cual


async def test_estado_proveedores_sigue_la_prioridad_y_el_punto_de_salud(falso, reloj):
    config.guardar_config({"prioridad": ["gemini", "groq"]})
    await juntar(proveedores.stream_chat("gemini", "m", MSG))
    await fallar(falso, 1)
    await fallar(falso, 2)
    por_id = {f["id"]: f for f in proveedores.estado_proveedores()}
    assert [f["id"] for f in proveedores.estado_proveedores()][:2] == ["gemini", "groq"]
    assert por_id["gemini"]["punto"] == "verde" and por_id["groq"]["punto"] == "rojo"
    assert por_id["groq"]["salud"]["ultimo_fallo"] == "server"
    assert por_id["gemini"]["salud"]["latencia_mediana_s"] is not None


# --- claves -------------------------------------------------------------------------------


def test_guardar_y_borrar_clave():
    assert not config.configurada("groq")
    proveedores.guardar_clave("groq", CENTINELA)
    assert config.configurada("groq")
    assert (
        next(f for f in proveedores.estado_proveedores() if f["id"] == "groq")["clave_origen"]
        == "planb"
    )
    proveedores.borrar_clave("groq")
    assert not config.configurada("groq")


def test_guardar_clave_de_cloudflare_necesita_token_y_cuenta():
    proveedores.guardar_clave("cloudflare", "tok_cloudflare_123456")
    assert not config.configurada("cloudflare")
    proveedores.guardar_clave("cloudflare", CUENTA_FALSA, variable="CLOUDFLARE_ACCOUNT_ID")
    assert config.configurada("cloudflare")
    proveedores.borrar_clave("cloudflare", variable="CLOUDFLARE_ACCOUNT_ID")
    assert not config.configurada("cloudflare")


@pytest.mark.parametrize(
    ("prov", "valor", "variable"),
    [
        ("openai", "clave_larga_123", None),
        ("ollama", "clave_larga_123", None),
        ("groq", "", None),
        ("groq", "con espacio", None),
        ("groq", "clave_larga_123", "GEMINI_API_KEY"),
        ("groq", "clave_larga_123", "PATH"),
    ],
)
def test_guardar_clave_invalida_da_error_de_proveedor_de_tipo_config(prov, valor, variable):
    with pytest.raises(ErrorProveedor) as e:
        proveedores.guardar_clave(prov, valor, variable=variable)
    assert e.value.kind == "config"
    tres_partes(e.value)
    assert valor not in str(e.value) or valor == ""


def test_borrar_clave_de_ollama_o_desconocido():
    for prov in ("ollama", "openai"):
        with pytest.raises(ErrorProveedor) as e:
            proveedores.borrar_clave(prov)
        assert e.value.kind == "config"


async def test_guardar_clave_invalida_la_cache_de_modelos(falso, monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY")
    assert await proveedores.listar_modelos_con_origen("groq") == (
        ["openai/gpt-oss-120b"],
        "sugerido",
    )
    falso.modelos("groq", ["vivo-1"])
    proveedores.guardar_clave("groq", "clave_nueva_123456")
    assert await proveedores.listar_modelos_con_origen("groq") == (["vivo-1"], "vivo")


# --- la clave no se filtra ----------------------------------------------------------------


async def test_ninguna_clave_aparece_en_repr_logs_ni_excepciones(falso, monkeypatch, caplog):
    caplog.set_level("DEBUG")
    monkeypatch.setenv("GROQ_API_KEY", CENTINELA)
    monkeypatch.setenv("COHERE_API_KEY", CENTINELA + "_cohere")
    # El servidor devuelve la clave dentro del mensaje, como hacen algunos proveedores reales.
    falso.programar(
        "groq",
        error_http(401, "Invalid API key", eco_clave=True),
        error_http(400, "bad", eco_clave=True),
        error_http(500, "boom", eco_clave=True, veces=2),
        ok("normal"),
    )
    falso.programar("cohere", error_http(401, "x", eco_clave=True, veces=3))
    recogido: list[str] = []

    def anotar(obj) -> None:
        recogido.append(repr(obj))
        recogido.append(str(obj))

    for _ in range(3):
        try:
            await juntar(proveedores.stream_chat("groq", "m", MSG, reintentos=0))
        except ErrorProveedor as e:
            anotar(e)
            anotar(e.a_dict())
            recogido.append("".join(traceback.format_exception(e)))
            recogido.append(json.dumps(e.a_dict()))
            assert "***" in e.por_que or "***" in (e.detalle or "")
    anotar(await proveedores.probar("groq"))
    anotar(await proveedores.probar("cohere"))
    try:
        await juntar(proveedores.stream_con_salto([("cohere", "a"), ("groq", "b")], MSG))
    except ErrorProveedor as e:
        anotar(e)
        recogido.append(json.dumps(e.intentos))
    await juntar(proveedores.stream_chat("groq", "m", MSG))
    anotar(proveedores.estado_proveedores())
    anotar(config.cargar_config())
    anotar(config.PROVEEDORES)
    anotar(config._leer_clave("groq"))
    anotar(await proveedores.listar_modelos_con_origen("groq"))
    recogido.append(caplog.text)
    recogido.append(
        (config.home() / "config.json").read_text()
        if (config.home() / "config.json").exists()
        else ""
    )

    for texto in recogido:
        assert CENTINELA not in texto
    assert "clave-falsa" not in caplog.text


async def test_la_clave_no_viaja_en_el_cuerpo_ni_en_la_url(falso, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", CENTINELA)
    await juntar(proveedores.stream_chat("groq", "m", MSG))
    (req,) = falso.peticiones("groq")
    assert CENTINELA not in json.dumps(req["cuerpo"]) and CENTINELA not in req["ruta"]
    assert req["cabeceras"]["authorization"] == f"Bearer {CENTINELA}"
