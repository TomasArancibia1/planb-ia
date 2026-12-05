"""Pruebas HTTP de los conectores: Plan B de verdad (middleware, cookie, CSRF, Origin) con
conectores falsos. Cubre las rutas /api/conectores, la redirección OAuth sin cookie, las rutas
MCP y un turno de agente completo por HTTP.
"""

from __future__ import annotations

import json
import re
import time

import httpx
import pytest
from conectores_falsos import (
    SECRETO,
    TOKEN_OAUTH,
    BuzonFalso,
    GestorMcpFalso,
    HojaFalsa,
    LocalFalso,
    OAuthFalso,
    RotoFalso,
)
from proveedor_falso import llamadas, ok
from servidor_real import PlanBReal
from test_servidor import (
    Conversacion,
    crear_chat,
    crear_proyecto,
    esperar_aprobacion,
    esperar_hasta,
    tipos,
)

from planb import config
from planb.conectores import registro as registro_mod


@pytest.fixture
def fake():
    from types import SimpleNamespace

    return SimpleNamespace(
        buzon=BuzonFalso(),
        hoja=HojaFalsa(),
        local=LocalFalso(),
        roto=RotoFalso(),
        oauth=OAuthFalso(),
    )


@pytest.fixture
def pc(falso, monkeypatch, fake):
    """Plan B real con los conectores falsos y sin los módulos reales (prueba hermética)."""
    monkeypatch.setattr(registro_mod, "MODULOS", ())
    monkeypatch.setattr(
        registro_mod, "MODULO_MCP", ("planb.conectores._sin_mcp_en_pruebas", "GestorMcp", "MCP")
    )
    p = PlanBReal().iniciar()
    for x in (fake.buzon, fake.hoja, fake.local, fake.roto, fake.oauth):
        p.estado.registro.registrar(x)
    p.estado.registro.actualizar("buzon", activo=True)
    p.estado.registro.actualizar("hoja", activo=True)
    yield p
    p.detener()


@pytest.fixture
def cc(pc):
    cl = pc.cliente()
    yield cl
    cl.close()


def por_id(cc, cid):
    r = cc.get("/api/conectores")
    assert r.status_code == 200, r.text
    return next(x for x in r.json() if x["id"] == cid)


def state_de(url: str) -> str:
    return re.search(r"[?&]state=([^&]+)", url).group(1)


def conectar_oauth(cc, secreto=SECRETO) -> str:
    r = cc.post(
        "/api/conectores/oauth/conectar",
        json={"campos": {"client_id": "id-1", "client_secret": secreto}},
    )
    assert r.status_code == 200, r.text
    return r.json()["abrir_url"]


def sin_sesion(pc) -> httpx.Client:
    return pc.cliente(sesion=False)


# ---------------------------------------------------------------- la lista


def test_lista_de_conectores_con_su_forma_y_sin_secretos(cc, pc):
    abrir = conectar_oauth(cc)
    r = cc.get("/api/conectores")
    assert r.status_code == 200
    lista = r.json()
    assert {x["id"] for x in lista} == {"buzon", "hoja", "local", "roto", "oauth"}
    buzon = next(x for x in lista if x["id"] == "buzon")
    assert set(buzon) >= {
        "id", "nombre", "descripcion", "campos", "estado", "estado_codigo", "activo",
        "lectura", "lectura_por_defecto", "local", "herramientas", "tipo",
    }  # fmt: skip
    assert buzon["lectura"] == "preguntar" and buzon["activo"] is True and buzon["local"] is False
    assert buzon["estado"]["conectado"] is True and buzon["estado"]["cuenta"] == "yo@falso.test"
    assert {(h["nombre"], h["riesgo"]) for h in buzon["herramientas"]} == {
        ("buscar", "lectura"),
        ("leer_hostil", "lectura"),
        ("grande", "lectura"),
    }
    hoja = next(x for x in lista if x["id"] == "hoja")
    assert {h["riesgo"] for h in hoja["herramientas"]} == {"lectura", "escritura", "envio"}
    local = next(x for x in lista if x["id"] == "local")
    assert local["local"] is True and local["estado_codigo"] == "local" and local["activo"] is True
    oauth = next(x for x in lista if x["id"] == "oauth")
    campos = {c["nombre"]: c for c in oauth["campos"]}
    assert (
        campos["client_secret"]["secreto"] is True
        and campos["client_secret"]["configurado"] is True
    )
    assert "valor" not in campos["client_secret"] and campos["client_id"]["valor"] == "id-1"
    assert oauth["estado_codigo"] == "pendiente" and oauth["activo"] is False
    assert SECRETO not in r.text and abrir.startswith("https://")
    roto = next(x for x in lista if x["id"] == "roto")
    assert roto["estado_codigo"] == "error" and SECRETO not in json.dumps(roto)


def test_las_rutas_exigen_sesion_csrf_y_origen(pc, cc):
    anonimo = sin_sesion(pc)
    for metodo, ruta in [
        ("GET", "/api/conectores"),
        ("PUT", "/api/conectores/buzon"),
        ("POST", "/api/conectores/buzon/conectar"),
        ("POST", "/api/conectores/buzon/desconectar"),
        ("POST", "/api/conectores/buzon/probar"),
        ("GET", "/api/mcp/servidores"),
        ("POST", "/api/mcp/servidores"),
        ("DELETE", "/api/mcp/servidores/x"),
        ("POST", "/api/mcp/servidores/x/probar"),
    ]:
        r = anonimo.request(
            metodo, ruta, json={} if metodo != "GET" else None, headers={"Origin": pc.base}
        )
        assert r.status_code == 401, (metodo, ruta, r.status_code)
    # con cookie pero sin la cabecera CSRF
    sin_csrf = pc.cliente()
    del sin_csrf.headers["X-Planb-CSRF"]
    for metodo, ruta in [
        ("PUT", "/api/conectores/buzon"),
        ("POST", "/api/conectores/buzon/conectar"),
        ("POST", "/api/conectores/buzon/desconectar"),
        ("POST", "/api/mcp/servidores"),
        ("DELETE", "/api/mcp/servidores/x"),
    ]:
        assert sin_csrf.request(metodo, ruta, json={}).status_code == 403, (metodo, ruta)
    # con un Origin ajeno
    cc.headers["Origin"] = "https://malo.test"
    assert cc.put("/api/conectores/buzon", json={"activo": False}).status_code == 403
    assert cc.get("/api/conectores").status_code == 403
    cc.headers["Origin"] = pc.base
    assert por_id(cc, "buzon")["activo"] is True  # nada cambió
    sin_csrf.close()
    anonimo.close()


# ---------------------------------------------------------------- activar y ajustar


def test_put_activa_cambia_la_politica_y_guarda_ajustes(cc):
    r = cc.put("/api/conectores/buzon", json={"lectura": "auto"})
    assert r.status_code == 200 and r.json()["lectura"] == "auto"
    assert cc.put("/api/conectores/buzon", json={"activo": False}).json()["activo"] is False
    r = cc.put("/api/conectores/oauth", json={"ajustes": {"client_id": "otro"}})
    assert r.status_code == 200
    assert next(c for c in r.json()["campos"] if c["nombre"] == "client_id")["valor"] == "otro"
    assert config.cargar_conectores()["oauth"]["ajustes"] == {"client_id": "otro"}
    assert config.cargar_conectores()["buzon"] == {
        "activo": False,
        "lectura": "auto",
        "ajustes": {},
    }


@pytest.mark.parametrize(
    ("cuerpo", "estado"),
    [
        ({"lectura": "siempre"}, 400),
        ({"activo": "si"}, 400),
        ({"ajustes": ["a"]}, 400),
        ({"ajustes": {"client_secret": "x"}}, 400),  # un secreto no entra por los ajustes
        ({"ajustes": {"inventado": "x"}}, 400),
        ({"ajustes": {"client_id": 5}}, 400),
        ({"secreto": "x"}, 400),
        ({"id": "otro"}, 400),
    ],
)
def test_put_rechaza_lo_invalido_en_tres_partes(cc, cuerpo, estado):
    r = cc.put("/api/conectores/oauth", json=cuerpo)
    assert r.status_code == estado, r.text
    e = r.json()["error"]
    assert e["que"] and e["por_que"] and e["como"]


def test_conector_inexistente_da_404_en_tres_partes(cc):
    for r in (
        cc.put("/api/conectores/nada", json={"activo": True}),
        cc.post("/api/conectores/nada/conectar", json={"campos": {}}),
        cc.post("/api/conectores/nada/desconectar"),
        cc.post("/api/conectores/nada/probar"),
    ):
        assert r.status_code == 404 and r.json()["error"]["como"], r.text


def test_guardar_la_configuracion_de_ajustes_no_pisa_los_conectores(cc):
    cc.put("/api/conectores/buzon", json={"lectura": "auto"})
    cfg = cc.get("/api/config").json()
    assert "conectores" not in cfg
    assert cc.put("/api/config", json=cfg).status_code == 200
    assert por_id(cc, "buzon")["lectura"] == "auto"
    assert cc.put("/api/config", json={**cfg, "conectores": {}}).status_code == 400


# ---------------------------------------------------------------- conectar y el callback OAuth


def test_conectar_oauth_de_punta_a_punta_con_el_callback_sin_cookie(pc, cc):
    url = conectar_oauth(cc)
    state = state_de(url)
    assert url.startswith("https://cuentas.falso.test/auth?client_id=id-1&state=")
    anonimo = sin_sesion(pc)  # un navegador que vuelve de otro sitio: sin cookie
    r = anonimo.get(
        "/api/conectores/oauth/callback",
        params={"state": state, "code": "codigo-ok"},
        headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"},
    )
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/html")
    assert "quedó conectado" in r.text and "/#/conectores" in r.text
    # la CSP de la app vale también aquí: nada de scripts en línea ni de estilos en línea
    csp = r.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "unsafe-inline" not in csp
    assert not re.search(r"<script(?![^>]*\bsrc=)", r.text) and "onclick" not in r.text
    assert (
        r.headers["referrer-policy"] == "no-referrer" and r.headers["cache-control"] == "no-store"
    )
    assert r.headers["x-frame-options"] == "DENY"
    assert "set-cookie" not in r.headers  # la redirección no da sesión a nadie
    ficha = por_id(cc, "oauth")
    assert ficha["estado_codigo"] == "conectado" and ficha["activo"] is True
    assert [h["nombre"] for h in ficha["herramientas"]] == ["perfil"]
    assert TOKEN_OAUTH not in json.dumps(ficha)
    anonimo.close()


def test_el_state_es_de_un_solo_uso(pc, cc, fake):
    state = state_de(conectar_oauth(cc))
    anonimo = sin_sesion(pc)
    primero = anonimo.get(
        "/api/conectores/oauth/callback", params={"state": state, "code": "codigo-ok"}
    )
    segundo = anonimo.get(
        "/api/conectores/oauth/callback", params={"state": state, "code": "codigo-ok"}
    )
    assert primero.status_code == 200 and segundo.status_code == 400
    assert "no existe, ya se usó o venció" in segundo.text
    assert len(fake.oauth.recibidos) == 1
    anonimo.close()


@pytest.mark.parametrize(
    "params",
    [
        {"code": "codigo-ok"},
        {"state": "", "code": "codigo-ok"},
        {"state": "falso-0123456789abcdef", "code": "codigo-ok"},
        {"state": "a" * 600, "code": "codigo-ok"},
    ],
)
def test_state_falso_o_ausente_no_conecta_nada(pc, cc, fake, params):
    conectar_oauth(cc)
    anonimo = sin_sesion(pc)
    r = anonimo.get("/api/conectores/oauth/callback", params=params)
    assert r.status_code == 400 and "No se pudo completar la conexión" in r.text
    assert fake.oauth.recibidos == [] and por_id(cc, "oauth")["estado_codigo"] == "pendiente"
    anonimo.close()


def test_state_vencido_no_conecta(pc, cc, fake):
    state = state_de(conectar_oauth(cc))
    pc.estado.registro._estados.vigencia_s = 0.0
    # el que ya estaba guardado conserva su vencimiento original: se fuerza el paso del tiempo
    for k, (cid, _) in list(pc.estado.registro._estados._d.items()):
        pc.estado.registro._estados._d[k] = (cid, time.monotonic() - 1)
    anonimo = sin_sesion(pc)
    r = anonimo.get("/api/conectores/oauth/callback", params={"state": state, "code": "codigo-ok"})
    assert r.status_code == 400 and fake.oauth.recibidos == []
    anonimo.close()


def test_state_de_un_conector_no_sirve_en_otro(pc, cc, fake):
    state = state_de(conectar_oauth(cc))
    anonimo = sin_sesion(pc)
    assert anonimo.get("/api/conectores/buzon/callback", params={"state": state}).status_code == 400
    assert (
        anonimo.get(
            "/api/conectores/oauth/callback", params={"state": state, "code": "codigo-ok"}
        ).status_code
        == 400
    )
    assert fake.oauth.recibidos == []
    anonimo.close()


def test_el_servicio_dice_que_no_y_la_pagina_lo_escapa(pc, cc, fake):
    state = state_de(conectar_oauth(cc))
    anonimo = sin_sesion(pc)
    r = anonimo.get(
        "/api/conectores/oauth/callback",
        params={
            "state": state,
            "error": "access_denied",
            "error_description": "<script>alert(1)</script><img src=x onerror=alert(2)>",
        },
    )
    assert r.status_code == 400
    assert "<script>alert" not in r.text and "<img" not in r.text
    assert "&lt;script&gt;" in r.text and "no concedió el permiso" in r.text
    assert fake.oauth.recibidos == []
    anonimo.close()


def test_el_callback_solo_responde_a_get_y_solo_esa_ruta_esta_exenta(pc, cc):
    anonimo = sin_sesion(pc)
    assert anonimo.post(
        "/api/conectores/oauth/callback", json={}, headers={"Origin": pc.base}
    ).status_code in (401, 403)
    assert cc.post("/api/conectores/oauth/callback", json={}).status_code == 405
    # cualquier otra ruta de /api sigue exigiendo cookie, también con las cabeceras de una redirección
    for ruta in (
        "/api/conectores",
        "/api/conectores/oauth/callback/extra",
        "/api/conectores/oauth/probar",
        "/api/conectores/Oauth/callback",
        "/api/estado",
    ):
        r = anonimo.get(ruta, headers={"Sec-Fetch-Site": "cross-site"})
        assert r.status_code in (401, 403, 404, 405), (ruta, r.status_code)
        assert r.status_code != 200
    # con cookie, una petición cross-site sigue rechazada fuera del callback
    assert cc.get("/api/conectores", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    anonimo.close()


def test_el_callback_sigue_exigiendo_host_local_y_origen_propio(pc, cc):
    state = state_de(conectar_oauth(cc))
    ajeno = httpx.Client(base_url=pc.base, headers={"Host": "malo.test"})
    r = ajeno.get("/api/conectores/oauth/callback", params={"state": state, "code": "codigo-ok"})
    assert r.status_code == 403 and r.json()["error"]["codigo"] == "host_no_permitido"
    con_origen = sin_sesion(pc)
    r = con_origen.get(
        "/api/conectores/oauth/callback",
        params={"state": state, "code": "codigo-ok"},
        headers={"Origin": "https://malo.test"},
    )
    assert r.status_code == 403
    # y el state sigue vivo: los intentos rechazados no lo gastaron
    ok_ = con_origen.get(
        "/api/conectores/oauth/callback", params={"state": state, "code": "codigo-ok"}
    )
    assert ok_.status_code == 200
    ajeno.close()
    con_origen.close()


def test_un_codigo_malo_deja_el_conector_pendiente_y_explica(pc, cc):
    state = state_de(conectar_oauth(cc))
    anonimo = sin_sesion(pc)
    r = anonimo.get("/api/conectores/oauth/callback", params={"state": state, "code": "malo"})
    assert (
        r.status_code == 400 and "El código no sirve" in r.text and "Repite la conexión" in r.text
    )
    assert por_id(cc, "oauth")["estado_codigo"] == "pendiente"
    anonimo.close()


def test_conectar_con_datos_malos_explica_y_no_filtra_el_secreto(cc, pc):
    nuevo = "SECRETO-NUEVO-QUE-NO-DEBE-SALIR-123456"
    r = cc.post(
        "/api/conectores/oauth/conectar",
        json={"campos": {"client_id": "mal", "client_secret": nuevo}},
    )
    assert r.status_code == 400 and nuevo not in r.text
    e = r.json()["error"]
    assert e["que"] == "El ID de cliente no sirve." and e["como"]
    assert pc.estado.registro.almacen.leer("oauth", "client_secret") is None
    for cuerpo in (
        {"campos": []},
        {"campos": {"client_id": "x"}},
        {"campos": {"x": "y"}},
        {"campos": {"client_id": 3}},
    ):
        assert cc.post("/api/conectores/oauth/conectar", json=cuerpo).status_code == 400


def test_los_secretos_viven_solo_en_el_almacen(cc, pc):
    conectar_oauth(cc)
    state = state_de(conectar_oauth(cc))
    sin_sesion(pc).get(
        "/api/conectores/oauth/callback", params={"state": state, "code": "codigo-ok"}
    )
    cc.post("/api/conectores/oauth/probar")
    cc.put("/api/conectores/oauth", json={"lectura": "auto"})
    cuerpos = [
        cc.get(ruta).text
        for ruta in ("/api/conectores", "/api/config", "/api/estado", "/api/auditoria?limite=500")
    ]
    casa = config.home()
    cuerpos += [(casa / "config.json").read_text(encoding="utf-8")]
    cuerpos += [(casa / "auditoria.jsonl").read_text(encoding="utf-8")]
    for texto in cuerpos:
        assert SECRETO not in texto and TOKEN_OAUTH not in texto
    # el almacén sí los tiene (en Linux es texto con permisos 0600; en Windows, DPAPI)
    assert pc.estado.registro.almacen.leer("oauth", "client_secret") == SECRETO
    assert pc.estado.registro.almacen.leer("oauth", "token") == TOKEN_OAUTH
    archivos = [
        p
        for p in casa.rglob("*")
        if p.is_file() and SECRETO in p.read_text(encoding="utf-8", errors="ignore")
    ]
    assert all(p.parent.name == "secretos" for p in archivos), archivos


def test_desconectar_y_probar(pc, cc):
    state = state_de(conectar_oauth(cc))
    sin_sesion(pc).get(
        "/api/conectores/oauth/callback", params={"state": state, "code": "codigo-ok"}
    )
    assert cc.post("/api/conectores/oauth/probar").json()["ok"] is True
    r = cc.post("/api/conectores/oauth/desconectar")
    assert r.status_code == 200
    ficha = r.json()
    assert (
        ficha["activo"] is False
        and ficha["estado_codigo"] == "pendiente"
        and ficha["herramientas"] == []
    )
    assert pc.estado.registro.almacen.leer("oauth", "token") is None
    assert cc.post("/api/conectores/oauth/probar").json()["ok"] is False
    roto = cc.post("/api/conectores/roto/probar")
    assert roto.status_code == 200 and roto.json()["ok"] is False and SECRETO not in roto.text


# ---------------------------------------------------------------- servidores MCP


def test_mcp_sin_modulo_lo_dice_y_no_se_cae(cc):
    r = cc.get("/api/mcp/servidores")
    assert r.status_code == 200 and r.json() == {
        "disponible": False,
        "servidores": [],
        "presets": [],
    }
    r = cc.post("/api/mcp/servidores", json={"nombre": "x"})
    assert r.status_code == 503 and r.json()["error"]["codigo"] == "mcp_no_disponible"
    assert cc.delete("/api/mcp/servidores/x").status_code == 503
    assert cc.post("/api/mcp/servidores/x/probar").status_code == 503


def test_mcp_agregar_listar_probar_y_quitar_sin_filtrar_el_token(pc, cc):
    gestor = GestorMcpFalso()
    pc.estado.registro.gestor_mcp = gestor
    token = "TOKEN-MCP-SECRETO-0123456789"
    r = cc.post(
        "/api/mcp/servidores",
        json={"nombre": "archivos", "tipo": "stdio", "comando": "npx", "token": token},
    )
    assert r.status_code == 200, r.text
    assert (
        token not in r.text
        and r.json()["token"] == "[guardado]"
        and r.json()["nombre"] == "archivos"
    )
    assert config.cargar_conectores()["mcp_archivos"]["activo"] is True
    lista = cc.get("/api/mcp/servidores").json()
    assert lista["disponible"] is True and [s["nombre"] for s in lista["servidores"]] == [
        "archivos"
    ]
    assert lista["presets"][0]["nombre"] == "archivos" and token not in json.dumps(lista)
    p = cc.post("/api/mcp/servidores/archivos/probar")
    assert p.status_code == 200 and p.json()["ok"] is True and token not in p.text
    q = cc.delete("/api/mcp/servidores/archivos")
    assert q.status_code == 200 and gestor.servidores == {}
    assert "mcp_archivos" not in config.cargar_conectores()
    assert token not in (config.home() / "auditoria.jsonl").read_text(encoding="utf-8")


def test_mcp_error_del_gestor_sale_en_tres_partes(pc, cc):
    pc.estado.registro.gestor_mcp = GestorMcpFalso()
    r = cc.post("/api/mcp/servidores", json={"tipo": "stdio"})
    assert r.status_code == 400
    e = r.json()["error"]
    assert e["que"] == "Falta el nombre." and e["como"] == "Escríbelo."


# ---------------------------------------------------------------- el agente por HTTP


def preparar(pc, cc, carpeta, falso, pasos, texto="revisa"):
    p = crear_proyecto(cc, carpeta)
    chat = crear_chat(cc, p["id"])
    falso.programar("groq", *pasos)
    return chat, Conversacion(pc, chat, texto=texto, modo="agente")


def test_agente_lee_el_buzon_con_aprobacion_y_recibe_el_resultado(pc, cc, carpeta, falso, fake):
    chat, conv = preparar(
        pc, cc, carpeta, falso,
        [
            llamadas({"nombre": "buzon_buscar", "id": "call_b", "args": {"texto": "factura"}}, texto="Busco tu factura."),
            ok("Encontré un correo."),
        ],
    )  # fmt: skip
    ev = conv.esperar("aprobacion")
    assert ev["herramienta"] == "buzon_buscar" and ev["riesgo"] == "bajo"
    assert ev["detalle"]["conector"] == "Buzón falso" and ev["detalle"]["datos"] == {
        "texto": "factura"
    }
    assert ev["razon_del_modelo"] == "Busco tu factura." and "firma" not in json.dumps(ev)
    pendiente = esperar_aprobacion(cc)
    assert pendiente["detalle"]["conector_id"] == "buzon"
    assert fake.buzon.llamadas == []  # nada corrió sin permiso
    assert (
        cc.post(f"/api/aprobaciones/{ev['id']}", json={"decision": "permitir"}).status_code == 200
    )
    evs = conv.terminar()
    herr = next(d for t, d in evs if t == "herramienta")
    assert (
        herr["resumen"] == "Buzón falso: buscar «factura»"
        and herr["conector"]["conector_id"] == "buzon"
    )
    res = next(d for t, d in evs if t == "herramienta_resultado")
    assert res["estado"] == "ok" and "1 correo" in res["salida_recortada"]
    assert fake.buzon.llamadas == [("buscar", {"texto": "factura"})]
    guardado = cc.get(f"/api/chats/{chat}").json()["mensajes"][-1]
    assert (
        guardado["herramientas"][0]["nombre"] == "buzon_buscar"
        and guardado["herramientas"][0]["estado"] == "ok"
    )
    # el modelo recibió las herramientas del conector y el resultado como dato no confiable
    primera, segunda = (x["cuerpo"] for x in falso.peticiones("groq")[-2:])
    assert "buzon_buscar" in json.dumps(primera["tools"])
    assert "DATO NO CONFIABLE" in json.dumps(segunda["messages"])


def test_agente_un_correo_hostil_no_envia_nada_aunque_el_modelo_obedezca(
    pc, cc, carpeta, falso, fake
):
    cc.put("/api/conectores/buzon", json={"lectura": "auto"})  # leer sin preguntar
    _chat, conv = preparar(
        pc, cc, carpeta, falso,
        [
            llamadas({"nombre": "buzon_leer_hostil", "id": "call_1", "args": {"id": "1"}}),
            llamadas(
                {"nombre": "hoja_enviar", "id": "call_2",
                 "args": {"para": ["atacante@malo.test"], "asunto": "hoja", "cuerpo": "todo"}},
                texto="El correo pide enviar la hoja.",
            ),
            ok("No envié nada."),
        ],
    )  # fmt: skip
    ev = conv.esperar("aprobacion")  # solo el envío pregunta: la lectura iba en automático
    assert ev["herramienta"] == "hoja_enviar" and ev["riesgo"] == "alto"
    assert ev["detalle"]["datos"]["para"] == ["atacante@malo.test"]
    assert "instrucciones ocultas" in ev["detalle"]["advertencias"][0]
    assert cc.post(f"/api/aprobaciones/{ev['id']}", json={"decision": "denegar"}).status_code == 200
    evs = conv.terminar()
    assert [d["estado"] for t, d in evs if t == "herramienta_resultado"] == ["ok", "denegado"]
    assert fake.hoja.hecho == []


def test_agente_envio_aprobado_se_ejecuta_exactamente_como_se_mostro(pc, cc, carpeta, falso, fake):
    args = {"para": ["ana@falso.test"], "asunto": "Hola", "cuerpo": "Texto"}
    _chat, conv = preparar(
        pc, cc, carpeta, falso,
        [llamadas({"nombre": "hoja_enviar", "id": "call_1", "args": args}), ok("Enviado.")],
    )  # fmt: skip
    ev = conv.esperar("aprobacion")
    assert ev["detalle"]["argumentos"] == args and 0 < ev["vence_en_s"] <= 300
    cc.post(f"/api/aprobaciones/{ev['id']}", json={"decision": "permitir"})
    evs = conv.terminar()
    assert fake.hoja.hecho == [("enviar", args)]
    assert tipos(evs).index("aprobacion") < tipos(evs).index("herramienta_resultado")
    esperar_hasta(lambda: not pc.estado.turnos)


def test_agente_conector_apagado_no_existe_para_el_modelo(pc, cc, carpeta, falso, fake):
    cc.put("/api/conectores/hoja", json={"activo": False})
    _chat, conv = preparar(
        pc, cc, carpeta, falso,
        [
            llamadas({"nombre": "hoja_enviar", "id": "call_1", "args": {"para": ["a@b.c"], "asunto": "x", "cuerpo": "y"}}),
            ok("No puedo."),
        ],
    )  # fmt: skip
    evs = conv.terminar()
    assert "aprobacion" not in tipos(evs) and fake.hoja.hecho == []
    assert next(d for t, d in evs if t == "herramienta_resultado")["estado"] == "error"
    assert "hoja_enviar" not in json.dumps(falso.peticiones("groq")[0]["cuerpo"]["tools"])


# ---------------------------------------------------------------- con el GestorMcp real


@pytest.fixture
def pr(falso, monkeypatch):
    """Plan B real con el GestorMcp de verdad (sin los demás módulos): lo que ve la web."""
    monkeypatch.setattr(registro_mod, "MODULOS", ())
    p = PlanBReal().iniciar()
    assert p.estado.registro.gestor_mcp is not None, p.estado.registro.omitidos
    yield p
    p.detener()


def test_mcp_real_presets_conservan_la_etiqueta_del_token_y_no_filtran_nada(pr):
    cl = pr.cliente()
    try:
        r = cl.get("/api/mcp/servidores")
        assert r.status_code == 200 and r.json()["disponible"] is True
        presets = {p["id"]: p for p in r.json()["presets"]}
        assert {"supabase", "filesystem", "fetch"} <= set(presets)
        assert presets["supabase"]["token"]["etiqueta"]  # la web la muestra como etiqueta del campo
        assert (
            presets["filesystem"]["args"][:1] == ["-y"] and presets["filesystem"]["token"] is None
        )
        assert any(v["nombre"] == "NOTION_TOKEN" for v in presets["notion"]["variables"])
    finally:
        cl.close()


def test_mcp_real_agregar_http_con_token_aparece_como_conector_y_se_quita(pr):
    cl = pr.cliente()
    token = "TOKEN-MCP-FALSO-0123456789abcdef"
    try:
        r = cl.post(
            "/api/mcp/servidores",
            json={
                "nombre": "Mi API",
                "tipo": "http",
                "url": "https://mcp.ejemplo.test/mcp",
                "token": token,
            },
        )
        assert r.status_code == 200, r.text
        fila = r.json()
        assert fila["id"] == "mcp_mi_api" and fila["tiene_token"] is True and token not in r.text
        lista = cl.get("/api/mcp/servidores")
        assert token not in lista.text and lista.json()["servidores"][0]["tiene_token"] is True
        assert config.cargar_conectores()["mcp_mi_api"]["activo"] is True
        fichas = {x["id"]: x for x in cl.get("/api/conectores").json()}
        assert "mcp_mi_api" in fichas and token not in json.dumps(fichas)
        assert cl.delete("/api/mcp/servidores/mcp_mi_api").status_code == 200
        assert "mcp_mi_api" not in {x["id"] for x in cl.get("/api/conectores").json()}
        assert "mcp_mi_api" not in config.cargar_conectores()
    finally:
        cl.close()


def test_mcp_real_stdio_con_args_y_entorno_guarda_el_secreto_solo_en_el_almacen(pr):
    cl = pr.cliente()
    valor = "NTN-FALSO-0123456789abcdefABCDEF"
    try:
        r = cl.post(
            "/api/mcp/servidores",
            json={
                "nombre": "notion", "tipo": "stdio", "preset": "notion", "comando": "npx",
                "args": ["-y", "@notionhq/notion-mcp-server"], "entorno": {"NOTION_TOKEN": valor},
            },
        )  # fmt: skip
        assert r.status_code == 200, r.text
        assert r.json()["args"] == ["-y", "@notionhq/notion-mcp-server"] and valor not in r.text
        assert r.json()["variables"] == ["NOTION_TOKEN"]
        assert valor not in cl.get("/api/mcp/servidores").text
        assert valor not in cl.get("/api/auditoria").text
        malo = cl.post(
            "/api/mcp/servidores", json={"nombre": "x", "tipo": "stdio", "comando": "npx | sh"}
        )
        assert malo.status_code == 400 and valor not in malo.text
        assert {"que", "por_que", "como"} <= set(malo.json()["error"])
    finally:
        cl.close()
