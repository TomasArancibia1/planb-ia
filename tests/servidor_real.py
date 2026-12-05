"""Plan B de verdad, en un hilo y en un puerto libre, para las pruebas de integración y E2E.

No es un doble: es `planb.servidor.crear_app` con su middleware de seguridad, servido por uvicorn.
Los proveedores sí son falsos (tests/proveedor_falso.py) porque conftest apunta PLANB_BASE_* a él.
"""

from __future__ import annotations

import socket
import threading
import time

import httpx
import uvicorn

from planb import config, seguridad, servidor


def puerto_libre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class PlanBReal:
    def __init__(self, puerto: int | None = None) -> None:
        self.puerto = puerto or puerto_libre()
        self.base = f"http://127.0.0.1:{self.puerto}"
        self.app = servidor.crear_app(puerto=self.puerto)
        self.estado: servidor.Estado = self.app.state.planb
        self.auth = seguridad.crear_auth(config.home(), self.puerto)
        self._server = uvicorn.Server(
            uvicorn.Config(
                self.app,
                host="127.0.0.1",
                port=self.puerto,
                log_level="critical",
                access_log=False,
                server_header=False,
                ws="none",
                http="h11",
                timeout_graceful_shutdown=3,
            )
        )
        self._hilo = threading.Thread(target=self._server.run, daemon=True, name="planb-real")

    def iniciar(self) -> PlanBReal:
        self._hilo.start()
        limite = time.monotonic() + 15
        while not self._server.started:
            if time.monotonic() > limite:
                raise RuntimeError("Plan B no arrancó en 15 s.")
            time.sleep(0.02)
        return self

    def detener(self) -> None:
        self._server.should_exit = True
        self._hilo.join(timeout=10)

    @property
    def token(self) -> str:
        return self.auth.crear_o_leer_token()

    def cliente(self, *, sesion: bool = True, timeout: float = 20.0) -> httpx.Client:
        """Cliente con la cookie de sesión (por /entrar, como el navegador) y la cabecera CSRF."""
        c = httpx.Client(
            base_url=self.base, timeout=timeout, headers={"Host": f"127.0.0.1:{self.puerto}"}
        )
        if sesion:
            r = c.get("/entrar", params={"t": self.token}, follow_redirects=False)
            assert r.status_code == 302, r.text
            estado = c.get("/api/estado")
            assert estado.status_code == 200, estado.text
            c.headers["X-Planb-CSRF"] = estado.json()["csrf"]
            c.headers["Origin"] = self.base
        return c


def eventos(respuesta: httpx.Response) -> list[tuple[str, dict]]:
    """Lee un SSE ya completo: [(tipo, datos)]."""
    import json

    salida = []
    for bloque in respuesta.text.split("\n\n"):
        tipo, datos = "message", None
        for linea in bloque.splitlines():
            if linea.startswith("event:"):
                tipo = linea[6:].strip()
            elif linea.startswith("data:"):
                datos = json.loads(linea[5:].strip())
        if datos is not None:
            salida.append((tipo, datos))
    return salida
