"""Genera scripts/planb.ico (16 a 256 px) con el mismo dibujo de los iconos de la PWA.

Uso: python scripts/generar_ico.py
Cada tamaño va como PNG dentro del contenedor ICO, que Windows lee desde Vista. Sin dependencias.
"""

from __future__ import annotations

import importlib.util
import io
import struct
import zlib
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
DESTINO = RAIZ / "scripts" / "planb.ico"
TAMANOS = (16, 24, 32, 48, 64, 128, 256)


def _dibujo():
    ruta = RAIZ / "tests" / "generar_iconos.py"
    espec = importlib.util.spec_from_file_location("generar_iconos", ruta)
    modulo = importlib.util.module_from_spec(espec)
    espec.loader.exec_module(modulo)
    return modulo


def _png(tam: int, datos: bytes) -> bytes:
    def trozo(tipo: bytes, contenido: bytes) -> bytes:
        crc = zlib.crc32(tipo + contenido) & 0xFFFFFFFF
        return struct.pack(">I", len(contenido)) + tipo + contenido + struct.pack(">I", crc)

    return (
        b"\x89PNG\r\n\x1a\n"
        + trozo(b"IHDR", struct.pack(">IIBBBBB", tam, tam, 8, 6, 0, 0, 0))
        + trozo(b"IDAT", zlib.compress(datos, 9))
        + trozo(b"IEND", b"")
    )


def construir() -> bytes:
    gi = _dibujo()
    imagenes = [(t, _png(t, gi.dibujar(t, maskable=False, muestras=4))) for t in TAMANOS]
    salida = io.BytesIO()
    salida.write(struct.pack("<HHH", 0, 1, len(imagenes)))
    offset = 6 + 16 * len(imagenes)
    for tam, png in imagenes:
        lado = 0 if tam >= 256 else tam
        salida.write(struct.pack("<BBBBHHII", lado, lado, 0, 0, 1, 32, len(png), offset))
        offset += len(png)
    for _, png in imagenes:
        salida.write(png)
    return salida.getvalue()


if __name__ == "__main__":
    DESTINO.write_bytes(construir())
    print("escrito", DESTINO)
