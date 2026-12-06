"""Pruebas del almacén de secretos: ida y vuelta, borrado, corrupción, permisos y fugas.

La rama DPAPI se prueba con un doble de las llamadas de ctypes (no se puede ejecutar DPAPI
en Linux): comprueba el empaquetado de los datos y el uso de la API, no el cifrado real de
Windows. (verificar en Windows)
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import logging
import os
import stat
import sys
import threading
from pathlib import Path

import pytest

from planb.conectores import almacen as modulo_almacen
from planb.conectores.almacen import AlmacenArchivo
from planb.conectores.base import AlmacenSecretos, ErrorConector

SECRETO = "ya29.CENTINELA-secreto-0123456789-abcdef"
POSIX = os.name == "posix"


@pytest.fixture
def carpeta(tmp_path: Path) -> Path:
    return tmp_path / "datos"


@pytest.fixture
def almacen(carpeta: Path) -> AlmacenArchivo:
    return AlmacenArchivo(carpeta)


# ---------------------------------------------------------------- modo archivo


def test_cumple_el_protocolo(almacen):
    usable: AlmacenSecretos = almacen  # el verificador de tipos comprueba el Protocolo
    for m in ("leer", "guardar", "borrar"):
        assert callable(getattr(usable, m))


@pytest.mark.skipif(sys.platform == "win32", reason="en Windows el modo es dpapi")
def test_modo_archivo_fuera_de_windows_y_avisa(carpeta, caplog):
    with caplog.at_level(logging.WARNING, logger="planb.almacen"):
        a = AlmacenArchivo(carpeta)
    assert a.modo == "archivo"
    assert any("sin cifrar" in r.getMessage() for r in caplog.records)


def test_ida_y_vuelta(almacen, carpeta):
    assert almacen.leer("google", "access_token") is None
    almacen.guardar("google", "access_token", SECRETO)
    assert almacen.leer("google", "access_token") == SECRETO
    # sobrevive a una instancia nueva
    assert AlmacenArchivo(carpeta).leer("google", "access_token") == SECRETO
    almacen.guardar("google", "access_token", "otro")
    assert almacen.leer("google", "access_token") == "otro"


def test_valores_con_unicode_y_saltos(almacen):
    valor = 'clave ñandú\n"comillas" \\ barra 日本'
    almacen.guardar("x", "k", valor)
    assert almacen.leer("x", "k") == valor


def test_valor_vacio_es_valido(almacen):
    almacen.guardar("x", "k", "")
    assert almacen.leer("x", "k") == ""


def test_borrar_por_clave_y_por_conector(almacen):
    almacen.guardar("google", "a", "1")
    almacen.guardar("google", "b", "2")
    almacen.guardar("mcp", "a", "3")
    almacen.borrar("google", "a")
    assert almacen.leer("google", "a") is None
    assert almacen.leer("google", "b") == "2"
    almacen.borrar("google")
    assert almacen.leer("google", "b") is None
    assert almacen.leer("mcp", "a") == "3"
    almacen.borrar("no-existe")
    almacen.borrar("mcp", "no-existe")
    assert almacen.leer("mcp", "a") == "3"


def test_borrar_persiste(almacen, carpeta):
    almacen.guardar("g", "a", SECRETO)
    almacen.borrar("g")
    assert AlmacenArchivo(carpeta).leer("g", "a") is None
    assert SECRETO not in (carpeta / "secretos.json").read_text()


@pytest.mark.skipif(not POSIX, reason="permisos POSIX")
def test_permisos_0600_y_carpeta_0700(almacen, carpeta):
    almacen.guardar("g", "a", SECRETO)
    ruta = carpeta / "secretos.json"
    assert stat.S_IMODE(ruta.stat().st_mode) == 0o600
    assert stat.S_IMODE(carpeta.stat().st_mode) == 0o700
    almacen.guardar("g", "b", "2")
    assert stat.S_IMODE(ruta.stat().st_mode) == 0o600


def test_escritura_atomica_no_deja_temporales(almacen, carpeta):
    for i in range(5):
        almacen.guardar("g", f"k{i}", str(i))
    assert sorted(p.name for p in carpeta.iterdir()) == ["secretos.json"]


def test_escritura_que_falla_no_toca_el_archivo_y_no_filtra(almacen, carpeta, monkeypatch):
    almacen.guardar("g", "a", "viejo")
    antes = (carpeta / "secretos.json").read_bytes()

    def falla(origen, destino):
        raise OSError(13, "Permission denied")

    monkeypatch.setattr(modulo_almacen.os, "replace", falla)
    with pytest.raises(ErrorConector) as e:
        almacen.guardar("g", "a", SECRETO)
    assert SECRETO not in str(e.value) and SECRETO not in repr(e.value)
    assert SECRETO not in repr(e.value.__dict__)
    monkeypatch.undo()
    assert (carpeta / "secretos.json").read_bytes() == antes
    assert sorted(p.name for p in carpeta.iterdir()) == ["secretos.json"]
    assert almacen.leer("g", "a") == "viejo"


# ---------------------------------------------------------------- corrupción


@pytest.mark.parametrize(
    "contenido",
    [
        b"{no es json",
        b"\xff\xfe\x00basura",
        b"[]",
        b'{"version": 99, "entradas": {}}',
        b'{"version": 1, "entradas": {"g": {"a": 5}}}',
        b'{"version": 1, "entradas": {"g": {"a": "sin-prefijo"}}}',
        b"",
    ],
)
def test_archivo_corrupto_se_aparta_y_arranca_vacio(carpeta, contenido, caplog):
    carpeta.mkdir()
    (carpeta / "secretos.json").write_bytes(contenido)
    with caplog.at_level(logging.WARNING, logger="planb.almacen"):
        a = AlmacenArchivo(carpeta)
        assert a.leer("g", "a") is None
    assert (carpeta / "secretos.json.corrupto").read_bytes() == contenido
    assert not (carpeta / "secretos.json").exists()
    a.guardar("g", "a", "nuevo")
    assert a.leer("g", "a") == "nuevo"
    assert any("dañado" in r.getMessage() for r in caplog.records)


def test_dos_corrupciones_no_pisan_el_respaldo(carpeta):
    carpeta.mkdir()
    (carpeta / "secretos.json").write_bytes(b"uno")
    AlmacenArchivo(carpeta).leer("g", "a")
    (carpeta / "secretos.json").write_bytes(b"dos")
    AlmacenArchivo(carpeta).leer("g", "a")
    assert (carpeta / "secretos.json.corrupto").read_bytes() == b"uno"
    assert (carpeta / "secretos.json.corrupto.1").read_bytes() == b"dos"


def test_archivo_no_legible_no_se_aparta(carpeta, monkeypatch):
    a = AlmacenArchivo(carpeta)
    a.guardar("g", "a", "valor")
    b = AlmacenArchivo(carpeta)

    def falla(self):
        raise PermissionError(13, "en uso")

    monkeypatch.setattr(Path, "read_bytes", falla)
    assert b.leer("g", "a") is None
    with pytest.raises(ErrorConector):
        b.guardar("g", "b", "x")
    monkeypatch.undo()
    assert not list(carpeta.glob("*.corrupto*"))
    assert AlmacenArchivo(carpeta).leer("g", "a") == "valor"


# ---------------------------------------------------------------- nombres y fugas


@pytest.mark.parametrize("malo", ["", "a\x00b", "x" * 201, None, 5])
def test_nombres_invalidos(almacen, malo):
    with pytest.raises(ErrorConector):
        almacen.guardar(malo, "k", "v")  # type: ignore[arg-type]
    with pytest.raises(ErrorConector):
        almacen.guardar("c", malo, "v")  # type: ignore[arg-type]
    with pytest.raises(ErrorConector):
        almacen.leer(malo, "k")  # type: ignore[arg-type]


def test_valor_invalido_no_se_filtra_en_la_excepcion(almacen):
    with pytest.raises(ErrorConector) as e:
        almacen.guardar("c", "k", SECRETO * 5000)
    assert SECRETO not in str(e.value)
    with pytest.raises(ErrorConector) as e2:
        almacen.guardar("c", "k", b"CENTINELA-bytes")  # type: ignore[arg-type]
    assert "CENTINELA" not in str(e2.value)


def test_ningun_valor_en_repr_str_ni_log(almacen, carpeta, caplog):
    with caplog.at_level(logging.DEBUG):
        almacen.guardar("google", "access_token", SECRETO)
        almacen.leer("google", "access_token")
        almacen.leer("google", "no-existe")
        almacen.borrar("google", "access_token")
        almacen.guardar("google", "access_token", SECRETO)
        # una instancia que encuentra el archivo dañado también registra sin valores
        (carpeta / "secretos.json").write_text("{roto " + SECRETO)
        AlmacenArchivo(carpeta).leer("google", "access_token")
    for texto in (repr(almacen), str(almacen), f"{almacen}", f"{almacen!r}"):
        assert SECRETO not in texto
        assert "google" not in texto
    assert SECRETO not in caplog.text
    for r in caplog.records:
        assert SECRETO not in r.getMessage()
        assert SECRETO not in str(r.args)


def test_no_se_serializa(almacen):
    import pickle

    with pytest.raises(TypeError):
        pickle.dumps(almacen)


# ---------------------------------------------------------------- hilos


def test_hilos_escribiendo_a_la_vez_no_pierden_datos(almacen, carpeta):
    errores: list[BaseException] = []

    def trabajo(n: int) -> None:
        try:
            for i in range(15):
                almacen.guardar(f"c{n}", f"k{i}", f"v{n}-{i}")
        except BaseException as e:
            errores.append(e)

    hilos = [threading.Thread(target=trabajo, args=(n,)) for n in range(8)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()
    assert not errores
    nuevo = AlmacenArchivo(carpeta)
    for n in range(8):
        for i in range(15):
            assert nuevo.leer(f"c{n}", f"k{i}") == f"v{n}-{i}"


def test_ve_cambios_hechos_por_otra_instancia(carpeta):
    a, b = AlmacenArchivo(carpeta), AlmacenArchivo(carpeta)
    a.guardar("g", "k", "uno")
    assert b.leer("g", "k") == "uno"
    a.guardar("g", "k", "dosdos")
    assert b.leer("g", "k") == "dosdos"


# ---------------------------------------------------------------- DPAPI con doble


class _CriptoFalsa:
    """Imita la semántica de crypt32/kernel32: bloques DATA_BLOB entrando y saliendo.

    "Cifra" con XOR contra un hash de la entropía; el prefijo permite saber si el descifrado
    usó la misma entropía. No es criptografía: solo ejercita el empaquetado de ctypes.
    """

    def __init__(self) -> None:
        self.llamadas: list[tuple[str, int]] = []
        self.liberados = 0
        self.fallar = False
        self._vivos: list[ctypes.Array] = []
        self.crypt32 = self
        self.kernel32 = self

    @staticmethod
    def _clave(entropia: bytes) -> bytes:
        return hashlib.sha256(entropia).digest()

    @staticmethod
    def _leer(blob_ref) -> bytes:
        blob = blob_ref._obj
        return ctypes.string_at(blob.pbData, blob.cbData)

    def _escribir(self, blob_ref, datos: bytes) -> None:
        buf = ctypes.create_string_buffer(datos, max(len(datos), 1))
        self._vivos.append(buf)
        blob = blob_ref._obj
        blob.cbData = len(datos)
        blob.pbData = ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))

    def _xor(self, datos: bytes, entropia: bytes) -> bytes:
        k = self._clave(entropia)
        return bytes(b ^ k[i % len(k)] for i, b in enumerate(datos))

    def CryptProtectData(self, entrada, descr, entropia, res, prompt, flags, salida):
        self.llamadas.append(("proteger", flags))
        if self.fallar:
            return 0
        datos, ent = self._leer(entrada), self._leer(entropia)
        self._escribir(salida, b"DP" + self._xor(datos, ent))
        return 1

    def CryptUnprotectData(self, entrada, descr, entropia, res, prompt, flags, salida):
        self.llamadas.append(("desproteger", flags))
        if self.fallar:
            return 0
        datos, ent = self._leer(entrada), self._leer(entropia)
        if not datos.startswith(b"DP"):
            return 0
        claro = self._xor(datos[2:], ent)
        self._escribir(salida, claro)
        return 1

    def LocalFree(self, puntero):
        self.liberados += 1
        return None


@pytest.fixture
def dpapi(monkeypatch):
    falsa = _CriptoFalsa()
    monkeypatch.setattr(modulo_almacen, "_es_windows", lambda: True)
    monkeypatch.setattr(modulo_almacen, "_api_windows", lambda: (falsa.crypt32, falsa.kernel32))
    return falsa


def test_dpapi_modo_y_ida_y_vuelta(dpapi, carpeta):
    a = AlmacenArchivo(carpeta)
    assert a.modo == "dpapi"
    a.guardar("google", "refresh_token", SECRETO)
    contenido = (carpeta / "secretos.json").read_text()
    assert SECRETO not in contenido
    assert "d1:" in contenido and "p1:" not in contenido
    assert AlmacenArchivo(carpeta).leer("google", "refresh_token") == SECRETO
    assert dpapi.liberados == len(dpapi.llamadas)
    assert {f for _, f in dpapi.llamadas} == {0x1}  # CRYPTPROTECT_UI_FORBIDDEN
    assert ("proteger", 1) in dpapi.llamadas and ("desproteger", 1) in dpapi.llamadas


def test_dpapi_valor_vacio_y_unicode(dpapi, carpeta):
    a = AlmacenArchivo(carpeta)
    a.guardar("c", "k", "")
    a.guardar("c", "u", "ñandú 日本")
    assert a.leer("c", "k") == ""
    assert a.leer("c", "u") == "ñandú 日本"


def test_dpapi_la_entropia_ata_el_valor_a_su_clave(dpapi, carpeta):
    a = AlmacenArchivo(carpeta)
    a.guardar("google", "a", SECRETO)
    a.guardar("google", "b", "otro-valor")
    ruta = carpeta / "secretos.json"
    datos = json.loads(ruta.read_text())
    datos["entradas"]["google"]["b"] = datos["entradas"]["google"]["a"]
    ruta.write_text(json.dumps(datos))
    nuevo = AlmacenArchivo(carpeta)
    assert nuevo.leer("google", "a") == SECRETO
    assert nuevo.leer("google", "b") != SECRETO


def test_dpapi_descifrado_roto_devuelve_none_sin_filtrar(dpapi, carpeta, caplog):
    a = AlmacenArchivo(carpeta)
    a.guardar("g", "a", SECRETO)
    ruta = carpeta / "secretos.json"
    datos = json.loads(ruta.read_text())
    datos["entradas"]["g"]["a"] = "d1:!!!no-base64!!!"
    ruta.write_text(json.dumps(datos))
    with caplog.at_level(logging.DEBUG):
        assert AlmacenArchivo(carpeta).leer("g", "a") is None
    assert SECRETO not in caplog.text


def test_dpapi_no_disponible_cae_a_archivo_con_aviso(dpapi, carpeta, caplog):
    dpapi.fallar = True
    with caplog.at_level(logging.WARNING, logger="planb.almacen"):
        a = AlmacenArchivo(carpeta)
    assert a.modo == "archivo"
    assert any("DPAPI" in r.getMessage() for r in caplog.records)
    a.guardar("g", "a", SECRETO)
    assert a.leer("g", "a") == SECRETO
    assert "p1:" in (carpeta / "secretos.json").read_text()


def test_dpapi_que_falla_al_guardar_cae_a_archivo(dpapi, carpeta, caplog):
    a = AlmacenArchivo(carpeta)
    assert a.modo == "dpapi"
    dpapi.fallar = True
    with caplog.at_level(logging.WARNING, logger="planb.almacen"):
        a.guardar("g", "a", SECRETO)
    assert a.modo == "archivo"
    assert a.leer("g", "a") == SECRETO
    assert SECRETO not in caplog.text


def test_entradas_dpapi_no_se_abren_sin_dpapi_pero_se_conservan(dpapi, carpeta, monkeypatch):
    AlmacenArchivo(carpeta).guardar("g", "a", SECRETO)
    monkeypatch.setattr(modulo_almacen, "_es_windows", lambda: False)
    sin = AlmacenArchivo(carpeta)
    assert sin.modo == "archivo"
    assert sin.leer("g", "a") is None
    sin.guardar("g", "b", "plano")
    assert sin.leer("g", "b") == "plano"
    monkeypatch.setattr(modulo_almacen, "_es_windows", lambda: True)
    de_nuevo = AlmacenArchivo(carpeta)
    assert de_nuevo.leer("g", "a") == SECRETO
    assert de_nuevo.leer("g", "b") == "plano"


def test_dpapi_sin_valores_en_log_repr_ni_excepciones(dpapi, carpeta, caplog):
    with caplog.at_level(logging.DEBUG):
        a = AlmacenArchivo(carpeta)
        a.guardar("g", "a", SECRETO)
        a.leer("g", "a")
    assert SECRETO not in caplog.text and SECRETO not in repr(a)
    assert repr(a) == "AlmacenArchivo(modo='dpapi')"
