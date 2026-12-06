"""Genera el .zip limpio de entrega de Plan B y su archivo de comprobación SHA-256.

Uso: python scripts/empaquetar.py [--salida RUTA.zip]
Por defecto escribe dist/planb-ia-entrega.zip y planb-ia-entrega.zip.sha256 al lado.
El zip no lleva cachés, entornos, capturas ni las pruebas que necesitan un navegador. Es
reproducible: mismo contenido, mismo hash.
"""

from __future__ import annotations

import argparse
import hashlib
import zipfile
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
SALIDA_DEFECTO = Path("dist/planb-ia-entrega.zip")
CARPETA_ZIP = "planb-ia"
FECHA_FIJA = (2026, 10, 8, 0, 0, 0)

CARPETAS_FUERA = {
    ".venv",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".git",
    "capturas",
    "dist",
    "build",
    "node_modules",
    ".planb",
    "test-results",
    "playwright-report",
}
# Pruebas que necesitan Chromium y las capturas de contraste: pesan y no sirven en el paquete de instalación.
ARCHIVOS_FUERA = {
    "tests/test_web.py",
    "tests/test_e2e.py",
    "tests/api_falsa.py",
    "tests/medidas_contraste.py",
    "tests/medidas_contraste.txt",
}
SUFIJOS_FUERA = (".pyc", ".pyo", ".log", ".zip")
NOMBRES_FUERA = {".env", ".DS_Store", "Thumbs.db"}


def incluir(ruta: Path) -> bool:
    rel = ruta.relative_to(RAIZ)
    if any(p in CARPETAS_FUERA for p in rel.parts[:-1]):
        return False
    if rel.as_posix() in ARCHIVOS_FUERA or rel.name in NOMBRES_FUERA:
        return False
    if rel.name.startswith(".env") and rel.name != ".env.example":
        return False
    return not rel.name.endswith(SUFIJOS_FUERA)


def archivos() -> list[Path]:
    return sorted(
        (f for f in RAIZ.rglob("*") if f.is_file() and not f.is_symlink() and incluir(f)),
        key=lambda f: f.relative_to(RAIZ).as_posix(),
    )


def empaquetar(destino: Path) -> tuple[Path, str]:
    destino.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(destino, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for f in archivos():
            info = zipfile.ZipInfo(f"{CARPETA_ZIP}/{f.relative_to(RAIZ).as_posix()}", FECHA_FIJA)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (0o755 if f.suffix in (".bat", ".ps1", ".py") else 0o644) << 16
            z.writestr(info, f.read_bytes())
    hash_ = hashlib.sha256(destino.read_bytes()).hexdigest()
    comprobacion = destino.with_name(destino.name + ".sha256")
    comprobacion.write_text(f"{hash_}  {destino.name}\n", encoding="utf-8")
    return comprobacion, hash_


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--salida", type=Path, default=SALIDA_DEFECTO)
    args = ap.parse_args()
    comprobacion, hash_ = empaquetar(args.salida)
    print(f"{args.salida}  ({args.salida.stat().st_size // 1024} KB)")
    print(f"SHA-256: {hash_}")
    print(f"Comprobación: {comprobacion}")


if __name__ == "__main__":
    main()
