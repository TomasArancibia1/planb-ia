"""Pruebas de los scripts de instalación y del empaquetado: lo que se puede probar sin Windows.

PowerShell de Windows no corre aquí. Con `pwsh` (PowerShell 7 de Linux) se comprueba la sintaxis y
la lógica portable (quitar accesos directos, no tocar datos ni proyectos sin confirmación).
Todo lo que usa WScript.Shell, el registro o rutas con `\\` queda para probar en Windows real.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import struct
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parent.parent
SCRIPTS = RAIZ / "scripts"
PWSH = shutil.which("pwsh")
requiere_pwsh = pytest.mark.skipif(PWSH is None, reason="pwsh no está instalado")
PS1 = ["instalar.ps1", "desinstalar.ps1", "crear-acceso-directo.ps1"]

sys.path.insert(0, str(SCRIPTS))


@pytest.mark.parametrize("nombre", PS1)
def test_ps1_lleva_bom_utf8_para_que_powershell_5_lea_los_acentos(nombre):
    crudo = (SCRIPTS / nombre).read_bytes()
    assert crudo.startswith(b"\xef\xbb\xbf")
    crudo.decode("utf-8-sig")


@requiere_pwsh
@pytest.mark.parametrize("nombre", PS1)
def test_ps1_sin_errores_de_sintaxis(nombre):
    orden = (
        "$e=$null;$t=$null;"
        f"[void][System.Management.Automation.Language.Parser]::ParseFile('{SCRIPTS / nombre}',[ref]$t,[ref]$e);"
        "if ($e.Count) { $e | % { $_.Message }; exit 1 }"
    )
    r = subprocess.run(
        [PWSH, "-NoProfile", "-Command", orden], capture_output=True, text=True, check=False
    )
    assert r.returncode == 0, r.stdout


def test_iniciar_bat_arranca_sin_consola_y_el_servidor_entiende_sus_argumentos():
    bat = (SCRIPTS / "iniciar.bat").read_bytes()
    assert b"\r\n" in bat and bat.isascii()
    texto = bat.decode("ascii")
    assert r".venv\Scripts\pythonw.exe" in texto and "-m planb" in texto
    assert "/silencioso" in texto and "--no-abrir" in texto
    assert "0.0.0.0" not in texto


def test_el_acceso_de_arranque_pasa_silencioso_y_los_demas_no():
    ps = (SCRIPTS / "crear-acceso-directo.ps1").read_text(encoding="utf-8-sig")
    assert "'/silencioso'" in ps and "iniciar.bat" in ps and "IconLocation" in ps
    assert "Startup" in ps and "Desktop" in ps and "Programs" in ps


def test_instalar_cumple_lo_prometido():
    ps = (SCRIPTS / "instalar.ps1").read_text(encoding="utf-8-sig")
    # uv se descarga del release fijado de GitHub y se verifica por SHA256; nunca se canaliza a Invoke-Expression
    assert "github.com/astral-sh/uv/releases/download/$UvVersion/" in ps
    assert "$UvVersion = '0.13.9'" in ps
    assert re.search(r"\$UvSha256 = '[0-9a-f]{64}'", ps)
    assert "Get-FileHash -Algorithm SHA256" in ps and "-ne $UvSha256" in ps
    assert "| iex" not in ps and "Invoke-Expression" not in ps
    assert "& $uv sync --no-dev --frozen" in ps
    # las claves solo se importan si el usuario pasa -ImportarClaves; el inicio con Windows es opt-in
    assert "arranque solo al iniciar sesión en Windows?' $false" in ps
    assert "ImportarClaves" in ps and "importar-claves" in ps and "Configurar-IAs" not in ps
    # nunca muestra una clave: no lee ni imprime el contenido del .env
    assert "Get-Content" not in ps and "Select-String" not in ps and "ReadAllText" not in ps
    assert "RunAs" not in ps and "-Verb" not in ps  # sin pedir administrador


def test_desinstalar_pide_confirmacion_explicita_para_los_datos():
    ps = (SCRIPTS / "desinstalar.ps1").read_text(encoding="utf-8-sig")
    assert "-ceq 'BORRAR'" in ps and "$BorrarDatos" in ps
    # solo se borran dos cosas: el entorno (.venv) y, confirmado, la carpeta de datos
    borrados = [ln.strip() for ln in ps.splitlines() if "Remove-Item" in ln]
    assert len(borrados) == 2
    assert "$venv" in borrados[0] and "$Datos" in borrados[1]


def test_el_ico_es_valido_y_trae_varios_tamanos():
    ico = (SCRIPTS / "planb.ico").read_bytes()
    reservado, tipo, n = struct.unpack_from("<HHH", ico)
    assert (reservado, tipo) == (0, 1) and n >= 5
    lados = []
    for i in range(n):
        ancho, alto, _, _, _, bits, largo, desde = struct.unpack_from("<BBBBHHII", ico, 6 + 16 * i)
        assert ancho == alto and bits == 32
        assert ico[desde : desde + 8] == b"\x89PNG\r\n\x1a\n" and desde + largo <= len(ico)
        lados.append(ancho or 256)
    assert 16 in lados and 256 in lados


def _pixeles_del_ico(datos: bytes) -> dict[int, bytes]:
    """Píxeles sin comprimir de cada tamaño del .ico (los PNG internos se descomprimen)."""
    import zlib

    salida = {}
    (n,) = struct.unpack_from("<H", datos, 4)
    for i in range(n):
        ancho, _, _, _, _, _, largo, desde = struct.unpack_from("<BBBBHHII", datos, 6 + 16 * i)
        png, pos, idat = datos[desde : desde + largo], 8, b""
        while pos < len(png):
            (ln,) = struct.unpack_from(">I", png, pos)
            if png[pos + 4 : pos + 8] == b"IDAT":
                idat += png[pos + 8 : pos + 8 + ln]
            pos += 12 + ln
        salida[ancho or 256] = zlib.decompress(idat)
    return salida


def test_el_generador_del_ico_reproduce_el_archivo():
    import generar_ico

    # Los bytes comprimidos de un PNG cambian con la versión de zlib; la imagen no.
    assert _pixeles_del_ico(generar_ico.construir()) == _pixeles_del_ico(
        (SCRIPTS / "planb.ico").read_bytes()
    )


# ---------------------------------------------------------------- desinstalar: lógica que no depende de Windows


@pytest.fixture
def copia(tmp_path):
    """Una copia de scripts/ con su propio .venv, para no tocar el entorno real."""
    base = tmp_path / "instalacion"
    shutil.copytree(SCRIPTS, base / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
    (base / ".venv" / "Scripts").mkdir(parents=True)
    (base / ".venv" / "Scripts" / "python.exe").write_text("falso")
    datos = tmp_path / "datos"
    datos.mkdir()
    (datos / ".env").write_text("GROQ_API_KEY=abc", encoding="utf-8")
    proyecto = tmp_path / "mi-proyecto"
    (proyecto / ".planb" / "chats").mkdir(parents=True)
    (proyecto / "codigo.py").write_text("print(1)", encoding="utf-8")
    accesos = tmp_path / "accesos"
    accesos.mkdir()
    (accesos / "Plan B.lnk").write_text("acceso")
    return base, datos, proyecto, accesos


def desinstalar(copia, *extra, entrada=""):
    base, datos, _, accesos = copia
    return subprocess.run(
        [
            PWSH,
            "-NoProfile",
            "-File",
            str(base / "scripts" / "desinstalar.ps1"),
            "-CarpetaDestinoAccesos",
            str(accesos),
            *extra,
        ],
        input=entrada,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={"PATH": "/usr/bin:/bin", "PLANB_HOME": str(datos), "HOME": str(base)},
        check=False,
        timeout=60,
    )


@requiere_pwsh
def test_desinstalar_quita_entorno_y_accesos_pero_no_datos_ni_proyectos(copia):
    base, datos, proyecto, accesos = copia
    r = desinstalar(copia)
    assert r.returncode == 0, r.stdout + r.stderr
    assert not (base / ".venv").exists() and not (accesos / "Plan B.lnk").exists()
    assert (datos / ".env").is_file()
    assert (proyecto / "codigo.py").is_file() and (proyecto / ".planb").is_dir()
    assert "Tus proyectos no se tocaron" in r.stdout


@requiere_pwsh
@pytest.mark.parametrize("respuesta", ["", "borrar", "no", "BORRAR YA"])
def test_borrar_datos_sin_la_confirmacion_exacta_no_borra_nada(copia, respuesta):
    _base, datos, proyecto, _ = copia
    r = desinstalar(copia, "-BorrarDatos", entrada=respuesta + "\n")
    assert r.returncode == 0, r.stdout + r.stderr
    assert (datos / ".env").is_file() and (proyecto / "codigo.py").is_file()
    assert "nada de tus datos" in r.stdout


@requiere_pwsh
def test_borrar_datos_con_confirmacion_solo_borra_la_carpeta_de_datos(copia):
    _base, datos, proyecto, _ = copia
    r = desinstalar(copia, "-BorrarDatos", entrada="BORRAR\n")
    assert r.returncode == 0, r.stdout + r.stderr
    assert not datos.exists()
    assert (proyecto / "codigo.py").is_file() and (proyecto / ".planb" / "chats").is_dir()


# ---------------------------------------------------------------- empaquetado


def test_el_paquete_es_limpio_reproducible_y_trae_su_hash(tmp_path):
    import empaquetar

    destino = tmp_path / "planb-ia-entrega.zip"
    comprobacion, hash_ = empaquetar.empaquetar(destino)
    assert comprobacion.name == "planb-ia-entrega.zip.sha256"
    assert comprobacion.read_text() == f"{hash_}  planb-ia-entrega.zip\n"
    assert hashlib.sha256(destino.read_bytes()).hexdigest() == hash_
    with zipfile.ZipFile(destino) as z:
        nombres = z.namelist()
        assert z.testzip() is None
    assert all(n.startswith("planb-ia/") for n in nombres)
    dentro = {n.removeprefix("planb-ia/") for n in nombres}
    for esperado in [
        "README.md",
        "SEGURIDAD.md",
        "pyproject.toml",
        "uv.lock",
        "LICENSE",
        "planb/servidor.py",
        "planb/__main__.py",
        "planb/web/index.html",
        "scripts/planb.ico",
        "scripts/instalar.ps1",
        "scripts/iniciar.bat",
        "scripts/desinstalar.ps1",
        "scripts/crear-acceso-directo.ps1",
        "tests/test_servidor.py",
        "tests/conftest.py",
    ]:
        assert esperado in dentro, esperado
    for n in dentro:
        partes = Path(n).parts
        assert not {
            "__pycache__",
            ".venv",
            "capturas",
            ".ruff_cache",
            ".pytest_cache",
            ".planb",
        } & set(partes), n
        assert not n.endswith((".pyc", ".log", ".zip")) and Path(n).name != ".env", n
    assert "tests/test_web.py" not in dentro and "tests/api_falsa.py" not in dentro
    assert "tests/test_e2e.py" not in dentro
    # mismo contenido, mismo hash
    _otra, hash2 = empaquetar.empaquetar(tmp_path / "otra.zip")
    assert (
        hash2 == hash_ or hashlib.sha256((tmp_path / "otra.zip").read_bytes()).hexdigest() == hash2
    )
    assert (tmp_path / "otra.zip").read_bytes() == destino.read_bytes()


def test_el_codigo_entregado_no_lleva_claves_con_forma_de_clave_real():
    """Ningún archivo del paquete (salvo pruebas y la doc de seguridad) contiene algo con forma de clave."""
    import re

    import empaquetar

    forma = re.compile(r"(gsk_|AIza|nvapi-|sk-or-v1-|sk-ant-)[A-Za-z0-9_-]{20,}")
    for f in empaquetar.archivos():
        if f.suffix in (".py", ".md", ".js", ".ps1", ".bat", ".toml", ".html", ".css", ".json"):
            if "tests" in f.parts or f.name == "SEGURIDAD.md":
                continue
            assert not forma.search(f.read_text(encoding="utf-8", errors="ignore")), f
