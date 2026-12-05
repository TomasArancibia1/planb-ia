"""Genera los iconos de la PWA sin dependencias: PNG escrito a mano con zlib y struct.

Uso: python tests/generar_iconos.py
Escribe planb/web/iconos/icono-192.png, icono-512.png, icono-maskable-512.png e icono.svg.
Pillow no hace falta: el dibujo es una "B" geométrica y un recorte de esquinas redondeadas.
"""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

DESTINO = Path(__file__).resolve().parent.parent / "planb" / "web" / "iconos"
ACENTO = (0x1D, 0x58, 0xA8)
BLANCO = (0xFF, 0xFF, 0xFF)

# Geometría de la B en coordenadas de 0 a 1 (alto 0.56, centrada).
TALLO = (0.30, 0.22, 0.40, 0.78)
BARRAS = [(0.30, 0.22, 0.52, 0.30), (0.30, 0.46, 0.54, 0.54), (0.30, 0.70, 0.54, 0.78)]
ARCOS = [(0.52, 0.38, 0.16, 0.08), (0.54, 0.62, 0.16, 0.08)]  # cx, cy, radio exterior, grosor


def dentro_de_b(x: float, y: float, escala: float) -> bool:
    """Devuelve True si el punto cae sobre la B; `escala` encoge el dibujo hacia el centro."""
    x = 0.5 + (x - 0.5) / escala
    y = 0.5 + (y - 0.5) / escala
    x0, y0, x1, y1 = TALLO
    if x0 <= x <= x1 and y0 <= y <= y1:
        return True
    for bx0, by0, bx1, by1 in BARRAS:
        if bx0 <= x <= bx1 and by0 <= y <= by1:
            return True
    for cx, cy, r, g in ARCOS:
        if x >= cx:
            d = math.hypot(x - cx, y - cy)
            if r - g <= d <= r:
                return True
    return False


def dentro_de_cuadrado(x: float, y: float, radio: float) -> bool:
    """Cuadrado de esquinas redondeadas que ocupa todo el lienzo."""
    cx = min(max(x, radio), 1 - radio)
    cy = min(max(y, radio), 1 - radio)
    return math.hypot(x - cx, y - cy) <= radio


def dibujar(tam: int, *, maskable: bool, muestras: int = 3) -> bytes:
    escala = 0.78 if maskable else 1.0  # el glifo maskable queda dentro de la zona segura
    radio = 0.0 if maskable else 0.22
    filas = bytearray()
    total = muestras * muestras
    for py in range(tam):
        filas.append(0)  # filtro PNG "ninguno"
        for px in range(tam):
            fondo = glifo = 0
            for sy in range(muestras):
                for sx in range(muestras):
                    x = (px + (sx + 0.5) / muestras) / tam
                    y = (py + (sy + 0.5) / muestras) / tam
                    if dentro_de_cuadrado(x, y, radio) if radio else True:
                        fondo += 1
                        if dentro_de_b(x, y, escala):
                            glifo += 1
            if fondo == 0:
                filas.extend((0, 0, 0, 0))
                continue
            f = glifo / fondo
            r = round(ACENTO[0] * (1 - f) + BLANCO[0] * f)
            g = round(ACENTO[1] * (1 - f) + BLANCO[1] * f)
            b = round(ACENTO[2] * (1 - f) + BLANCO[2] * f)
            filas.extend((r, g, b, round(255 * fondo / total)))
    return bytes(filas)


def escribir_png(ruta: Path, tam: int, datos: bytes) -> None:
    def trozo(tipo: bytes, contenido: bytes) -> bytes:
        crc = zlib.crc32(tipo + contenido) & 0xFFFFFFFF
        return struct.pack(">I", len(contenido)) + tipo + contenido + struct.pack(">I", crc)

    cabecera = struct.pack(">IIBBBBB", tam, tam, 8, 6, 0, 0, 0)
    ruta.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + trozo(b"IHDR", cabecera)
        + trozo(b"IDAT", zlib.compress(datos, 9))
        + trozo(b"IEND", b"")
    )


def svg() -> str:
    def rect(x0, y0, x1, y1):
        return f'<rect x="{x0 * 512:g}" y="{y0 * 512:g}" width="{(x1 - x0) * 512:g}" height="{(y1 - y0) * 512:g}"/>'

    partes = [rect(*TALLO)] + [rect(*b) for b in BARRAS]
    for cx, cy, r, g in ARCOS:
        ro, ri = r * 512, (r - g) * 512
        partes.append(
            f'<path d="M{cx * 512:g} {cy * 512 - ro:g}A{ro:g} {ro:g} 0 0 1 {cx * 512:g} {cy * 512 + ro:g}'
            f'V{cy * 512 + ri:g}A{ri:g} {ri:g} 0 0 0 {cx * 512:g} {cy * 512 - ri:g}Z"/>'
        )
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">'
        '<rect width="512" height="512" rx="112" fill="#1d58a8"/>'
        f'<g fill="#fff">{"".join(partes)}</g></svg>\n'
    )


def main() -> None:
    DESTINO.mkdir(parents=True, exist_ok=True)
    for nombre, tam, maskable in (
        ("icono-192.png", 192, False),
        ("icono-512.png", 512, False),
        ("icono-maskable-512.png", 512, True),
    ):
        escribir_png(DESTINO / nombre, tam, dibujar(tam, maskable=maskable))
        print("escrito", DESTINO / nombre)
    (DESTINO / "icono.svg").write_text(svg(), encoding="utf-8")
    print("escrito", DESTINO / "icono.svg")


if __name__ == "__main__":
    main()
