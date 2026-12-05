"""Pruebas del catálogo de modelos: datos, etiquetas, recomendados, medición y rutas HTTP.

La medición se prueba solo contra el proveedor falso (tests/proveedor_falso.py): ninguna de estas
pruebas toca un proveedor real ni gasta cupo.
"""

from __future__ import annotations

import asyncio
import copy
import json
import re
import time
from datetime import UTC, datetime, timedelta

import pytest
from proveedor_falso import error_http, lento, llamadas, ok
from servidor_real import PlanBReal

from planb import catalogo, config
from planb.catalogo import ErrorCatalogo

MODELO = ("groq", "openai/gpt-oss-20b")
OTRO = ("groq", "openai/gpt-oss-120b")

CODIGO_BUENO = (
    "```python\n"
    "def es_palindromo(texto: str) -> bool:\n"
    "    limpio = [c.lower() for c in texto if c.isalnum()]\n"
    "    return limpio == limpio[::-1]\n"
    "```"
)
JSON_BUENO = '{"saludo": "hola mundo", "cantidad": 3, "colores": ["rojo", "verde", "azul"]}'
CLIMA = llamadas({"nombre": "obtener_clima", "args": {"ciudad": "Valparaíso", "unidad": "celsius"}})


def pasos_buenos() -> list[dict]:
    """Una respuesta correcta por prueba, en el orden en que `medir` las hace."""
    return [
        ok("listo"),
        CLIMA,
        ok(JSON_BUENO),
        ok(CODIGO_BUENO),
        ok("7 x 1250 = 8750; menos 500 = 8250; 10000 - 8250 = 1750.\nRESPUESTA: 1750"),
    ]


@pytest.fixture(autouse=True)
def sin_pausas(monkeypatch):
    """Las esperas entre peticiones no deben dormir de verdad en las pruebas."""

    async def dormir(_s: float) -> None:
        await asyncio.sleep(0)

    monkeypatch.setattr(catalogo, "_dormir", dormir)


@pytest.fixture(autouse=True)
def limpiar_estado_servidor():
    yield
    ev = catalogo._MED.get("cancelar")
    if ev is not None:
        ev.set()
    catalogo._MED.update(corriendo=False, tarea=None, cancelar=None, resumen=None, error=None)


def ahora_iso(dias_atras: float = 0.0) -> str:
    return (datetime.now(UTC) - timedelta(days=dias_atras)).isoformat(timespec="seconds")


def medida(*, agente=True, codigo=True, razon=True, formato=True, primer=0.4, dias=0.0, **kw):
    """Una entrada de medidas.json como la escribe `medir`."""

    def p(valor, **extra):
        return {"ok": valor, "razon": None if valor else "mal", "transitorio": False, **extra}

    pruebas = {
        "latencia": p(True, primer_token_s=primer, total_s=primer + 0.2, s=primer + 0.2),
        "herramientas": p(agente),
        "formato": p(formato),
        "codigo": p(codigo),
        "razonamiento": p(razon),
    }
    return {"fecha": ahora_iso(dias), "estado": "ok", "pruebas": pruebas, **kw}


def medidas_guardadas() -> dict:
    ruta = config.home() / "medidas.json"
    return json.loads(ruta.read_text(encoding="utf-8"))["modelos"]


# --- el catálogo ----------------------------------------------------------------------------


def test_el_catalogo_real_es_valido_y_completo():
    doc = catalogo.cargar_catalogo()
    assert catalogo.validar_catalogo(doc) == []
    assert doc["version"] == 1 and doc["revisado"]
    assert len(doc["modelos"]) >= 100
    proveedores = {m["provider"] for m in doc["modelos"]}
    assert proveedores == {
        "groq",
        "gemini",
        "mistral",
        "cohere",
        "cloudflare",
        "openrouter",
        "nvidia",
        "omniroute",
    }


def test_ids_unicos_y_etiquetas_dentro_del_conjunto():
    doc = catalogo.cargar_catalogo()
    pares = [(m["provider"], m["id"]) for m in doc["modelos"]]
    assert len(pares) == len(set(pares))
    validas = set(catalogo.ETIQUETAS)
    assert len(validas) == 11
    for m in doc["modelos"]:
        assert set(m["etiquetas"]) <= validas, m["id"]
        assert 2 <= len(m["bueno_para"].split()) <= 5, m["id"]
        assert m["fuente"].startswith("https://"), m["id"]


def test_lo_no_verificado_lo_dice_en_la_nota_o_en_el_texto():
    sin_verificar = [m for m in catalogo.cargar_catalogo()["modelos"] if not m["verificado"]]
    assert sin_verificar
    for m in sin_verificar:
        assert m.get("nota") or "sin evaluar" in m["bueno_para"] or m.get("alias_de"), m["id"]
        assert m["bueno_para"] != "", m["id"]


def test_no_hay_retirados_ni_no_chat_en_el_catalogo():
    ids = {(m["provider"], m["id"]) for m in catalogo.cargar_catalogo()["modelos"]}
    # Retirados de NVIDIA desde 2026-08-26 (revisión del 2026-10-08)
    assert ("nvidia", "meta/llama-3.3-70b-instruct") not in ids
    assert ("nvidia", "meta/llama-3.1-8b-instruct") not in ids
    chat_no = re.compile(
        r"embed|whisper|tts|guard|moderat|reward|rerank|flux|stable-diffusion", re.I
    )
    for _, i in ids:
        assert not chat_no.search(i), i


def test_los_excluidos_no_estan_en_modelos():
    doc = catalogo.cargar_catalogo()
    modelos = {(m["provider"], m["id"]) for m in doc["modelos"]}
    for x in doc["excluidos"]:
        assert (x["provider"], x["id"]) not in modelos
        assert x["motivo"].strip()


def test_cargar_catalogo_devuelve_una_copia():
    a = catalogo.cargar_catalogo()
    a["modelos"].clear()
    assert len(catalogo.cargar_catalogo()["modelos"]) > 0


@pytest.mark.parametrize(
    "cambio, texto",
    [
        (lambda m: m.update(etiquetas=["inventada"]), "etiquetas"),
        (lambda m: m.update(bueno_para="uno"), "bueno_para"),
        (lambda m: m.update(bueno_para="una dos tres cuatro cinco seis"), "bueno_para"),
        (lambda m: m.update(fuente="http://x"), "https"),
        (lambda m: m.update(provider="nadie"), "proveedor"),
        (lambda m: m.update(estado="raro"), "estado"),
        (lambda m: m.pop("nombre"), "nombre"),
        (lambda m: m.update(etiquetas=["agente"], herramientas=False), "agente"),
        (lambda m: m.update(etiquetas=["visión"], entrada=["texto"]), "visión"),
        (lambda m: m.update(contexto=2_000_000, etiquetas=[]), "contexto largo"),
        (lambda m: m.update(estado="por_retirar", etiquetas=[]), "retiro"),
    ],
)
def test_el_validador_rechaza_entradas_malas(cambio, texto):
    doc = catalogo.cargar_catalogo()
    m = doc["modelos"][0]
    m.update(
        contexto=1000, herramientas=True, espanol=True, entrada=["texto"], etiquetas=["general"]
    )
    m.pop("retiro", None)
    cambio(m)
    errores = catalogo.validar_catalogo(doc)
    assert any(texto in e for e in errores), errores


def test_el_validador_detecta_ids_repetidos_y_entradas_que_no_son_objetos():
    doc = catalogo.cargar_catalogo()
    doc["modelos"].append(copy.deepcopy(doc["modelos"][0]))
    assert any("repetido" in e for e in catalogo.validar_catalogo(doc))
    assert catalogo.validar_catalogo([]) == ["el catálogo no es un objeto JSON"]
    assert catalogo.validar_catalogo({"etiquetas": list(catalogo.ETIQUETAS), "modelos": []})


def test_un_catalogo_danado_da_un_error_en_tres_partes(monkeypatch, tmp_path):
    malo = tmp_path / "catalogo.json"
    malo.write_text("{no es json", encoding="utf-8")
    monkeypatch.setattr(catalogo, "RUTA_CATALOGO", malo)
    monkeypatch.setattr(catalogo, "_cache_catalogo", None)
    try:
        with pytest.raises(ErrorCatalogo) as e:
            catalogo.cargar_catalogo()
        assert e.value.que and e.value.por_que and e.value.como
        assert str(e.value).count("\n") == 2
    finally:
        monkeypatch.undo()
        catalogo._cache_catalogo = None


# --- etiqueta e info ------------------------------------------------------------------------


def test_etiqueta_sin_medicion_muestra_solo_el_catalogo():
    e = catalogo.etiqueta(*MODELO, medidas={})
    assert e == catalogo.info(*MODELO, medidas={})["bueno_para"].replace("(", ", ").replace(")", "")
    assert "✓" not in e and "agente" not in e.split("·")[-1]
    assert catalogo.info(*MODELO, medidas={})["insignias"] == []


def test_etiqueta_con_medicion_agrega_insignias_medidas():
    meds = {"groq|openai/gpt-oss-20b": medida(primer=0.4)}
    e = catalogo.etiqueta(*MODELO, medidas=meds)
    assert "agente ✓" in e and "código ✓" in e and "rápido" in e
    assert e.startswith(catalogo.etiqueta(*MODELO, medidas={}))


def test_etiqueta_no_anida_parentesis():
    for m in catalogo.cargar_catalogo()["modelos"]:
        e = catalogo.etiqueta(m["provider"], m["id"], medidas={})
        assert "(" not in e and ")" not in e, m["id"]


def test_modelo_desconocido_sale_sin_evaluar():
    assert catalogo.etiqueta("groq", "modelo/que-no-existe", medidas={}) == "sin evaluar"
    ficha = catalogo.info("groq", "modelo/que-no-existe", medidas={})
    assert (
        ficha["en_catalogo"] is False and ficha["etiquetas"] == [] and ficha["verificado"] is False
    )


def test_una_medicion_vencida_no_da_insignias():
    meds = {"groq|openai/gpt-oss-20b": medida(dias=45)}
    assert catalogo.insignias(*MODELO, medidas=meds) == []
    assert "✓" not in catalogo.etiqueta(*MODELO, medidas=meds)


def test_agente_descartado_y_retirado():
    meds = {
        "groq|openai/gpt-oss-20b": medida(agente=False),
        "groq|openai/gpt-oss-120b": {"fecha": ahora_iso(), "estado": "retirado", "pruebas": {}},
    }
    textos = [i["texto"] for i in catalogo.insignias(*MODELO, medidas=meds)]
    assert "agente ✗" in textos and "agente ✓" not in textos
    assert catalogo.insignias(*OTRO, medidas=meds) == [
        {"clave": "retirado", "texto": "retirado", "ok": False}
    ]


def test_un_fallo_transitorio_no_descarta_el_agente():
    m = medida()
    m["pruebas"]["herramientas"] = {"ok": False, "razon": "límite", "transitorio": True}
    textos = [
        i["texto"] for i in catalogo.insignias(*MODELO, medidas={"groq|openai/gpt-oss-20b": m})
    ]
    assert "agente ✗" not in textos and "agente ✓" not in textos


def test_clases_de_velocidad():
    assert catalogo.clase_velocidad(None) is None
    assert catalogo.clase_velocidad(0.3) == "rápido"
    assert catalogo.clase_velocidad(3.0) == "medio"
    assert catalogo.clase_velocidad(9.0) == "lento"


def test_medidas_danadas_se_leen_como_vacias():
    casa = config.home()
    casa.mkdir(parents=True, exist_ok=True)
    (casa / "medidas.json").write_text("{roto", encoding="utf-8")
    assert catalogo.leer_medidas() == {}
    (casa / "medidas.json").write_text('{"modelos": 3}', encoding="utf-8")
    assert catalogo.leer_medidas() == {}
    assert catalogo.etiqueta(*MODELO)  # no revienta


# --- recomendados ---------------------------------------------------------------------------


TAREAS = [t for t in catalogo.ETIQUETAS if t != "general"]


def test_recomendados_sin_claves_esta_vacio():
    rec = catalogo.recomendados(medidas={})
    assert set(rec) == set(TAREAS)
    assert all(v == [] for v in rec.values())


def test_recomendados_solo_usa_proveedores_pedidos():
    rec = catalogo.recomendados(proveedores_ok={"groq"}, medidas={})
    assert rec["código"] and rec["agente"]
    for filas in rec.values():
        assert {f["provider"] for f in filas} <= {"groq"}


def test_recomendados_respeta_el_maximo_por_proveedor_y_la_tarea():
    rec = catalogo.recomendados(proveedores_ok=set(config.PROVEEDORES), medidas={}, por_tarea=4)
    for tarea, filas in rec.items():
        assert len(filas) <= 4
        por = {}
        for f in filas:
            por[f["provider"]] = por.get(f["provider"], 0) + 1
            assert tarea in catalogo.info(f["provider"], f["model"], medidas={})["etiquetas"]
        assert max(por.values(), default=0) <= catalogo.MAX_POR_PROVEEDOR


def test_recomendados_no_incluye_pago_ni_descontinuados():
    rec = catalogo.recomendados(proveedores_ok={"cloudflare", "mistral"}, medidas={})
    for filas in rec.values():
        for f in filas:
            ficha = catalogo.info(f["provider"], f["model"], medidas={})
            assert ficha.get("gratis") is not False
            assert ficha["estado"] != "descontinuado"


def test_las_mediciones_reordenan_y_descartan():
    meds = {
        "groq|openai/gpt-oss-20b": medida(),
        "groq|openai/gpt-oss-120b": medida(agente=False, dias=1),
    }
    # el 120b falló la herramienta de verdad: no se recomienda para agente
    rec = catalogo.recomendados(proveedores_ok={"groq"}, medidas=meds)
    modelos = [f["model"] for f in rec["agente"]]
    assert modelos[0] == "openai/gpt-oss-20b"
    assert "openai/gpt-oss-120b" not in modelos
    assert rec["agente"][0]["medido"] is True
    assert "Medido aquí" in rec["agente"][0]["motivo"]


def test_lo_no_medido_dice_que_es_de_la_documentacion():
    rec = catalogo.recomendados(proveedores_ok={"groq"}, medidas={})
    f = rec["razonamiento"][0]
    assert f["medido"] is False and "sin medir" in f["motivo"]


def test_un_modelo_retirado_medido_sale_de_los_recomendados():
    meds = {
        f"groq|{i}": {"fecha": ahora_iso(), "estado": "retirado", "pruebas": {}}
        for i in ("openai/gpt-oss-20b", "openai/gpt-oss-120b", "qwen/qwen3.8-27b")
    }
    rec = catalogo.recomendados(proveedores_ok={"groq"}, medidas=meds)
    assert all(v == [] for v in rec.values())


def test_los_vivos_filtran_lo_que_el_proveedor_ya_no_ofrece():
    vivos = {"groq": (["openai/gpt-oss-20b"], "vivo")}
    rec = catalogo.recomendados(vivos=vivos, proveedores_ok={"groq"}, medidas={})
    assert {f["model"] for f in rec["agente"]} == {"openai/gpt-oss-20b"}
    # con lista «sugerida» no se filtra
    sug = {"groq": (["openai/gpt-oss-20b"], "sugerido")}
    rec2 = catalogo.recomendados(vivos=sug, proveedores_ok={"groq"}, medidas={})
    assert len({f["model"] for f in rec2["agente"]}) > 1


def test_el_modelo_por_retirar_baja_y_vencido_desaparece(monkeypatch):
    ent = next(
        m for m in catalogo.cargar_catalogo()["modelos"] if m["id"] == "poolside/laguna-s-2.1:free"
    )
    tarea = ent["etiquetas"][0]
    retiro = datetime.fromisoformat(ent["retiro"]).replace(tzinfo=UTC).timestamp()
    monkeypatch.setattr(catalogo, "_ahora", lambda: retiro - 90 * 86400)
    lejos = catalogo._puntaje(ent, tarea, None)[0]
    monkeypatch.setattr(catalogo, "_ahora", lambda: retiro - 10 * 86400)
    cerca, motivo = catalogo._puntaje(ent, tarea, None)
    assert cerca < lejos - 40 and ent["retiro"] in motivo
    monkeypatch.setattr(catalogo, "_ahora", lambda: retiro + 86400)
    assert catalogo._puntaje(ent, tarea, None) is None


def test_recomendados_usa_la_salud_real_de_los_proveedores(falso):
    rec = catalogo.recomendados(medidas={})
    assert rec["código"], "con claves en todos los proveedores debe haber candidatos"
    assert {f["provider"] for f in rec["código"]} <= {
        p for p, v in config.PROVEEDORES.items() if not v.local
    }
    assert "groq" in catalogo._proveedores_sanos()


# --- listar ---------------------------------------------------------------------------------


def test_combinar_vivo_quita_excluidos_y_marca_los_desconocidos():
    ids = [
        "openai/gpt-oss-20b",
        "canopylabs/orpheus-v1-english",
        "modelo/raro",
        "openai/gpt-oss-120b",
    ]
    filas = catalogo.combinar("groq", ids, "vivo", medidas={})
    por_id = {f["id"]: f for f in filas}
    assert "canopylabs/orpheus-v1-english" not in por_id
    assert por_id["modelo/raro"]["en_catalogo"] is False
    assert por_id["modelo/raro"]["etiqueta"] == "sin evaluar"
    assert por_id["modelo/raro"]["medido"] is None and por_id["modelo/raro"]["insignias"] == []
    assert set(por_id) == {"openai/gpt-oss-20b", "openai/gpt-oss-120b", "modelo/raro"}
    # los desconocidos van detrás de los catalogados vigentes
    assert filas[-1]["id"] == "modelo/raro"
    assert filas[0]["recomendado"] is True


def test_combinar_sugerido_agrega_los_del_catalogo():
    filas = catalogo.combinar("cloudflare", ["@cf/openai/gpt-oss-20b"], "sugerido", medidas={})
    assert len(filas) >= 20
    assert all(f["origen"] == "sugerido" for f in filas)
    assert len({f["id"] for f in filas}) == len(filas)


def test_combinar_manda_los_de_pago_y_retirados_al_final():
    filas = catalogo.combinar("cloudflare", [], "sugerido", medidas={})
    pago = [i for i, f in enumerate(filas) if f["gratis"] is False]
    libres = [
        i for i, f in enumerate(filas) if f["gratis"] is not False and f["estado"] == "vigente"
    ]
    assert pago and libres and max(libres) < min(pago)


async def test_listar_cruza_la_lista_viva_con_el_catalogo(falso):
    falso.modelos("groq", ["openai/gpt-oss-20b", "modelo/nuevo-2027"])
    filas = await catalogo.listar("groq")
    assert [f["id"] for f in filas] == ["openai/gpt-oss-20b", "modelo/nuevo-2027"]
    assert filas[0]["origen"] == "vivo"


# --- verificadores de la batería ------------------------------------------------------------


@pytest.mark.parametrize(
    "texto, esperado",
    [
        (JSON_BUENO, True),
        ("```json\n" + JSON_BUENO + "\n```", True),
        ("Claro: " + JSON_BUENO, True),
        ('{"saludo": "hola mundo", "cantidad": "3", "colores": ["rojo", "verde", "azul"]}', False),
        ('{"saludo": "hola mundo", "cantidad": 3, "colores": ["verde", "rojo", "azul"]}', False),
        ('{"saludo": "hola mundo", "cantidad": 3.0, "colores": ["rojo", "verde", "azul"]}', False),
        ('{"saludo": "hola mundo", "cantidad": true, "colores": ["rojo", "verde", "azul"]}', False),
        ('{"saludo": "hola mundo", "cantidad": 3}', False),
        ("no hay json", False),
        ("{roto", False),
        ("[1, 2, 3]", False),
    ],
)
def test_verificar_formato(texto, esperado):
    assert catalogo.verificar_formato(texto)[0] is esperado


@pytest.mark.parametrize(
    "texto, esperado",
    [
        ("RESPUESTA: 1750", True),
        ("8250 y 8750... RESPUESTA: 1.750", True),
        ("RESPUESTA: $1750", True),
        ("RESPUESTA: 1750.", True),
        ("La respuesta es 1750", True),
        ("RESPUESTA: 1,750", True),
        ("RESPUESTA: 1500", False),
        ("RESPUESTA: 1750\nPerdón, RESPUESTA: 1850", False),
        ("sin números", False),
    ],
)
def test_verificar_razonamiento(texto, esperado):
    assert catalogo.verificar_razonamiento(texto)[0] is esperado


def test_verificar_herramienta():
    bien = [
        {
            "id": "1",
            "nombre": "obtener_clima",
            "args": {"ciudad": "Valparaíso", "unidad": "celsius"},
        }
    ]
    assert catalogo.verificar_herramienta(bien)[0] is True
    assert catalogo.verificar_herramienta([])[0] is False
    assert catalogo.verificar_herramienta([{**bien[0], "nombre": "otra"}])[0] is False
    assert (
        catalogo.verificar_herramienta(
            [{**bien[0], "args": {"ciudad": "Lima", "unidad": "celsius"}}]
        )[0]
        is False
    )
    assert (
        catalogo.verificar_herramienta(
            [{**bien[0], "args": {"ciudad": "valparaiso", "unidad": "kelvin"}}]
        )[0]
        is False
    )
    assert catalogo.verificar_herramienta([{**bien[0], "args_invalidos": True}])[0] is False
    assert catalogo.verificar_herramienta([{**bien[0], "args": "texto"}])[0] is False


def test_ejecutar_codigo_bueno_y_malo():
    assert catalogo.ejecutar_codigo(catalogo.extraer_codigo(CODIGO_BUENO)) == (True, None)
    mal = "def es_palindromo(t):\n    return True\n"
    ok_, razon = catalogo.ejecutar_codigo(mal)
    assert not ok_ and "incorrecto" in razon
    ok_, razon = catalogo.ejecutar_codigo("def otra(t):\n    return True\n")
    assert not ok_ and "es_palindromo" in razon
    assert catalogo.ejecutar_codigo("def es_palindromo(t:\n")[0] is False
    ok_, razon = catalogo.ejecutar_codigo("def es_palindromo(t):\n    return 1 / 0\n")
    assert not ok_


def test_ejecutar_codigo_corta_los_bucles_infinitos():
    t0 = time.monotonic()
    ok_, razon = catalogo.ejecutar_codigo(
        "def es_palindromo(t):\n    while True:\n        pass\n", limite_s=1.0
    )
    assert not ok_ and "tardó demasiado" in razon
    assert time.monotonic() - t0 < 5


@pytest.mark.parametrize(
    "codigo",
    [
        "import os\ndef es_palindromo(t):\n    return os.getcwd() == ''\n",
        "import socket\ndef es_palindromo(t):\n    return True\n",
        "from subprocess import run\ndef es_palindromo(t):\n    return True\n",
        "def es_palindromo(t):\n    return open('x', 'w') is None\n",
        "def es_palindromo(t):\n    return eval('1') == 1\n",
        "def es_palindromo(t):\n    return __import__('os') is None\n",
        "def es_palindromo(t):\n    return t.__class__ is None\n",
        "def es_palindromo(t):\n    return getattr(t, 'x', 1) == 1\n",
    ],
)
def test_ejecutar_codigo_rechaza_lo_peligroso(codigo):
    ok_, razon = catalogo.ejecutar_codigo(codigo)
    assert ok_ is False and razon


def test_ejecutar_codigo_no_escribe_ni_lee_el_entorno(tmp_path, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_NO_DEBE_VERSE_1234567890")
    centinela = tmp_path / "creado.txt"
    codigo = (
        f"def es_palindromo(t):\n    f = [c for c in {str(centinela)!r}]\n    return t == t[::-1]\n"
    )
    assert catalogo.ejecutar_codigo(codigo)[0] in (True, False)
    assert not centinela.exists()


# --- medir() contra el proveedor falso ------------------------------------------------------


async def test_medir_todo_bien_guarda_medidas_y_da_las_insignias(falso):
    falso.programar("groq", *pasos_buenos())
    eventos = []
    r = await catalogo.medir(modelos=[MODELO], progreso=eventos.append, con_pausas=False)
    assert r["modelos"] == 1 and r["medidos"] == 1 and r["peticiones"] == 5
    assert r["estados"] == {"ok": 1} and r["cancelada"] is False
    m = medidas_guardadas()["groq|openai/gpt-oss-20b"]
    assert m["estado"] == "ok"
    assert {n: p["ok"] for n, p in m["pruebas"].items()} == dict.fromkeys(
        catalogo.ORDEN_PRUEBAS, True
    )
    assert m["pruebas"]["latencia"]["primer_token_s"] is not None
    textos = [i["texto"] for i in catalogo.insignias(*MODELO)]
    assert "agente ✓" in textos and "código ✓" in textos
    assert eventos[0]["tipo"] == "inicio" and eventos[-1]["tipo"] == "fin"
    assert any(e["tipo"] == "prueba" and e["prueba"] == "codigo" for e in eventos)
    # las peticiones salen en español, una por prueba, con la herramienta solo en la suya
    cuerpos = [p["cuerpo"] for p in falso.peticiones("groq")]
    assert len(cuerpos) == 5
    assert sum(1 for c in cuerpos if c.get("tools")) == 1
    assert all(c["model"] == "openai/gpt-oss-20b" for c in cuerpos)


async def test_medir_no_filtra_claves_ni_texto_del_servidor(falso):
    falso.programar("groq", error_http(429, eco_clave=True, mensaje="NO_LO_MUESTRES"))
    eventos = []
    r = await catalogo.medir(modelos=[MODELO], progreso=eventos.append, con_pausas=False)
    todo = json.dumps(r) + json.dumps(eventos) + (config.home() / "medidas.json").read_text("utf-8")
    assert "clave-falsa" not in todo and "NO_LO_MUESTRES" not in todo


async def test_medir_registra_el_429_como_limite(falso):
    falso.programar("groq", error_http(429, retry_after="1"))
    r = await catalogo.medir(modelos=[MODELO], con_pausas=False)
    m = medidas_guardadas()["groq|openai/gpt-oss-20b"]
    assert m["estado"] == "limite" and r["estados"] == {"limite": 1}
    lat = m["pruebas"]["latencia"]
    assert lat["ok"] is False and lat["transitorio"] is True and "límite" in lat["razon"]
    assert len(falso.peticiones("groq")) == 1, "tras un 429 no sigue con el mismo modelo"
    assert catalogo.insignias(*MODELO) == []


async def test_medir_se_detiene_si_el_proveedor_sigue_limitando(falso):
    falso.programar("groq", defecto=error_http(429))
    r = await catalogo.medir(modelos=[MODELO, OTRO, ("groq", "qwen/qwen3.8-27b")], con_pausas=False)
    assert r["proveedores"]["groq"]["parado"]
    assert "limita" in r["proveedores"]["groq"]["parado"]
    assert r["peticiones"] <= 3


async def test_medir_registra_el_503_como_error_transitorio(falso):
    falso.programar("groq", error_http(503))
    await catalogo.medir(modelos=[MODELO], con_pausas=False)
    lat = medidas_guardadas()["groq|openai/gpt-oss-20b"]["pruebas"]["latencia"]
    assert lat["ok"] is False and lat["transitorio"] is True and "503" in lat["razon"]
    assert medidas_guardadas()["groq|openai/gpt-oss-20b"]["estado"] == "error"


async def test_medir_marca_retirado_con_404(falso):
    falso.programar("groq", error_http(404, "The model does not exist"))
    r = await catalogo.medir(modelos=[MODELO], con_pausas=False)
    m = medidas_guardadas()["groq|openai/gpt-oss-20b"]
    assert m["estado"] == "retirado" and r["retirados"] == ["groq|openai/gpt-oss-20b"]
    assert "retirado" in m["pruebas"]["latencia"]["razon"]
    assert catalogo.insignias(*MODELO)[0]["texto"] == "retirado"
    # y desaparece de los recomendados
    rec = catalogo.recomendados(proveedores_ok={"groq"})
    assert "openai/gpt-oss-20b" not in {f["model"] for v in rec.values() for f in v}


async def test_medir_410_tambien_cuenta_como_retirado(falso):
    falso.programar("groq", error_http(410))
    await catalogo.medir(modelos=[MODELO], con_pausas=False)
    assert medidas_guardadas()["groq|openai/gpt-oss-20b"]["estado"] == "retirado"


async def test_medir_con_timeout_no_cuelga(falso, monkeypatch):
    monkeypatch.setitem(catalogo.LIMITE_PRUEBA_S, "latencia", 0.4)
    falso.programar("groq", lento(6, "listo"))
    t0 = time.monotonic()
    await catalogo.medir(modelos=[MODELO], con_pausas=False)
    assert time.monotonic() - t0 < 4
    lat = medidas_guardadas()["groq|openai/gpt-oss-20b"]["pruebas"]["latencia"]
    assert (
        lat["ok"] is False and lat["transitorio"] is True and "tardó más de 0.4 s" in lat["razon"]
    )


async def test_medir_para_si_la_clave_es_rechazada(falso):
    falso.programar("groq", defecto=error_http(401))
    modelos = [MODELO, OTRO, ("groq", "qwen/qwen3.8-27b"), ("groq", "allam-2-7b")]
    r = await catalogo.medir(modelos=modelos, con_pausas=False)
    assert "clave" in r["proveedores"]["groq"]["parado"]
    assert r["peticiones"] <= 2, "con la clave rechazada no se insiste"


async def test_medir_respeta_el_tope_de_peticiones(falso, monkeypatch):
    monkeypatch.setitem(catalogo.TOPE_PETICIONES, "groq", 3)
    falso.programar("groq", *pasos_buenos())
    r = await catalogo.medir(modelos=[MODELO, OTRO], con_pausas=False)
    assert r["peticiones"] == 3
    assert "tope" in r["proveedores"]["groq"]["parado"]


async def test_medir_no_pasa_de_dos_en_paralelo_por_proveedor(falso):
    falso.programar("groq", defecto=ok("listo", demora_chunk_s=0.06))
    modelos = [MODELO, OTRO, ("groq", "qwen/qwen3.8-27b"), ("groq", "allam-2-7b")]
    maximo = 0

    async def vigilar():
        nonlocal maximo
        while True:
            maximo = max(maximo, falso.abiertas)
            await asyncio.sleep(0.01)

    v = asyncio.create_task(vigilar())
    try:
        await catalogo.medir(modelos=modelos, con_pausas=False)
    finally:
        v.cancel()
    assert 1 <= maximo <= catalogo.PARALELO_POR_PROVEEDOR


async def test_medir_respeta_el_intervalo_entre_peticiones(falso, monkeypatch):
    esperas: list[float] = []

    async def dormir(s: float) -> None:
        esperas.append(s)

    monkeypatch.setattr(catalogo, "_dormir", dormir)
    falso.programar("groq", *pasos_buenos())
    await catalogo.medir(modelos=[MODELO], con_pausas=True)
    assert len(esperas) >= 4 and all(0 < s <= catalogo.INTERVALO_S["groq"] for s in esperas)


async def test_medir_se_puede_cancelar_con_el_evento(falso):
    falso.programar("groq", defecto=lento(10, "listo"))
    ev = asyncio.Event()
    tarea = asyncio.create_task(
        catalogo.medir(modelos=[MODELO, OTRO], cancelar=ev, con_pausas=False)
    )
    await asyncio.sleep(0.5)
    t0 = time.monotonic()
    ev.set()
    r = await asyncio.wait_for(tarea, 5)
    assert r["cancelada"] is True
    assert time.monotonic() - t0 < 3
    assert r["estados"] == {} or "ok" not in r["estados"]


async def test_cancelar_la_tarea_conserva_lo_medido(falso):
    # El primer modelo termina bien; el segundo queda colgado y se cancela la tarea entera.
    falso.programar("groq", *pasos_buenos(), defecto=lento(10, "listo"))
    primero = asyncio.create_task(catalogo.medir(modelos=[MODELO], con_pausas=False))
    await primero
    antes = medidas_guardadas()
    tarea = asyncio.create_task(catalogo.medir(modelos=[OTRO], con_pausas=False))
    await asyncio.sleep(0.4)
    tarea.cancel()
    with pytest.raises(asyncio.CancelledError):
        await tarea
    despues = medidas_guardadas()
    assert antes["groq|openai/gpt-oss-20b"] == despues["groq|openai/gpt-oss-20b"]
    assert not list(config.home().glob(".medidas-*.tmp"))


async def test_un_fallo_transitorio_no_borra_un_resultado_bueno(falso):
    config.home().mkdir(parents=True, exist_ok=True)
    previo = medida()
    (config.home() / "medidas.json").write_text(
        json.dumps({"version": 1, "modelos": {"groq|openai/gpt-oss-20b": previo}}), "utf-8"
    )
    falso.programar("groq", error_http(503))
    await catalogo.medir(modelos=[MODELO], con_pausas=False)
    pruebas = medidas_guardadas()["groq|openai/gpt-oss-20b"]["pruebas"]
    assert pruebas["latencia"]["ok"] is True
    assert pruebas["herramientas"]["ok"] is True


async def test_medir_sin_modelos_elige_los_catalogados_con_clave(falso):
    falso.modelos("groq", ["openai/gpt-oss-20b", "modelo/nuevo-2027"])
    plan = await catalogo._plan(["groq"], None, {}, False, False)
    assert plan == {"groq": ["openai/gpt-oss-20b"]}, (
        "solo catalogados y vivos; los alias y sin etiquetas no"
    )
    # recién medido: se salta salvo que se pida repetir
    fresco = {"groq|openai/gpt-oss-20b": medida()}
    assert await catalogo._plan(["groq"], None, fresco, False, False) == {}
    assert await catalogo._plan(["groq"], None, fresco, True, False) == {
        "groq": ["openai/gpt-oss-20b"]
    }


async def test_medir_sin_clave_explica_que_hacer(falso, monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    with pytest.raises(ErrorCatalogo) as e:
        await catalogo.medir(["groq"], con_pausas=False)
    assert "clave" in e.value.que.lower() and e.value.como
    with pytest.raises(ErrorCatalogo):
        await catalogo.medir(["ollama"], con_pausas=False)
    with pytest.raises(ErrorCatalogo):
        await catalogo.medir(modelos=[("nadie", "x")], con_pausas=False)


async def test_un_callback_de_progreso_roto_no_frena_la_medicion(falso):
    def malo(_ev):
        raise RuntimeError("boom")

    falso.programar("groq", *pasos_buenos())
    r = await catalogo.medir(modelos=[MODELO], progreso=malo, con_pausas=False)
    assert r["medidos"] == 1


async def test_medidas_json_se_escribe_atomicamente(falso, monkeypatch):
    falso.programar("groq", *pasos_buenos())
    llamadas_replace = []
    real = catalogo.Path.replace

    def espia(self, destino):
        llamadas_replace.append((self.name, str(destino)))
        return real(self, destino)

    monkeypatch.setattr(catalogo.Path, "replace", espia)
    await catalogo.medir(modelos=[MODELO], con_pausas=False)
    suyas = [(n, d) for n, d in llamadas_replace if d.endswith("medidas.json")]
    assert suyas and all(n.startswith(".medidas-") for n, _ in suyas)
    assert not list(config.home().glob(".medidas-*"))


# --- línea de comandos ----------------------------------------------------------------------


def test_cli_medir_un_modelo(falso, capsys):
    falso.programar("groq", *pasos_buenos())
    codigo = catalogo.cli_medir(["--modelo", "groq", "openai/gpt-oss-20b"])
    salida = capsys.readouterr().out
    assert codigo == 0
    assert "Midiendo 1 modelos" in salida and "groq/openai/gpt-oss-20b: ok" in salida
    assert "clave-falsa" not in salida
    assert "medidas.json" in salida


def test_cli_medir_sin_argumentos_del_modelo_explica(falso):
    with pytest.raises(ErrorCatalogo) as e:
        catalogo.cli_medir(["--modelo", "groq"])
    assert "Ejemplo" in e.value.como


def test_la_ayuda_del_comando_esta_documentada():
    assert "python -m planb medir" in catalogo.AYUDA_MEDIR
    assert "--repetir" in catalogo.AYUDA_MEDIR


# --- rutas HTTP (con la seguridad real del servidor) ----------------------------------------


@pytest.fixture
def con_catalogo(falso):
    p = PlanBReal()
    catalogo.registrar(p.app, p.estado)
    p.iniciar()
    c = p.cliente()
    yield p, c
    c.close()
    p.detener()


def esperar_fin(c, segundos: float = 15.0) -> dict:
    limite = time.monotonic() + segundos
    while time.monotonic() < limite:
        m = c.get("/api/catalogo", params={"proveedor": "groq"}).json()["medicion"]
        if not m["corriendo"]:
            return m
        time.sleep(0.05)
    raise AssertionError("la medición no terminó")


def test_ruta_catalogo_exige_cookie(con_catalogo):
    p, _ = con_catalogo
    anonimo = p.cliente(sesion=False)
    r = anonimo.get("/api/catalogo")
    assert r.status_code in (401, 403)
    anonimo.close()


def test_ruta_catalogo_lista_por_proveedor(con_catalogo, falso):
    _, c = con_catalogo
    falso.modelos("groq", ["openai/gpt-oss-20b", "modelo/raro"])
    r = c.get("/api/catalogo", params={"proveedor": "groq"})
    assert r.status_code == 200
    d = r.json()
    assert d["revisado"] and set(d["etiquetas"]) == set(catalogo.ETIQUETAS)
    assert [t["clave"] for t in d["tareas"]] == [k for k, _ in catalogo.TAREAS_UI]
    filas = d["proveedores"]["groq"]["modelos"]
    assert [f["id"] for f in filas] == ["openai/gpt-oss-20b", "modelo/raro"]
    assert filas[1]["etiqueta"] == "sin evaluar"
    assert d["medicion"]["corriendo"] is False
    assert "clave-falsa" not in r.text


def test_ruta_catalogo_todos_los_proveedores_y_proveedor_desconocido(con_catalogo):
    _, c = con_catalogo
    d = c.get("/api/catalogo").json()
    assert set(d["proveedores"]) == {p for p, v in config.PROVEEDORES.items() if not v.local}
    r = c.get("/api/catalogo", params={"proveedor": "nadie"})
    assert r.status_code == 404
    e = r.json()["error"]
    assert e["que"] and e["por_que"] and e["como"] and e["codigo"] == "proveedor"
    assert c.get("/api/catalogo", params={"proveedor": "ollama"}).status_code == 404


def test_ruta_recomendados(con_catalogo):
    _, c = con_catalogo
    d = c.get("/api/catalogo/recomendados").json()
    assert set(d["tareas"]) == set(TAREAS)
    assert d["tareas"]["código"] and "groq" in d["proveedores"]
    fila = d["tareas"]["código"][0]
    assert {"provider", "model", "nombre", "motivo", "medido", "etiqueta"} <= set(fila)


def test_ruta_recomendados_sin_claves_viene_vacia(con_catalogo, monkeypatch):
    _, c = con_catalogo
    for prov in config.PROVEEDORES.values():
        if prov.variable_clave:
            monkeypatch.delenv(prov.variable_clave, raising=False)
    d = c.get("/api/catalogo/recomendados").json()
    assert d["proveedores"] == [] and all(v == [] for v in d["tareas"].values())


def test_ruta_medir_exige_csrf_y_origen(con_catalogo):
    p, _ = con_catalogo
    sin_csrf = p.cliente()
    del sin_csrf.headers["X-Planb-CSRF"]
    r = sin_csrf.post(
        "/api/catalogo/medir", json={"modelos": [{"proveedor": "groq", "modelo": MODELO[1]}]}
    )
    assert r.status_code in (400, 403)
    ajeno = p.cliente()
    ajeno.headers["Origin"] = "http://sitio-ajeno.example"
    r = ajeno.post("/api/catalogo/medir", json={})
    assert r.status_code in (400, 403)
    sin_csrf.close()
    ajeno.close()
    assert catalogo._MED["corriendo"] is False


def test_ruta_medir_corre_en_segundo_plano_y_guarda(con_catalogo, falso):
    _, c = con_catalogo
    falso.modelos("groq", [MODELO[1]])
    falso.programar("groq", *pasos_buenos())
    r = c.post(
        "/api/catalogo/medir", json={"modelos": [{"proveedor": "groq", "modelo": MODELO[1]}]}
    )
    assert r.status_code == 202, r.text
    assert r.json()["iniciada"] is True and r.json()["total"] == 1
    m = esperar_fin(c)
    assert m["resumen"]["medidos"] == 1 and m["error"] is None
    fila = c.get("/api/catalogo", params={"proveedor": "groq"}).json()["proveedores"]["groq"][
        "modelos"
    ]
    ficha = next(f for f in fila if f["id"] == MODELO[1])
    assert any(i["clave"] == "agente" and i["ok"] for i in ficha["insignias"])
    assert "clave-falsa" not in json.dumps(m)


def test_ruta_medir_valida_el_cuerpo(con_catalogo):
    _, c = con_catalogo
    for cuerpo, codigo in [
        ({"proveedores": "groq"}, "validacion"),
        ({"proveedores": [1]}, "validacion"),
        ({"modelos": [{"proveedor": "groq"}]}, "validacion"),
        ({"modelos": "x"}, "validacion"),
        ({"repetir": "si"}, "validacion"),
    ]:
        r = c.post("/api/catalogo/medir", json=cuerpo)
        assert r.status_code == 400, cuerpo
        e = r.json()["error"]
        assert e["que"] and e["por_que"] and e["como"] and e["codigo"] == codigo
    r = c.post(
        "/api/catalogo/medir", content=b"[1,2]", headers={"Content-Type": "application/json"}
    )
    assert r.status_code == 400
    r = c.post("/api/catalogo/medir", json={"proveedores": ["ollama"]})
    assert r.status_code == 400 and r.json()["error"]["que"]
    assert catalogo._MED["corriendo"] is False


def test_ruta_medir_sin_claves_dice_que_no_hay_nada(con_catalogo, monkeypatch):
    _, c = con_catalogo
    for prov in config.PROVEEDORES.values():
        if prov.variable_clave:
            monkeypatch.delenv(prov.variable_clave, raising=False)
    r = c.post("/api/catalogo/medir", json={})
    assert r.status_code == 409 and r.json()["error"]["codigo"] == "nada_que_medir"


def test_ruta_medir_rechaza_una_segunda_corrida_y_se_cancela(con_catalogo, falso):
    _, c = con_catalogo
    falso.programar("groq", defecto=lento(10, "listo"))
    cuerpo = {"modelos": [{"proveedor": "groq", "modelo": MODELO[1]}]}
    assert c.post("/api/catalogo/medir", json=cuerpo).status_code == 202
    time.sleep(0.4)
    r2 = c.post("/api/catalogo/medir", json=cuerpo)
    assert r2.status_code == 409 and r2.json()["error"]["codigo"] == "medicion_en_curso"
    estado = c.get("/api/catalogo", params={"proveedor": "groq"}).json()["medicion"]
    assert estado["corriendo"] is True and estado["total"] == 1
    t0 = time.monotonic()
    assert c.post("/api/catalogo/medir", json={"cancelar": True}).status_code == 202
    m = esperar_fin(c, 8)
    assert m["resumen"]["cancelada"] is True and time.monotonic() - t0 < 6
    r3 = c.post("/api/catalogo/medir", json={"cancelar": True})
    assert r3.status_code == 409 and r3.json()["error"]["codigo"] == "sin_medicion"


def test_cancelar_medicion_sin_nada_en_curso_devuelve_false():
    assert catalogo.cancelar_medicion() is False
    assert catalogo.estado_medicion()["corriendo"] is False
