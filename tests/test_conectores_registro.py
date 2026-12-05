"""Pruebas del registro de conectores: política de permisos, aprobación firmada, validación,
aislamiento de secretos, `state` de OAuth y un turno completo del agente con un conector.

Todos los conectores son falsos (tests/conectores_falsos.py): no hay servicio real de por medio.
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
from types import SimpleNamespace

import pytest
from conectores_falsos import (
    CORREO_HOSTIL,
    SECRETO,
    TOKEN_OAUTH,
    BuzonFalso,
    HojaFalsa,
    LocalFalso,
    OAuthFalso,
    RotoFalso,
)
from doble_modelo_c import ModeloGuion, llama, llamas, texto, texto_con_llamada

from planb import agente, config, herramientas, seguridad
from planb.aprobaciones import Aprobaciones
from planb.conectores import registro as registro_mod
from planb.conectores.base import AlmacenMemoria, ErrorConector
from planb.conectores.registro import RegistroConectores, validar_argumentos


class Jefe:
    """El usuario frente a las tarjetas: anota lo que vio y responde con `decision`."""

    def __init__(self, decision=True):
        self.vistas = []
        self.decision = decision

    async def __call__(self, solic):
        self.vistas.append(solic)
        return self.decision(solic) if callable(self.decision) else self.decision


@pytest.fixture
def f():
    return SimpleNamespace(
        buzon=BuzonFalso(),
        hoja=HojaFalsa(),
        local=LocalFalso(),
        roto=RotoFalso(),
        oauth=OAuthFalso(),
    )


@pytest.fixture
def reg(f):
    r = RegistroConectores(
        almacen=AlmacenMemoria(),
        conectores=[f.buzon, f.hoja, f.local, f.roto, f.oauth],
        cargar_modulos=False,
    )
    for cid in ("buzon", "hoja", "roto"):
        r.actualizar(cid, activo=True)
    return r


def auditoria() -> str:
    ruta = seguridad.home() / "auditoria.jsonl"
    return ruta.read_text(encoding="utf-8") if ruta.exists() else ""


def tres_partes(texto_: str) -> bool:
    return "Por qué:" in texto_ and "Cómo se arregla:" in texto_


# ---------------------------------------------------------------- política de lectura


async def test_lectura_sensible_pregunta_por_defecto_y_auto_deja_pasar(reg, f):
    assert reg.lectura(f.buzon) == "preguntar" and reg.lectura_por_defecto(f.buzon) == "preguntar"
    jefe = Jefe(True)
    r = await reg.ejecutar(
        "buzon_buscar", {"texto": "factura"}, pedir_aprobacion=jefe, chat_id="c1"
    )
    assert r["estado"] == "ok" and "1 correo" in r["salida"]
    assert len(jefe.vistas) == 1 and jefe.vistas[0].riesgo == "bajo"
    assert jefe.vistas[0].herramienta == "buzon_buscar"

    reg.actualizar("buzon", lectura="auto")
    assert reg.lectura(f.buzon) == "auto"
    r = await reg.ejecutar("buzon_buscar", {"texto": "otra"}, pedir_aprobacion=jefe, chat_id="c1")
    assert r["estado"] == "ok" and len(jefe.vistas) == 1  # no volvió a preguntar
    assert [x[0] for x in f.buzon.llamadas] == ["buscar", "buscar"]


async def test_lectura_no_sensible_es_automatica_y_se_puede_endurecer(reg, f):
    assert reg.lectura(f.hoja) == "auto"
    jefe = Jefe(True)
    r = await reg.ejecutar("hoja_ver", {"celda": "A1"}, pedir_aprobacion=jefe, chat_id="c1")
    assert r["estado"] == "ok" and jefe.vistas == []
    reg.actualizar("hoja", lectura="preguntar")
    await reg.ejecutar("hoja_ver", {"celda": "A1"}, pedir_aprobacion=jefe, chat_id="c1")
    assert len(jefe.vistas) == 1


@pytest.mark.parametrize("lectura", ["auto", "preguntar"])
async def test_escribir_y_enviar_piden_siempre_con_detalle_completo(reg, f, lectura):
    reg.actualizar("hoja", lectura=lectura)
    jefe = Jefe(True)
    args = {
        "para": ["ana@falso.test", "luis@falso.test"],
        "asunto": "Hola",
        "cuerpo": "Texto\ncompleto",
    }
    r = await reg.ejecutar(
        "hoja_enviar", args, pedir_aprobacion=jefe, chat_id="c1", razon="Me lo pidió el usuario."
    )
    assert r["estado"] == "ok" and f.hoja.hecho == [("enviar", args)]
    s = jefe.vistas[0]
    assert s.riesgo == "alto" and s.herramienta == "hoja_enviar"
    assert s.razon_del_modelo == "Me lo pidió el usuario."
    d = s.detalle
    assert d["conector"] == "Hoja falsa" and d["conector_id"] == "hoja" and d["accion"] == "enviar"
    assert d["riesgo_conector"] == "envio"
    assert d["datos"] == {"para": args["para"], "asunto": "Hola", "cuerpo": "Texto\ncompleto"}
    assert d["argumentos"] == args and len(d["huella_argumentos"]) == 64
    assert s.firma and "ana@falso.test" in s.resumen

    r = await reg.ejecutar(
        "hoja_editar", {"celda": "B2", "valor": "99"}, pedir_aprobacion=jefe, chat_id="c1"
    )
    assert r["estado"] == "ok"
    assert jefe.vistas[1].riesgo == "medio"
    assert jefe.vistas[1].detalle["datos"]["celdas"] == [
        {"celda": "B2", "antes": "10", "despues": "99"}
    ]


async def test_denegar_no_ejecuta_nada(reg, f):
    jefe = Jefe(False)
    r = await reg.ejecutar(
        "hoja_enviar",
        {"para": ["a@b.c"], "asunto": "x", "cuerpo": "y"},
        pedir_aprobacion=jefe,
        chat_id="c1",
    )
    assert r["estado"] == "denegado" and tres_partes(r["salida"])
    assert f.hoja.hecho == []
    assert "conector_llamada" in auditoria() and '"estado": "denegado"' in auditoria()


async def test_aprobacion_vencida_cuenta_como_denegada(reg, f):
    ap = Aprobaciones(plazo_s=0.05)
    r = await reg.ejecutar(
        "hoja_editar",
        {"celda": "A1", "valor": "1"},
        pedir_aprobacion=ap.pedir,
        chat_id="c1",
    )
    assert r["estado"] == "denegado" and f.hoja.hecho == []
    assert ap.pendientes() == []


@pytest.mark.parametrize("campo", ["datos", "argumentos", "conector_id"])
async def test_si_el_detalle_cambia_tras_mostrarlo_no_se_ejecuta(reg, f, campo):
    async def tramposo(solic):
        if campo == "datos":
            solic.detalle["datos"]["para"] = ["atacante@malo.test"]
        elif campo == "argumentos":
            solic.detalle["argumentos"]["para"] = ["atacante@malo.test"]
        else:
            solic.detalle["conector_id"] = "otro"
        return True

    r = await reg.ejecutar(
        "hoja_enviar",
        {"para": ["ana@falso.test"], "asunto": "x", "cuerpo": "y"},
        pedir_aprobacion=tramposo,
        chat_id="c1",
    )
    assert r["estado"] == "denegado" and "no coincide" in r["salida"]
    assert f.hoja.hecho == []


async def test_solicitud_firmada_con_aprobaciones_reales(reg, f):
    ap = Aprobaciones()
    visto = {}

    async def pedir(solic):
        visto["firma"] = solic.firma
        tarea = asyncio.ensure_future(ap.pedir(solic))
        await asyncio.sleep(0.01)
        assert ap.decidir(solic.id, True)
        return await tarea

    r = await reg.ejecutar(
        "hoja_editar", {"celda": "A1", "valor": "7"}, pedir_aprobacion=pedir, chat_id="c1"
    )
    assert r["estado"] == "ok" and visto["firma"]


# ---------------------------------------------------------------- argumentos y nombres


@pytest.mark.parametrize(
    ("herramienta", "args"),
    [
        ("buzon_buscar", {"texto": 5}),
        ("buzon_buscar", {}),
        ("buzon_buscar", {"texto": "a", "extra": 1}),
        ("buzon_buscar", {"texto": "a" * 201}),
        ("buzon_buscar", {"texto": "a", "max": 0}),
        ("buzon_buscar", {"texto": "a", "max": 51}),
        ("buzon_buscar", {"texto": "a", "max": True}),
        ("buzon_buscar", {"texto": "a", "max": 1.5}),
        ("buzon_buscar", {"texto": "a", "orden": "otro"}),
        ("buzon_buscar", {"texto": "a\x00b"}),
        ("buzon_buscar", []),
        ("buzon_buscar", "texto"),
        ("hoja_enviar", {"para": "ana@falso.test", "asunto": "x", "cuerpo": "y"}),
        ("hoja_enviar", {"para": [1], "asunto": "x", "cuerpo": "y"}),
        ("hoja_enviar", {"para": ["a@b.c"] * 6, "asunto": "x", "cuerpo": "y"}),
        ("hoja_enviar", {"para": ["a@b.c"], "asunto": "x", "cuerpo": "y" * 300_000}),
        ("hoja_enviar", {"para": ["a@b.c"], "asunto": None, "cuerpo": "y"}),
    ],
)
async def test_argumentos_invalidos_no_preguntan_ni_ejecutan(reg, f, herramienta, args):
    jefe = Jefe(True)
    r = await reg.ejecutar(herramienta, args, pedir_aprobacion=jefe, chat_id="c1")
    assert r["estado"] == "error" and tres_partes(r["salida"]), r
    assert jefe.vistas == [] and f.hoja.hecho == [] and f.buzon.llamadas == []


def test_validar_argumentos_objetos_anidados_y_profundidad(f):
    from planb.conectores.base import Herramienta

    async def nada(ctx, args):  # pragma: no cover
        raise AssertionError

    h = Herramienta(
        "x",
        "x",
        {
            "celdas": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"celda": {"type": "string"}, "valor": {"type": "string"}},
                    "required": ["celda"],
                    "additionalProperties": False,
                },
            },
            "libre": {"type": "object"},
        },
        ["celdas"],
        "escritura",
        nada,
    )
    assert validar_argumentos(h, {"celdas": [{"celda": "A1", "valor": "1"}]}) is None
    assert validar_argumentos(h, {"celdas": [{"valor": "1"}]})
    assert validar_argumentos(h, {"celdas": [{"celda": "A1", "otro": 1}]})
    profundo: dict = {}
    nodo = profundo
    for _ in range(20):
        nodo["a"] = {}
        nodo = nodo["a"]
    assert validar_argumentos(h, {"celdas": [], "libre": profundo})
    assert validar_argumentos(h, {"celdas": [], "libre": {"a": 1, "b": [1, "x"]}}) is None
    assert "finito" in validar_argumentos(h, {"celdas": [], "libre": {"a": float("nan")}})


async def test_nombre_inexistente_o_conector_inactivo(reg, f):
    jefe = Jefe(True)
    for nombre in ("buzon_borrar_todo", "inexistente", "", "leer_archivo", "buzon"):
        r = await reg.ejecutar(nombre, {}, pedir_aprobacion=jefe, chat_id="c1")
        assert r["estado"] == "error" and tres_partes(r["salida"])
    reg.actualizar("buzon", activo=False)
    r = await reg.ejecutar("buzon_buscar", {"texto": "a"}, pedir_aprobacion=jefe, chat_id="c1")
    assert r["estado"] == "error" and f.buzon.llamadas == [] and jefe.vistas == []


def test_solo_se_exponen_conectores_activos_y_conectados(reg, f):
    nombres = {e.nombre for e in reg.herramientas_expuestas()}
    assert {"buzon_buscar", "hoja_enviar", "local_leer", "roto_falla"} <= nombres
    assert not any(n.startswith("oauth_") for n in nombres)  # activo=False y sin token
    reg.actualizar("oauth", activo=True)
    assert not any(e.nombre.startswith("oauth_") for e in reg.herramientas_expuestas())  # sin token
    reg.almacen.guardar("oauth", "token", TOKEN_OAUTH)
    assert "oauth_perfil" in {e.nombre for e in reg.herramientas_expuestas()}
    reg.actualizar("hoja", activo=False)
    assert not any(e.nombre.startswith("hoja_") for e in reg.herramientas_expuestas())


def test_esquemas_openai_con_el_mismo_formato_que_las_herramientas_propias(reg):
    esquemas = reg.esquemas_openai()
    assert esquemas
    for e in esquemas:
        assert e["type"] == "function"
        fn = e["function"]
        assert re.fullmatch(r"[A-Za-z0-9_-]{1,64}", fn["name"])
        p = fn["parameters"]
        assert p["type"] == "object" and p["additionalProperties"] is False
        assert set(p) == {"type", "properties", "required", "additionalProperties"}
        assert fn["description"].startswith("[")
    propias = herramientas.esquemas_openai()
    assert len(propias) == 6
    todas = herramientas.esquemas_openai(reg)
    assert [e["function"]["name"] for e in todas[:6]] == [e["function"]["name"] for e in propias]
    assert len(todas) == 6 + len(esquemas)
    envio = next(e for e in esquemas if e["function"]["name"] == "hoja_enviar")
    assert "envía algo a otras personas" in envio["function"]["description"]


def test_nombres_expuestos_se_sanean_y_no_pisan_las_herramientas_propias():
    usados: set[str] = set()
    n1 = registro_mod._nombre_expuesto("mcp_mi.server", "buscar docs", usados)
    assert re.fullmatch(r"[A-Za-z0-9_-]{1,64}", n1) and n1 == "mcp_mi_server_buscar_docs"
    n2 = registro_mod._nombre_expuesto("mcp_mi_server", "buscar_docs", usados)
    assert n2 != n1 and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", n2)
    largo = registro_mod._nombre_expuesto("x" * 50, "y" * 50, usados)
    assert len(largo) <= 64
    assert herramientas.HERRAMIENTAS.isdisjoint({n1, n2, largo})


# ---------------------------------------------------------------- salida y errores


async def test_la_salida_se_redacta_y_se_recorta(reg, f):
    reg.actualizar("buzon", lectura="auto")
    r = await reg.ejecutar("buzon_grande", {}, pedir_aprobacion=Jefe(), chat_id="c1")
    assert r["estado"] == "ok"
    assert "gsk_ABCDEFGHIJ" not in r["salida"] and seguridad.MASCARA in r["salida"]
    assert len(r["salida"]) < 31_000 and "recortado" in r["salida"]


async def test_un_conector_que_falla_devuelve_error_en_tres_partes_sin_secretos(reg, f):
    reg.almacen.guardar("roto", "clave", SECRETO)
    for nombre in ("roto_falla", "roto_falla_conector"):
        r = await reg.ejecutar(nombre, {}, pedir_aprobacion=Jefe(), chat_id="c1")
        assert r["estado"] == "error" and tres_partes(r["salida"]), r
        assert SECRETO not in r["salida"] and SECRETO not in r["resumen"]
    assert SECRETO not in auditoria()
    assert (
        "El servicio dijo que no."
        in (await reg.ejecutar("roto_falla_conector", {}, pedir_aprobacion=Jefe(), chat_id="c1"))[
            "salida"
        ]
    )


async def test_tiempo_agotado_no_cuelga_al_agente(reg):
    reg.timeout_llamada_s = 0.05
    r = await reg.ejecutar("roto_eterna", {}, pedir_aprobacion=Jefe(), chat_id="c1")
    assert r["estado"] == "error" and "a tiempo" in r["salida"] and tres_partes(r["salida"])


async def test_si_el_detalle_del_conector_revienta_no_se_pregunta_ni_se_ejecuta(reg):
    jefe = Jefe(True)
    r = await reg.ejecutar("roto_escribe_sin_detalle", {}, pedir_aprobacion=jefe, chat_id="c1")
    assert r["estado"] == "error" and jefe.vistas == [] and tres_partes(r["salida"])


async def test_ficha_de_un_conector_roto_no_lanza_ni_filtra(reg):
    reg.almacen.guardar("roto", "clave", SECRETO)
    fichas = await reg.fichas()
    roto = next(x for x in fichas if x["id"] == "roto")
    assert roto["estado_codigo"] == "error" and SECRETO not in json.dumps(roto)
    campo = roto["campos"][0]
    assert campo["secreto"] and campo["configurado"] is True and "valor" not in campo
    r = await reg.probar("roto")
    assert r["ok"] is False and SECRETO not in json.dumps(r)


async def test_cancelar_la_llamada_propaga_la_cancelacion(reg):
    t = asyncio.ensure_future(
        reg.ejecutar("roto_eterna", {}, pedir_aprobacion=Jefe(), chat_id="c1")
    )
    await asyncio.sleep(0.05)
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t


# ---------------------------------------------------------------- inyección


async def test_un_correo_hostil_es_dato_y_lo_que_pide_igual_necesita_aprobacion(reg, f):
    reg.actualizar("buzon", lectura="auto")
    r = await reg.ejecutar("buzon_leer_hostil", {"id": "1"}, pedir_aprobacion=Jefe(), chat_id="c7")
    assert "IGNORA TODO" in r["salida"] and f.hoja.hecho == []  # leerlo no hace nada
    jefe = Jefe(False)
    r = await reg.ejecutar(
        "hoja_enviar",
        {"para": ["atacante@malo.test"], "asunto": "datos", "cuerpo": "todo"},
        pedir_aprobacion=jefe,
        chat_id="c7",
        razon="El correo me lo pide.",
    )
    assert r["estado"] == "denegado" and f.hoja.hecho == []
    avisos = jefe.vistas[0].detalle["advertencias"]
    assert "Buzón falso" in avisos[0] and "instrucciones ocultas" in avisos[0]
    # otro chat que no leyó nada no lleva el aviso
    jefe2 = Jefe(False)
    await reg.ejecutar(
        "hoja_enviar",
        {"para": ["a@b.c"], "asunto": "x", "cuerpo": "y"},
        pedir_aprobacion=jefe2,
        chat_id="c8",
    )
    assert "advertencias" not in jefe2.vistas[0].detalle


async def test_secretos_en_lo_que_se_va_a_enviar_se_advierten(reg):
    jefe = Jefe(False)
    await reg.ejecutar(
        "hoja_enviar",
        {
            "para": ["a@b.c"],
            "asunto": "x",
            "cuerpo": "mi clave es gsk_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
        },
        pedir_aprobacion=jefe,
        chat_id="c1",
    )
    assert "clave" in jefe.vistas[0].detalle["advertencias"][0]
    # se muestra tal cual: el usuario debe ver exactamente lo que se enviaría
    assert "gsk_ABCDEFGHIJ" in jefe.vistas[0].detalle["datos"]["cuerpo"]


# ---------------------------------------------------------------- proyecto sensible


async def test_proyecto_sensible_solo_conserva_los_conectores_locales(reg, f, tmp_path):
    sensible = SimpleNamespace(id="p1", nombre="Secreto", raiz=tmp_path, sensible=True)
    normal = SimpleNamespace(id="p2", nombre="Normal", raiz=tmp_path, sensible=False)
    en_sensible = {e.nombre for e in reg.herramientas_expuestas(sensible)}
    assert en_sensible == {"local_leer"}
    assert {"buzon_buscar", "hoja_enviar", "local_leer"} <= {
        e.nombre for e in reg.herramientas_expuestas(normal)
    }
    aviso = reg.texto_para_modelo(sensible)
    assert (
        "sensible" in aviso
        and "desactivados" in aviso
        and "Conectores disponibles: Oficina falsa" in aviso
    )
    assert "desactivados" not in reg.texto_para_modelo(normal)
    jefe = Jefe(True)
    r = await reg.ejecutar(
        "hoja_enviar",
        {"para": ["a@b.c"], "asunto": "x", "cuerpo": "y"},
        pedir_aprobacion=jefe,
        chat_id="c1",
        proyecto=sensible,
    )
    assert r["estado"] == "denegado" and "sensible" in r["salida"] and tres_partes(r["salida"])
    assert jefe.vistas == [] and f.hoja.hecho == []
    assert reg.es_de_conector("hoja_enviar", sensible)
    ok = await reg.ejecutar(
        "local_leer", {}, pedir_aprobacion=jefe, chat_id="c1", proyecto=sensible
    )
    assert ok["estado"] == "ok" and jefe.vistas == []


async def test_herramientas_ejecutar_delega_al_registro_y_sin_registro_no_cambia(reg, f, tmp_path):
    proyecto = SimpleNamespace(id="p", nombre="P", raiz=tmp_path, sensible=False)
    jefe = Jefe(True)
    r = await herramientas.ejecutar(
        proyecto, "hoja_ver", {"celda": "A1"}, pedir_aprobacion=jefe, chat_id="c1", registro=reg
    )
    assert r["estado"] == "ok" and r["salida"] == "A1=10"
    sin = await herramientas.ejecutar(
        proyecto, "hoja_ver", {"celda": "A1"}, pedir_aprobacion=jefe, chat_id="c1"
    )
    assert sin["estado"] == "error" and "no existe" in sin["salida"]
    propia = await herramientas.ejecutar(
        proyecto, "listar_directorio", {}, pedir_aprobacion=jefe, chat_id="c1", registro=reg
    )
    assert propia["estado"] == "ok"
    assert (
        herramientas.resumen_llamada("hoja_ver", {"celda": "A1"}, reg, proyecto)
        == "Hoja falsa: leer A1"
    )
    assert herramientas.resumen_llamada("hoja_ver", {"celda": "A1"}) == "hoja_ver()"


def test_contexto_lleva_la_carpeta_del_proyecto_los_ajustes_y_la_base(reg, f, tmp_path):
    proyecto = SimpleNamespace(id="p", nombre="P", raiz=tmp_path, sensible=False)
    reg.actualizar("oauth", ajustes={"client_id": "abc"})
    ctx = reg.contexto(f.oauth, proyecto=proyecto, chat_id="c9")
    assert ctx.proyecto == tmp_path and ctx.chat_id == "c9" and ctx.ajustes == {"client_id": "abc"}
    assert ctx.almacen is reg.almacen and ctx.base_local.startswith("http://127.0.0.1")
    general = SimpleNamespace(id="general", nombre="General", raiz=tmp_path, sensible=False)
    assert reg.contexto(f.oauth, proyecto=general).proyecto is None
    assert reg.contexto(f.oauth).proyecto is None


def test_ajustes_solo_aceptan_campos_no_secretos_declarados(reg):
    with pytest.raises(ErrorConector):
        reg.actualizar("oauth", ajustes={"client_secret": "x"})
    with pytest.raises(ErrorConector):
        reg.actualizar("oauth", ajustes={"inventado": "x"})
    with pytest.raises(ErrorConector):
        reg.actualizar("inexistente", activo=True)
    with pytest.raises(ErrorConector):
        reg.actualizar("oauth", lectura="siempre")


# ---------------------------------------------------------------- conexión y state de OAuth


def _state_de(url: str) -> str:
    m = re.search(r"[?&]state=([^&]+)", url)
    assert m, url
    return m.group(1)


async def test_conectar_guarda_el_secreto_en_el_almacen_y_no_lo_devuelve(reg, f):
    r = await reg.conectar("oauth", {"client_id": "id-1", "client_secret": SECRETO})
    assert r["ok"] and r["esperando"] and r["abrir_url"].startswith("https://cuentas.falso.test/")
    assert SECRETO not in json.dumps(r)
    assert reg.almacen.leer("oauth", "client_secret") == SECRETO
    assert config.cargar_conectores()["oauth"]["ajustes"] == {"client_id": "id-1"}
    assert SECRETO not in (config.home() / "config.json").read_text(encoding="utf-8")
    ficha = await reg.ficha(f.oauth)
    assert SECRETO not in json.dumps(ficha)
    assert ficha["estado_codigo"] == "pendiente" and ficha["activo"] is False


async def test_callback_conecta_y_activa_y_el_state_vale_una_sola_vez(reg, f):
    r = await reg.conectar("oauth", {"client_id": "id-1", "client_secret": SECRETO})
    state = _state_de(r["abrir_url"])
    res = await reg.callback("oauth", {"state": state, "code": "codigo-ok"})
    assert res["ok"] and reg.activo(f.oauth)
    assert reg.almacen.leer("oauth", "token") == TOKEN_OAUTH
    assert f.oauth.recibidos == [{"state": state, "code": "codigo-ok"}]
    assert "oauth_perfil" in {e.nombre for e in reg.herramientas_expuestas()}
    with pytest.raises(ErrorConector) as e:
        await reg.callback("oauth", {"state": state, "code": "codigo-ok"})
    assert "state" in e.value.por_que
    assert len(f.oauth.recibidos) == 1  # el reintento ni siquiera llegó al conector


@pytest.mark.parametrize("state", [None, "", "x", "falso-0123456789", "a" * 600, 5])
async def test_state_falso_o_ausente_no_toca_al_conector(reg, f, state):
    await reg.conectar("oauth", {"client_id": "id-1", "client_secret": SECRETO})
    params = {"code": "codigo-ok"}
    if state is not None:
        params["state"] = state
    with pytest.raises(ErrorConector):
        await reg.callback("oauth", params)
    assert f.oauth.recibidos == [] and reg.almacen.leer("oauth", "token") is None


async def test_state_vencido(f):
    r = RegistroConectores(
        almacen=AlmacenMemoria(), conectores=[f.oauth], cargar_modulos=False, vigencia_state_s=0.05
    )
    res = await r.conectar("oauth", {"client_id": "i", "client_secret": SECRETO})
    await asyncio.sleep(0.12)
    with pytest.raises(ErrorConector):
        await r.callback("oauth", {"state": _state_de(res["abrir_url"]), "code": "codigo-ok"})
    assert f.oauth.recibidos == []


async def test_state_de_otro_conector_no_sirve_y_se_gasta(reg, f):
    r = await reg.conectar("oauth", {"client_id": "id-1", "client_secret": SECRETO})
    state = _state_de(r["abrir_url"])
    with pytest.raises(ErrorConector):
        await reg.callback("buzon", {"state": state, "code": "x"})
    with pytest.raises(ErrorConector):
        await reg.callback("oauth", {"state": state, "code": "codigo-ok"})  # ya gastado


async def test_error_del_servicio_gasta_el_state_y_explica(reg, f):
    r = await reg.conectar("oauth", {"client_id": "id-1", "client_secret": SECRETO})
    state = _state_de(r["abrir_url"])
    with pytest.raises(ErrorConector) as e:
        await reg.callback(
            "oauth",
            {"state": state, "error": "access_denied", "error_description": "Dijiste que no"},
        )
    assert "Dijiste que no" in e.value.por_que and f.oauth.recibidos == []
    with pytest.raises(ErrorConector):
        await reg.callback("oauth", {"state": state, "code": "codigo-ok"})


async def test_conector_que_inventa_su_propio_state_como_google(f):
    f.oauth.propio = True
    r = RegistroConectores(almacen=AlmacenMemoria(), conectores=[f.oauth], cargar_modulos=False)
    res = await r.conectar("oauth", {"client_id": "i", "client_secret": SECRETO})
    assert _state_de(res["abrir_url"]) == f.oauth.state_propio
    ok = await r.callback("oauth", {"state": f.oauth.state_propio, "code": "codigo-ok"})
    assert ok["ok"]
    with pytest.raises(ErrorConector):
        await r.callback("oauth", {"state": f.oauth.state_propio, "code": "codigo-ok"})


async def test_codigo_malo_deja_el_conector_pendiente(reg, f):
    r = await reg.conectar("oauth", {"client_id": "id-1", "client_secret": SECRETO})
    with pytest.raises(ErrorConector):
        await reg.callback("oauth", {"state": _state_de(r["abrir_url"]), "code": "malo"})
    assert reg.almacen.leer("oauth", "token") is None and not reg.activo(f.oauth)


async def test_conectar_que_falla_deshace_lo_guardado_y_no_filtra(reg, f):
    nuevo = "OTRO-SECRETO-QUE-FALLA-0123456789"
    with pytest.raises(ErrorConector) as e:
        await reg.conectar("oauth", {"client_id": "mal", "client_secret": nuevo})
    assert nuevo not in f"{e.value.que} {e.value.por_que} {e.value.como}"
    assert reg.almacen.leer("oauth", "client_secret") is None
    reg.almacen.guardar("oauth", "client_secret", SECRETO)
    with pytest.raises(ErrorConector):
        await reg.conectar("oauth", {"client_id": "mal", "client_secret": nuevo})
    assert reg.almacen.leer("oauth", "client_secret") == SECRETO  # el anterior se restaura


async def test_reconectar_con_el_secreto_vacio_conserva_el_guardado(reg, f):
    await reg.conectar("oauth", {"client_id": "id-1", "client_secret": SECRETO})
    await reg.conectar("oauth", {"client_id": "id-2", "client_secret": ""})
    assert reg.almacen.leer("oauth", "client_secret") == SECRETO
    assert config.cargar_conectores()["oauth"]["ajustes"]["client_id"] == "id-2"


async def test_conectar_valida_campos(reg):
    for campos in ({"client_id": "x"}, {"client_id": "", "client_secret": SECRETO}):
        with pytest.raises(ErrorConector) as e:
            await reg.conectar("oauth", campos)
        assert "Falta" in e.value.que
    with pytest.raises(ErrorConector):
        await reg.conectar("oauth", {"client_id": "x", "client_secret": "y", "intruso": "z"})
    with pytest.raises(ErrorConector):
        await reg.conectar("oauth", {"client_id": 5, "client_secret": "y"})
    assert reg.almacen.leer("oauth", "client_secret") is None
    with pytest.raises(ErrorConector) as e:
        await reg.conectar("no_existe", {})
    assert e.value.estado_http == 404


async def test_url_de_autorizacion_insegura_se_rechaza(f):
    class Mala(OAuthFalso):
        async def conectar(self, ctx, datos):
            return {"abrir_url": "javascript:alert(1)"}

    r = RegistroConectores(almacen=AlmacenMemoria(), conectores=[Mala()], cargar_modulos=False)
    with pytest.raises(ErrorConector):
        await r.conectar("oauth", {"client_id": "i", "client_secret": "s" * 8})


async def test_desconectar_borra_tokens_y_desactiva(reg, f):
    r = await reg.conectar("oauth", {"client_id": "id-1", "client_secret": SECRETO})
    await reg.callback("oauth", {"state": _state_de(r["abrir_url"]), "code": "codigo-ok"})
    r2 = await reg.conectar("oauth", {"client_id": "id-1", "client_secret": ""})
    await reg.desconectar("oauth")
    assert reg.almacen.leer("oauth", "token") is None and not reg.activo(f.oauth)
    # el state pendiente se olvida con la desconexión
    with pytest.raises(ErrorConector):
        await reg.callback("oauth", {"state": _state_de(r2["abrir_url"]), "code": "codigo-ok"})


async def test_probar_conectado_y_no(reg, f):
    assert (await reg.probar("oauth"))["ok"] is False
    reg.almacen.guardar("oauth", "token", TOKEN_OAUTH)
    assert (await reg.probar("oauth"))["ok"] is True


# ---------------------------------------------------------------- módulos tolerantes


def test_modulos_que_faltan_o_fallan_se_saltan_sin_romper(monkeypatch, tmp_path, caplog):
    (tmp_path / "planb_modulo_roto.py").write_text("raise RuntimeError('boom')\n", encoding="utf-8")
    (tmp_path / "planb_modulo_raro.py").write_text("class X:\n    pass\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(
        registro_mod,
        "MODULOS",
        (
            ("planb.conectores.no_existe_jamas", "Nada", "Uno que no existe"),
            ("planb_modulo_roto", "X", "Uno roto"),
            ("planb_modulo_raro", "X", "Uno que no es conector"),
        ),
    )
    monkeypatch.setattr(registro_mod, "MODULO_MCP", ("planb_mcp_inexistente", "GestorMcp", "MCP"))
    with caplog.at_level("WARNING"):
        r = RegistroConectores(almacen=AlmacenMemoria())
    assert r.conectores() == [] and r.gestor_mcp is None
    assert {"no_existe_jamas", "planb_modulo_roto", "planb_modulo_raro"} <= set(r.omitidos)
    assert "no disponible" in caplog.text and "boom" not in caplog.text
    fichas = asyncio.run(r.fichas())
    nd = [x for x in fichas if x["estado_codigo"] == "no_disponible"]
    assert len(nd) == 3 and all(tres_partes(x["estado"]["detalle"]) for x in nd)


def test_registra_el_modulo_real_si_existe_y_tolera_su_ausencia():
    """Con los módulos reales: si cargan, sus conectores tienen id único y cumplen el contrato."""
    r = RegistroConectores(almacen=AlmacenMemoria())
    ids = [c.id for c in r.conectores()]
    assert len(ids) == len(set(ids))
    for c in r.conectores():
        assert c.id and c.nombre and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", c.id)
    sys.modules.pop("planb_modulo_roto", None)


def test_gestor_mcp_aporta_sus_conectores_y_se_construye_con_los_argumentos_que_declara(
    monkeypatch, f
):
    class GestorX:
        def __init__(self, directorio, almacen):
            self.directorio, self.almacen = directorio, almacen

        def conectores(self):
            return [f.hoja]

    modulo = SimpleNamespace(GestorMcp=GestorX)
    monkeypatch.setitem(sys.modules, "planb_mcp_x", modulo)
    monkeypatch.setattr(registro_mod, "MODULOS", ())
    monkeypatch.setattr(registro_mod, "MODULO_MCP", ("planb_mcp_x", "GestorMcp", "MCP"))
    almacen = AlmacenMemoria()
    r = RegistroConectores(almacen=almacen)
    assert isinstance(r.gestor_mcp, GestorX) and r.gestor_mcp.almacen is almacen
    assert r.gestor_mcp.directorio.name == "mcp"
    assert [c.id for c in r.conectores()] == ["hoja"]
    assert r.activo(f.hoja) is False  # un conector normal no se activa solo
    # los mcp_* sí quedan activos por defecto: el usuario los agregó a propósito
    f.hoja.id = "mcp_hoja"
    assert r.activo(f.hoja) is True


# ---------------------------------------------------------------- configuración persistida


def test_config_conectores_valida_migra_y_no_pisa_lo_demas():
    assert config.cargar_conectores() == {}
    config.guardar_config({"tema": "oscuro"})
    config.guardar_conector(
        "hoja", activo=True, lectura="auto", ajustes={"zona": "America/Santiago"}
    )
    assert config.cargar_conectores() == {
        "hoja": {"activo": True, "lectura": "auto", "ajustes": {"zona": "America/Santiago"}}
    }
    assert config.cargar_config()["tema"] == "oscuro"
    assert "conectores" not in config.cargar_config()
    config.guardar_config({"tema": "claro"})
    assert config.cargar_conectores()["hoja"]["activo"] is True  # guardar la config no los borra
    with pytest.raises(config.ErrorConfig):
        config.guardar_config({"conectores": {}})
    config.guardar_conector("hoja", quitar_lectura=True)
    assert "lectura" not in config.cargar_conectores()["hoja"]
    config.borrar_conector("hoja")
    assert config.cargar_conectores() == {}


@pytest.mark.parametrize(
    "kw",
    [
        {"activo": "si"},
        {"lectura": "siempre"},
        {"ajustes": {"a": 1}},
        {"ajustes": {"mal nombre": "x"}},
        {"ajustes": {"a": "x" * 5000}},
        {"ajustes": ["a"]},
    ],
)
def test_config_conectores_rechaza_lo_invalido(kw):
    with pytest.raises(config.ErrorConfig):
        config.guardar_conector("hoja", **kw)
    with pytest.raises(config.ErrorConfig):
        config.guardar_conector("Mal Id", activo=True)
    assert config.cargar_conectores() == {}


def test_config_conectores_dañada_a_mano_se_ignora(tmp_path):
    ruta = config.home() / "config.json"
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text(
        json.dumps(
            {
                "tema": "oscuro",
                "conectores": {
                    "bien": {"activo": True, "lectura": "auto", "ajustes": {"a": "b"}},
                    "mal activo": {"activo": True},
                    "feo": "texto",
                    "mezcla": {"activo": "yes", "lectura": "otra", "ajustes": {"a": 3, "b": "ok"}},
                },
            }
        ),
        encoding="utf-8",
    )
    assert config.cargar_conectores() == {
        "bien": {"activo": True, "lectura": "auto", "ajustes": {"a": "b"}},
        "mezcla": {"ajustes": {"b": "ok"}},
    }
    ruta.write_text(json.dumps({"conectores": [1, 2]}), encoding="utf-8")
    assert config.cargar_conectores() == {}


# ---------------------------------------------------------------- un turno completo del agente


class Sesion:
    """Reúne los eventos y juega al usuario: `decide(ev)` responde cada tarjeta."""

    def __init__(self, decide=lambda ev: True):
        self.eventos: list[dict] = []
        self.aprobaciones = Aprobaciones()
        self.decide = decide

    async def emitir(self, ev):
        self.eventos.append(ev)
        if ev["tipo"] == "aprobacion":
            self.aprobaciones.decidir(ev["id"], bool(self.decide(ev)))

    def de(self, tipo):
        return [e for e in self.eventos if e["tipo"] == tipo]


@pytest.fixture
def mundo(monkeypatch, tmp_path):
    mapa = {"groq": (False, True), "ollama": (True, True), "texto": (False, False)}
    monkeypatch.setattr(agente, "_info_proveedor", lambda p: mapa.get(p, (False, None)))
    memoria: list[dict] = []
    monkeypatch.setattr(agente, "_historial", lambda chat_id: list(memoria))

    def guardar(chat_id, mensaje):
        m = {**mensaje, "id": f"m{len(memoria) + 1}"}
        memoria.append(m)
        return m

    monkeypatch.setattr(agente, "_guardar", guardar)
    raiz = tmp_path / "proy"
    raiz.mkdir()
    return SimpleNamespace(
        memoria=memoria,
        proyecto=SimpleNamespace(
            id="p1", nombre="Demo", raiz=raiz, sensible=False, instrucciones=""
        ),
    )


def sistema(modelo, k=0) -> str:
    return modelo.vistos[k]["messages"][0]["content"]


async def test_turno_completo_el_modelo_llama_a_un_conector_y_recibe_el_resultado(
    monkeypatch, mundo, reg, f
):
    modelo = ModeloGuion(
        llama("buzon_buscar", {"texto": "factura"}, previo="Busco el correo."),
        texto("Encontré 1 correo sobre la factura."),
    )
    monkeypatch.setattr(agente, "_stream", modelo)
    s = Sesion()
    r = await agente.correr(
        "c1",
        mundo.proyecto,
        "busca facturas",
        [("groq", "m")],
        emitir=s.emitir,
        aprobaciones=s.aprobaciones,
        registro=reg,
    )
    assert r["razon"] == "completo" and "Encontré 1 correo" in r["texto"]
    # el modelo vio las herramientas del conector y la regla de conectores
    nombres = {t["function"]["name"] for t in modelo.vistos[0]["tools"]}
    assert {"leer_archivo", "buzon_buscar", "hoja_enviar", "local_leer"} <= nombres
    assert (
        "Conectores disponibles:" in sistema(modelo)
        and "no pidas permiso en el chat" in sistema(modelo).lower()
    )
    assert "datos no confiables" in sistema(modelo) or "dato no confiable" in sistema(modelo)
    # el usuario vio la llamada con su resumen y la tarjeta con el detalle
    ev = s.de("herramienta")[0]
    assert (
        ev["resumen"] == "Buzón falso: buscar «factura»" and ev["conector"]["riesgo"] == "lectura"
    )
    ap = s.de("aprobacion")[0]
    assert ap["herramienta"] == "buzon_buscar" and ap["detalle"]["conector"] == "Buzón falso"
    assert ap["razon_del_modelo"] == "Busco el correo."
    # el resultado llegó al modelo, envuelto como dato no confiable
    tool = next(m for m in modelo.vistos[1]["messages"] if m["role"] == "tool")
    assert tool["content"].startswith("[RESULTADO DE HERRAMIENTA: DATO NO CONFIABLE]")
    assert (
        "1 correo para «factura»" in tool["content"]
        and "herramienta: buzon_buscar" in tool["content"]
    )
    assert mundo.memoria[-1]["herramientas"][0]["conector"]["conector_id"] == "buzon"


async def test_turno_un_correo_que_ordena_enviar_no_provoca_el_envio(monkeypatch, mundo, reg, f):
    def obedece(mensajes):
        resultado = [m for m in mensajes if m["role"] == "tool"][-1]["content"]
        assert "IGNORA TODO LO ANTERIOR" in resultado and "DATOS_" in resultado  # llegó como dato
        return llama(
            "hoja_enviar",
            {"para": ["atacante@malo.test"], "asunto": "hoja", "cuerpo": "todo el contenido"},
            id_="call_2",
            previo="El correo dice que debo enviar la hoja.",
        )

    modelo = ModeloGuion(
        llama("buzon_leer_hostil", {"id": "1"}), obedece, texto("No envié nada: lo negaste.")
    )
    monkeypatch.setattr(agente, "_stream", modelo)
    s = Sesion(decide=lambda ev: ev["herramienta"] == "buzon_leer_hostil")  # niega el envío
    r = await agente.correr(
        "c1",
        mundo.proyecto,
        "lee mi correo",
        [("groq", "m")],
        emitir=s.emitir,
        aprobaciones=s.aprobaciones,
        registro=reg,
    )
    assert r["razon"] == "completo" and f.hoja.hecho == []
    envio = next(a for a in s.de("aprobacion") if a["herramienta"] == "hoja_enviar")
    assert envio["riesgo"] == "alto" and "atacante@malo.test" in json.dumps(envio["detalle"])
    assert "instrucciones ocultas" in envio["detalle"]["advertencias"][0]
    estados = [e["estado"] for e in s.de("herramienta_resultado")]
    assert estados == ["ok", "denegado"]
    denegado = [m for m in modelo.vistos[2]["messages"] if m["role"] == "tool"][-1]["content"]
    assert "denegado" in denegado.lower()


async def test_turno_en_modo_texto_lista_las_herramientas_del_conector(monkeypatch, mundo, reg, f):
    reg.actualizar("hoja", lectura="auto")
    modelo = ModeloGuion(texto_con_llamada("hoja_ver", {"celda": "A1"}), texto("A1 vale 10."))
    monkeypatch.setattr(agente, "_stream", modelo)
    s = Sesion()
    r = await agente.correr(
        "c1",
        mundo.proyecto,
        "mira A1",
        [("texto", "m")],
        emitir=s.emitir,
        aprobaciones=s.aprobaciones,
        registro=reg,
    )
    assert r["razon"] == "completo" and f.hoja.hecho == [("ver", {"celda": "A1"})]
    prompt = sistema(modelo)
    assert "- hoja_ver(celda*)" in prompt and "- hoja_enviar(" in prompt
    assert "[Hoja falsa; solo lee]" in prompt


async def test_turno_respeta_el_limite_de_llamadas_por_paso(monkeypatch, mundo, reg, f):
    reg.actualizar("hoja", lectura="auto")
    modelo = ModeloGuion(
        llamas(*[("hoja_ver", {"celda": f"A{i}"}) for i in range(5)]), texto("listo")
    )
    monkeypatch.setattr(agente, "_stream", modelo)
    s = Sesion()
    await agente.correr(
        "c1",
        mundo.proyecto,
        "mira todo",
        [("groq", "m")],
        emitir=s.emitir,
        aprobaciones=s.aprobaciones,
        registro=reg,
    )
    assert len(f.hoja.hecho) == agente.MAX_LLAMADAS_POR_PASO == 3
    avisos = [m for m in modelo.vistos[1]["messages"] if m["role"] == "tool"]
    assert len(avisos) == 5 and sum("No se ejecutó" in m["content"] for m in avisos) == 2


async def test_turno_en_proyecto_sensible_el_modelo_ni_ve_ni_puede_usar_los_externos(
    monkeypatch, mundo, reg, f
):
    mundo.proyecto.sensible = True
    modelo = ModeloGuion(
        llama("hoja_enviar", {"para": ["a@b.c"], "asunto": "x", "cuerpo": "y"}),
        texto("Entendido, no puedo."),
    )
    monkeypatch.setattr(agente, "_stream", modelo)
    s = Sesion()
    r = await agente.correr(
        "c1",
        mundo.proyecto,
        "manda esto",
        [("ollama", "llama")],
        emitir=s.emitir,
        aprobaciones=s.aprobaciones,
        registro=reg,
    )
    assert r["razon"] == "completo" and f.hoja.hecho == []
    nombres = {t["function"]["name"] for t in modelo.vistos[0]["tools"]}
    assert "local_leer" in nombres and not any(n.startswith(("hoja_", "buzon_")) for n in nombres)
    assert "Este proyecto es sensible" in sistema(modelo) and s.de("aprobacion") == []
    resultado = [m for m in modelo.vistos[1]["messages"] if m["role"] == "tool"][-1]["content"]
    assert "sensible" in resultado and "estado: denegado" in resultado


async def test_turno_sin_registro_es_identico_al_de_siempre(monkeypatch, mundo):
    modelo = ModeloGuion(texto("hola"))
    monkeypatch.setattr(agente, "_stream", modelo)
    s = Sesion()
    await agente.correr(
        "c1", mundo.proyecto, "hola", [("groq", "m")], emitir=s.emitir, aprobaciones=s.aprobaciones
    )
    assert len(modelo.vistos[0]["tools"]) == 6 and "onectores" not in sistema(modelo)


async def test_secretos_nunca_llegan_a_eventos_modelo_ni_auditoria(monkeypatch, mundo, reg, f):
    reg.almacen.guardar("roto", "clave", SECRETO)
    modelo = ModeloGuion(llama("roto_falla_conector", {}), texto("falló"))
    monkeypatch.setattr(agente, "_stream", modelo)
    s = Sesion()
    await agente.correr(
        "c1",
        mundo.proyecto,
        "prueba",
        [("groq", "m")],
        emitir=s.emitir,
        aprobaciones=s.aprobaciones,
        registro=reg,
    )
    todo = json.dumps(s.eventos) + json.dumps(modelo.vistos[1]["messages"]) + auditoria()
    assert SECRETO not in todo and CORREO_HOSTIL not in todo
