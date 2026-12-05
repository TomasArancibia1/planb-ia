"""Pruebas del conector de oficina: Excel, CSV, Word, PDF y PowerPoint dentro del proyecto.

Los libros, documentos y PDF de prueba se generan en tmp_path. Lo que depende de Windows
(nombres reservados, flujos NTFS) se prueba con las validaciones de texto de seguridad.py, que
rechazan esos nombres también en Linux. (verificar en Windows: apertura real de CON, NUL, ADS)
"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import openpyxl
import pytest
from openpyxl.styles import Font

from planb.conectores import oficina
from planb.conectores.base import AlmacenMemoria, Contexto, Herramienta, Resultado
from planb.conectores.oficina import ConectorOficina

POSIX = sys.platform != "win32"
CLAVE_FALSA = "gsk_" + "Z" * 30


@pytest.fixture
def raiz(tmp_path: Path) -> Path:
    r = tmp_path / "proy"
    r.mkdir()
    return r


@pytest.fixture
def ctx(raiz: Path) -> Contexto:
    return Contexto(
        AlmacenMemoria(), {}, SimpleNamespace(id="p1", nombre="Demo", raiz=raiz), chat_id="chat1"
    )


@pytest.fixture
def ctx_sin_proyecto() -> Contexto:
    return Contexto(AlmacenMemoria(), {}, None, chat_id="chat1")


class Usuario:
    """Hace lo que hace Plan B: pide el detalle, y si el usuario aprueba, ejecuta."""

    def __init__(self, ctx: Contexto) -> None:
        self.ctx = ctx
        self.h: dict[str, Herramienta] = {h.nombre: h for h in ConectorOficina().herramientas(ctx)}
        self.detalles: list[dict] = []

    def detalle(self, nombre: str, **args) -> dict:
        d = self.h[nombre].detalle(args)
        json.dumps(d)  # debe ser serializable
        return d

    async def __call__(self, nombre: str, **args) -> Resultado:
        d = self.h[nombre].detalle(args)
        json.dumps(d)
        self.detalles.append(d)
        r = await self.h[nombre].ejecutar(self.ctx, args)
        assert isinstance(r, Resultado)
        return r


@pytest.fixture
def usar(ctx: Contexto) -> Usuario:
    return Usuario(ctx)


def tres_partes(r: Resultado) -> None:
    assert r.ok is False
    assert len(r.texto.split(". ")) >= 3 or r.texto.count(".") >= 3, r.texto


def libro(ruta: Path, hojas: dict[str, list[list]] | None = None) -> Path:
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for nombre, filas in (
        hojas or {"Ventas": [["Producto", "Cant", "Precio"], ["Pan", 2, 1500]]}
    ).items():
        ws = wb.create_sheet(nombre)
        for f in filas:
            ws.append(f)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    wb.save(ruta)
    return ruta


def zip_con(ruta: Path, partes: dict[str, bytes | str], nivel: int = zipfile.ZIP_DEFLATED) -> Path:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(ruta, "w", nivel) as z:
        for n, c in partes.items():
            z.writestr(n, c)
    return ruta


# ---------------------------------------------------------------- el conector


def test_contrato_del_conector(ctx):
    c = ConectorOficina()
    assert c.id == "oficina" and c.siempre_listo is True and c.lectura_sensible is False
    hs = c.herramientas(ctx)
    assert {h.nombre for h in hs} == {
        "excel_listar_hojas",
        "excel_leer",
        "excel_buscar",
        "excel_escribir_celdas",
        "excel_crear",
        "csv_leer",
        "csv_escribir",
        "word_leer",
        "word_crear",
        "pdf_leer",
        "pptx_leer",
    }
    escrituras = {"excel_escribir_celdas", "excel_crear", "csv_escribir", "word_crear"}
    for h in hs:
        assert h.riesgo == ("escritura" if h.nombre in escrituras else "lectura")
        assert "Ejemplo" in h.descripcion or "ejemplo" in h.descripcion.lower()
        assert set(h.requeridos) <= set(h.parametros)
        json.dumps(h.parametros)
    assert c.herramientas(None)  # también sin proyecto


async def test_estado_y_probar(ctx, ctx_sin_proyecto):
    c = ConectorOficina()
    assert (await c.estado(ctx)).conectado
    e = await c.estado(ctx_sin_proyecto)
    assert e.conectado and "proyecto" in e.detalle
    assert (await c.probar(ctx)).ok
    assert await c.conectar(ctx, {}) == {"ok": True}
    await c.desconectar(ctx)


def test_resumen_no_incluye_contenido(ctx, usar):
    h = usar.h["excel_escribir_celdas"]
    r = h.resumen(
        {"ruta": "a.xlsx", "hoja": "H", "celdas": {"A1": CLAVE_FALSA, "B1": "texto secreto"}}
    )
    assert CLAVE_FALSA not in r and "texto secreto" not in r and "2 celdas" in r
    assert "\n" not in usar.h["excel_leer"].resumen({"ruta": "a\nb.xlsx"})
    assert usar.h["excel_leer"].resumen("no es dict")  # nunca lanza
    assert (
        usar.h["word_crear"].resumen({"ruta": "x.docx", "bloques": [{"texto": CLAVE_FALSA}]})
        == "Crear Word · x.docx"
    )


# ---------------------------------------------------------------- sin proyecto


@pytest.mark.parametrize(
    ("nombre", "args"),
    [
        ("excel_listar_hojas", {"ruta": "a.xlsx"}),
        ("excel_leer", {"ruta": "a.xlsx"}),
        ("excel_buscar", {"ruta": "a.xlsx", "texto": "x"}),
        ("excel_escribir_celdas", {"ruta": "a.xlsx", "hoja": "H", "celdas": {"A1": 1}}),
        ("excel_crear", {"ruta": "a.xlsx", "hojas": [{"nombre": "H"}]}),
        ("csv_leer", {"ruta": "a.csv"}),
        ("csv_escribir", {"ruta": "a.csv", "filas": [["a"]]}),
        ("word_leer", {"ruta": "a.docx"}),
        ("word_crear", {"ruta": "a.docx", "bloques": [{"tipo": "parrafo", "texto": "x"}]}),
        ("pdf_leer", {"ruta": "a.pdf"}),
        ("pptx_leer", {"ruta": "a.pptx"}),
    ],
)
async def test_sin_proyecto_error_en_tres_partes(ctx_sin_proyecto, nombre, args):
    u = Usuario(ctx_sin_proyecto)
    r = await u(nombre, **args)
    assert r.ok is False
    assert "No hay un proyecto abierto" in r.texto
    assert "Abre o crea un proyecto" in r.texto
    assert "carpeta de un proyecto" in r.texto
    d = u.detalles[-1]
    json.dumps(d)


# ---------------------------------------------------------------- Excel: lectura


async def test_excel_listar_y_leer(raiz, usar):
    libro(
        raiz / "v.xlsx",
        {
            "Ventas": [["Producto", "Cant", "Precio"], ["Pan", 2, 1500], ["Té", 1, 2300.5]],
            "Notas": [["x"]],
        },
    )
    r = await usar("excel_listar_hojas", ruta="v.xlsx")
    assert r.ok and '"Ventas" — A1:C3' in r.texto and '"Notas"' in r.texto
    r = await usar("excel_leer", ruta="v.xlsx")
    assert r.ok
    assert "| # | A | B | C |" in r.texto
    assert "| 1 | Producto | Cant | Precio |" in r.texto
    assert "| 3 | Té | 1 | 2300.5 |" in r.texto


async def test_excel_leer_rangos(raiz, usar):
    libro(raiz / "v.xlsx", {"H": [[f"{c}{f}" for c in "ABCDE"] for f in range(1, 11)]})
    r = await usar("excel_leer", ruta="v.xlsx", hoja="H", rango="B2:C3")
    assert (
        "| # | B | C |" in r.texto and "| 2 | B2 | C2 |" in r.texto and "| 3 | B3 | C3 |" in r.texto
    )
    assert "A2" not in r.texto and "D2" not in r.texto
    r = await usar("excel_leer", ruta="v.xlsx", rango="D:E", max_filas=2)
    assert "| 1 | D1 | E1 |" in r.texto and "| 2 | D2 | E2 |" in r.texto and "| 3 |" not in r.texto
    assert "Hay más filas" in r.texto
    r = await usar("excel_leer", ruta="v.xlsx", rango="9:10")
    assert "| 9 | A9 |" in r.texto and "| 10 | A10 |" in r.texto
    r = await usar("excel_leer", ruta="v.xlsx", rango="C5")
    assert "| 5 | C5 |" in r.texto
    r = await usar("excel_leer", ruta="v.xlsx", max_columnas=2, max_filas=1)
    assert "| 1 | A1 | B1 |" in r.texto and "Hay más columnas" in r.texto


@pytest.mark.parametrize("rango", ["A1:", "Z", "A0", "1A", "A1:B", "A1:B2:C3", "XFE1", "A1048577"])
async def test_excel_rango_invalido(raiz, usar, rango):
    libro(raiz / "v.xlsx")
    r = await usar("excel_leer", ruta="v.xlsx", rango=rango)
    assert r.ok is False and "rango" in r.texto.lower()


async def test_excel_hoja_inexistente_lista_las_que_hay(raiz, usar):
    libro(raiz / "v.xlsx", {"Ventas": [["a"]], "Notas": [["b"]]})
    r = await usar("excel_leer", ruta="v.xlsx", hoja="Gastos")
    assert r.ok is False and "`Ventas`" in r.texto and "`Notas`" in r.texto
    assert (await usar("excel_leer", ruta="v.xlsx", hoja="ventas")).ok  # sin distinguir mayúsculas


async def test_excel_hoja_vacia_y_limites_de_argumentos(raiz, usar):
    wb = openpyxl.Workbook()
    wb.save(raiz / "v.xlsx")
    r = await usar("excel_leer", ruta="v.xlsx")
    assert r.ok and "no tiene datos" in r.texto
    for malo in (
        {"max_filas": 0},
        {"max_filas": 10**6},
        {"max_columnas": 1000},
        {"max_filas": True},
    ):
        assert (await usar("excel_leer", ruta="v.xlsx", **malo)).ok is False
    assert (await usar("excel_leer", ruta="v.xlsx", extra=1)).ok is False
    assert (await usar("excel_leer")).ok is False


async def test_excel_formulas_con_y_sin_valor_guardado(raiz, usar):
    libro(raiz / "v.xlsx", {"H": [[2, 3, "=A1*B1"]]})
    r = await usar("excel_leer", ruta="v.xlsx")
    assert "(sin calcular)" in r.texto and "no se inventó" in r.texto
    r = await usar("excel_leer", ruta="v.xlsx", formulas=True)
    assert "=A1*B1 → (sin calcular)" in r.texto


async def test_excel_formulas_con_valor_guardado(raiz, usar):
    # un libro como lo deja Excel: la fórmula lleva su valor calculado
    libro(raiz / "base.xlsx", {"H": [[2, 3]]})
    with zipfile.ZipFile(raiz / "base.xlsx") as z:
        partes = {n: z.read(n) for n in z.namelist()}
    hoja = partes["xl/worksheets/sheet1.xml"].decode()
    assert "</row>" in hoja
    hoja = hoja.replace("</row>", '<c r="C1"><f>A1*B1</f><v>6</v></c></row>', 1)
    partes["xl/worksheets/sheet1.xml"] = hoja.encode()
    zip_con(raiz / "v.xlsx", partes)
    r = await usar("excel_leer", ruta="v.xlsx")
    assert "| 1 | 2 | 3 | 6 |" in r.texto and "sin calcular" not in r.texto
    r = await usar("excel_leer", ruta="v.xlsx", formulas=True)
    assert "=A1*B1 → 6" in r.texto
    r = await usar("excel_buscar", ruta="v.xlsx", texto="6")
    assert "H!C1: 6 (fórmula =A1*B1)" in r.texto


async def test_excel_fechas_y_tipos(raiz, usar):
    import datetime as dt

    libro(
        raiz / "v.xlsx",
        {"H": [[dt.datetime(2026, 10, 1), dt.datetime(2026, 10, 1, 8, 30), True, 0.1 + 0.2]]},
    )
    r = await usar("excel_leer", ruta="v.xlsx")
    assert "2026-10-01 |" in r.texto and "2026-10-01 08:30:00" in r.texto
    assert "VERDADERO" in r.texto and "| 0.3 |" in r.texto


async def test_excel_texto_largo_y_pipes_se_escapan(raiz, usar):
    libro(raiz / "v.xlsx", {"H": [["a|b", "x" * 500, "l1\nl2"]]})
    r = await usar("excel_leer", ruta="v.xlsx")
    assert "a\\|b" in r.texto and "x" * 199 + "…" in r.texto and "x" * 201 not in r.texto
    assert "l1\\nl2" in r.texto


async def test_excel_salida_redacta_claves(raiz, usar):
    libro(raiz / "v.xlsx", {"H": [["token", CLAVE_FALSA]]})
    r = await usar("excel_leer", ruta="v.xlsx")
    assert CLAVE_FALSA not in r.texto and "[REDACTADO]" in r.texto
    r = await usar("excel_buscar", ruta="v.xlsx", texto="gsk_")
    assert CLAVE_FALSA not in r.texto


async def test_excel_salida_grande_se_corta_con_aviso(raiz, usar):
    filas = [[("x" * 190) + str(i) for _ in range(30)] for i in range(200)]
    libro(raiz / "v.xlsx", {"H": filas})
    r = await usar("excel_leer", ruta="v.xlsx", max_filas=200)
    assert r.ok and len(r.texto) <= oficina.MAX_CARACTERES + 200
    assert "se cortó antes de la fila" in r.texto


async def test_excel_buscar(raiz, usar):
    libro(raiz / "v.xlsx", {"A": [["Ana", "x"], ["Luis", "ana maría"]], "B": [["ANA"]]})
    r = await usar("excel_buscar", ruta="v.xlsx", texto="ana")
    assert (
        "3 coincidencias" in r.texto
        and "A!A1: Ana" in r.texto
        and "A!B2: ana maría" in r.texto
        and "B!A1: ANA" in r.texto
    )
    r = await usar("excel_buscar", ruta="v.xlsx", texto="ana", mayusculas=True)
    assert "1 coincidencias" in r.texto and "A!B2" in r.texto
    r = await usar("excel_buscar", ruta="v.xlsx", texto="ana", exacto=True, hoja="A")
    assert "1 coincidencias" in r.texto and "A!A1" in r.texto
    r = await usar("excel_buscar", ruta="v.xlsx", texto="nada")
    assert r.ok and "Sin coincidencias" in r.texto
    assert (await usar("excel_buscar", ruta="v.xlsx", texto="")).ok is False
    assert (await usar("excel_buscar", ruta="v.xlsx", texto="a", en="otro")).ok is False
    r = await usar("excel_buscar", ruta="v.xlsx", texto="a", max_resultados=1)
    assert "1 coincidencias" in r.texto and "Se muestran las primeras 1" in r.texto


async def test_excel_buscar_en_formulas(raiz, usar):
    libro(raiz / "v.xlsx", {"H": [[1, 2, "=SUM(A1:B1)"]]})
    r = await usar("excel_buscar", ruta="v.xlsx", texto="SUM", en="formulas")
    assert "H!C1: =SUM(A1:B1)" in r.texto
    r = await usar("excel_buscar", ruta="v.xlsx", texto="SUM", en="valores")
    assert "Sin coincidencias" in r.texto


# ---------------------------------------------------------------- rutas y sandbox

LECTORES = [
    ("excel_leer", ".xlsx"),
    ("excel_listar_hojas", ".xlsx"),
    ("excel_buscar", ".xlsx"),
    ("csv_leer", ".csv"),
    ("word_leer", ".docx"),
    ("pdf_leer", ".pdf"),
    ("pptx_leer", ".pptx"),
]


def args_de(nombre: str, ruta: str) -> dict:
    return {"ruta": ruta, **({"texto": "x"} if nombre == "excel_buscar" else {})}


@pytest.mark.parametrize(("nombre", "ext"), LECTORES)
async def test_lectores_rechazan_rutas_fuera_del_proyecto(raiz, tmp_path, usar, nombre, ext):
    fuera = tmp_path / f"fuera{ext}"
    fuera.write_bytes(b"x")
    for ruta in (
        str(fuera),
        f"/etc/passwd{ext}",
        f"../fuera{ext}",
        f"sub/../../fuera{ext}",
        f"~/a{ext}",
        f"C:\\a{ext}",
    ):
        r = await usar(nombre, **args_de(nombre, ruta))
        assert r.ok is False, ruta
        assert "Por qué" in r.texto or "proyecto" in r.texto, r.texto


@pytest.mark.skipif(not POSIX, reason="enlaces simbólicos")
@pytest.mark.parametrize(("nombre", "ext"), LECTORES)
async def test_lectores_rechazan_symlinks_que_salen(raiz, tmp_path, usar, nombre, ext):
    fuera = tmp_path / f"externo{ext}"
    libro(tmp_path / "externo.xlsx") if ext == ".xlsx" else fuera.write_bytes(b"dato")
    (raiz / f"enlace{ext}").symlink_to(fuera)
    (raiz / "carpeta_enlace").symlink_to(tmp_path)
    for ruta in (f"enlace{ext}", f"carpeta_enlace/externo{ext}"):
        r = await usar(nombre, **args_de(nombre, ruta))
        assert r.ok is False and "fuera de la carpeta del proyecto" in r.texto


@pytest.mark.skipif(not POSIX, reason="enlaces simbólicos")
async def test_symlink_dentro_del_proyecto_si_se_permite(raiz, usar):
    libro(raiz / "real.xlsx")
    (raiz / "alias.xlsx").symlink_to(raiz / "real.xlsx")
    assert (await usar("excel_leer", ruta="alias.xlsx")).ok


@pytest.mark.parametrize(
    "nombre_malo",
    [
        "CON.xlsx",
        "NUL.xlsx",
        "com1.xlsx",
        "LPT9.xlsx",
        "aux.xlsx",
        "libro.xlsx:flujo",
        "libro.xlsx::$DATA",
        "a?.xlsx",
        "libro.xlsx ",
    ],
)
async def test_nombres_de_windows_rechazados(raiz, usar, nombre_malo):
    for nombre in (
        "excel_leer",
        "excel_escribir_celdas",
        "excel_crear",
        "csv_escribir",
        "word_crear",
    ):
        args = {
            "excel_leer": {"ruta": nombre_malo},
            "excel_escribir_celdas": {"ruta": nombre_malo, "hoja": "H", "celdas": {"A1": 1}},
            "excel_crear": {"ruta": nombre_malo, "hojas": [{"nombre": "H"}]},
            "csv_escribir": {"ruta": nombre_malo, "filas": [["a"]]},
            "word_crear": {"ruta": nombre_malo, "bloques": [{"tipo": "parrafo", "texto": "x"}]},
        }[nombre]
        r = await usar(nombre, **args)
        assert r.ok is False and r.resumen == "ruta rechazada", (nombre, r.texto)
    assert not list(raiz.iterdir())


@pytest.mark.parametrize(
    "secreto",
    [
        "credentials.xlsx",
        "secretos.xlsx",
        "token.csv",
        ".env",
        "claves/id_rsa",
        "config/client_secret.json",
    ],
)
async def test_archivos_secretos_bloqueados(raiz, usar, secreto):
    destino = raiz / secreto
    destino.parent.mkdir(parents=True, exist_ok=True)
    if secreto.endswith(".xlsx"):
        libro(destino)
    else:
        destino.write_text("CLAVE=" + CLAVE_FALSA)
    for nombre in ("excel_leer", "csv_leer", "word_leer", "pdf_leer", "pptx_leer"):
        r = await usar(nombre, ruta=secreto)
        assert r.ok is False and "secretos" in r.texto and CLAVE_FALSA not in r.texto, (
            nombre,
            r.texto,
        )
    r = await usar(
        "csv_escribir",
        ruta=secreto if secreto.endswith(".csv") else "token.csv",
        filas=[["a"]],
        modo="sobrescribir",
    )
    assert r.ok is False


async def test_carpeta_interna_y_datos_de_planb_bloqueados(raiz, usar, aislar_planb):
    (raiz / ".planb").mkdir()
    libro(raiz / ".planb" / "x.xlsx")
    assert (await usar("excel_leer", ruta=".planb/x.xlsx")).ok is False
    assert (await usar("csv_escribir", ruta=".git/a.csv", filas=[["a"]])).ok is False
    assert (
        await usar("excel_crear", ruta=".planb/respaldo/n.xlsx", hojas=[{"nombre": "H"}])
    ).ok is False


async def test_ruta_es_una_carpeta_o_no_existe(raiz, usar):
    (raiz / "carpeta.xlsx").mkdir()
    r = await usar("excel_leer", ruta="carpeta.xlsx")
    assert r.ok is False and "carpeta" in r.texto
    r = await usar("excel_leer", ruta="no_existe.xlsx")
    assert r.ok is False and "no existe" in r.texto
    r = await usar("excel_leer", ruta="")
    assert r.ok is False


async def test_extension_incorrecta(raiz, usar):
    (raiz / "a.txt").write_text("x")
    for nombre in ("excel_leer", "word_leer", "pdf_leer", "pptx_leer"):
        r = await usar(nombre, ruta="a.txt")
        assert r.ok is False and "no termina en" in r.texto


@pytest.mark.parametrize("ext", [".xlsm", ".xlsb", ".xls", ".xltm", ".xlam"])
async def test_formatos_con_macros_rechazados_con_mensaje_claro(raiz, usar, ext):
    (raiz / f"m{ext}").write_bytes(b"PK\x03\x04")
    for nombre in ("excel_leer", "excel_listar_hojas", "excel_buscar"):
        r = await usar(nombre, **args_de(nombre, f"m{ext}"))
        assert r.ok is False and "macros" in r.texto and ".xlsx" in r.texto, r.texto
    r = await usar("excel_escribir_celdas", ruta=f"m{ext}", hoja="H", celdas={"A1": 1})
    assert r.ok is False and "macros" in r.texto
    r = await usar("excel_crear", ruta=f"nuevo{ext}", hojas=[{"nombre": "H"}])
    assert r.ok is False and "macros" in r.texto
    assert not (raiz / f"nuevo{ext}").exists()


@pytest.mark.parametrize(
    ("ext", "nombre"),
    [(".docm", "word_leer"), (".doc", "word_leer"), (".pptm", "pptx_leer"), (".ppt", "pptx_leer")],
)
async def test_documentos_con_macros_rechazados(raiz, usar, ext, nombre):
    (raiz / f"m{ext}").write_bytes(b"PK\x03\x04")
    r = await usar(nombre, ruta=f"m{ext}")
    assert r.ok is False and "macros" in r.texto


async def test_xlsx_con_vbaproject_adentro_rechazado(raiz, usar):
    libro(raiz / "base.xlsx")
    with zipfile.ZipFile(raiz / "base.xlsx") as z:
        partes = {n: z.read(n) for n in z.namelist()}
    partes["xl/vbaProject.bin"] = b"\x00macro"
    zip_con(raiz / "v.xlsx", partes)
    for nombre in ("excel_leer", "excel_listar_hojas"):
        r = await usar(nombre, ruta="v.xlsx")
        assert r.ok is False and "macros" in r.texto
    r = await usar("excel_escribir_celdas", ruta="v.xlsx", hoja="Ventas", celdas={"A1": 1})
    assert r.ok is False and "macros" in r.texto


# ---------------------------------------------------------------- archivos hostiles


async def test_archivo_enorme_se_rechaza_sin_leerlo_entero(raiz, usar):
    with (raiz / "grande.xlsx").open("wb") as f:
        f.truncate(oficina.MAX_ARCHIVO + 1)
    for nombre in ("excel_leer", "word_leer", "pdf_leer", "pptx_leer", "csv_leer"):
        ruta = "grande.xlsx"
        ext = {
            "excel_leer": ".xlsx",
            "word_leer": ".docx",
            "pdf_leer": ".pdf",
            "pptx_leer": ".pptx",
            "csv_leer": ".csv",
        }[nombre]
        (raiz / ruta).replace(raiz / f"grande{ext}")
        r = await usar(nombre, ruta=f"grande{ext}")
        assert r.ok is False and "demasiado grande" in r.texto and "20 MB" in r.texto
        (raiz / f"grande{ext}").replace(raiz / ruta)


async def test_archivo_vacio_y_no_zip(raiz, usar):
    (raiz / "v.xlsx").write_bytes(b"")
    assert "vacío" in (await usar("excel_leer", ruta="v.xlsx")).texto
    (raiz / "v.xlsx").write_bytes(b"esto no es un zip")
    r = await usar("excel_leer", ruta="v.xlsx")
    assert r.ok is False and "no es un .xlsx válido" in r.texto
    (raiz / "v.xlsx").write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 100)
    r = await usar("excel_leer", ruta="v.xlsx")
    assert r.ok is False and "contraseña" in r.texto
    (raiz / "v.xlsx").write_bytes(b"PK\x03\x04truncado")
    assert (await usar("excel_leer", ruta="v.xlsx")).ok is False


async def test_zip_bomb_por_razon_de_compresion(raiz, usar):
    ceros = b"\x00" * (60 * 1024 * 1024)
    zip_con(
        raiz / "v.xlsx",
        {"[Content_Types].xml": "<x/>", "xl/workbook.xml": "<x/>", "xl/relleno.xml": ceros},
    )
    zip_con(raiz / "d.docx", {"word/document.xml": ceros})
    zip_con(raiz / "p.pptx", {"ppt/presentation.xml": ceros})
    assert (raiz / "v.xlsx").stat().st_size < oficina.MAX_ARCHIVO
    for nombre, ruta in (
        ("excel_leer", "v.xlsx"),
        ("word_leer", "d.docx"),
        ("pptx_leer", "p.pptx"),
        ("excel_listar_hojas", "v.xlsx"),
    ):
        r = await usar(nombre, ruta=ruta)
        assert r.ok is False and "bomba zip" in r.texto, (nombre, r.texto)
    r = await usar("excel_escribir_celdas", ruta="v.xlsx", hoja="H", celdas={"A1": 1})
    assert r.ok is False and "bomba zip" in r.texto


async def test_zip_bomb_por_bytes_totales(raiz, usar, monkeypatch):
    monkeypatch.setattr(oficina, "MAX_DESCOMPRIMIDO_LECTURA", 1024 * 1024)
    zip_con(
        raiz / "v.xlsx",
        {"xl/workbook.xml": "<x/>", "a.bin": os.urandom(600_000), "b.bin": os.urandom(600_000)},
    )
    r = await usar("excel_leer", ruta="v.xlsx")
    assert r.ok is False and "bomba zip" in r.texto and "demasiado" in r.texto


async def test_zip_con_demasiadas_entradas(raiz, usar):
    zip_con(raiz / "d.docx", {f"p{i}.txt": "x" for i in range(oficina.MAX_ENTRADAS_ZIP + 10)})
    r = await usar("word_leer", ruta="d.docx")
    assert r.ok is False and "bomba zip" in r.texto and "demasiadas partes" in r.texto


async def test_zip_que_miente_en_el_tamano_declarado(raiz, usar):
    zip_con(raiz / "d.docx", {"word/document.xml": b"<w:document/>" + b"A" * 5000})
    crudo = bytearray((raiz / "d.docx").read_bytes())
    # el directorio central declara 10 bytes de tamaño real: zipfile corta la lectura
    i = crudo.rfind(b"PK\x01\x02")
    crudo[i + 24 : i + 28] = (10).to_bytes(4, "little")
    (raiz / "d.docx").write_bytes(bytes(crudo))
    r = await usar("word_leer", ruta="d.docx")
    assert r.ok is False  # error limpio, no excepción


DOCTYPE = b'<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;&lol;">]>'
DOCTYPE_EXTERNO = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'


@pytest.mark.parametrize("cabecera", [DOCTYPE, DOCTYPE_EXTERNO])
async def test_xml_con_entidades_rechazado(raiz, usar, cabecera):
    cuerpo = (
        cabecera
        + b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>&xxe;&lol2;</w:t></w:r></w:p></w:body></w:document>'
    )
    zip_con(raiz / "d.docx", {"word/document.xml": cuerpo})
    r = await usar("word_leer", ruta="d.docx")
    assert r.ok is False and "XML no permitido" in r.texto and "root:" not in r.texto
    zip_con(raiz / "p.pptx", {"ppt/presentation.xml": cuerpo})
    assert "XML no permitido" in (await usar("pptx_leer", ruta="p.pptx")).texto
    libro(raiz / "base.xlsx")
    with zipfile.ZipFile(raiz / "base.xlsx") as z:
        partes = {n: z.read(n) for n in z.namelist()}
    partes["xl/sharedStrings.xml"] = cabecera + b"<sst/>"
    zip_con(raiz / "v.xlsx", partes)
    for nombre in ("excel_leer", "excel_listar_hojas", "excel_buscar"):
        r = await usar(nombre, **args_de(nombre, "v.xlsx"))
        assert r.ok is False and "XML no permitido" in r.texto, (nombre, r.texto)
    r = await usar("excel_escribir_celdas", ruta="v.xlsx", hoja="Ventas", celdas={"A1": 1})
    assert r.ok is False and "XML no permitido" in r.texto


async def test_xml_utf16_o_codificacion_rara_no_esconde_doctype(raiz, usar):
    doc = '<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE x [<!ENTITY a "b">]><x/>'.encode(
        "utf-16"
    )
    zip_con(raiz / "d.docx", {"word/document.xml": doc})
    assert "XML no permitido" in (await usar("word_leer", ruta="d.docx")).texto
    ebcdic = '<?xml version="1.0" encoding="cp037"?><x/>'.encode("cp037")
    zip_con(raiz / "d.docx", {"word/document.xml": ebcdic})
    assert "XML no permitido" in (await usar("word_leer", ruta="d.docx")).texto
    zip_con(
        raiz / "d.docx", {"word/document.xml": b'<?xml version="1.0" encoding="iso-8859-1"?><x/>'}
    )
    assert "XML no permitido" in (await usar("word_leer", ruta="d.docx")).texto


async def test_xml_con_anidamiento_extremo(raiz, usar):
    n = oficina.MAX_PROFUNDIDAD_XML + 50
    w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    doc = (
        f"<w:document {w}><w:body>"
        + "<w:sdt>" * n
        + "<w:p/>"
        + "</w:sdt>" * n
        + "</w:body></w:document>"
    )
    zip_con(raiz / "d.docx", {"word/document.xml": doc})
    r = await usar("word_leer", ruta="d.docx")
    assert r.ok is False and "anidado" in r.texto


async def test_xml_mal_formado(raiz, usar):
    zip_con(raiz / "d.docx", {"word/document.xml": "<w:document><w:body>"})
    r = await usar("word_leer", ruta="d.docx")
    assert r.ok is False and "dañado" in r.texto


async def test_una_herramienta_nunca_lanza(raiz, usar):
    (raiz / "v.xlsx").write_bytes(zipfile_vacio())
    for nombre, ruta in (("excel_leer", "v.xlsx"), ("word_leer", "v.xlsx")):
        r = await usar(nombre, ruta=ruta)
        assert isinstance(r, Resultado) and r.ok is False
    for args in ("texto", 5, None, [1], {"ruta": 5}, {"ruta": ["a"]}):
        for h in usar.h.values():
            r = await h.ejecutar(usar.ctx, args)
            assert isinstance(r, Resultado) and r.ok is False
            h.resumen(args)
            h.detalle(args)


def zipfile_vacio() -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w"):
        pass
    return b.getvalue()


# ---------------------------------------------------------------- Excel: escritura


def leer_hoja(ruta: Path, hoja: str | None = None, *, data_only: bool = False):
    wb = openpyxl.load_workbook(ruta, data_only=data_only)
    return wb[hoja] if hoja else wb.active


async def test_escribir_celdas_con_respaldo_y_diff(raiz, usar):
    libro(raiz / "v.xlsx", {"Ventas": [["Producto", "Cant", "Total"], ["Pan", 2, "=B2*100"]]})
    original = (raiz / "v.xlsx").read_bytes()
    args = {"ruta": "v.xlsx", "hoja": "Ventas", "celdas": {"B2": 5, "C3": "nuevo", "A2": "Pan"}}
    d = usar.detalle("excel_escribir_celdas", **args)
    assert d["accion"] == "editar celdas" and d["hoja"] == "Ventas" and d["total_cambios"] == 2
    por_celda = {c["celda"]: c for c in d["cambios"]}
    assert por_celda["B2"] == {
        "celda": "B2",
        "antes": 2,
        "despues": 5,
        "tipo_antes": "valor",
        "tipo_despues": "valor",
    }
    assert por_celda["C3"]["antes"] is None and por_celda["C3"]["tipo_antes"] == "vacía"
    assert "A2" not in por_celda  # no cambió
    assert d["antes_sha256"] and "recalcular" in d["nota"] and "respaldo" in d["respaldo"].lower()
    r = await usar("excel_escribir_celdas", **args)
    assert r.ok, r.texto
    assert "Respaldo del original en .planb/respaldo/" in r.texto and "sin calcular" in r.texto
    respaldos = list((raiz / ".planb" / "respaldo").iterdir())
    assert len(respaldos) == 1 and respaldos[0].read_bytes() == original
    ws = leer_hoja(raiz / "v.xlsx", "Ventas")
    assert ws["B2"].value == 5 and ws["C3"].value == "nuevo"
    assert r.meta["celdas"] == 2


async def test_escribir_conserva_formulas_y_estilos(raiz, usar):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "H"
    ws["A1"] = "Titulo"
    ws["A1"].font = Font(bold=True, color="FF0000")
    ws["B1"] = 10
    ws["B1"].number_format = "#,##0.00"
    ws["C1"] = "=B1*2"
    ws["D1"] = "=SUM(B1:C1)"
    ws.column_dimensions["A"].width = 33
    ws.merge_cells("F1:G1")
    ws.freeze_panes = "A2"
    wb.save(raiz / "v.xlsx")
    r = await usar("excel_escribir_celdas", ruta="v.xlsx", hoja="H", celdas={"B1": 20, "E1": "x"})
    assert r.ok, r.texto
    ws = leer_hoja(raiz / "v.xlsx", "H")
    assert ws["C1"].value == "=B1*2" and ws["D1"].value == "=SUM(B1:C1)"
    assert (ws["A1"].font.bold and ws["A1"].font.color.rgb == "00FF0000") or ws[
        "A1"
    ].font.color.rgb.endswith("FF0000")
    assert ws["B1"].number_format == "#,##0.00" and ws["B1"].value == 20
    assert ws.column_dimensions["A"].width == 33
    assert "F1:G1" in {str(m) for m in ws.merged_cells.ranges}
    assert ws.freeze_panes == "A2"
    wb2 = openpyxl.load_workbook(raiz / "v.xlsx")
    assert wb2.calculation.fullCalcOnLoad is True


async def test_escribir_formula_y_advertencia_al_pisar_formula(raiz, usar):
    libro(raiz / "v.xlsx", {"H": [[1, 2, "=A1+B1"]]})
    d = usar.detalle(
        "excel_escribir_celdas", ruta="v.xlsx", hoja="H", celdas={"C1": 99, "D1": "=C1*2"}
    )
    c = {x["celda"]: x for x in d["cambios"]}
    assert (
        c["C1"]["antes"] == "=A1+B1"
        and c["C1"]["tipo_antes"] == "fórmula"
        and c["C1"]["tipo_despues"] == "valor"
    )
    assert c["D1"]["tipo_despues"] == "fórmula"
    assert any("Reemplaza fórmulas" in a and "C1" in a for a in d["advertencias"])
    assert (
        await usar(
            "excel_escribir_celdas", ruta="v.xlsx", hoja="H", celdas={"C1": 99, "D1": "=C1*2"}
        )
    ).ok
    ws = leer_hoja(raiz / "v.xlsx", "H")
    assert ws["C1"].value == 99 and ws["D1"].value == "=C1*2"


async def test_escribir_no_inventa_resultados_de_formulas(raiz, usar):
    libro(raiz / "v.xlsx", {"H": [[2, 3]]})
    r = await usar("excel_escribir_celdas", ruta="v.xlsx", hoja="H", celdas={"C1": "=A1*B1"})
    assert (
        "no puede recalcular" in r.texto and "6" not in r.texto.replace("6 ", "")
    ) or "recalcular" in r.texto
    assert "= 6" not in r.texto and "→ 6" not in r.texto
    assert leer_hoja(raiz / "v.xlsx", "H", data_only=True)["C1"].value is None
    leido = await usar("excel_leer", ruta="v.xlsx")
    assert "(sin calcular)" in leido.texto


async def test_escribir_sin_cambios_no_toca_ni_respalda(raiz, usar):
    libro(raiz / "v.xlsx", {"H": [["a", 1]]})
    antes = (raiz / "v.xlsx").read_bytes()
    r = await usar("excel_escribir_celdas", ruta="v.xlsx", hoja="H", celdas={"A1": "a", "B1": 1})
    assert r.ok and "no se cambió nada" in r.texto
    assert (raiz / "v.xlsx").read_bytes() == antes and not (raiz / ".planb").exists()


async def test_escribir_hoja_nueva_solo_si_se_pide(raiz, usar):
    libro(raiz / "v.xlsx", {"H": [["a"]]})
    r = await usar("excel_escribir_celdas", ruta="v.xlsx", hoja="Otra", celdas={"A1": 1})
    assert r.ok is False and "`H`" in r.texto and "crear_hoja" in r.texto
    d = usar.detalle(
        "excel_escribir_celdas", ruta="v.xlsx", hoja="Otra", celdas={"A1": 1}, crear_hoja=True
    )
    assert d["hoja_nueva"] is True
    assert (
        await usar(
            "excel_escribir_celdas", ruta="v.xlsx", hoja="Otra", celdas={"A1": 1}, crear_hoja=True
        )
    ).ok
    assert leer_hoja(raiz / "v.xlsx", "Otra")["A1"].value == 1
    for malo in ("a/b", "x" * 32, "[x]", "'x", "History"):
        r = await usar(
            "excel_escribir_celdas", ruta="v.xlsx", hoja=malo, celdas={"A1": 1}, crear_hoja=True
        )
        assert r.ok is False, malo


async def test_escribir_validaciones_de_celdas(raiz, usar):
    libro(raiz / "v.xlsx", {"H": [["a"]]})
    casos = [
        {},
        {"A1:B2": 1},
        {"ZZZZ1": 1},
        {"A0": 1},
        {"A1048577": 1},
        {"A1": [1]},
        {"A1": {"x": 1}},
        {"A1": "x\x00y"},
        {"A1": float("nan")},
        {"A1": "x" * 40000},
        {"a1": 1, "A1": 2},
        {"A1": "=" + "1+" * 5000 + "1"},
    ]
    for celdas in casos:
        r = await usar("excel_escribir_celdas", ruta="v.xlsx", hoja="H", celdas=celdas)
        assert r.ok is False, celdas
    muchas = {f"A{i}": i for i in range(1, oficina.MAX_CELDAS_ESCRIBIR + 2)}
    assert (
        "demasiadas"
        in (await usar("excel_escribir_celdas", ruta="v.xlsx", hoja="H", celdas=muchas)).texto
    )


@pytest.mark.parametrize(
    "formula",
    [
        "=cmd|'/c calc'!A1",
        '=WEBSERVICE("http://x")',
        '=EXEC("calc")',
        "='C:\\datos\\[otro.xlsx]Hoja1'!A1",
        "=[otro.xlsx]Hoja1!A1",
        '=HYPERLINK("http://malo","x")',
        '=CALL("a")',
    ],
)
async def test_formulas_peligrosas_bloqueadas(raiz, usar, formula):
    libro(raiz / "v.xlsx", {"H": [["a"]]})
    antes = (raiz / "v.xlsx").read_bytes()
    r = await usar("excel_escribir_celdas", ruta="v.xlsx", hoja="H", celdas={"B1": formula})
    assert r.ok is False and "no está permitida" in r.texto
    assert (raiz / "v.xlsx").read_bytes() == antes
    r = await usar("excel_crear", ruta="n.xlsx", hojas=[{"nombre": "H", "filas": [[formula]]}])
    assert r.ok is False and not (raiz / "n.xlsx").exists()


async def test_escribir_celda_combinada_y_hoja_protegida(raiz, usar):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "H"
    ws.merge_cells("A1:B2")
    wb.create_sheet("P").protection.sheet = True
    wb.save(raiz / "v.xlsx")
    r = await usar("excel_escribir_celdas", ruta="v.xlsx", hoja="H", celdas={"B2": 1})
    assert r.ok is False and "combinado" in r.texto
    assert (await usar("excel_escribir_celdas", ruta="v.xlsx", hoja="H", celdas={"A1": 1})).ok
    r = await usar("excel_escribir_celdas", ruta="v.xlsx", hoja="P", celdas={"A1": 1})
    assert r.ok is False and "protegida" in r.texto


async def test_escribir_advierte_si_se_perderian_graficos(raiz, usar):
    from openpyxl.chart import BarChart, Reference

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "H"
    for i in range(1, 4):
        ws.append([i])
    g = BarChart()
    g.add_data(Reference(ws, min_col=1, min_row=1, max_row=3))
    ws.add_chart(g, "C1")
    wb.save(raiz / "v.xlsx")
    d = usar.detalle("excel_escribir_celdas", ruta="v.xlsx", hoja="H", celdas={"A1": 9})
    assert any("gráficos" in a for a in d["advertencias"])
    assert "gráficos" in (await usar("excel_listar_hojas", ruta="v.xlsx")).texto


async def test_escribir_clave_en_celda_advierte(raiz, usar):
    libro(raiz / "v.xlsx", {"H": [["a"]]})
    d = usar.detalle("excel_escribir_celdas", ruta="v.xlsx", hoja="H", celdas={"B1": CLAVE_FALSA})
    assert any("clave" in a for a in d["advertencias"])


async def test_escribir_archivo_inexistente_apunta_a_excel_crear(raiz, usar):
    r = await usar("excel_escribir_celdas", ruta="nada.xlsx", hoja="H", celdas={"A1": 1})
    assert r.ok is False and "no existe" in r.texto


async def test_cambio_entre_aprobacion_y_ejecucion_se_detecta(raiz, usar):
    libro(raiz / "v.xlsx", {"H": [["a", 1]]})
    args = {"ruta": "v.xlsx", "hoja": "H", "celdas": {"B1": 2}}
    usar.h["excel_escribir_celdas"].detalle(args)  # el usuario ve esto
    libro(raiz / "v.xlsx", {"H": [["a", 1], ["otro", "cambio"]]})  # alguien edita el archivo
    modificado = (raiz / "v.xlsx").read_bytes()
    r = await usar.h["excel_escribir_celdas"].ejecutar(usar.ctx, args)
    assert r.ok is False and "cambió mientras esperabas" in r.texto
    assert (raiz / "v.xlsx").read_bytes() == modificado and not (raiz / ".planb").exists()


async def test_cambio_a_mitad_de_escritura_tambien_se_detecta(raiz, usar, monkeypatch):
    libro(raiz / "v.xlsx", {"H": [["a", 1]]})
    original_aplicar = oficina._aplicar_bytes

    def cambia_antes(raiz_, ruta, nuevo, sha):
        libro(raiz_ / ruta, {"H": [["z", 9]]})
        return original_aplicar(raiz_, ruta, nuevo, sha)

    monkeypatch.setattr(oficina, "_aplicar_bytes", cambia_antes)
    r = await usar("excel_escribir_celdas", ruta="v.xlsx", hoja="H", celdas={"B1": 2})
    assert r.ok is False and "cambió" in r.texto
    assert leer_hoja(raiz / "v.xlsx", "H")["A1"].value == "z"


async def test_escritura_no_deja_temporales_y_audita(raiz, usar, aislar_planb):
    libro(raiz / "v.xlsx", {"H": [["a"]]})
    assert (await usar("excel_escribir_celdas", ruta="v.xlsx", hoja="H", celdas={"A2": "b"})).ok
    assert not [p for p in raiz.iterdir() if p.name.startswith(".planb-tmp")]
    linea = json.loads((aislar_planb / "auditoria.jsonl").read_text().splitlines()[-1])
    assert (
        linea["evento"] == "archivo_escrito"
        and linea["ruta"] == "v.xlsx"
        and linea["chat"] == "chat1"
    )
    assert linea["accion"] == "editar celdas" and linea["respaldo"].startswith(".planb/respaldo/")


async def test_excel_crear_completo(raiz, usar):
    args = {
        "ruta": "informes/gastos.xlsx",
        "hojas": [
            {
                "nombre": "Gastos",
                "encabezados": ["Fecha", "Detalle", "Monto"],
                "filas": [["2026-10-01", "Café", 2500], ["2026-10-02", "Taxi", 8300.5]],
            },
            {"nombre": "Resumen", "filas": [["Total", "=SUM(Gastos!C2:C3)"]]},
        ],
    }
    d = usar.detalle("excel_crear", **args)
    assert (
        d["total_celdas"] == 11 and d["crea_carpetas"] == ["informes"] and d["antes_sha256"] is None
    )
    assert (
        d["hojas"][0]["filas"][1] == ["2026-10-02", "Taxi", 8300.5]
        and d["hojas"][1]["encabezados"] == []
    )
    r = await usar("excel_crear", **args)
    assert r.ok, r.texto
    wb = openpyxl.load_workbook(raiz / "informes" / "gastos.xlsx")
    assert wb.sheetnames == ["Gastos", "Resumen"]
    g = wb["Gastos"]
    assert g["A1"].font.bold and g.freeze_panes == "A2" and g["C3"].value == 8300.5
    assert wb["Resumen"]["B1"].value == "=SUM(Gastos!C2:C3)"
    assert g.column_dimensions["B"].width >= 8
    leido = await usar("excel_leer", ruta="informes/gastos.xlsx", hoja="Gastos")
    assert "| 3 | 2026-10-02 | Taxi | 8300.5 |" in leido.texto


async def test_excel_crear_no_pisa_y_valida(raiz, usar):
    libro(raiz / "v.xlsx")
    original = (raiz / "v.xlsx").read_bytes()
    r = await usar("excel_crear", ruta="v.xlsx", hojas=[{"nombre": "H"}])
    assert r.ok is False and "ya existe" in r.texto and (raiz / "v.xlsx").read_bytes() == original
    malos = [
        [],
        [{"nombre": "A"}, {"nombre": "a"}],
        [{"nombre": "x" * 40}],
        [{"nombre": "H", "filas": [[1] * 101]}],
        [{"nombre": "H", "filas": "no"}],
        [{"nombre": "H", "extra": 1}],
        [{"nombre": "H", "filas": [[{"a": 1}]]}],
        ["no objeto"],
        [{"nombre": f"H{i}"} for i in range(oficina.MAX_HOJAS_CREAR + 1)],
        [{"nombre": "H", "filas": [[i] * 10 for i in range(600)]}],
    ]
    for hojas in malos:
        assert (await usar("excel_crear", ruta="n.xlsx", hojas=hojas)).ok is False, hojas
    assert not (raiz / "n.xlsx").exists()


async def test_excel_crear_texto_que_parece_numero_se_conserva(raiz, usar):
    assert (
        await usar(
            "excel_crear",
            ruta="n.xlsx",
            hojas=[{"nombre": "H", "filas": [["00123", "1e3", "2026-01-05", 7, True, None]]}],
        )
    ).ok
    ws = leer_hoja(raiz / "n.xlsx", "H")
    assert ws["A1"].value == "00123" and ws["B1"].value == "1e3" and ws["C1"].value == "2026-01-05"
    assert ws["D1"].value == 7 and ws["E1"].value is True and ws["F1"].value is None


# ---------------------------------------------------------------- CSV


@pytest.mark.parametrize(
    ("sep", "nombre"),
    [(",", "coma"), (";", "punto y coma"), ("\t", "tabulador"), ("|", "barra vertical")],
)
async def test_csv_detecta_separador(raiz, usar, sep, nombre):
    filas = [["producto", "precio", "nota"], ["pan", "1,5", "ok"], ["té", "2.5", "x y"]]
    import csv as _csv

    with (raiz / "d.csv").open("w", newline="", encoding="utf-8") as f:
        _csv.writer(f, delimiter=sep).writerows(filas)
    r = await usar("csv_leer", ruta="d.csv")
    assert r.ok and f"separador {nombre}" in r.texto, r.texto
    assert "| 2 | pan | 1,5 | ok |" in r.texto and "| 3 | té | 2.5 | x y |" in r.texto


async def test_csv_decimales_con_coma_no_confunden_al_punto_y_coma(raiz, usar):
    (raiz / "d.csv").write_text("Producto;Precio;Cant\nPan;1,5;3\nTé;2,25;4\n", encoding="utf-8")
    r = await usar("csv_leer", ruta="d.csv")
    assert "punto y coma" in r.texto and "| 2 | Pan | 1,5 | 3 |" in r.texto


@pytest.mark.parametrize(
    ("codec", "esperada", "texto"),
    [
        ("utf-8", "utf-8", "ñandú;año"),
        ("utf-8-sig", "utf-8-sig", "ñandú;año"),
        ("cp1252", "cp1252", "ñandú;año “comillas” €"),
        ("latin-1", "cp1252", "ñandú;año"),
    ],
)
async def test_csv_detecta_codificacion(raiz, usar, codec, esperada, texto):
    (raiz / "d.csv").write_bytes(f"a;b\n{texto}\n".encode(codec))
    r = await usar("csv_leer", ruta="d.csv")
    assert r.ok and f"codificación {esperada}" in r.texto and "ñandú" in r.texto, r.texto
    if "€" in texto:
        assert "€" in r.texto and "“comillas”" in r.texto


async def test_csv_codificacion_y_separador_forzados(raiz, usar):
    (raiz / "d.csv").write_bytes("a;b\nñ;é\n".encode("latin-1"))
    r = await usar("csv_leer", ruta="d.csv", codificacion="latin-1", separador="punto y coma")
    assert r.ok and "| 2 | ñ | é |" in r.texto
    r = await usar("csv_leer", ruta="d.csv", codificacion="utf-8")
    assert r.ok is False and "no está en utf-8" in r.texto
    assert (await usar("csv_leer", ruta="d.csv", codificacion="klingon")).ok is False
    assert (await usar("csv_leer", ruta="d.csv", separador="xx")).ok is False


async def test_csv_paginacion_y_campos_con_comillas(raiz, usar):
    filas = "\n".join(f'{i},"hola, {i}","l1\nl2"' for i in range(1, 31))
    (raiz / "d.csv").write_text("a,b,c\n" + filas, encoding="utf-8")
    r = await usar("csv_leer", ruta="d.csv", max_filas=5)
    assert "31 filas" in r.texto and "desde_fila`=6" in r.texto and "hola, 1" in r.texto
    r = await usar("csv_leer", ruta="d.csv", desde_fila=30, max_filas=5)
    assert "hola, 29" in r.texto and "l1\\nl2" in r.texto and "Quedan filas" not in r.texto
    r = await usar("csv_leer", ruta="d.csv", desde_fila=500)
    assert r.ok and "sin filas" in r.texto


async def test_csv_binario_y_mal_formado(raiz, usar):
    (raiz / "d.csv").write_bytes(b"a,b\x00\x01\xff\xfe")
    assert (await usar("csv_leer", ruta="d.csv")).ok is False
    (raiz / "d.csv").write_text('a,b\n"sin cerrar,1\nx,y\n', encoding="utf-8")
    assert (await usar("csv_leer", ruta="d.csv")).ok in (True, False)  # nunca lanza


async def test_csv_escribir_crear_sobrescribir_anadir(raiz, usar):
    r = await usar(
        "csv_escribir",
        ruta="s/d.csv",
        filas=[["n", "v"], ["Ana", 1.5], ["Luis", None], ["Sí", True]],
        separador=";",
        codificacion="utf-8-sig",
    )
    assert r.ok, r.texto
    bruto = (raiz / "s" / "d.csv").read_bytes()
    assert (
        bruto.startswith(b"\xef\xbb\xbf")
        and b"n;v\r\nAna;1.5\r\nLuis;\r\nS\xc3\xad;TRUE\r\n" in bruto
    )
    d = usar.detalle("csv_escribir", ruta="s/d.csv", filas=[["x", 1]], modo="añadir")
    assert (
        d["accion"] == "añadir filas"
        and d["contenido_anadido"].startswith("x;1")
        and d["separador"].startswith("punto y coma")
    )
    assert d["codificacion"] == "utf-8-sig" and d["antes_sha256"]
    assert (await usar("csv_escribir", ruta="s/d.csv", filas=[["x", 1]], modo="añadir")).ok
    leido = await usar("csv_leer", ruta="s/d.csv")
    assert "codificación utf-8-sig" in leido.texto and "| 5 | x | 1 |" in leido.texto
    assert (raiz / "s" / "d.csv").read_bytes().count(b"\xef\xbb\xbf") == 1  # el BOM no se repite
    d = usar.detalle(
        "csv_escribir", ruta="s/d.csv", filas=[["solo", "uno"]], modo="sobrescribir", separador=","
    )
    assert d["accion"] == "sobrescribir" and "-Ana" in d["diff"] and "+solo,uno" in d["diff"]
    r = await usar(
        "csv_escribir", ruta="s/d.csv", filas=[["solo", "uno"]], modo="sobrescribir", separador=","
    )
    assert r.ok and "Respaldo" in r.texto
    assert len(list((raiz / ".planb" / "respaldo").iterdir())) == 2


async def test_csv_escribir_reglas_de_modo(raiz, usar):
    (raiz / "d.csv").write_text("a;b\n1;2", encoding="utf-8")
    assert "ya existe" in (await usar("csv_escribir", ruta="d.csv", filas=[["x"]])).texto
    assert (
        "no existe"
        in (await usar("csv_escribir", ruta="n.csv", filas=[["x"]], modo="añadir")).texto
    )
    assert (
        "no existe"
        in (await usar("csv_escribir", ruta="n.csv", filas=[["x"]], modo="sobrescribir")).texto
    )
    r = await usar("csv_escribir", ruta="d.csv", filas=[["x", "y"]], modo="añadir", separador=",")
    assert r.ok is False and "no coincide" in r.texto
    assert (await usar("csv_escribir", ruta="d.csv", filas=[["x", "y"]], modo="borrar")).ok is False
    assert (await usar("csv_escribir", ruta="d.csv", filas=[])).ok is False
    # el archivo no terminaba en salto de línea: se agrega solo uno
    assert (await usar("csv_escribir", ruta="d.csv", filas=[["3", "4"]], modo="añadir")).ok
    assert (raiz / "d.csv").read_text(encoding="utf-8") == "a;b\n1;2\n3;4\n"


async def test_csv_escribir_neutraliza_formulas(raiz, usar):
    filas = [
        [
            "=cmd|' /C calc'!A0",
            "+1+1",
            "@SUM(1)",
            "-5",
            "-1.5e3",
            "-malo",
            "normal",
            "+56912345678",
            7,
        ]
    ]
    d = usar.detalle("csv_escribir", ruta="d.csv", filas=filas)
    assert (
        d["celdas_neutralizadas"] == ["A1", "B1", "C1", "F1"] or "A1" in d["celdas_neutralizadas"]
    )
    assert any("apóstrofo" in a for a in d["advertencias"])
    assert (await usar("csv_escribir", ruta="d.csv", filas=filas)).ok
    texto = (raiz / "d.csv").read_text(encoding="utf-8")
    assert (
        "'=cmd" in texto
        and "'@SUM" in texto
        and "'-malo" in texto
        and ",-5," in texto
        and ",-1.5e3," in texto
    )
    assert ",normal," in texto
    assert (await usar("csv_escribir", ruta="e.csv", filas=filas, proteger_formulas=False)).ok
    assert (raiz / "e.csv").read_text(encoding="utf-8").startswith("=cmd")


async def test_csv_escribir_codificaciones_y_limites(raiz, usar):
    r = await usar("csv_escribir", ruta="l.csv", filas=[["日本"]], codificacion="latin-1")
    assert r.ok is False and "no puede escribir" in r.texto
    assert (await usar("csv_escribir", ruta="l.csv", filas=[["año"]], codificacion="cp1252")).ok
    assert (raiz / "l.csv").read_bytes().startswith(b"a\xf1o")
    r = await usar("csv_escribir", ruta="g.csv", filas=[["x" * 1000] * 20] * 40)
    assert r.ok is False and "demasiado grande" in r.texto
    for malo in ([[float("inf")]], [[{"a": 1}]], [["a\x00"]], ["no lista"], [[1] * 101]):
        assert (await usar("csv_escribir", ruta="m.csv", filas=malo)).ok is False, malo
    assert not (raiz / "m.csv").exists()


# ---------------------------------------------------------------- Word


async def test_word_crear_y_leer_ida_y_vuelta(raiz, usar):
    args = {
        "ruta": "docs/propuesta.docx",
        "titulo": "Propuesta comercial",
        "bloques": [
            {"tipo": "titulo", "nivel": 1, "texto": "Alcance"},
            {
                "tipo": "parrafo",
                "texto": 'Texto con ñ, tildes á é í, & ampersand, <ángulos> y "comillas".\nSegunda línea.',
            },
            {"tipo": "titulo", "nivel": 2, "texto": "Detalle"},
            {"tipo": "lista", "items": ["Uno", "Dos"]},
            {"tipo": "lista", "ordenada": True, "items": ["Primero", "Segundo"]},
            {"tipo": "lista", "ordenada": True, "items": ["Otra A", "Otra B"]},
            {
                "tipo": "tabla",
                "encabezado": True,
                "filas": [["Ítem", "Precio"], ["Pan", "1000"], ["a|b", "2"]],
            },
            {"tipo": "parrafo", "texto": "Fin."},
        ],
    }
    d = usar.detalle("word_crear", **args)
    assert (
        d["accion"] == "crear"
        and d["crea_carpetas"] == ["docs"]
        and len(d["bloques"]) == 8
        and d["titulo"] == "Propuesta comercial"
    )
    r = await usar("word_crear", **args)
    assert r.ok, r.texto
    leido = await usar("word_leer", ruta="docs/propuesta.docx")
    t = leido.texto
    assert leido.ok and "# Propuesta comercial" in t and "# Alcance" in t and "## Detalle" in t
    assert "<ángulos>" in t and "& ampersand" in t and "Segunda línea." in t
    assert "- Uno" in t and "- Dos" in t
    assert (
        "1. Primero" in t and "2. Segundo" in t and "1. Otra A" in t
    )  # la numeración reinicia por lista
    assert "| Ítem | Precio |" in t and "| a\\|b | 2 |" in t and t.rstrip().endswith("Fin.")
    assert leido.meta["tablas"] == 1


async def test_word_docx_es_un_paquete_valido(raiz, usar):
    assert (await usar("word_crear", ruta="d.docx", bloques=[{"tipo": "parrafo", "texto": "x"}])).ok
    with zipfile.ZipFile(raiz / "d.docx") as z:
        assert z.testzip() is None
        nombres = set(z.namelist())
        assert {
            "[Content_Types].xml",
            "_rels/.rels",
            "word/document.xml",
            "word/styles.xml",
            "word/numbering.xml",
        } <= nombres
        for n in nombres:
            oficina._parsear_xml(z.read(n), n)  # todo es XML bien formado, sin DOCTYPE


async def test_word_crear_no_pisa_y_valida(raiz, usar):
    (raiz / "d.docx").write_bytes(b"existente")
    r = await usar("word_crear", ruta="d.docx", bloques=[{"tipo": "parrafo", "texto": "x"}])
    assert (
        r.ok is False and "ya existe" in r.texto and (raiz / "d.docx").read_bytes() == b"existente"
    )
    malos = [
        [],
        "no lista",
        [{"tipo": "otro"}],
        [{"tipo": "titulo", "nivel": 9, "texto": "x"}],
        [{"tipo": "titulo", "nivel": True, "texto": "x"}],
        [{"tipo": "parrafo", "texto": 5}],
        [{"tipo": "lista", "items": []}],
        [{"tipo": "tabla", "filas": []}],
        [{"tipo": "tabla", "filas": [[]]}],
        [{"tipo": "parrafo", "texto": "x" * (oficina.MAX_TEXTO_WORD + 1)}],
        ["no objeto"],
    ]
    for b in malos:
        assert (await usar("word_crear", ruta="n.docx", bloques=b)).ok is False, b
    assert not (raiz / "n.docx").exists()
    assert (
        await usar(
            "word_crear",
            ruta="n.docx",
            titulo="x" * 600,
            bloques=[{"tipo": "parrafo", "texto": "x"}],
        )
    ).ok is False


async def test_word_crear_caracteres_de_control_y_tabulador(raiz, usar):
    r = await usar(
        "word_crear", ruta="d.docx", bloques=[{"tipo": "parrafo", "texto": "a\x00b\x0bc\tD"}]
    )
    assert r.ok, r.texto
    t = (await usar("word_leer", ruta="d.docx")).texto
    assert "abc\tD" in t


def docx_manual(
    raiz: Path, cuerpo: str, extra: dict | None = None, estilos: str | None = None
) -> Path:
    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    partes = {
        "[Content_Types].xml": '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>',
        "word/document.xml": f'<?xml version="1.0"?><w:document xmlns:w="{w}"><w:body>{cuerpo}</w:body></w:document>',
        **(extra or {}),
    }
    if estilos:
        partes["word/styles.xml"] = estilos
    return zip_con(raiz / "m.docx", partes)


async def test_word_leer_ignora_borrados_y_duplicados_alternativos(raiz, usar):
    docx_manual(
        raiz,
        "<w:p><w:r><w:t>Visible</w:t></w:r><w:del><w:r><w:delText>Borrado</w:delText></w:r></w:del>"
        "<w:ins><w:r><w:t> insertado</w:t></w:r></w:ins></w:p>"
        "<w:p><w:r><w:t>A</w:t></w:r><w:r><w:tab/></w:r><w:r><w:t>B</w:t></w:r><w:r><w:br/></w:r><w:r><w:t>C</w:t></w:r></w:p>"
        "<w:sdt><w:sdtContent><w:p><w:r><w:t>Dentro de control</w:t></w:r></w:p></w:sdtContent></w:sdt>",
    )
    t = (await usar("word_leer", ruta="m.docx")).texto
    assert (
        "Visible insertado" in t
        and "Borrado" not in t
        and "A\tB\nC" in t
        and "Dentro de control" in t
    )


async def test_word_leer_estilos_en_espanol_y_macros(raiz, usar):
    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    estilos = f'<w:styles xmlns:w="{w}"><w:style w:styleId="Ttulo1"><w:name w:val="heading 1"/></w:style></w:styles>'
    docx_manual(
        raiz,
        '<w:p><w:pPr><w:pStyle w:val="Ttulo1"/></w:pPr><w:r><w:t>Capítulo</w:t></w:r></w:p>',
        extra={"word/vbaProject.bin": b"\x00macro"},
        estilos=estilos,
    )
    r = await usar("word_leer", ruta="m.docx")
    assert "# Capítulo" in r.texto and "contiene macros" in r.texto and "no las ejecuta" in r.texto


async def test_word_leer_texto_largo_se_pagina(raiz, usar):
    bloques = [{"tipo": "parrafo", "texto": f"Párrafo {i} " + "palabra " * 40} for i in range(120)]
    assert (await usar("word_crear", ruta="d.docx", bloques=bloques)).ok
    r1 = await usar("word_leer", ruta="d.docx", max_caracteres=2000)
    assert (
        "desde_caracter=" in r1.texto and "Párrafo 0" in r1.texto and "Párrafo 119" not in r1.texto
    )
    siguiente = int(r1.texto.rsplit("desde_caracter=", 1)[1].split("]")[0])
    r2 = await usar("word_leer", ruta="d.docx", max_caracteres=2000, desde_caracter=siguiente)
    assert r2.ok and "Párrafo" in r2.texto


async def test_word_leer_redacta_claves_y_sin_cuerpo(raiz, usar):
    assert (
        await usar(
            "word_crear",
            ruta="d.docx",
            bloques=[{"tipo": "parrafo", "texto": f"clave {CLAVE_FALSA}"}],
        )
    ).ok
    t = (await usar("word_leer", ruta="d.docx")).texto
    assert CLAVE_FALSA not in t and "[REDACTADO]" in t
    zip_con(
        raiz / "x.docx",
        {
            "word/document.xml": "<w:document xmlns:w='http://schemas.openxmlformats.org/wordprocessingml/2006/main'/>"
        },
    )
    assert (await usar("word_leer", ruta="x.docx")).ok is False
    zip_con(raiz / "y.docx", {"otra.xml": "<a/>"})
    assert "no es un documento de Word" in (await usar("word_leer", ruta="y.docx")).texto
    assert (
        await usar("word_crear", ruta="z.docx", bloques=[{"tipo": "parrafo", "texto": CLAVE_FALSA}])
    ).ok is True
    d = usar.detalle(
        "word_crear", ruta="w.docx", bloques=[{"tipo": "parrafo", "texto": CLAVE_FALSA}]
    )
    assert any("clave" in a for a in d["advertencias"])


@pytest.mark.skipif(
    shutil.which("soffice") is None, reason="LibreOffice (soffice) no está instalado"
)
async def test_libreoffice_abre_los_docx_y_xlsx_generados(raiz, usar, tmp_path):
    bloques = [
        {"tipo": "titulo", "nivel": 1, "texto": "Resumen ejecutivo"},
        {"tipo": "parrafo", "texto": "Línea uno con ñandú."},
        {"tipo": "lista", "items": ["alfa", "beta"]},
        {"tipo": "lista", "ordenada": True, "items": ["uno", "dos"]},
        {"tipo": "tabla", "filas": [["Col1", "Col2"], ["x1", "y1"]]},
    ]
    assert (await usar("word_crear", ruta="d.docx", titulo="Titulo del doc", bloques=bloques)).ok
    assert (
        await usar(
            "excel_crear",
            ruta="n.xlsx",
            hojas=[
                {
                    "nombre": "Datos",
                    "encabezados": ["a", "b"],
                    "filas": [[2, 3], ["=A2*B2", "=A2+B2"]],
                }
            ],
        )
    ).ok
    perfil = tmp_path / "perfil_lo"
    salida = tmp_path / "salida_lo"
    salida.mkdir()
    entorno = {**os.environ, "HOME": str(tmp_path / "home_lo")}
    for archivo, formato in (
        ("d.docx", "txt:Text:UTF8"),
        ("n.xlsx", "csv:Text - txt - csv (StarCalc):44,34,76"),
    ):
        subprocess.run(  # noqa: ASYNC221
            [
                "soffice",
                "--headless",
                f"-env:UserInstallation=file://{perfil}",
                "--convert-to",
                formato,
                "--outdir",
                str(salida),
                str(raiz / archivo),
            ],
            check=True,
            capture_output=True,
            timeout=180,
            env=entorno,
        )
    texto = (salida / "d.txt").read_text(encoding="utf-8")
    for esperado in (
        "Titulo del doc",
        "Resumen ejecutivo",
        "Línea uno con ñandú.",
        "alfa",
        "beta",
        "Col2",
        "y1",
    ):
        assert esperado in texto
    csv_txt = (salida / "n.csv").read_text(encoding="utf-8")
    assert csv_txt.replace("\r", "").split("\n")[:3] == [
        "a,b",
        "2,3",
        "6,5",
    ]  # LibreOffice sí calcula las fórmulas


# ---------------------------------------------------------------- PDF


def pdf_simple(paginas: list[str | None]) -> bytes:
    """PDF 1.4 válido escrito a mano. `None` produce una página sin texto (como un escaneo)."""
    objs: list[bytes] = []
    n = len(paginas)
    objs.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(n))
    objs.append(f"<< /Type /Pages /Kids [{kids}] /Count {n} >>".encode())
    for i, texto in enumerate(paginas):
        contenido = 4 + 2 * i
        objs.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {contenido} 0 R "
            f"/Resources << /Font << /F1 {3 + 2 * n} 0 R >> >> >>".encode()
        )
        if texto is None:
            flujo = b"0.5 g 100 100 200 200 re f"
        else:
            seguro = texto.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            flujo = f"BT /F1 12 Tf 72 720 Td ({seguro}) Tj ET".encode("latin-1")
        objs.append(b"<< /Length %d >>\nstream\n" % len(flujo) + flujo + b"\nendstream")
    objs.append(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
    )
    salida = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, o in enumerate(objs, 1):
        offsets.append(len(salida))
        salida += f"{i} 0 obj\n".encode() + o + b"\nendobj\n"
    xref = len(salida)
    salida += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        salida += f"{off:010d} 00000 n \n".encode()
    salida += (
        f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(salida)


async def test_pdf_leer_paginas(raiz, usar):
    (raiz / "i.pdf").write_bytes(pdf_simple([f"Contenido de la pagina {i}" for i in range(1, 16)]))
    r = await usar("pdf_leer", ruta="i.pdf")
    assert r.ok, r.texto
    assert (
        "15 páginas" in r.texto
        and "--- Página 1 ---" in r.texto
        and "Contenido de la pagina 10" in r.texto
    )
    assert "pagina 11" not in r.texto and "Quedan páginas" in r.texto and "`11-15`" in r.texto
    r = await usar("pdf_leer", ruta="i.pdf", paginas="3,5-6,99")
    assert (
        "pagina 3" in r.texto
        and "pagina 5" in r.texto
        and "pagina 6" in r.texto
        and "pagina 4" not in r.texto
    )
    assert r.meta["paginas_total"] == 15


async def test_pdf_acentos_y_parentesis(raiz, usar):
    (raiz / "i.pdf").write_bytes(pdf_simple(["Facturación (neta) año"]))
    assert "Facturación (neta) año" in (await usar("pdf_leer", ruta="i.pdf")).texto


@pytest.mark.parametrize("sel", ["0", "5-2", "abc", "1;2", "-3", "2-", "1.5"])
async def test_pdf_seleccion_invalida(raiz, usar, sel):
    (raiz / "i.pdf").write_bytes(pdf_simple(["a", "b"]))
    assert (await usar("pdf_leer", ruta="i.pdf", paginas=sel)).ok is False


async def test_pdf_pagina_fuera_de_rango_y_demasiadas(raiz, usar):
    (raiz / "i.pdf").write_bytes(pdf_simple(["a"] * 60))
    r = await usar("pdf_leer", ruta="i.pdf", paginas="70-80")
    assert r.ok is False and "fuera del documento" in r.texto
    r = await usar("pdf_leer", ruta="i.pdf", paginas="1-60")
    assert r.ok is False and "demasiadas" in r.texto and str(oficina.MAX_PAGINAS_PDF) in r.texto


async def test_pdf_escaneado_sin_texto_dice_que_no_hay_ocr(raiz, usar):
    (raiz / "e.pdf").write_bytes(pdf_simple([None, None]))
    r = await usar("pdf_leer", ruta="e.pdf")
    assert (
        r.ok is False
        and "OCR" in r.texto
        and "escaneado" in r.texto
        and "Pide una versión con texto" in r.texto
    )


async def test_pdf_mezcla_paginas_con_y_sin_texto(raiz, usar):
    (raiz / "m.pdf").write_bytes(pdf_simple(["hola", None, "adios"]))
    r = await usar("pdf_leer", ruta="m.pdf")
    assert (
        r.ok
        and "hola" in r.texto
        and "adios" in r.texto
        and "Sin texto" in r.texto
        and "páginas: 2" in r.texto
    )


async def test_pdf_limite_de_caracteres(raiz, usar):
    (raiz / "i.pdf").write_bytes(pdf_simple(["x" * 80 + f" fin{i}" for i in range(1, 11)]))
    r = await usar("pdf_leer", ruta="i.pdf", max_caracteres=500)
    assert r.ok and "límite de caracteres" in r.texto and "fin10" not in r.texto


async def test_pdf_invalidos(raiz, usar):
    (raiz / "a.pdf").write_bytes(b"no es un pdf")
    assert "no es un PDF válido" in (await usar("pdf_leer", ruta="a.pdf")).texto
    (raiz / "b.pdf").write_bytes(b"%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\n%%EOF")
    r = await usar("pdf_leer", ruta="b.pdf")
    assert r.ok is False and isinstance(r, Resultado)
    (raiz / "c.pdf").write_bytes(pdf_simple(["texto"])[:200])
    assert (await usar("pdf_leer", ruta="c.pdf")).ok is False


async def test_pdf_cifrado_con_contrasena(raiz, usar):
    import pypdf

    w = pypdf.PdfWriter()
    w.append(pypdf.PdfReader(io.BytesIO(pdf_simple(["secreto"]))))
    try:
        w.encrypt("clave-usuario", algorithm="RC4-128")
    except Exception as e:  # pragma: no cover
        pytest.skip(f"pypdf no puede cifrar aquí: {type(e).__name__}")
    salida = io.BytesIO()
    w.write(salida)
    (raiz / "c.pdf").write_bytes(salida.getvalue())
    r = await usar("pdf_leer", ruta="c.pdf")
    assert r.ok is False and "contraseña" in r.texto and "secreto" not in r.texto


async def test_pdf_salida_redacta_claves(raiz, usar):
    (raiz / "k.pdf").write_bytes(pdf_simple([f"la clave es {CLAVE_FALSA} ok"]))
    t = (await usar("pdf_leer", ruta="k.pdf")).texto
    assert CLAVE_FALSA not in t


# ---------------------------------------------------------------- PowerPoint


def pptx_manual(
    ruta: Path, laminas: list[tuple[str | None, list[str], str | None]], extra: dict | None = None
) -> Path:
    a = "http://schemas.openxmlformats.org/drawingml/2006/main"
    p = "http://schemas.openxmlformats.org/presentationml/2006/main"
    r = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    partes: dict[str, bytes | str] = {
        "[Content_Types].xml": '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>'
    }
    ids = "".join(f'<p:sldId id="{256 + i}" r:id="rId{i + 1}"/>' for i in range(len(laminas)))
    # el orden de presentation.xml manda: la lámina 1 es slide3.xml a propósito
    orden = list(range(len(laminas)))[::-1]
    partes["ppt/presentation.xml"] = (
        f'<p:presentation xmlns:p="{p}" xmlns:r="{r}"><p:sldIdLst>{ids}</p:sldIdLst></p:presentation>'
    )
    rels = "".join(
        f'<Relationship Id="rId{i + 1}" Type="x" Target="slides/slide{orden[i] + 1}.xml"/>'
        for i in range(len(laminas))
    )
    partes["ppt/_rels/presentation.xml.rels"] = (
        f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{rels}</Relationships>'
    )
    for i, (titulo, textos, notas) in enumerate(laminas):
        archivo = f"ppt/slides/slide{orden[i] + 1}.xml"
        forma_titulo = (
            '<p:sp><p:nvSpPr><p:cNvPr id="2" name="T"/><p:cNvSpPr/><p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr>'
            f"<p:txBody><a:p><a:r><a:t>{titulo}</a:t></a:r></a:p></p:txBody></p:sp>"
            if titulo
            else ""
        )
        cuerpo = "".join(
            f'<p:sp><p:nvSpPr><p:cNvPr id="{10 + k}" name="C"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
            f"<p:txBody><a:p><a:r><a:t>{t}</a:t></a:r></a:p></p:txBody></p:sp>"
            for k, t in enumerate(textos)
        )
        tabla = (
            "<p:graphicFrame><a:graphic><a:graphicData><a:tbl><a:tr><a:tc><a:txBody><a:p><a:r><a:t>H1</a:t></a:r></a:p></a:txBody></a:tc>"
            "<a:tc><a:txBody><a:p><a:r><a:t>H2</a:t></a:r></a:p></a:txBody></a:tc></a:tr></a:tbl></a:graphicData></a:graphic></p:graphicFrame>"
            if titulo == "Con tabla"
            else ""
        )
        partes[archivo] = (
            f'<p:sld xmlns:p="{p}" xmlns:a="{a}"><p:cSld><p:spTree>{forma_titulo}{cuerpo}{tabla}</p:spTree></p:cSld></p:sld>'
        )
        if notas:
            partes[f"ppt/notesSlides/notesSlide{orden[i] + 1}.xml"] = (
                f'<p:notes xmlns:p="{p}" xmlns:a="{a}"><p:cSld><p:spTree><p:sp><p:nvSpPr><p:cNvPr id="3" name="N"/><p:cNvSpPr/>'
                f'<p:nvPr><p:ph type="body"/></p:nvPr></p:nvSpPr><p:txBody><a:p><a:r><a:t>{notas}</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:notes>'
            )
            partes[f"ppt/slides/_rels/slide{orden[i] + 1}.xml.rels"] = (
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                f'<Relationship Id="rId1" Type="x" Target="../notesSlides/notesSlide{orden[i] + 1}.xml"/></Relationships>'
            )
    partes.update(extra or {})
    return zip_con(ruta, partes)


async def test_pptx_leer_en_el_orden_de_la_presentacion(raiz, usar):
    pptx_manual(
        raiz / "p.pptx",
        [
            ("Bienvenida", ["Hola equipo"], "Decir hola"),
            ("Con tabla", ["Ver datos"], None),
            (None, ["Sin título &amp; símbolos"], None),
        ],
    )
    r = await usar("pptx_leer", ruta="p.pptx")
    assert r.ok, r.texto
    t = r.texto
    assert "3 láminas" in t
    assert (
        t.index("Lámina 1: Bienvenida")
        < t.index("Lámina 2: Con tabla")
        < t.index("--- Lámina 3 ---")
    )
    assert "Hola equipo" in t and "| H1 | H2 |" in t and "Sin título & símbolos" in t
    assert "Decir hola" not in t
    r = await usar("pptx_leer", ruta="p.pptx", incluir_notas=True, laminas="1")
    assert "Notas: Decir hola" in r.texto and "Lámina 2" not in r.texto


async def test_pptx_macros_vacio_y_errores(raiz, usar):
    pptx_manual(raiz / "p.pptx", [("T", ["x"], None)], extra={"ppt/vbaProject.bin": b"\x00"})
    assert "contiene macros" in (await usar("pptx_leer", ruta="p.pptx")).texto
    assert (await usar("pptx_leer", ruta="p.pptx", laminas="5-9")).ok is False
    zip_con(raiz / "v.pptx", {"ppt/presentation.xml": "<p:presentation xmlns:p='x'/>"})
    r = await usar("pptx_leer", ruta="v.pptx")
    assert r.ok and "no tiene láminas" in r.texto
    zip_con(raiz / "x.pptx", {"otra.xml": "<a/>"})
    assert "no es una presentación" in (await usar("pptx_leer", ruta="x.pptx")).texto


async def test_pptx_redacta_claves(raiz, usar):
    pptx_manual(raiz / "p.pptx", [("T", [f"clave {CLAVE_FALSA}"], None)])
    assert CLAVE_FALSA not in (await usar("pptx_leer", ruta="p.pptx")).texto


# ---------------------------------------------------------------- plazos


async def test_lectura_lenta_se_abandona_con_error_claro(raiz, usar, monkeypatch):
    libro(raiz / "v.xlsx")
    import time as _t

    def lenta(ctx, args):
        _t.sleep(0.5)
        return Resultado(True, "tarde")

    monkeypatch.setattr(oficina, "PLAZO_HERRAMIENTA_LECTURA_S", 0.05)
    ejecutar = oficina._ejecutor(lenta, lectura=True)
    r = await ejecutar(usar.ctx, {})
    assert r.ok is False and "tardó demasiado" in r.texto and "`rango`" in r.texto
    # una escritura no se abandona: terminar y avisar es más seguro que avisar y terminar después
    r = await oficina._ejecutor(lenta)(usar.ctx, {})
    assert r.ok is True


def test_con_plazo_corta_lecturas_eternas(monkeypatch):
    monkeypatch.setattr(oficina, "PLAZO_LECTURA_S", -1.0)
    with pytest.raises(oficina._Falla) as e:
        list(oficina._con_plazo(iter(range(10_000))))
    assert "demasiado" in str(e.value) and "csv_leer" in str(e.value)


@pytest.mark.skipif(
    shutil.which("soffice") is None, reason="LibreOffice (soffice) no está instalado"
)
async def test_lee_archivos_reescritos_por_libreoffice(raiz, usar, tmp_path):
    """Archivos reales (no armados por Plan B): LibreOffice reescribe el docx, el xlsx y exporta PDF."""
    bloques = [
        {"tipo": "titulo", "nivel": 1, "texto": "Alcance"},
        {"tipo": "lista", "items": ["uno", "dos"]},
        {"tipo": "lista", "ordenada": True, "items": ["a", "b"]},
        {"tipo": "tabla", "filas": [["A", "B"], ["1", "2"]]},
    ]
    assert (await usar("word_crear", ruta="origen/d.docx", bloques=bloques)).ok
    hojas = [{"nombre": "A", "encabezados": ["x", "y"], "filas": [[2, 3], ["=A2*B2", "=A2+B2"]]}]
    assert (await usar("excel_crear", ruta="origen/n.xlsx", hojas=hojas)).ok
    salida = raiz / "lo"
    salida.mkdir()
    perfil = tmp_path / "perfil_lo2"
    entorno = {**os.environ, "HOME": str(tmp_path / "home_lo2")}
    for archivo, formato in (
        ("d.docx", "docx:MS Word 2007 XML"),
        ("d.docx", "pdf"),
        ("n.xlsx", "xlsx"),
    ):
        subprocess.run(  # noqa: ASYNC221
            [
                "soffice",
                "--headless",
                f"-env:UserInstallation=file://{perfil}",
                "--convert-to",
                formato,
                "--outdir",
                str(salida),
                str(raiz / "origen" / archivo),
            ],
            check=True,
            capture_output=True,
            timeout=180,
            env=entorno,
        )
    t = (await usar("word_leer", ruta="lo/d.docx")).texto
    assert "# Alcance" in t and "- uno" in t and "1. a" in t and "2. b" in t and "| 1 | 2 |" in t
    assert "• uno" in (await usar("pdf_leer", ruta="lo/d.pdf")).texto
    # LibreOffice sí guarda el valor calculado de cada fórmula
    e = (await usar("excel_leer", ruta="lo/n.xlsx", formulas=True)).texto
    assert "=A2*B2 → 6" in e and "=A2+B2 → 5" in e and "sin calcular" not in e
