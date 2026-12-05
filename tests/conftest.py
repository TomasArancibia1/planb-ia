"""Fixtures compartidas. Los demás módulos las reutilizan tal cual.

- aislar_planb (automático): PLANB_HOME en una carpeta temporal, sin claves ni direcciones
  heredadas del entorno, sin leer el .env del repositorio.
- falso: servidor compatible con OpenAI en 127.0.0.1. Todos los proveedores del registro apuntan
  a él y tienen una clave falsa. Ver tests/proveedor_falso.py para armar respuestas y fallos.
- reloj: reloj simulado para la salud y el enfriamiento (reloj.avanzar(segundos)).
- esperas: sustituye las esperas de reintento por una lista, sin dormir de verdad.
"""

from __future__ import annotations

import pytest
from proveedor_falso import ProveedorFalso
from servidor_real import PlanBReal

from planb import config, propios, proveedores

CUENTA_FALSA = "0123456789abcdef0123456789abcdef"
CENTINELA = "gsk_CENTINELA0123456789abcdefABCDEF0123456789"


@pytest.fixture(scope="session")
def _servidor_falso():
    servidor = ProveedorFalso().iniciar()
    yield servidor
    servidor.detener()


@pytest.fixture(autouse=True)
def aislar_planb(tmp_path, monkeypatch):
    casa = tmp_path / "planb_home"
    monkeypatch.setenv("PLANB_HOME", str(casa))
    monkeypatch.setenv("PLANB_IGNORAR_ENV_LOCAL", "1")
    for var in config.VARIABLES_CONOCIDAS:
        monkeypatch.delenv(var, raising=False)
    for pid in config.PROVEEDORES:
        monkeypatch.delenv(f"PLANB_BASE_{pid.upper()}", raising=False)
    proveedores.reiniciar()
    propios.reiniciar_registro()
    yield casa
    propios.reiniciar_registro()
    proveedores.reiniciar()


@pytest.fixture
def falso(_servidor_falso, monkeypatch):
    _servidor_falso.reiniciar()
    _servidor_falso._monkeypatch = monkeypatch
    for pid, prov in config.PROVEEDORES.items():
        monkeypatch.setenv(f"PLANB_BASE_{pid.upper()}", _servidor_falso.base(pid))
        if prov.variable_clave:
            monkeypatch.setenv(prov.variable_clave, f"clave-falsa-{pid}-0123456789")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", CUENTA_FALSA)
    return _servidor_falso


class RelojFalso:
    def __init__(self) -> None:
        self.t = 1_800_000_000.0

    def __call__(self) -> float:
        return self.t

    def avanzar(self, segundos: float) -> None:
        self.t += segundos


@pytest.fixture
def reloj(monkeypatch):
    r = RelojFalso()
    monkeypatch.setattr(proveedores, "_reloj", r)
    return r


@pytest.fixture
def esperas(monkeypatch):
    """Lista con los segundos que habría esperado cada reintento. Sin jitter para ser exacta."""
    lista: list[float] = []

    async def dormir(segundos: float) -> None:
        lista.append(segundos)

    monkeypatch.setattr(proveedores, "_dormir", dormir)
    monkeypatch.setattr(proveedores, "_azar", lambda: 0.0)
    return lista


# --- Plan B de verdad (lo usan test_servidor.py y test_ataques.py) ---


@pytest.fixture
def plan(falso):
    p = PlanBReal().iniciar()
    yield p
    p.detener()


@pytest.fixture
def c(plan):
    cl = plan.cliente()
    yield cl
    cl.close()


@pytest.fixture
def carpeta(tmp_path):
    d = tmp_path / "mi proyecto"
    (d / "src").mkdir(parents=True)
    (d / "src" / "carrito.py").write_text("def total():\n    return 1\n", encoding="utf-8")
    (d / "README.md").write_text("# Tienda\nUn texto con acción y palabra_unica_zafiro.\n", "utf-8")
    (d / ".env").write_text("GROQ_API_KEY=" + CENTINELA + "\n", encoding="utf-8")
    return d
