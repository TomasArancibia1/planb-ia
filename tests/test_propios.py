"""IAs propias: agregar cualquier API compatible con OpenAI sin tocar código.

Cubre la validación, la persistencia (sin la clave), el registro en PROVEEDORES, el flujo completo
contra el proveedor falso (probar, listar modelos, chatear, quitar), las rutas /api con CSRF y la
línea de comandos. Los ataques están en tests/test_ataques_propios.py.
"""

from __future__ import annotations

import dataclasses
import io
import json
import os
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from proveedor_falso import ok
from test_servidor import crear_chat, enviar, texto_de

from planb import __main__ as cli
from planb import agente, config, propios, proveedores, seguridad
from planb.config import PROVEEDORES, ErrorConfig

CLAVE = "sk-propia-CENTINELA-0123456789abcdef"


def datos(**kw) -> dict:
    base = {
        "id": "mio",
        "nombre": "Mi IA",
        "base": "https://api.example.com/v1",
        "modelo": "modelo-1",
        "modelos_sugeridos": [],
        "tools": None,
        "nota": "",
        "local": False,
        "sin_clave": False,
    }
    return {**base, **kw}


def archivo() -> Path:
    return config.home() / propios.ARCHIVO


# ---------------------------------------------------------------- validación


@pytest.mark.parametrize(
    ("entrada", "esperado"),
    [
        ("https://api.openai.com/v1/", "https://api.openai.com/v1"),
        ("  HTTPS://API.DeepSeek.com  ", "https://api.deepseek.com"),
        ("https://api.fireworks.ai/inference/v1", "https://api.fireworks.ai/inference/v1"),
        ("http://127.0.0.1:1234/v1", "http://127.0.0.1:1234/v1"),
        ("http://localhost:11434/v1/", "http://localhost:11434/v1"),
        ("http://[::1]:8000/v1", "http://[::1]:8000/v1"),
        ("https://192.168.1.5:8443/v1", "https://192.168.1.5:8443/v1"),
    ],
)
def test_validar_base_acepta_y_normaliza(entrada, esperado):
    assert propios.validar_base(entrada) == esperado


@pytest.mark.parametrize(
    "malo", ["", "   ", None, 5, [], "api.openai.com/v1", "https://", "https:///v1"]
)
def test_validar_base_rechaza_lo_que_no_es_url(malo):
    with pytest.raises(ErrorConfig) as e:
        propios.validar_base(malo)
    assert e.value.que and e.value.por_que and e.value.como


@pytest.mark.parametrize(
    "malo",
    [
        "https://api.x.com/v1?key=1",
        "https://api.x.com/v1#frag",
        "https://api.x.com/v1;a=b",
        "https://api.x.com/v1/chat/completions",
        "https://api.x.com/v1/models",
        "https://api.x.com/../v1",
        "https://api.x.com//v1",
        "https://api.x.com/v 1",
        "https://api.x.com:99999/v1",
        "https://api.x.com:0/v1",
        "https://exámple.com/v1",
        "https://api.x.com/v%31",
        "https://api.x.com\\@evil.com/v1",
        "https://" + "a" * 250 + ".com/v1",
    ],
)
def test_validar_base_rechaza_formas_peligrosas(malo):
    with pytest.raises(ErrorConfig):
        propios.validar_base(malo)


def test_validar_acepta_un_proveedor_completo_y_rechaza_campos_ajenos():
    v = propios.validar(
        datos(modelos_sugeridos=["a", "a", "b"], tools=True, nota="Mi nota", local=False)
    )
    assert v["modelos_sugeridos"] == ["a", "b"] and v["tools"] is True and v["nota"] == "Mi nota"
    with pytest.raises(ErrorConfig):
        propios.validar({**datos(), "clave": CLAVE})  # la clave nunca va en los datos
    for campo, malo in [
        ("nombre", ""),
        ("nombre", "x" * 61),
        ("nombre", "a\nb"),
        ("modelo", "dos palabras"),
        ("modelo", "m" * 201),
        ("modelo", 5),
        ("modelos_sugeridos", "a"),
        ("modelos_sugeridos", ["a b"]),
        ("modelos_sugeridos", ["m"] * 31),
        ("tools", "si"),
        ("nota", "x" * 301),
        ("nota", "a\nb"),
        ("local", "si"),
        ("sin_clave", 1),
    ]:
        with pytest.raises(ErrorConfig):
            propios.validar(datos(**{campo: malo}))


def test_la_variable_de_la_clave_sigue_la_regla():
    assert propios.variable_de("mi-servidor-2") == "PLANB_KEY_MI_SERVIDOR_2"


def test_las_plantillas_solo_traen_urls_conocidas_y_ningun_modelo():
    por_clave = {p["clave"]: p for p in propios.PLANTILLAS}
    assert por_clave["openai"]["base"] == "https://api.openai.com/v1"
    assert por_clave["deepseek"]["base"] == "https://api.deepseek.com"
    assert por_clave["together"]["base"] == "https://api.together.xyz/v1"
    assert por_clave["fireworks"]["base"] == "https://api.fireworks.ai/inference/v1"
    assert por_clave["xai"]["base"] == "https://api.x.ai/v1"
    assert por_clave["lmstudio"]["base"] == "http://127.0.0.1:1234/v1"
    assert por_clave["lmstudio"]["sin_clave"] and por_clave["lmstudio"]["local"]
    sin_url = [p for p in propios.PLANTILLAS if p["escribir_url"]]
    assert len(sin_url) == 3 and all(p["base"] == "" for p in sin_url)
    assert all("modelo" not in p for p in propios.PLANTILLAS)
    integrados = {i for i, p in PROVEEDORES.items() if not p.propio}
    for p in propios.PLANTILLAS:
        if p["id"]:
            assert p["id"] not in integrados
            propios.validar(datos(id=p["id"], base=p["base"] or "https://api.example.com/v1"))


# ---------------------------------------------------------------- persistencia y registro


def test_agregar_guarda_sin_clave_en_el_json_y_con_clave_en_el_almacen():
    antes = list(PROVEEDORES)
    ficha = propios.agregar(datos(), CLAVE)
    assert ficha["variable"] == "PLANB_KEY_MIO" and ficha["configurada"] is True
    crudo = archivo().read_text("utf-8")
    assert CLAVE not in crudo and json.loads(crudo)["proveedores"][0]["id"] == "mio"
    assert f"PLANB_KEY_MIO={CLAVE}" in (config.home() / ".env").read_text("utf-8")
    if os.name != "nt":
        assert stat.S_IMODE(archivo().stat().st_mode) == 0o600
    assert list(PROVEEDORES) == [*antes, "mio"]  # integrados en su orden, el propio al final
    p = PROVEEDORES["mio"]
    assert p.propio and not p.local and p.variable_clave == "PLANB_KEY_MIO"
    assert p.modelos_sugeridos == ("modelo-1",)
    assert "api.example.com" in p.nota_datos and "sensibles" in p.nota_datos
    assert not list(archivo().parent.glob(".proveedores_propios*.tmp"))


def test_actualizar_conserva_la_posicion_y_la_clave():
    propios.agregar(datos(), CLAVE)
    propios.agregar(datos(id="otro"), None)
    orden = list(PROVEEDORES)
    propios.agregar(datos(nombre="Renombrada", modelo="m2"))
    assert list(PROVEEDORES) == orden and PROVEEDORES["mio"].nombre == "Renombrada"
    assert config.configurada("mio")  # la clave sigue ahí
    assert len(propios.listar()) == 2


def test_sin_clave_no_guarda_variable_y_cuenta_como_configurada():
    propios.agregar(datos(sin_clave=True))
    assert PROVEEDORES["mio"].variable_clave is None and config.configurada("mio")
    with pytest.raises(ErrorConfig):
        propios.agregar(datos(sin_clave=True), CLAVE)


def test_cambiar_a_sin_clave_borra_la_clave_huerfana():
    propios.agregar(datos(), CLAVE)
    propios.agregar(datos(sin_clave=True))
    assert CLAVE not in (config.home() / ".env").read_text("utf-8")


def test_maximo_20(tmp_path):
    for i in range(propios.MAXIMO):
        propios.agregar(datos(id=f"ia-{i:02d}"))
    with pytest.raises(ErrorConfig) as e:
        propios.agregar(datos(id="una-mas"))
    assert "20" in e.value.que and "una-mas" not in PROVEEDORES
    propios.agregar(datos(id="ia-00", nombre="Se puede actualizar"))  # actualizar no cuenta


def test_la_clave_invalida_no_deja_nada_a_medias():
    with pytest.raises(ErrorConfig):
        propios.agregar(datos(), "tiene espacios y 'comillas'")
    assert "mio" not in PROVEEDORES and not archivo().exists()


def test_cargar_registra_lo_guardado_y_cargar_si_cambio_ve_cambios_externos():
    propios.agregar(datos(id="uno"))
    propios.reiniciar_registro()
    assert "uno" not in PROVEEDORES
    assert [d["id"] for d in propios.cargar()] == ["uno"] and "uno" in PROVEEDORES
    texto = json.loads(archivo().read_text("utf-8"))
    texto["proveedores"].append(datos(id="dos"))
    archivo().write_text(json.dumps(texto), "utf-8")
    propios.cargar_si_cambio()
    assert "dos" in PROVEEDORES
    archivo().write_text(json.dumps({"version": 1, "proveedores": []}), "utf-8")
    propios.cargar_si_cambio()
    assert "uno" not in PROVEEDORES and "dos" not in PROVEEDORES


def test_cargar_con_json_corrupto_parte_de_cero_y_conserva_el_original():
    config._asegurar_home()
    archivo().write_text("{esto no es json", "utf-8")
    assert propios.cargar() == []
    assert (
        (archivo().parent / (propios.ARCHIVO + ".corrupto")).read_text("utf-8").startswith("{esto")
    )
    assert "groq" in PROVEEDORES


def test_cargar_ignora_entradas_malas_duplicadas_y_las_que_chocan_con_integrados():
    config._asegurar_home()
    lista = [
        datos(id="buena"),
        datos(id="buena", nombre="duplicada"),
        datos(id="groq"),
        datos(id="mala-url", base="http://example.com/v1"),
        {"id": "a"},
        "texto",
        datos(id="../x"),
    ]
    archivo().write_text(json.dumps({"version": 1, "proveedores": lista}), "utf-8")
    assert [d["id"] for d in propios.cargar()] == ["buena"]
    assert PROVEEDORES["groq"].propio is False and PROVEEDORES["buena"].nombre == "Mi IA"


def test_quitar_borra_proveedor_clave_prioridad_y_modelos():
    propios.agregar(datos(), CLAVE)
    config.guardar_config(
        {"prioridad": ["mio", *[p for p in PROVEEDORES if p != "mio"]], "modelos": {"mio": "m"}}
    )
    assert propios.quitar("mio") == {"quitada": "mio"}
    assert "mio" not in PROVEEDORES and propios.listar() == []
    assert "PLANB_KEY_MIO" not in (config.home() / ".env").read_text("utf-8")
    cfg = config.cargar_config()
    assert "mio" not in cfg["prioridad"] and "mio" not in cfg["modelos"]
    assert cfg["prioridad"][0] == next(iter(PROVEEDORES))  # la prioridad sigue siendo válida
    for malo in ("groq", "no-existe", "../x", None):
        with pytest.raises(ErrorConfig):
            propios.quitar(malo)
    assert "groq" in PROVEEDORES


def test_quitar_y_volver_a_agregar_no_hereda_la_salud():
    propios.agregar(datos(sin_clave=True))
    proveedores._registrar("mio", False, None, "server")
    assert proveedores._resumen_salud("mio")["fallos_seguidos"] == 1
    propios.quitar("mio")
    propios.agregar(datos(sin_clave=True))
    assert proveedores._resumen_salud("mio")["fallos_seguidos"] == 0


# ---------------------------------------------------------------- flujo completo con proveedor falso


async def test_flujo_completo_estado_prueba_modelos_y_chat(falso):
    propios.agregar(datos(base=falso.base("mio"), modelo="modelo-mio-1"), CLAVE)
    ficha = next(f for f in proveedores.estado_proveedores() if f["id"] == "mio")
    assert ficha["configurado"] and not ficha["local"] and ficha["host"].startswith("127.0.0.1")
    assert ficha["variables"] == ["PLANB_KEY_MIO"] and CLAVE not in json.dumps(ficha)
    assert ("mio", "modelo-mio-1") in proveedores.cadena_por_defecto()
    assert ("mio", "modelo-mio-1") not in proveedores.cadena_por_defecto(sensible=True)

    r = await proveedores.probar("mio")
    assert r["ok"], r
    peticion = falso.peticiones("mio")[-1]
    assert peticion["cabeceras"]["authorization"] == f"Bearer {CLAVE}"
    assert peticion["cuerpo"]["model"] == "modelo-mio-1"

    modelos, origen = await proveedores.listar_modelos_con_origen("mio")
    assert origen == "vivo" and modelos == ["modelo-mio-1", "modelo-mio-2"]

    falso.programar("mio", ok("Hola desde mi IA"))
    texto = ""
    async for ev in proveedores.stream_chat(
        "mio", "modelo-mio-1", [{"role": "user", "content": "hi"}]
    ):
        if ev["tipo"] == "delta":
            texto += ev["texto"]
    assert texto == "Hola desde mi IA"


async def test_el_salto_automatico_pasa_de_un_propio_caido_a_otro(falso):
    propios.agregar(datos(base=falso.url_muerta, sin_clave=True))
    falso.programar("groq", ok("respaldo"))
    textos = ""
    async for ev in proveedores.stream_con_salto(
        [("mio", "m"), ("groq", "x")], [{"role": "user", "content": "hi"}]
    ):
        if ev["tipo"] == "delta":
            textos += ev["texto"]
    assert textos == "respaldo"


def test_la_variable_de_entorno_no_puede_redirigir_un_propio(monkeypatch):
    propios.agregar(datos(base="https://api.example.com/v1"))
    monkeypatch.setenv("PLANB_BASE_MIO", "http://127.0.0.1:9/v1")
    assert proveedores._resolver_base(PROVEEDORES["mio"]) == "https://api.example.com/v1"


# ---------------------------------------------------------------- sensible


def test_solo_cuenta_como_local_un_loopback_declarado():
    propios.agregar(datos(id="lm", base="http://127.0.0.1:1234/v1", local=True, sin_clave=True))
    propios.agregar(datos(id="lm-no", base="http://127.0.0.1:1234/v1", local=False, sin_clave=True))
    propios.agregar(datos(id="nube", base="https://api.example.com/v1", local=True))
    assert PROVEEDORES["lm"].local is True
    assert PROVEEDORES["lm-no"].local is False  # que sea loopback no basta: hay que declararlo
    assert PROVEEDORES["nube"].local is False  # declararlo no basta: tiene que ser loopback
    assert [p for p, _ in proveedores.cadena_por_defecto(sensible=True)] == ["ollama", "lm"]
    p = SimpleNamespace(sensible=True)
    assert agente.error_proyecto_sensible(p, [("lm", "m")]) is None
    for pid in ("lm-no", "nube"):
        err = agente.error_proyecto_sensible(p, [(pid, "m")])
        assert err and pid in err["que"] and "sensible" in err["que"]


def test_un_local_cuya_base_deja_de_ser_loopback_se_niega_a_conectar():
    propios.agregar(datos(id="lm", base="http://127.0.0.1:1234/v1", local=True, sin_clave=True))
    manipulado = dataclasses.replace(PROVEEDORES["lm"], base="https://api.example.com/v1")
    with pytest.raises(proveedores.ErrorProveedor) as e:
        proveedores._credenciales(manipulado)
    assert "local" in e.value.que


# ---------------------------------------------------------------- rutas /api


def test_rutas_crear_listar_chatear_y_borrar(c, falso):
    r = c.get("/api/proveedores-propios")
    assert r.status_code == 200
    j = r.json()
    assert j["propios"] == [] and j["maximo"] == 20 and len(j["plantillas"]) == 9

    cuerpo = {**datos(base=falso.base("mio"), modelo="modelo-mio-1"), "clave": CLAVE}
    r = c.post("/api/proveedores-propios", json=cuerpo)
    assert r.status_code == 200, r.text
    assert CLAVE not in r.text and r.json()["proveedor"]["configurada"] is True

    for ruta in ("/api/proveedores-propios", "/api/estado", "/api/config"):
        assert CLAVE not in c.get(ruta).text, ruta
    estado = c.get("/api/estado").json()
    ficha = next(p for p in estado["proveedores"] if p["id"] == "mio")
    assert ficha["configurado"] and "mio" in estado["prioridad"]

    chat = crear_chat(c)
    evs = enviar(c, chat, "hola", modelos=[{"proveedor": "mio", "modelo": "modelo-mio-1"}])
    assert texto_de(evs)
    assert falso.peticiones("mio")[-1]["cabeceras"]["authorization"] == f"Bearer {CLAVE}"

    r = c.post("/api/salud", json={"proveedores": ["mio"]})
    assert r.status_code == 200 and r.json()[0]["ok"] is True
    r = c.get("/api/proveedores/mio/modelos")
    assert r.json() == {"modelos": ["modelo-mio-1", "modelo-mio-2"], "origen": "vivo"}

    assert c.delete("/api/proveedores-propios/mio").status_code == 200
    assert "mio" not in {p["id"] for p in c.get("/api/estado").json()["proveedores"]}
    assert "PLANB_KEY_MIO" not in (config.home() / ".env").read_text("utf-8")
    assert c.delete("/api/proveedores-propios/mio").status_code == 400
    assert c.put("/api/claves/mio", json={"valor": "x" * 12}).status_code == 404


def test_rutas_errores_en_tres_partes(c):
    for cuerpo in (
        datos(base="https://u:p@api.example.com/v1"),
        datos(id="groq"),
        datos(id="../x"),
        {**datos(), "clave": 5},
        {**datos(), "extra": 1},
    ):
        r = c.post("/api/proveedores-propios", json=cuerpo)
        assert r.status_code == 400, cuerpo
        e = r.json()["error"]
        assert e["que"] and e["por_que"] and e["como"] and "p@" not in r.text
    assert c.post("/api/proveedores-propios", content=b"[1]").status_code == 400
    assert c.post("/api/proveedores-propios", content=b"").status_code == 400


def test_rutas_exigen_sesion_y_csrf(plan):
    sin_sesion = plan.cliente(sesion=False)
    assert sin_sesion.get("/api/proveedores-propios").status_code == 401
    # Sin cookie ni Origin las escrituras ni siquiera llegan a la ruta (401 o 403).
    assert sin_sesion.post("/api/proveedores-propios", json=datos()).status_code in (401, 403)
    assert sin_sesion.delete("/api/proveedores-propios/mio").status_code in (401, 403)

    sin_csrf = plan.cliente()
    sin_csrf.headers.pop("X-Planb-CSRF")
    for r in (
        sin_csrf.post("/api/proveedores-propios", json=datos()),
        sin_csrf.delete("/api/proveedores-propios/mio"),
    ):
        assert r.status_code == 403 and r.json()["error"]["codigo"] == "csrf"
    ajeno = plan.cliente()
    ajeno.headers["Origin"] = "http://evil.example"
    assert ajeno.post("/api/proveedores-propios", json=datos()).status_code == 403
    assert "mio" not in PROVEEDORES and not archivo().exists()


def test_la_auditoria_registra_el_alta_y_la_baja_sin_la_clave(c):
    c.post("/api/proveedores-propios", json={**datos(), "clave": CLAVE})
    c.delete("/api/proveedores-propios/mio")
    crudo = (config.home() / "auditoria.jsonl").read_text("utf-8")
    assert "proveedor_propio_guardado" in crudo and "proveedor_propio_quitado" in crudo
    assert CLAVE not in crudo


def test_una_ia_agregada_por_la_cli_aparece_en_el_servidor_sin_reiniciar(c):
    assert c.get("/api/proveedores-propios").json()["propios"] == []
    assert (
        cli.main(
            [
                "agregar-ia",
                "--id",
                "desde-cli",
                "--url",
                "https://api.example.com/v1",
                "--modelo",
                "m",
                "--sin-clave",
            ]
        )
        == 0
    )
    propios.reiniciar_registro()  # como si la CLI hubiera corrido en otro proceso
    assert "desde-cli" in {p["id"] for p in c.get("/api/estado").json()["proveedores"]}


# ---------------------------------------------------------------- línea de comandos


def test_cli_agregar_con_clave_por_stdin_y_quitar(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO(CLAVE + "\n"))
    code = cli.main(
        [
            "agregar-ia",
            "--id",
            "x-ia",
            "--nombre",
            "X",
            "--url",
            "https://api.example.com/v1",
            "--modelo",
            "m1",
            "--clave-stdin",
            "--tools",
            "si",
        ]
    )
    salida = capsys.readouterr()
    assert code == 0 and CLAVE not in salida.out + salida.err
    assert f"PLANB_KEY_X_IA={CLAVE}" in (config.home() / ".env").read_text("utf-8")
    assert CLAVE not in archivo().read_text("utf-8")
    assert json.loads(archivo().read_text("utf-8"))["proveedores"][0]["tools"] is True
    assert cli.main(["quitar-ia", "x-ia"]) == 0
    assert "PLANB_KEY_X_IA" not in (config.home() / ".env").read_text("utf-8")
    assert propios.listar() == []


def test_cli_rechaza_la_clave_como_argumento(capsys):
    for opcion in (["--clave", CLAVE], [f"--clave={CLAVE}"], ["--api-key", CLAVE]):
        code = cli.main(
            [
                "agregar-ia",
                "--id",
                "x-ia",
                "--url",
                "https://api.example.com/v1",
                "--modelo",
                "m",
                *opcion,
            ]
        )
        err = capsys.readouterr().err
        assert code == 1 and "Por qué" in err and "Cómo se arregla" in err and CLAVE not in err
    assert not archivo().exists()


def test_cli_errores_en_tres_partes(monkeypatch, capsys):
    casos = [
        ["agregar-ia"],
        ["agregar-ia", "--id", "x-ia", "--url", "file:///etc/passwd", "--modelo", "m"],
        ["agregar-ia", "--id", "groq", "--url", "https://api.example.com/v1", "--modelo", "m"],
        ["agregar-ia", "--id", "x-ia", "--url", "https://a.com", "--modelo", "m", "--raro"],
        ["agregar-ia", "--id", "x-ia", "--url", "https://a.com", "--modelo", "m", "--tools", "tal"],
        ["quitar-ia"],
        ["quitar-ia", "no-existe"],
    ]
    for args in casos:
        assert cli.main(args) == 1, args
        err = capsys.readouterr().err
        assert "Por qué" in err and "Cómo se arregla" in err, args
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert (
        cli.main(
            [
                "agregar-ia",
                "--id",
                "x-ia",
                "--url",
                "https://a.com",
                "--modelo",
                "m",
                "--clave-stdin",
            ]
        )
        == 1
    )
    assert not archivo().exists()


def test_el_js_nuevo_no_usa_innerhtml_ni_cdn():
    raiz = Path(__file__).resolve().parent.parent / "planb" / "web"
    fuente = (raiz / "js" / "propios.js").read_text("utf-8")
    for prohibido in (
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write",
        "eval(",
        "from 'http",
        "cdn",
        "unpkg",
        "jsdelivr",
    ):
        assert prohibido not in fuente, prohibido
    sw = (raiz / "sw.js").read_text("utf-8")
    assert "/js/propios.js" in sw


def test_redactar_enmascara_la_clave_de_una_ia_propia():
    propios.agregar(datos(), CLAVE)
    assert CLAVE not in seguridad.redactar(f"fallo con la clave {CLAVE} en la cabecera")
    err = config.ErrorTresPartes(f"x {CLAVE}", f"y {CLAVE}", f"z {CLAVE}")
    assert CLAVE not in str(err) and CLAVE not in json.dumps(err.a_dict())


def test_detectar_modelos_antes_de_guardar_no_registra_nada(c, falso):
    falso.modelos("lista", ["modelo-a", "whisper-1", "modelo-b"])
    r = c.post(
        "/api/proveedores-propios/detectar", json={"base": falso.base("lista"), "clave": CLAVE}
    )
    assert r.status_code == 200 and r.json() == {"modelos": ["modelo-a", "modelo-b"]}
    assert falso.peticiones("lista")[-1]["cabeceras"]["authorization"] == f"Bearer {CLAVE}"
    assert not archivo().exists() and not (config.home() / ".env").exists()

    falso.modelos("rechaza", 401)
    r = c.post(
        "/api/proveedores-propios/detectar", json={"base": falso.base("rechaza"), "clave": CLAVE}
    )
    e = r.json()["error"]
    assert r.status_code == 502 and e["codigo"] == "auth" and e["por_que"] and e["como"]
    assert CLAVE not in r.text
    r = c.post("/api/proveedores-propios/detectar", json={"base": falso.url_muerta})
    assert r.status_code == 502 and r.json()["error"]["codigo"] == "network"
    for malo in ("https://169.254.169.254/v1", "file:///etc/passwd", "http://example.com/v1", None):
        r = c.post("/api/proveedores-propios/detectar", json={"base": malo})
        assert r.status_code == 400, malo
    assert (
        falso.peticiones("lista") and len(falso.peticiones()) == 2
    )  # nada salió hacia las URLs malas
