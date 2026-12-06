"""Pruebas de planb.chats: formato, escritura atómica, bloqueo y cierres bruscos."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest

from planb import chats, proyectos
from planb.proyectos import ErrorAlmacen, ErrorPlanB, ErrorValidacion, NoEncontrado

RAIZ_REPO = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def entorno(tmp_path, monkeypatch):
    home = tmp_path / "planb_home"
    usuario = tmp_path / "usuario"
    usuario.mkdir()
    monkeypatch.setenv("PLANB_HOME", str(home))
    monkeypatch.setenv("HOME", str(usuario))
    monkeypatch.setenv("USERPROFILE", str(usuario))
    monkeypatch.setenv("PLANB_PROYECTOS", str(usuario / "PlanB"))
    chats._cache_meta.clear()
    return types.SimpleNamespace(home=home, usuario=usuario, tmp=tmp_path)


@pytest.fixture
def proyecto(entorno):
    carpeta = entorno.tmp / "proyecto"
    carpeta.mkdir()
    return proyectos.crear_proyecto("Proyecto de prueba", str(carpeta))


def entorno_hijo(entorno) -> dict[str, str]:
    env = dict(os.environ)
    env.update(
        PLANB_HOME=str(entorno.home),
        HOME=str(entorno.usuario),
        USERPROFILE=str(entorno.usuario),
        PYTHONPATH=str(RAIZ_REPO),
        PYTHONDONTWRITEBYTECODE="1",
    )
    return env


def ruta_chat(p: proyectos.Proyecto, chat_id: str) -> Path:
    return p.dir_planb / "chats" / f"{chat_id}.json"


# ------------------------------------------------------------ forma y ciclo de vida


def test_crear_y_obtener_chat(proyecto):
    c = chats.crear_chat(proyecto.id)
    assert c["titulo"] == "Chat nuevo" and c["proyecto_id"] == proyecto.id and c["mensajes"] == []
    assert c["creado"].endswith("Z") and c["version"] == 1
    leido = chats.obtener_chat(c["id"])
    assert {"id", "proyecto_id", "titulo", "creado", "mensajes"} <= set(leido)
    assert leido["id"] == c["id"] and leido["mensajes"] == []
    assert chats.crear_chat(proyecto.id, "  Plan   del viaje ")["titulo"] == "Plan del viaje"


def test_json_legible_con_version_y_sin_escapes(proyecto):
    c = chats.crear_chat(proyecto.id, "Reunión ñandú")
    chats.agregar_mensaje(c["id"], {"rol": "user", "contenido": "¿Qué acción sigue? 🙂"})
    crudo = ruta_chat(proyecto, c["id"]).read_text(encoding="utf-8")
    assert "Reunión ñandú" in crudo and "¿Qué acción sigue? 🙂" in crudo  # no \uXXXX
    assert crudo.startswith("{\n  ") and crudo.endswith(
        "}\n"
    )  # indentado: se puede abrir en el bloc de notas
    assert json.loads(crudo)["version"] == 1


def test_agregar_mensaje_asigna_id_ts_y_conserva_campos(proyecto):
    c = chats.crear_chat(proyecto.id)
    herramientas = [
        {
            "id": "h1",
            "nombre": "leer_archivo",
            "args": {"ruta": "a.txt"},
            "resultado_resumen": "12 líneas",
            "estado": "ok",
        }
    ]
    alternativas = [
        {"proveedor": "groq", "modelo": "m", "texto": "uno", "error": None},
        {"proveedor": "gemini", "modelo": "n", "texto": "", "error": {"que": "falló"}},
    ]
    m1 = chats.agregar_mensaje(c["id"], {"rol": "user", "contenido": "hola"})
    m2 = chats.agregar_mensaje(
        c["id"],
        {
            "rol": "assistant",
            "contenido": "qué tal",
            "proveedor": "groq",
            "modelo": "m",
            "herramientas": herramientas,
            "alternativas": alternativas,
        },
    )
    assert m1["id"] != m2["id"] and m1["id"].startswith("m") and m2["ts"] >= m1["ts"]
    assert m1["herramientas"] == [] and m1["alternativas"] is None and m1["proveedor"] is None
    guardado = chats.obtener_chat(c["id"])["mensajes"]
    assert [m["id"] for m in guardado] == [m1["id"], m2["id"]]
    assert (
        guardado[1]["herramientas"] == herramientas and guardado[1]["alternativas"] == alternativas
    )
    assert guardado[1]["proveedor"] == "groq"


def test_el_mensaje_del_llamador_no_se_modifica(proyecto):
    c = chats.crear_chat(proyecto.id)
    original = {"rol": "user", "contenido": "x", "herramientas": [{"id": "a"}]}
    chats.agregar_mensaje(c["id"], original)
    assert original == {"rol": "user", "contenido": "x", "herramientas": [{"id": "a"}]}


@pytest.mark.parametrize(
    "malo",
    [
        {"rol": "sistema", "contenido": "x"},
        {"contenido": "x"},
        {"rol": "user", "contenido": 5},
        "texto suelto",
        None,
    ],
)
def test_mensaje_invalido(proyecto, malo):
    c = chats.crear_chat(proyecto.id)
    with pytest.raises(ErrorValidacion) as e:
        chats.agregar_mensaje(c["id"], malo)  # type: ignore[arg-type]
    assert e.value.que and e.value.por_que and e.value.como
    assert chats.obtener_chat(c["id"])["mensajes"] == []


def test_primer_mensaje_del_usuario_pone_titulo(proyecto):
    c = chats.crear_chat(proyecto.id)
    chats.agregar_mensaje(
        c["id"],
        {"rol": "user", "contenido": "# Ayúdame a ordenar mis facturas de 2026\nmás detalle"},
    )
    assert chats.obtener_chat(c["id"])["titulo"] == "Ayúdame a ordenar mis facturas de 2026"
    chats.agregar_mensaje(c["id"], {"rol": "user", "contenido": "otra cosa"})
    assert chats.obtener_chat(c["id"])["titulo"] == "Ayúdame a ordenar mis facturas de 2026"
    explicito = chats.crear_chat(proyecto.id, "Mi título")
    chats.agregar_mensaje(explicito["id"], {"rol": "user", "contenido": "hola"})
    assert chats.obtener_chat(explicito["id"])["titulo"] == "Mi título"


@pytest.mark.parametrize(
    ("texto", "esperado"),
    [
        ("", "Chat nuevo"),
        ("   \n  \n", "Chat nuevo"),
        ("hola", "hola"),
        ("\n\n  ## Resumen **del** `plan`  \nsegunda", "Resumen del plan"),
        ("a" * 200, "a" * 60 + "…"),
        ("palabra " * 20, "palabra palabra palabra palabra palabra palabra palabra…"),
        (
            "¿Cómo configuro el servidor de correo en mi VPS con Docker y nginx?",
            "¿Cómo configuro el servidor de correo en mi VPS con Docker…",
        ),
    ],
)
def test_titulo_automatico(texto, esperado):
    assert chats.titulo_automatico(texto) == esperado
    assert len(chats.titulo_automatico(texto)) <= 61


def test_reemplazar_ultimo_mensaje(proyecto):
    c = chats.crear_chat(proyecto.id)
    with pytest.raises(ErrorValidacion):
        chats.reemplazar_ultimo_mensaje(c["id"], {"rol": "assistant", "contenido": "x"})
    chats.agregar_mensaje(c["id"], {"rol": "user", "contenido": "pregunta"})
    parcial = chats.agregar_mensaje(c["id"], {"rol": "assistant", "contenido": "respue"})
    final = chats.reemplazar_ultimo_mensaje(
        c["id"],
        {
            "rol": "assistant",
            "contenido": "respuesta completa",
            "proveedor": "groq",
            "modelo": "gpt",
        },
    )
    assert final["id"] == parcial["id"] and final["ts"] == parcial["ts"]
    mensajes = chats.obtener_chat(c["id"])["mensajes"]
    assert (
        len(mensajes) == 2
        and mensajes[1]["contenido"] == "respuesta completa"
        and mensajes[1]["proveedor"] == "groq"
    )


def test_renombrar_y_borrar(proyecto, entorno):
    c = chats.crear_chat(proyecto.id)
    assert chats.renombrar_chat(c["id"], "  Nuevo   nombre ")["titulo"] == "Nuevo nombre"
    assert chats.obtener_chat(c["id"])["titulo"] == "Nuevo nombre"
    with pytest.raises(ErrorValidacion):
        chats.renombrar_chat(c["id"], "   ")
    chats.borrar_chat(c["id"])
    with pytest.raises(KeyError):
        chats.obtener_chat(c["id"])
    with pytest.raises(NoEncontrado):
        chats.borrar_chat(c["id"])
    restos = [
        f.name for f in (proyecto.dir_planb / "chats").iterdir() if not f.name.endswith(".lock")
    ]
    assert (
        restos == []
    )  # sin temporales (en Windows puede quedar un .lock vacío si otro lo tenía abierto)


def test_listar_chats_ordenado_con_resumen(proyecto):
    a = chats.crear_chat(proyecto.id, "Primero")
    b = chats.crear_chat(proyecto.id, "Segundo")
    vacio = chats.crear_chat(proyecto.id, "Vacío")
    time.sleep(
        0.005
    )  # los ts tienen resolución de 1 ms: sin pausa, a y vacío pueden empatar y el orden es azar
    chats.agregar_mensaje(a["id"], {"rol": "user", "contenido": "mensaje   largo " + "x" * 300})
    time.sleep(0.005)
    chats.agregar_mensaje(b["id"], {"rol": "assistant", "contenido": "respuesta\ncorta"})
    lista = chats.listar_chats(proyecto.id)
    assert [c["id"] for c in lista][:2] == [b["id"], a["id"]]
    por_id = {c["id"]: c for c in lista}
    assert por_id[b["id"]]["resumen"] == "respuesta corta"
    assert por_id[a["id"]]["resumen"].endswith("…") and len(por_id[a["id"]]["resumen"]) == 121
    assert por_id[vacio["id"]]["resumen"] == "" and por_id[vacio["id"]]["ts"] == vacio["creado"]
    assert all("mensajes" not in c and c["proyecto_id"] == proyecto.id for c in lista)
    # El caché se invalida al escribir.
    chats.agregar_mensaje(a["id"], {"rol": "user", "contenido": "nuevo"})
    assert chats.listar_chats(proyecto.id)[0]["id"] == a["id"]
    assert chats.listar_chats(proyecto.id)[0]["resumen"] == "nuevo"


def test_listar_chats_global_incluye_general_y_todos_los_proyectos(entorno, proyecto):
    otro = proyectos.crear_proyecto("Otro", str(entorno.tmp / "otro"))
    suelto = chats.crear_chat("general", "Suelto")
    c1, c2 = chats.crear_chat(proyecto.id), chats.crear_chat(otro.id)
    todos = chats.listar_chats()
    assert {c["id"] for c in todos} == {suelto["id"], c1["id"], c2["id"]}
    assert {c["proyecto_id"] for c in todos} == {"general", proyecto.id, otro.id}
    assert (entorno.home / "general" / "chats" / f"{suelto['id']}.json").is_file()
    assert chats.obtener_chat(suelto["id"])["proyecto_id"] == "general"
    assert [c["id"] for c in chats.listar_chats("general")] == [suelto["id"]]
    with pytest.raises(KeyError):
        chats.listar_chats("no-existe")


def test_chats_del_proyecto_estan_en_su_carpeta_y_en_ninguna_otra(proyecto, entorno):
    c = chats.crear_chat(proyecto.id)
    assert ruta_chat(proyecto, c["id"]).is_file()
    assert ruta_chat(proyecto, c["id"]).parent == proyecto.raiz / ".planb" / "chats"
    en_home = [x.relative_to(entorno.home).as_posix() for x in entorno.home.rglob("*.json")]
    assert en_home == ["proyectos.json"]  # solo el registro; los chats no se copian a PLANB_HOME


# ------------------------------------------------------------ identificadores hostiles


@pytest.mark.parametrize(
    "malo",
    [
        "../x",
        "..\\x",
        "a/b",
        "a\\b",
        "",
        " ",
        ".",
        "..",
        "x" * 65,
        "a\x00b",
        "/etc/passwd",
        "C:\\Windows\\win.ini",
        "%2e%2e%2fx",
        "x.json",
        "ñ",
    ],
)
def test_chat_id_hostil_no_toca_el_disco(entorno, proyecto, malo):
    (entorno.tmp / "x.json").write_text("{}")
    for operacion in (
        chats.obtener_chat,
        chats.borrar_chat,
        lambda i: chats.agregar_mensaje(i, {"rol": "user", "contenido": "x"}),
        lambda i: chats.renombrar_chat(i, "t"),
    ):
        with pytest.raises(NoEncontrado) as e:
            operacion(malo)
        assert e.value.como
    assert (entorno.tmp / "x.json").read_text() == "{}"


# ------------------------------------------------------------ robustez


def test_chat_danado_no_esconde_a_los_demas(proyecto):
    bueno = chats.crear_chat(proyecto.id, "Bueno")
    malo = chats.crear_chat(proyecto.id, "Malo")
    ruta_chat(proyecto, malo["id"]).write_text('{"version": 1, "mensajes": [', encoding="utf-8")
    assert [c["id"] for c in chats.listar_chats(proyecto.id)] == [bueno["id"]]
    with pytest.raises(ErrorAlmacen) as e:
        chats.obtener_chat(malo["id"])
    assert isinstance(e.value, ErrorPlanB) and e.value.como


def test_chat_con_formato_mas_nuevo_se_rechaza(proyecto):
    c = chats.crear_chat(proyecto.id)
    ruta = ruta_chat(proyecto, c["id"])
    datos = json.loads(ruta.read_text(encoding="utf-8"))
    datos["version"] = 99
    ruta.write_text(json.dumps(datos), encoding="utf-8")
    with pytest.raises(ErrorAlmacen) as e:
        chats.obtener_chat(c["id"])
    assert "más nueva" in e.value.por_que


def test_chat_sin_campo_version_se_lee_como_formato_1(proyecto):
    c = chats.crear_chat(proyecto.id)
    ruta = ruta_chat(proyecto, c["id"])
    datos = json.loads(ruta.read_text(encoding="utf-8"))
    del datos["version"]
    ruta.write_text(json.dumps(datos), encoding="utf-8")
    assert chats.obtener_chat(c["id"])["id"] == c["id"]


def test_corte_antes_del_reemplazo_deja_el_chat_anterior_intacto(proyecto, monkeypatch):
    c = chats.crear_chat(proyecto.id)
    chats.agregar_mensaje(c["id"], {"rol": "user", "contenido": "uno"})
    original = os.replace

    def cae(*a, **k):
        raise OSError("corte simulado")

    monkeypatch.setattr(os, "replace", cae)
    with pytest.raises(OSError):
        chats.agregar_mensaje(c["id"], {"rol": "user", "contenido": "dos " * 50000})
    monkeypatch.setattr(os, "replace", original)
    assert [m["contenido"] for m in chats.obtener_chat(c["id"])["mensajes"]] == ["uno"]
    assert not list((proyecto.dir_planb / "chats").glob(".*.tmp"))
    chats.agregar_mensaje(c["id"], {"rol": "user", "contenido": "tres"})  # y el bloqueo quedó libre
    assert len(chats.obtener_chat(c["id"])["mensajes"]) == 2


def test_escrituras_simultaneas_de_hilos_no_pierden_mensajes(proyecto):
    c = chats.crear_chat(proyecto.id)
    errores = []

    def escribir(k: int):
        try:
            for i in range(15):
                chats.agregar_mensaje(c["id"], {"rol": "user", "contenido": f"h{k}-{i}"})
        except Exception as e:
            errores.append(e)

    hilos = [threading.Thread(target=escribir, args=(k,)) for k in range(8)]
    [h.start() for h in hilos]
    [h.join() for h in hilos]
    assert errores == []
    mensajes = chats.obtener_chat(c["id"])["mensajes"]
    assert len(mensajes) == 120 and len({m["id"] for m in mensajes}) == 120
    for k in range(8):  # el orden de cada hilo se conserva
        propios = [m["contenido"] for m in mensajes if m["contenido"].startswith(f"h{k}-")]
        assert propios == [f"h{k}-{i}" for i in range(15)]


CODIGO_ESCRITOR = """
import sys
from planb import chats
cid, etiqueta, n = sys.argv[1], sys.argv[2], int(sys.argv[3])
for i in range(n):
    chats.agregar_mensaje(cid, {"rol": "user", "contenido": f"{etiqueta}-{i} " + "relleno " * 200})
"""


def test_escrituras_simultaneas_de_procesos_no_corrompen(proyecto, entorno):
    c = chats.crear_chat(proyecto.id)
    hijos = [
        subprocess.Popen(
            [sys.executable, "-c", CODIGO_ESCRITOR, c["id"], f"p{k}", "12"],
            env=entorno_hijo(entorno),
            stderr=subprocess.PIPE,
        )
        for k in range(5)
    ]
    salidas = [h.communicate(timeout=120)[1].decode(errors="replace") for h in hijos]
    assert [h.returncode for h in hijos] == [0] * 5, salidas
    mensajes = chats.obtener_chat(c["id"])["mensajes"]
    assert len(mensajes) == 60 and len({m["id"] for m in mensajes}) == 60
    assert not list((proyecto.dir_planb / "chats").glob(".*.tmp"))


CODIGO_ESCRITOR_INFINITO = """
import sys
from planb import chats
cid = sys.argv[1]
print("listo", flush=True)
i = 0
while True:
    chats.agregar_mensaje(cid, {"rol": "user", "contenido": f"m{i} " + "relleno " * 3000})
    i += 1
"""


@pytest.mark.parametrize("espera", [0.05, 0.12, 0.25])
def test_cierre_brusco_del_proceso_deja_json_valido_y_sin_bloqueo_eterno(proyecto, entorno, espera):
    c = chats.crear_chat(proyecto.id)
    hijo = subprocess.Popen(
        [sys.executable, "-c", CODIGO_ESCRITOR_INFINITO, c["id"]],
        env=entorno_hijo(entorno),
        stdout=subprocess.PIPE,
    )
    assert hijo.stdout.readline().strip() == b"listo"
    time.sleep(espera)
    hijo.kill()  # SIGKILL en Linux, TerminateProcess en Windows: sin oportunidad de limpiar
    hijo.wait(timeout=10)
    datos = json.loads(ruta_chat(proyecto, c["id"]).read_text(encoding="utf-8"))
    assert datos["version"] == 1 and isinstance(datos["mensajes"], list)
    n = len(datos["mensajes"])
    assert [m["contenido"].split()[0] for m in datos["mensajes"]] == [f"m{i}" for i in range(n)]
    # Si murió con el bloqueo tomado, el siguiente escritor lo rompe en lugar de quedarse esperando.
    t0 = time.monotonic()
    chats.agregar_mensaje(c["id"], {"rol": "user", "contenido": "después del cierre"})
    assert time.monotonic() - t0 < 10
    assert len(chats.obtener_chat(c["id"])["mensajes"]) == n + 1


def test_chat_en_proyecto_no_disponible(entorno, proyecto):
    c = chats.crear_chat(proyecto.id)
    proyecto.raiz.rename(entorno.tmp / "ausente")
    with pytest.raises(NoEncontrado):
        chats.obtener_chat(c["id"])
    with pytest.raises(ErrorAlmacen):
        chats.crear_chat(proyecto.id)
    assert chats.listar_chats(proyecto.id) == []
    (entorno.tmp / "ausente").rename(proyecto.raiz)
    assert chats.obtener_chat(c["id"])["id"] == c["id"]


def test_borrar_chat_quita_su_entrada_del_indice(proyecto):
    from planb import indice

    c = chats.crear_chat(proyecto.id, "Pronóstico")
    chats.agregar_mensaje(c["id"], {"rol": "user", "contenido": "zanahoria mágica"})
    indice.indexar_chat(c["id"])
    assert indice.buscar("zanahoria")
    chats.borrar_chat(c["id"])
    assert indice.buscar("zanahoria") == []
