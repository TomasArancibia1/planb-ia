"""Pruebas de planb.indice: FTS5, reindexado incremental, saneado de consultas y exclusiones."""

from __future__ import annotations

import os
import random
import re
import sqlite3
import sys
import threading
import time
import types
from itertools import pairwise
from pathlib import Path

import pytest

from planb import chats, indice, proyectos
from planb.proyectos import ErrorAlmacen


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


def hacer(base: Path, archivos: dict[str, str | bytes]) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    for rel, contenido in archivos.items():
        ruta = base / rel
        ruta.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(contenido, bytes):
            ruta.write_bytes(contenido)
        else:
            ruta.write_text(contenido, encoding="utf-8")
    return base


def montar(
    entorno, archivos: dict[str, str | bytes], nombre: str = "Proyecto", carpeta: str = "proy"
):
    base = hacer(entorno.tmp / carpeta, archivos)
    return proyectos.crear_proyecto(nombre, str(base))


def rutas(resultados: list[dict]) -> list[str]:
    return [r.get("ruta") or r["chat_id"] for r in resultados]


def cambiar(ruta: Path, texto: str, segundos: int = 5) -> None:
    ruta.write_text(texto, encoding="utf-8")
    ahora = time.time() + segundos
    os.utime(ruta, (ahora, ahora))


# ------------------------------------------------------------ saneado de consultas


@pytest.mark.parametrize(
    ("q", "esperado"),
    [
        ("hola mundo", '"hola" "mundo"*'),
        ("accion", '"accion"*'),
        ("a", '"a"'),
        ("", None),
        ("   ", None),
        ("***", None),
        ('"', None),
        ("()", None),
        ("-", None),
        ("_", None),
        ('"frase entre comillas"', '"frase" "entre" "comillas"*'),
        ("alfa OR beta", '"alfa" "OR" "beta"*'),
        ("NOT alfa", '"NOT" "alfa"*'),
        ("NEAR(alfa beta, 3)", '"NEAR" "alfa" "beta" "3"'),
        ("titulo:alfa", '"titulo" "alfa"*'),
        ("alfa*", '"alfa"*'),
        ("^alfa", '"alfa"*'),
        ("a-b", '"a" "b"'),
        ("mi_variable", '"mi" "variable"*'),
        ("'; DROP TABLE docs; --", '"DROP" "TABLE" "docs"*'),
        ("ñandú ACCIÓN", '"ñandú" "ACCIÓN"*'),
        ("日本語 テスト", '"日本語" "テスト"*'),
    ],
)
def test_consulta_fts(q, esperado):
    assert indice.consulta_fts(q) == esperado


def test_consulta_fts_limita_terminos_y_tolera_tipos_raros():
    assert (
        indice.consulta_fts(" ".join(f"t{i}" for i in range(100))).count('"')
        == 2 * indice.MAX_TOKENS_CONSULTA + 0
    )
    assert indice.consulta_fts(None) is None  # type: ignore[arg-type]
    assert indice.consulta_fts(123) is None  # type: ignore[arg-type]


CONSULTAS_MALICIOSAS = [
    '"',
    "'",
    '""',
    '"sin cerrar',
    ")",
    "(",
    "((((",
    "))))",
    "*",
    "**",
    "* *",
    "a*b*c",
    "NEAR",
    "NEAR(",
    "NEAR(a b)",
    "NEAR/2",
    "a NEAR b",
    "AND",
    "OR",
    "NOT",
    "a AND",
    "OR a",
    "NOT NOT",
    "a OR OR b",
    "-a",
    "+a",
    "^a",
    "a:b",
    "texto:alfa",
    "titulo:alfa",
    "rowid:1",
    "{texto}: alfa",
    "\x00",
    "a\x00b",
    "\x02\x03",
    "\\",
    "\\\\",
    "%",
    "'; DROP TABLE docs; --",
    "' OR 1=1 --",
    '" OR ""="',
    "1; ATTACH DATABASE '/tmp/x' AS x",
    "alfa) OR (beta",
    "x" * 10000,
    "ñ" * 5000,
    "🙂",
    "a b c d e f g h i j k l m n o p q r s t u v w x y z",
    "col1 col2",
    "trozos MATCH",
    "docs.clave",
    "SELECT * FROM docs",
    "bm25()",
    "snippet(",
    "\n\n",
    "\t",
    "‮",
    "ｆｕｌｌ",
    "é",
    "NULL",
    "true",
    "0x41",
    "1e999",
]


@pytest.mark.parametrize("q", CONSULTAS_MALICIOSAS)
def test_consulta_maliciosa_no_rompe_ni_inyecta(entorno, q):
    p = montar(entorno, {"a.txt": "alfa beta gamma NEAR OR AND NOT", "b.txt": "delta"})
    indice.reindexar(p.id)
    resultado = indice.buscar(q)
    assert isinstance(resultado, list)
    assert all(
        set(r) >= {"tipo", "proyecto_id", "titulo", "fragmento", "puntaje"} for r in resultado
    )
    con = sqlite3.connect(entorno.home / "indice.db")
    try:
        assert con.execute("SELECT count(*) FROM docs").fetchone()[0] == 2  # la tabla sigue intacta
    finally:
        con.close()
    assert not Path("/tmp/x.db").exists()


def test_operadores_del_usuario_son_texto_literal(entorno):
    p = montar(entorno, {"uno.txt": "alfa", "dos.txt": "beta", "ambos.txt": "alfa beta"})
    indice.reindexar(p.id)
    assert rutas(indice.buscar("alfa")) and set(rutas(indice.buscar("alfa"))) == {
        "uno.txt",
        "ambos.txt",
    }
    # Con OR de FTS5 saldrían tres archivos; como literal, ningún archivo contiene la palabra «or».
    assert indice.buscar("alfa OR beta") == []
    assert indice.buscar("alfa AND beta") == []
    assert rutas(indice.buscar("alfa beta")) == ["ambos.txt"]
    assert set(rutas(indice.buscar("NOT alfa"))) == set()  # NOT no excluye: busca la palabra «not»
    assert indice.buscar("NEAR(alfa beta)") == []
    assert indice.buscar("titulo:alfa") == []  # los filtros de columna no existen para el usuario
    assert set(rutas(indice.buscar("alf*"))) == {"uno.txt", "ambos.txt"}


def test_sin_indice_buscar_devuelve_vacio(entorno):
    assert indice.buscar("lo que sea") == []
    assert not (entorno.home / "indice.db").exists()


# ------------------------------------------------------------ resultados


def test_resultado_de_archivo_y_fragmento_marcado(entorno):
    p = montar(
        entorno,
        {
            "notas/plan.md": "Primero revisar el presupuesto.\n\nLuego pedir la cotización al proveedor."
        },
    )
    r = indice.reindexar(p.id)
    assert (
        r["archivos"] == 1 and r["actualizados"] == 1 and r["borrados"] == 0 and r["segundos"] >= 0
    )
    res = indice.buscar("cotizacion")
    assert len(res) == 1
    item = res[0]
    assert (
        item["tipo"] == "archivo"
        and item["proyecto_id"] == p.id
        and item["ruta"] == "notas/plan.md"
    )
    assert item["titulo"] == "plan.md" and "chat_id" not in item
    assert "<mark>cotización</mark>" in item["fragmento"]
    assert isinstance(item["puntaje"], float) and item["puntaje"] > 0


@pytest.mark.parametrize(
    ("texto", "consulta"),
    [
        ("La acción empieza hoy", "accion"),
        ("La acción empieza hoy", "ACCIÓN"),
        ("La ACCION empieza hoy", "acción"),
        ("El pingüino de Valdivia", "pinguino"),
        ("El PINGÜINO", "pingüino"),
        ("Ñandú y café", "nandu"),
        ("Ñandú y café", "cafe"),
        ("Año nuevo", "ano"),
        ("Año nuevo", "año"),
        ("Reunión", "reunion"),
        ("function hacerCosa() {}", "hacercosa"),
        ("Un texto con ÁÉÍÓÚ", "aeiou"),
    ],
)
def test_busqueda_ignora_tildes_y_mayusculas(entorno, texto, consulta):
    p = montar(entorno, {"a.txt": texto})
    indice.reindexar(p.id)
    res = indice.buscar(consulta)
    assert rutas(res) == ["a.txt"], res
    assert "<mark>" in res[0]["fragmento"]


def test_prefijo_en_el_ultimo_termino(entorno):
    p = montar(entorno, {"a.txt": "configuración del servidor"})
    indice.reindexar(p.id)
    assert rutas(indice.buscar("configur")) == ["a.txt"]
    assert rutas(indice.buscar("servidor configur")) == ["a.txt"]
    assert indice.buscar("configur servidor") == []  # el prefijo solo vale para el último término


def test_el_nombre_del_archivo_tambien_se_busca(entorno):
    p = montar(
        entorno, {"informes/presupuesto_2026.txt": "contenido sin relación", "otro.txt": "nada"}
    )
    indice.reindexar(p.id)
    res = indice.buscar("presupuesto")
    assert rutas(res) == ["informes/presupuesto_2026.txt"]
    assert "<mark>" in res[0]["fragmento"]


def test_fragmento_escapa_html_del_archivo_y_solo_deja_marcas_propias(entorno):
    malo = '<script>alert("xss")</script> <img src=x onerror=alert(1)> &amp; acción <b>negrita</b> \x02 \x03 "comillas" \'simples\''
    p = montar(entorno, {"web.html": malo, "b.txt": "<mark>falsa</mark> acción"})
    indice.reindexar(p.id)
    for q in ("accion", "script", "negrita", "mark", "falsa", "onerror"):
        for r in indice.buscar(q):
            f = r["fragmento"]
            sin_marcas = f.replace("<mark>", "").replace("</mark>", "")
            assert "<" not in sin_marcas and ">" not in sin_marcas, f
            assert f.count("<mark>") == f.count("</mark>")
            assert "\x02" not in f and "\x03" not in f
    f = indice.buscar("negrita")[0]["fragmento"]
    assert "&lt;b&gt;<mark>negrita</mark>&lt;/b&gt;" in f
    assert (
        "&lt;<mark>script</mark>&gt;alert(&quot;xss&quot;)"
        in indice.buscar("script")[0]["fragmento"]
    )
    # El <mark> literal del archivo queda escapado: la interfaz no puede confundirlo con una marca propia.
    f_b = next(r for r in indice.buscar("falsa") if r["ruta"] == "b.txt")["fragmento"]
    assert f_b.startswith("&lt;mark&gt;<mark>falsa</mark>&lt;/mark&gt;")


def test_un_resultado_por_documento_aunque_haya_muchos_trozos(entorno):
    parrafos = "\n\n".join(
        f"Párrafo {i} sobre la palabra repetida " + "relleno " * 150 for i in range(30)
    )
    p = montar(entorno, {"largo.txt": parrafos, "corto.txt": "repetida una vez"})
    indice.reindexar(p.id)
    res = indice.buscar("repetida")
    assert sorted(rutas(res)) == ["corto.txt", "largo.txt"]
    assert indice.buscar("repetida", limite=1)[0]["ruta"] in {"corto.txt", "largo.txt"}
    assert len(indice.buscar("repetida", limite=1)) == 1


def test_ranking_bm25_prefiere_mas_coincidencias_y_ordena_de_mayor_a_menor(entorno):
    archivos = {f"ruido{i}.txt": "texto neutro sin la palabra " + "relleno " * 40 for i in range(5)}
    archivos["mucho.txt"] = "tomate " * 30 + "y algo más"
    archivos["poco.txt"] = "una mención de tomate perdida " + "relleno " * 80
    p = montar(entorno, archivos)
    indice.reindexar(p.id)
    res = indice.buscar("tomate")
    assert rutas(res) == ["mucho.txt", "poco.txt"]
    puntajes = [r["puntaje"] for r in res]
    assert puntajes == sorted(puntajes, reverse=True) and puntajes[0] > puntajes[1] > 0


def test_limite_y_filtro_por_proyecto(entorno):
    a = montar(entorno, {f"a{i}.txt": "mango dulce" for i in range(8)}, "A", "pa")
    b = montar(entorno, {"b.txt": "mango maduro"}, "B", "pb")
    indice.reindexar(a.id)
    indice.reindexar(b.id)
    assert len(indice.buscar("mango")) == 9
    assert len(indice.buscar("mango", limite=3)) == 3
    assert {r["proyecto_id"] for r in indice.buscar("mango", proyecto_id=a.id)} == {a.id}
    assert rutas(indice.buscar("mango", proyecto_id=b.id)) == ["b.txt"]
    assert indice.buscar("mango", proyecto_id="no-existe") == []
    assert (
        len(indice.buscar("mango", limite=0)) == 1
        and len(indice.buscar("mango", limite=10_000)) == 9
    )


# ------------------------------------------------------------ qué se indexa y qué no


def test_exclusiones_no_aparecen_en_ninguna_busqueda(entorno):
    fuera = hacer(entorno.tmp / "fuera", {"secreto.txt": "contenido_externo_zzz"})
    carpeta = hacer(
        entorno.tmp / "excl",
        {
            "visible.txt": "palabra_visible_zzz",
            ".env": "palabra_env_zzz=1",
            ".env.local": "palabra_envlocal_zzz",
            "clave.pem": "palabra_pem_zzz",
            "id_rsa": "palabra_rsa_zzz",
            "secrets.json": '{"palabra_json_zzz": 1}',
            ".git/config": "palabra_git_zzz",
            "node_modules/m/i.js": "palabra_node_zzz",
            ".venv/x.py": "palabra_venv_zzz",
            "mivenv/pyvenv.cfg": "home = x",
            "mivenv/lib/x.py": "palabra_pyvenv_zzz",
            "imagen.png": b"\x89PNG palabra_png_zzz",
            "datos.bin": b"palabra_bin_zzz\x00\x01",
            "falso.txt": b"palabra_nulo_zzz\x00resto",
            "grande.txt": "palabra_grande_zzz " + "a" * 1_000_001,
            "doc.pdf": b"%PDF palabra_pdf_zzz",
            "build/salida.txt": "palabra_build_zzz",
            ".gitignore": "build/\n*.tmp\n",
            "x.tmp": "palabra_tmp_zzz",
            ".planb/nota.txt": "palabra_planb_zzz",
            "sub/.planb/n.txt": "palabra_planb2_zzz",
        },
    )
    (carpeta / "enlace_dir").symlink_to(fuera, target_is_directory=True)
    (carpeta / "enlace_arch.txt").symlink_to(fuera / "secreto.txt")
    p = proyectos.crear_proyecto("Excl", str(carpeta))
    indice.reindexar(p.id)
    for palabra in (
        "env",
        "envlocal",
        "pem",
        "rsa",
        "json",
        "git",
        "node",
        "venv",
        "pyvenv",
        "png",
        "bin",
        "nulo",
        "grande",
        "pdf",
        "build",
        "tmp",
        "planb",
        "planb2",
    ):
        assert indice.buscar(f"palabra_{palabra}_zzz") == [], palabra
        assert indice.buscar(f"palabra {palabra} zzz") == [], palabra
    assert (
        indice.buscar("contenido_externo_zzz") == []
        and indice.buscar("contenido externo zzz") == []
    )
    assert rutas(indice.buscar("palabra visible zzz")) == ["visible.txt"]
    con = sqlite3.connect(entorno.home / "indice.db")
    try:
        omitidos = [r[0] for r in con.execute("SELECT clave FROM docs WHERE estado='omitido'")]
        assert omitidos == [
            "falso.txt"
        ]  # lo único que se anotó como omitido: pasó los filtros baratos
        rutas_ok = sorted(
            r[0] for r in con.execute("SELECT clave FROM docs WHERE estado='ok' AND tipo='archivo'")
        )
        assert rutas_ok == [".gitignore", "visible.txt"]
    finally:
        con.close()


def test_archivo_justo_en_el_limite_si_se_indexa(entorno):
    p = montar(entorno, {"justo.txt": ("palabra_limite " + "b" * 50 + "\n") * 14_900})
    assert (Path(p.raiz) / "justo.txt").stat().st_size <= 1_000_000
    assert indice.reindexar(p.id)["archivos"] == 1
    assert rutas(indice.buscar("palabra limite")) == ["justo.txt"]


def test_codificaciones(entorno):
    p = montar(
        entorno,
        {
            "latin.txt": "La acción empezó".encode("cp1252"),
            "utf16.txt": "El pingüino nadó".encode("utf-16"),
            "bom.txt": "﻿Columna ñandú",
            "crlf.txt": "uno\r\ndos\r\n\r\ntres cuatro",
        },
    )
    indice.reindexar(p.id)
    assert rutas(indice.buscar("accion")) == ["latin.txt"]
    assert rutas(indice.buscar("pinguino")) == ["utf16.txt"]
    assert rutas(indice.buscar("nandu")) == ["bom.txt"]
    assert rutas(indice.buscar("cuatro")) == ["crlf.txt"]


def test_gitignore_cambia_y_el_archivo_sale_del_indice(entorno):
    p = montar(entorno, {"a.log": "palabra_log_zzz", "b.txt": "palabra_txt_zzz"})
    indice.reindexar(p.id)
    assert indice.buscar("palabra log zzz")
    cambiar(p.raiz / ".gitignore", "*.log\n")
    r = indice.reindexar(p.id)
    assert indice.buscar("palabra log zzz") == [] and r["borrados"] == 1
    assert rutas(indice.buscar("palabra txt zzz")) == ["b.txt"]


def test_gitignore_en_windows_simulado_ignora_mayusculas(entorno, monkeypatch):
    p = montar(
        entorno,
        {"Registro.LOG": "palabra_log_zzz", "ok.txt": "palabra_ok_zzz", ".gitignore": "*.log\n"},
    )
    indice.reindexar(p.id)
    if (
        sys.platform != "win32"
    ):  # semántica de Linux: *.log no cubre .LOG (en Windows ya ignora mayúsculas)
        assert indice.buscar("palabra log zzz")
    monkeypatch.setattr(proyectos, "_es_windows", lambda: True)
    indice.reindexar(p.id)
    assert indice.buscar("palabra log zzz") == []
    assert rutas(indice.buscar("palabra ok zzz")) == ["ok.txt"]


def test_rutas_del_resultado_siempre_con_barra_normal(entorno):
    p = montar(entorno, {"una carpeta/otra carpeta/ñandú café.txt": "contenido_unico_zzz"})
    indice.reindexar(p.id)
    assert rutas(indice.buscar("contenido unico zzz")) == [
        "una carpeta/otra carpeta/ñandú café.txt"
    ]
    assert indice.buscar("contenido unico zzz")[0]["titulo"] == "ñandú café.txt"


# ------------------------------------------------------------ incremental


def test_reindexado_incremental(entorno):
    p = montar(entorno, {"a.txt": "alfa uno", "b.txt": "beta dos", "c/d.txt": "gamma tres"})
    r1 = indice.reindexar(p.id)
    assert (r1["archivos"], r1["actualizados"], r1["borrados"]) == (3, 3, 0)
    r2 = indice.reindexar(p.id)
    assert (r2["archivos"], r2["actualizados"], r2["borrados"]) == (3, 0, 0)
    cambiar(p.raiz / "b.txt", "beta cambiado cuatro")
    r3 = indice.reindexar(p.id)
    assert (r3["archivos"], r3["actualizados"], r3["borrados"]) == (3, 1, 0)
    assert indice.buscar("dos") == [] and rutas(indice.buscar("cuatro")) == ["b.txt"]
    (p.raiz / "c" / "d.txt").unlink()
    (p.raiz / "nuevo.txt").write_text("delta cinco", encoding="utf-8")
    r4 = indice.reindexar(p.id)
    assert (r4["archivos"], r4["actualizados"], r4["borrados"]) == (3, 1, 1)
    assert indice.buscar("gamma") == [] and rutas(indice.buscar("cinco")) == ["nuevo.txt"]
    # Mismo contenido pero mtime distinto también cuenta (el criterio es mtime y tamaño, no el hash).
    ahora = time.time() + 100
    os.utime(p.raiz / "a.txt", (ahora, ahora))
    assert indice.reindexar(p.id)["actualizados"] == 1
    # Mismo mtime y distinto tamaño.
    antes = (p.raiz / "a.txt").stat()
    (p.raiz / "a.txt").write_text("alfa uno más largo", encoding="utf-8")
    os.utime(p.raiz / "a.txt", ns=(antes.st_atime_ns, antes.st_mtime_ns))
    assert indice.reindexar(p.id)["actualizados"] == 1
    assert rutas(indice.buscar("largo")) == ["a.txt"]


def test_reindexar_completo_rehace_todo(entorno):
    p = montar(entorno, {"a.txt": "alfa", "b.txt": "beta"})
    indice.reindexar(p.id)
    r = indice.reindexar(p.id, completo=True)
    assert r["actualizados"] == 2 and r["archivos"] == 2 and r["borrados"] == 0
    assert sorted(rutas(indice.buscar("alfa")) + rutas(indice.buscar("beta"))) == ["a.txt", "b.txt"]


def test_archivo_que_pasa_a_ser_binario_o_a_exceder_el_limite_sale(entorno):
    p = montar(entorno, {"a.txt": "palabra_a_zzz", "b.txt": "palabra_b_zzz"})
    indice.reindexar(p.id)
    (p.raiz / "a.txt").write_bytes(b"palabra_a_zzz\x00\x00")
    (p.raiz / "b.txt").write_text("palabra_b_zzz " + "x" * 1_100_000, encoding="utf-8")
    for nombre in ("a.txt", "b.txt"):
        ahora = time.time() + 50
        os.utime(p.raiz / nombre, (ahora, ahora))
    r = indice.reindexar(p.id)
    assert (
        r["archivos"] == 0
        and indice.buscar("palabra a zzz") == []
        and indice.buscar("palabra b zzz") == []
    )
    r2 = indice.reindexar(p.id)
    assert r2["actualizados"] == 0  # el binario anotado como omitido no se relee en cada pasada


def test_dos_proyectos_no_se_pisan_en_el_indice(entorno):
    a = montar(entorno, {"mismo.txt": "contenido de a"}, "A", "pa")
    b = montar(entorno, {"mismo.txt": "contenido de b"}, "B", "pb")
    indice.reindexar(a.id)
    indice.reindexar(b.id)
    (b.raiz / "mismo.txt").unlink()
    indice.reindexar(b.id)
    assert [r["proyecto_id"] for r in indice.buscar("contenido")] == [a.id]


def test_reindexar_proyecto_no_disponible_da_error_y_la_busqueda_lo_oculta(entorno):
    p = montar(entorno, {"a.txt": "palabra_zzz"})
    indice.reindexar(p.id)
    p.raiz.rename(entorno.tmp / "movida")
    with pytest.raises(ErrorAlmacen) as e:
        indice.reindexar(p.id)
    assert e.value.que and e.value.por_que and e.value.como
    assert indice.buscar("palabra zzz") == []
    (entorno.tmp / "movida").rename(p.raiz)
    assert rutas(indice.buscar("palabra zzz")) == ["a.txt"]
    with pytest.raises(KeyError):
        indice.reindexar("no-existe")


def test_olvidar_proyecto_limpia_su_indice(entorno):
    p = montar(entorno, {"a.txt": "palabra_zzz"})
    q = montar(entorno, {"b.txt": "palabra_zzz"}, "Q", "q")
    indice.reindexar(p.id)
    indice.reindexar(q.id)
    proyectos.olvidar_proyecto(p.id)
    assert [r["proyecto_id"] for r in indice.buscar("palabra zzz")] == [q.id]


# ------------------------------------------------------------ chats en el índice


def test_chats_se_indexan_con_titulo_y_mensajes(entorno):
    p = montar(entorno, {"a.txt": "archivo"})
    c = chats.crear_chat(p.id, "Receta de empanadas")
    chats.agregar_mensaje(
        c["id"], {"rol": "user", "contenido": "¿Cuánto horno para la pastelería?"}
    )
    chats.agregar_mensaje(
        c["id"], {"rol": "assistant", "contenido": "Unos 25 minutos a 200 grados."}
    )
    chats.agregar_mensaje(c["id"], {"rol": "tool", "contenido": "salida_de_herramienta_zzz"})
    indice.indexar_chat(c["id"])
    for q, ok in (
        ("empanadas", True),
        ("pasteleria", True),
        ("grados", True),
        ("salida de herramienta zzz", False),
    ):
        res = indice.buscar(q)
        assert bool(res) is ok, q
        if ok:
            assert (
                res[0]["tipo"] == "chat"
                and res[0]["chat_id"] == c["id"]
                and res[0]["proyecto_id"] == p.id
            )
            assert res[0]["titulo"] == "Receta de empanadas" and "ruta" not in res[0]
    assert "<mark>" in indice.buscar("empanadas")[0]["fragmento"]
    chats.agregar_mensaje(
        c["id"], {"rol": "user", "contenido": "gracias, ahora el postre de manjar"}
    )
    indice.indexar_chat(c["id"])
    assert indice.buscar("manjar") and len(indice.buscar("empanadas")) == 1  # reindexar no duplica


def test_reindexar_incluye_chats_incrementalmente_y_borrados(entorno):
    p = montar(entorno, {"a.txt": "archivo"})
    c1 = chats.crear_chat(p.id, "Uno")
    c2 = chats.crear_chat(p.id, "Dos")
    chats.agregar_mensaje(c1["id"], {"rol": "user", "contenido": "hablemos de quesos"})
    chats.agregar_mensaje(c2["id"], {"rol": "user", "contenido": "hablemos de vinos"})
    assert indice.reindexar(p.id)["actualizados"] == 3
    assert indice.reindexar(p.id)["actualizados"] == 0
    chats.agregar_mensaje(c1["id"], {"rol": "assistant", "contenido": "el gouda es holandés"})
    assert indice.reindexar(p.id)["actualizados"] == 1 and indice.buscar("gouda")
    ruta = p.dir_planb / "chats" / f"{c2['id']}.json"
    ruta.unlink()  # borrado a mano, sin pasar por borrar_chat
    assert indice.reindexar(p.id)["borrados"] == 1 and indice.buscar("vinos") == []


def test_busqueda_global_en_archivos_y_chats_de_todos_los_proyectos(entorno):
    a = montar(entorno, {"a.txt": "el cohete despega"}, "A", "pa")
    b = montar(entorno, {"b.txt": "nada"}, "B", "pb")
    cb = chats.crear_chat(b.id, "Cohetes")
    chats.agregar_mensaje(cb["id"], {"rol": "user", "contenido": "háblame del cohete"})
    cg = chats.crear_chat("general", "Suelto")
    chats.agregar_mensaje(cg["id"], {"rol": "user", "contenido": "otro cohete cualquiera"})
    indice.reindexar_todos()
    res = indice.buscar("cohete")
    assert {(r["tipo"], r["proyecto_id"]) for r in res} == {
        ("archivo", a.id),
        ("chat", b.id),
        ("chat", "general"),
    }
    assert [r["chat_id"] for r in indice.buscar("cohete", proyecto_id="general")] == [cg["id"]]


def test_chat_con_caracteres_raros_y_tamano_grande(entorno):
    p = montar(entorno, {"a.txt": "x"})
    c = chats.crear_chat(p.id, '<img src=x onerror=alert(1)> "t" \x02')
    chats.agregar_mensaje(
        c["id"], {"rol": "user", "contenido": "mensaje " * 20_000 + " palabra_final_zzz"}
    )
    indice.indexar_chat(c["id"])
    res = indice.buscar("palabra final zzz")
    assert res and res[0]["chat_id"] == c["id"]
    f = res[0]["fragmento"].replace("<mark>", "").replace("</mark>", "")
    assert "<" not in f and ">" not in f


# ------------------------------------------------------------ troceado


def test_trocear_parrafos_y_ventanas_con_solape():
    assert indice.trocear("") == [] and indice.trocear("  \n\n  ") == []
    assert indice.trocear("uno\n\ndos\n\ntres") == ["uno\n\ndos\n\ntres"]
    parrafos = [f"P{i} " + "x" * 700 for i in range(5)]
    trozos = indice.trocear("\n\n".join(parrafos))
    assert len(trozos) == 3 and all(len(t) <= indice.TROZO for t in trozos)
    assert "".join(trozos).replace("\n", "") == "".join(
        parrafos
    )  # ningún párrafo se parte ni se pierde
    palabras = [f"palabra{i:05d}" for i in range(2000)]
    largo = " ".join(palabras)  # un solo párrafo de ~24.000 caracteres
    trozos = indice.trocear(largo)
    assert all(len(t) <= indice.TROZO for t in trozos) and len(trozos) > 15
    vistas = {w for t in trozos for w in t.split()}
    assert vistas == set(palabras)  # cobertura total
    for anterior, siguiente in pairwise(trozos):
        comun = set(anterior.split()) & set(siguiente.split())
        assert comun, "los trozos consecutivos deben solaparse"
        assert siguiente.split()[0] in anterior.split() or len(comun) >= 1
    sin_espacios = "a" * 5000
    assert all(len(t) <= indice.TROZO for t in indice.trocear(sin_espacios))
    assert "".join(indice.trocear("a" * 5000)).count("a") >= 5000


def test_trocear_elimina_las_marcas_internas_y_nulos():
    assert indice.trocear("a\x02b\x03c\x00d") == ["a b cd"]


def test_busca_una_palabra_en_cualquier_posicion_de_un_archivo_largo(entorno):
    cuerpo = " ".join(f"relleno{i}" for i in range(6000))
    texto = cuerpo[:20000] + " aguja_unica_zzz " + cuerpo[20000:]
    p = montar(entorno, {"largo.txt": texto})
    indice.reindexar(p.id)
    res = indice.buscar("aguja unica zzz")
    assert rutas(res) == ["largo.txt"] and "<mark>aguja</mark>" in res[0]["fragmento"]


# ------------------------------------------------------------ índice derivado, esquema y robustez


def foto_de_busquedas(consultas):
    return {
        q: [
            (
                r["tipo"],
                r["proyecto_id"],
                r.get("ruta") or r["chat_id"],
                r["fragmento"],
                r["puntaje"],
            )
            for r in indice.buscar(q)
        ]
        for q in consultas
    }


def test_borrar_indice_y_reindexar_reproduce_los_mismos_resultados(entorno):
    a = montar(
        entorno,
        {
            "notas/uno.md": "Acción pendiente: revisar el presupuesto de la fiesta.\n\nOtra línea con café.",
            "src/main.py": "def hacer_cosa():\n    return 'presupuesto'\n",
            "zeta.txt": "nada importante " * 50,
            ".gitignore": "*.tmp\n",
            "x.tmp": "presupuesto oculto",
        },
        "A",
        "pa",
    )
    b = montar(
        entorno, {"b/dos.txt": "El presupuesto del año nuevo y la acción siguiente"}, "B", "pb"
    )
    c = chats.crear_chat(a.id, "Presupuesto de la fiesta")
    chats.agregar_mensaje(c["id"], {"rol": "user", "contenido": "¿Cómo reduzco el presupuesto?"})
    chats.agregar_mensaje(
        c["id"], {"rol": "assistant", "contenido": "Recorta la acción de catering."}
    )
    g = chats.crear_chat("general", "Café")
    chats.agregar_mensaje(
        g["id"], {"rol": "user", "contenido": "receta de café con presupuesto bajo"}
    )
    indice.reindexar_todos()
    consultas = [
        "presupuesto",
        "accion",
        "cafe",
        "hacer cosa",
        "fiesta",
        "ano nuevo",
        "nada",
        "oculto",
        "catering",
    ]
    antes = foto_de_busquedas(consultas)
    assert antes["presupuesto"] and not antes["oculto"]
    assert len(antes["presupuesto"]) == 5
    (entorno.home / "indice.db").unlink()
    for sufijo in ("-wal", "-shm"):
        (entorno.home / f"indice.db{sufijo}").unlink(missing_ok=True)
    assert indice.buscar("presupuesto") == []
    indice.reindexar_todos()
    despues = foto_de_busquedas(consultas)
    assert despues == antes
    # Y reindexando en el orden contrario también.
    (entorno.home / "indice.db").unlink()
    for p in reversed(proyectos.listar_proyectos()):
        indice.reindexar(p.id)
    assert foto_de_busquedas(consultas) == antes
    assert b.id  # B participó en todo lo anterior


def test_esquema_versionado_y_reconstruccion_si_cambia(entorno):
    p = montar(entorno, {"a.txt": "alfa"})
    indice.reindexar(p.id)
    ruta = entorno.home / "indice.db"
    con = sqlite3.connect(ruta)
    assert con.execute("PRAGMA user_version").fetchone()[0] == indice.ESQUEMA == 1
    assert (
        con.execute("SELECT sql FROM sqlite_master WHERE name='trozos'")
        .fetchone()[0]
        .lower()
        .count("unicode61 remove_diacritics 2")
        == 1
    )
    con.execute("PRAGMA user_version = 0")
    con.execute("DROP TABLE docs")
    con.execute("CREATE TABLE docs(basura TEXT)")
    con.commit()
    con.close()
    assert indice.buscar("alfa") == []  # el esquema viejo se descarta, no se intenta migrar
    assert indice.reindexar(p.id)["actualizados"] == 1 and rutas(indice.buscar("alfa")) == ["a.txt"]


def test_indice_corrupto_se_aparta_y_se_rehace(entorno):
    p = montar(entorno, {"a.txt": "alfa"})
    indice.reindexar(p.id)
    (entorno.home / "indice.db").write_bytes(b"esto no es sqlite" * 1000)
    for sufijo in ("-wal", "-shm"):
        (entorno.home / f"indice.db{sufijo}").unlink(missing_ok=True)
    assert indice.buscar("alfa") == []
    assert list(entorno.home.glob("indice.corrupto-*.db"))
    assert indice.reindexar(p.id)["archivos"] == 1 and rutas(indice.buscar("alfa")) == ["a.txt"]


def test_reindexar_y_buscar_concurrentes(entorno):
    p = montar(entorno, {f"f{i}.txt": f"documento numero{i} comun" for i in range(60)})
    errores: list[Exception] = []

    def reindexa():
        try:
            for _ in range(3):
                indice.reindexar(p.id, completo=False)
        except Exception as e:
            errores.append(e)

    def busca():
        try:
            for _ in range(15):
                indice.buscar("comun")
        except Exception as e:
            errores.append(e)

    hilos = [threading.Thread(target=reindexa) for _ in range(3)] + [
        threading.Thread(target=busca) for _ in range(3)
    ]
    [h.start() for h in hilos]
    [h.join() for h in hilos]
    assert errores == []
    assert len(indice.buscar("comun", limite=100)) == 60
    con = sqlite3.connect(entorno.home / "indice.db")
    try:
        assert con.execute("SELECT count(*) FROM docs").fetchone()[0] == 60
        assert (
            con.execute("SELECT count(DISTINCT rowid / ?) FROM trozos", (indice.MULT,)).fetchone()[
                0
            ]
            == 60
        )
    finally:
        con.close()


def test_no_quedan_trozos_huerfanos_tras_actualizar_y_borrar(entorno):
    p = montar(
        entorno,
        {"a.txt": "\n\n".join(f"parrafo {i} " + "z" * 900 for i in range(10)), "b.txt": "b"},
    )
    indice.reindexar(p.id)
    cambiar(p.raiz / "a.txt", "corto")
    (p.raiz / "b.txt").unlink()
    indice.reindexar(p.id)
    con = sqlite3.connect(entorno.home / "indice.db")
    try:
        assert con.execute("SELECT count(*) FROM trozos").fetchone()[0] == 1
        assert con.execute("SELECT count(*) FROM docs").fetchone()[0] == 1
    finally:
        con.close()


# ------------------------------------------------------------ rendimiento


def test_mil_archivos_se_indexan_en_tiempo_razonable(entorno):
    azar = random.Random(7)
    vocabulario = [f"termino{i}" for i in range(3000)] + [
        "acción",
        "café",
        "función",
        "servidor",
        "presupuesto",
    ]
    base = entorno.tmp / "mil"
    for i in range(1000):
        carpeta = base / f"d{i % 25}" / f"s{i % 7}"
        carpeta.mkdir(parents=True, exist_ok=True)
        palabras = [azar.choice(vocabulario) for _ in range(azar.randint(150, 600))]
        (carpeta / f"archivo_{i:04d}.md").write_text(
            "\n\n".join(" ".join(palabras[j : j + 40]) for j in range(0, len(palabras), 40))
            + f"\nmarca_{i:04d}\n",
            encoding="utf-8",
        )
    p = proyectos.crear_proyecto("Mil", str(base))
    t0 = time.perf_counter()
    r1 = indice.reindexar(p.id)
    t_inicial = time.perf_counter() - t0
    t0 = time.perf_counter()
    r2 = indice.reindexar(p.id)
    t_sin_cambios = time.perf_counter() - t0
    for i in range(0, 1000, 100):
        archivo = next(base.rglob(f"archivo_{i:04d}.md"))
        cambiar(archivo, "contenido nuevo " + archivo.read_text(encoding="utf-8"))
    t0 = time.perf_counter()
    r3 = indice.reindexar(p.id)
    t_diez = time.perf_counter() - t0
    t0 = time.perf_counter()
    res = indice.buscar("presupuesto servidor")
    t_busqueda = time.perf_counter() - t0
    t0 = time.perf_counter()
    for _ in range(20):
        indice.buscar("marca_0500")
    t_busquedas = (time.perf_counter() - t0) / 20
    print(
        f"\n[RENDIMIENTO] 1000 archivos: inicial {t_inicial:.2f}s | sin cambios {t_sin_cambios:.2f}s | "
        f"10 cambiados {t_diez:.2f}s | busqueda amplia {t_busqueda * 1000:.0f}ms | busqueda puntual {t_busquedas * 1000:.0f}ms"
    )
    assert (r1["archivos"], r1["actualizados"]) == (1000, 1000)
    assert (r2["archivos"], r2["actualizados"]) == (1000, 0)
    assert (r3["archivos"], r3["actualizados"]) == (1000, 10)
    assert rutas(indice.buscar("marca_0500")) == [
        str(next(base.rglob("archivo_0500.md")).relative_to(base).as_posix())
    ]
    assert res and t_inicial < 60 and t_sin_cambios < 5 and t_diez < 10 and t_busqueda < 2
    assert re.fullmatch(r"\d+\.\d+|\d+", str(r1["segundos"]))


def test_archivo_que_se_vuelve_enlace_a_un_secreto_entre_el_listado_y_la_lectura(
    entorno, monkeypatch
):
    # Carrera simulada: el archivo candidato se reemplaza por un enlace a .env justo antes de leerlo.
    p = montar(entorno, {"a.txt": "inocente", ".env": "palabra_secreta_zzz"})
    original = proyectos.recorrer_indexables

    def recorrer_y_cambiar(proyecto):
        for item in original(proyecto):
            (proyecto.raiz / "a.txt").unlink()
            (proyecto.raiz / "a.txt").symlink_to(proyecto.raiz / ".env")
            yield item

    monkeypatch.setattr(proyectos, "recorrer_indexables", recorrer_y_cambiar)
    indice.reindexar(p.id)
    assert indice.buscar("palabra secreta zzz") == []
