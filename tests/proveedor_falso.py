"""Servidor falso compatible con OpenAI, para probar Plan B sin claves ni internet.

Lo reutilizan todos los módulos. Desde un test basta con pedir el fixture `falso` (ver conftest.py):

    def test_algo(falso):
        falso.programar("groq", error_http(429, retry_after="2"), ok("Hola"))
        ...                                  # el primer POST recibe 429; el segundo, "Hola"
        assert falso.peticiones("groq")      # lo que llegó, con cabeceras y cuerpo

Cada proveedor del registro vive bajo su propio prefijo: /<id>/v1/chat/completions y /<id>/v1/models.
Una petición toma el siguiente paso programado de ese proveedor; sin pasos, responde un "ok" normal.
Los pasos se arman con las funciones de este módulo (ok, llamadas, error_http, corte, ...). Todos
aceptan `veces=N` (repetir N veces; None repite siempre), `demora_s` (espera antes de responder) y
`demora_chunk_s` (espera entre trozos). También se puede programar por HTTP (POST /__falso__/programar)
con la misma forma de diccionarios.
"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

# --- constructores de pasos --------------------------------------------------------------


def ok(texto: str | None = None, **kw: Any) -> dict:
    """Respuesta correcta en stream. kw: trozos, razonamiento, think_inline, uso, razon, sin_done..."""
    return {"tipo": "ok", "texto": texto, **kw}


def llamadas(*lista: dict, **kw: Any) -> dict:
    """Llamadas a herramientas nativas. Cada una: {"nombre", "args": dict, "id"?}.

    kw: fragmentos (en cuántos pedazos llegan los argumentos), estilo ("openai" por defecto,
    "gemini" = sin index y con las llamadas completas en un chunk), texto (texto previo).
    """
    return {"tipo": "llamadas", "llamadas": list(lista), **kw}


def error_http(status: int, mensaje: str | None = None, **kw: Any) -> dict:
    """Responde un error HTTP. kw: retry_after, formato (openai|lista|cloudflare|texto), eco_clave."""
    return {"tipo": "http", "status": status, "mensaje": mensaje, **kw}


def corte(texto: str = "Hola, esto se corta", despues_de: int = 2, **kw: Any) -> dict:
    """Manda `despues_de` líneas del stream y corta la conexión sin cerrar bien."""
    return ok(texto, corte_despues_de=despues_de, **kw)


def colgado(texto: str = "Hola", despues_de: int = 1, **kw: Any) -> dict:
    """Manda unas líneas y se queda esperando para siempre (prueba el timeout de lectura)."""
    return ok(texto, colgado_despues_de=despues_de, **kw)


def lento(demora_s: float, texto: str | None = None, **kw: Any) -> dict:
    return ok(texto, demora_s=demora_s, **kw)


def json_entero(texto: str = "Respuesta completa", **kw: Any) -> dict:
    """Ignora stream=true y responde un JSON de chat.completion normal."""
    return {"tipo": "json", "texto": texto, **kw}


def error_en_stream(codigo: int = 429, mensaje: str = "límite alcanzado", **kw: Any) -> dict:
    """HTTP 200 con un objeto error dentro del stream (lo hace OpenRouter)."""
    return {"tipo": "error_en_stream", "codigo": codigo, "mensaje": mensaje, **kw}


def basura(**kw: Any) -> dict:
    """HTTP 200 text/event-stream con líneas que no son JSON."""
    return {"tipo": "basura", **kw}


def vacio(**kw: Any) -> dict:
    """HTTP 200 text/event-stream que se cierra sin mandar nada."""
    return {"tipo": "vacio", **kw}


# --- estado compartido -------------------------------------------------------------------


class _Estado:
    def __init__(self) -> None:
        self.cerrojo = threading.Lock()
        self.reiniciar()

    def reiniciar(self) -> None:
        with self.cerrojo:
            self.colas: dict[str, list[list[Any]]] = {}
            self.defectos: dict[str, dict] = {}
            self.registro: list[dict] = []
            self.modelos: dict[str, Any] = {}
            self.desconexiones = 0
            self.abiertas = 0

    def siguiente(self, prov: str) -> dict:
        with self.cerrojo:
            cola = self.colas.get(prov, [])
            while cola:
                paso, restantes = cola[0]
                if restantes is None:
                    return paso
                if restantes <= 1:
                    cola.pop(0)
                else:
                    cola[0][1] = restantes - 1
                return paso
            return self.defectos.get(prov) or ok()


ESTADO = _Estado()


def _sse(obj: Any) -> bytes:
    cuerpo = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)
    return f"data: {cuerpo}\n\n".encode()


def _trozos(texto: str, n: int | None) -> list[str]:
    if not texto:
        return []
    if n:
        paso = max(1, -(-len(texto) // n))
        return [texto[i : i + paso] for i in range(0, len(texto), paso)]
    palabras = texto.split(" ")
    return [p + (" " if i < len(palabras) - 1 else "") for i, p in enumerate(palabras)]


def _chunk(modelo: str, delta: dict, razon: str | None = None, **extra: Any) -> dict:
    return {
        "id": "chatcmpl-falso",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": modelo,
        "choices": [{"index": 0, "delta": delta, "finish_reason": razon}],
        **extra,
    }


def _usage(paso: dict) -> dict:
    u = paso.get("uso")
    if isinstance(u, dict):
        return u
    return {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}


def _lineas_ok(paso: dict, prov: str, modelo: str, pidio_uso: bool) -> list[bytes]:
    texto = paso.get("texto")
    if texto is None:
        texto = f"Respuesta falsa de {prov}/{modelo}."
    lineas = [_sse(_chunk(modelo, {"role": "assistant", "content": ""}))]
    campo = paso.get("campo_razonamiento", "reasoning")
    for t in _trozos(paso.get("razonamiento") or "", 2):
        lineas.append(_sse(_chunk(modelo, {campo: t})))
    if paso.get("think_inline"):
        texto = f"<think>{paso['think_inline']}</think>\n\n{texto}"
    n = paso.get("trozos")
    for t in _trozos(texto, n):
        contenido: Any = t
        if paso.get("contenido_lista"):
            contenido = [{"type": "text", "text": t}]
        lineas.append(_sse(_chunk(modelo, {"content": contenido})))
    razon = None if paso.get("sin_razon") else paso.get("razon", "stop")
    ultimo: dict = {}
    if paso.get("uso") and paso.get("uso_en") == "groq":
        ultimo = {"x_groq": {"usage": _usage(paso)}}
    elif paso.get("uso") and paso.get("uso_en") == "ultimo":
        ultimo = {"usage": _usage(paso)}
    lineas.append(_sse(_chunk(modelo, {}, razon, **ultimo)))
    if (paso.get("uso") or pidio_uso) and paso.get("uso_en") not in ("groq", "ultimo"):
        lineas.append(
            _sse({"id": "chatcmpl-falso", "model": modelo, "choices": [], "usage": _usage(paso)})
        )
    if not paso.get("sin_done"):
        lineas.append(b"data: [DONE]\n\n")
    return lineas


def _lineas_llamadas(paso: dict, modelo: str) -> list[bytes]:
    lineas = [_sse(_chunk(modelo, {"role": "assistant", "content": paso.get("texto") or ""}))]
    estilo = paso.get("estilo", "openai")
    for i, ll in enumerate(paso["llamadas"]):
        ident = ll.get("id") or f"call_{i}"
        args = json.dumps(ll.get("args", {}), ensure_ascii=False)
        if estilo == "gemini":
            # Gemini manda cada llamada entera, sin index y a veces con el mismo índice.
            frag = {
                "id": ident,
                "type": "function",
                "function": {"name": ll["nombre"], "arguments": args},
            }
            lineas.append(_sse(_chunk(modelo, {"tool_calls": [frag]})))
            continue
        n = max(1, int(paso.get("fragmentos", 3)))
        trozos = _trozos(args, n) or [""]
        lineas.append(
            _sse(
                _chunk(
                    modelo,
                    {
                        "tool_calls": [
                            {
                                "index": i,
                                "id": ident,
                                "type": "function",
                                "function": {"name": ll["nombre"], "arguments": ""},
                            }
                        ]
                    },
                )
            )
        )
        for t in trozos:
            lineas.append(
                _sse(_chunk(modelo, {"tool_calls": [{"index": i, "function": {"arguments": t}}]}))
            )
    lineas.append(_sse(_chunk(modelo, {}, paso.get("razon", "tool_calls"))))
    lineas.append(b"data: [DONE]\n\n")
    return lineas


def _cuerpo_error(paso: dict, clave: str) -> tuple[Any, str]:
    status = paso["status"]
    mensaje = paso.get("mensaje") or {
        401: "Incorrect API key provided.",
        403: "Forbidden.",
        404: "The model `x` does not exist or you do not have access to it.",
        429: "Rate limit reached. Please try again later.",
        500: "Internal server error.",
        503: "Service temporarily unavailable.",
    }.get(status, "Error simulado.")
    if paso.get("eco_clave"):
        mensaje += f" (clave recibida: {clave})"
    formato = paso.get("formato", "openai")
    if "cuerpo" in paso:
        return paso["cuerpo"], "json"
    if formato == "lista":  # Gemini manda una lista con un objeto error
        return [{"error": {"code": status, "message": mensaje, "status": "ERROR"}}], "json"
    if formato == "cloudflare":
        return {"success": False, "errors": [{"code": 1000, "message": mensaje}]}, "json"
    if formato == "texto":
        return mensaje, "texto"
    return {"error": {"message": mensaje, "type": "error", "code": status}}, "json"


async def _esperar(request: Request, segundos: float) -> bool:
    """Duerme mirando si el cliente se fue. Devuelve False si se desconectó."""
    fin = time.monotonic() + segundos
    while time.monotonic() < fin:
        if await request.is_disconnected():
            with ESTADO.cerrojo:
                ESTADO.desconexiones += 1
            return False
        await asyncio.sleep(min(0.05, max(0.0, fin - time.monotonic())))
    return True


async def _chat(request: Request) -> Response:
    prov = request.path_params.get("prov", "cloudflare")
    try:
        cuerpo = await request.json()
    except ValueError:
        return JSONResponse({"error": {"message": "JSON inválido"}}, status_code=400)
    clave = request.headers.get("authorization", "").removeprefix("Bearer ")
    with ESTADO.cerrojo:
        ESTADO.registro.append(
            {
                "proveedor": prov,
                "ruta": request.url.path,
                "cabeceras": {k.lower(): v for k, v in request.headers.items()},
                "cuerpo": cuerpo,
                "t": time.time(),
            }
        )
    paso = ESTADO.siguiente(prov)
    modelo = cuerpo.get("model", "modelo-falso")
    if paso.get("demora_s") and not await _esperar(request, float(paso["demora_s"])):
        return Response(status_code=499)
    tipo = paso["tipo"]
    if tipo == "http":
        datos, forma = _cuerpo_error(paso, clave)
        cab = (
            {"retry-after": str(paso["retry_after"])} if paso.get("retry_after") is not None else {}
        )
        if forma == "texto":
            return Response(datos, status_code=paso["status"], headers=cab, media_type="text/plain")
        return JSONResponse(datos, status_code=paso["status"], headers=cab)
    if tipo == "json":
        mensaje: dict = {"role": "assistant", "content": paso.get("texto", "")}
        return JSONResponse(
            {
                "id": "chatcmpl-falso",
                "object": "chat.completion",
                "model": modelo,
                "choices": [{"index": 0, "message": mensaje, "finish_reason": "stop"}],
                "usage": _usage(paso),
            }
        )
    pidio_uso = bool((cuerpo.get("stream_options") or {}).get("include_usage"))
    if tipo == "ok":
        lineas = _lineas_ok(paso, prov, modelo, pidio_uso)
    elif tipo == "llamadas":
        lineas = _lineas_llamadas(paso, modelo)
    elif tipo == "error_en_stream":
        lineas = [_sse(_chunk(modelo, {"role": "assistant", "content": paso.get("texto", "")}))]
        lineas.append(_sse({"error": {"code": paso["codigo"], "message": paso["mensaje"]}}))
    elif tipo == "basura":
        lineas = [b"data: esto no es json\n\n", b"<html>captive portal</html>\n"] * 4
    elif tipo == "vacio":
        lineas = []
    else:
        return JSONResponse({"error": {"message": f"paso desconocido: {tipo}"}}, status_code=500)

    corte_en = paso.get("corte_despues_de")
    cuelga_en = paso.get("colgado_despues_de")
    pausa = float(paso.get("demora_chunk_s", 0))

    async def generador():
        with ESTADO.cerrojo:
            ESTADO.abiertas += 1
        try:
            for i, linea in enumerate(lineas):
                if corte_en is not None and i >= corte_en:
                    raise RuntimeError("corte simulado")
                if cuelga_en is not None and i >= cuelga_en:
                    while await _esperar(request, 1.0):
                        pass
                    return
                if paso.get("sse_extra"):
                    linea = b": keepalive\n\nevent: message\nid: " + str(i).encode() + b"\n" + linea
                if paso.get("crlf"):
                    linea = linea.replace(b"\n", b"\r\n")
                paso_bytes = paso.get("bytes_de")
                if paso_bytes:
                    # Parte los bytes para que un carácter UTF-8 llegue cortado entre dos lecturas.
                    for j in range(0, len(linea), paso_bytes):
                        yield linea[j : j + paso_bytes]
                        await asyncio.sleep(0)
                else:
                    yield linea
                if pausa and not await _esperar(request, pausa):
                    return
                await asyncio.sleep(0)
        except asyncio.CancelledError:
            with ESTADO.cerrojo:
                ESTADO.desconexiones += 1
            raise
        finally:
            with ESTADO.cerrojo:
                ESTADO.abiertas -= 1

    return StreamingResponse(generador(), media_type="text/event-stream")


async def _modelos(request: Request) -> Response:
    prov = request.path_params["prov"]
    with ESTADO.cerrojo:
        ESTADO.registro.append(
            {
                "proveedor": prov,
                "ruta": request.url.path,
                "cabeceras": {k.lower(): v for k, v in request.headers.items()},
                "cuerpo": None,
                "t": time.time(),
            }
        )
    config = ESTADO.modelos.get(prov)
    if isinstance(config, int):
        return JSONResponse({"error": {"message": "no hay lista"}}, status_code=config)
    if config is None:
        config = [f"modelo-{prov}-1", f"modelo-{prov}-2"]
    return JSONResponse({"object": "list", "data": [{"id": m, "object": "model"} for m in config]})


async def _programar(request: Request) -> Response:
    d = await request.json()
    FALSO_ACTUAL.programar(d["proveedor"], *d.get("pasos", []), defecto=d.get("defecto"))
    return JSONResponse({"ok": True})


async def _reset(request: Request) -> Response:
    ESTADO.reiniciar()
    return JSONResponse({"ok": True})


async def _peticiones(request: Request) -> Response:
    return JSONResponse(ESTADO.registro)


APP = Starlette(
    routes=[
        Route("/__falso__/programar", _programar, methods=["POST"]),
        Route("/__falso__/reset", _reset, methods=["POST"]),
        Route("/__falso__/peticiones", _peticiones, methods=["GET"]),
        Route("/{prov}/v1/chat/completions", _chat, methods=["POST"]),
        Route(
            "/cloudflare/client/v4/accounts/{cuenta}/ai/v1/chat/completions",
            _chat,
            methods=["POST"],
        ),
        Route("/{prov}/v1/models", _modelos, methods=["GET"]),
    ]
)


class ProveedorFalso:
    """El servidor en un hilo, con puerto efímero en 127.0.0.1."""

    def __init__(self) -> None:
        self._servidor: uvicorn.Server | None = None
        self._hilo: threading.Thread | None = None
        self._socket: socket.socket | None = None
        self.url = ""
        self._monkeypatch: Any = None

    def iniciar(self) -> ProveedorFalso:
        global FALSO_ACTUAL
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        sock.listen(64)
        self._socket = sock
        self.url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        cfg = uvicorn.Config(APP, log_level="critical", lifespan="off", access_log=False)
        self._servidor = uvicorn.Server(cfg)
        self._hilo = threading.Thread(
            target=self._servidor.run,
            kwargs={"sockets": [sock]},
            daemon=True,
            name="proveedor-falso",
        )
        self._hilo.start()
        limite = time.monotonic() + 10
        while not self._servidor.started:
            if time.monotonic() > limite:
                raise RuntimeError("El proveedor falso no arrancó en 10 s.")
            time.sleep(0.01)
        FALSO_ACTUAL = self
        return self

    def detener(self) -> None:
        if self._servidor:
            self._servidor.should_exit = True
            self._servidor.force_exit = True
        if self._hilo:
            self._hilo.join(timeout=5)
        if self._socket:
            self._socket.close()

    # --- API para los tests ---
    def base(self, proveedor: str) -> str:
        return f"{self.url}/{proveedor}/v1"

    @property
    def url_muerta(self) -> str:
        """Una dirección en 127.0.0.1 donde no escucha nadie (conexión rechazada)."""
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.bind(("127.0.0.1", 0))
        puerto = s.getsockname()[1]
        s.close()
        return f"http://127.0.0.1:{puerto}/v1"

    def programar(self, proveedor: str, *pasos: dict, defecto: dict | None = None) -> None:
        with ESTADO.cerrojo:
            cola = ESTADO.colas.setdefault(proveedor, [])
            for p in pasos:
                cola.append([p, p.get("veces", 1)])
            if defecto is not None:
                ESTADO.defectos[proveedor] = defecto

    def modelos(self, proveedor: str, lista: list[str] | int) -> None:
        """Lista que devuelve GET /models, o un status HTTP de error."""
        with ESTADO.cerrojo:
            ESTADO.modelos[proveedor] = lista

    def peticiones(self, proveedor: str | None = None) -> list[dict]:
        with ESTADO.cerrojo:
            return [r for r in ESTADO.registro if proveedor in (None, r["proveedor"])]

    def reiniciar(self) -> None:
        ESTADO.reiniciar()

    def caer(self, proveedor: str) -> None:
        """Hace que el proveedor apunte a un puerto cerrado (la conexión se rechaza)."""
        self._monkeypatch.setenv(f"PLANB_BASE_{proveedor.upper()}", self.url_muerta)

    @property
    def desconexiones(self) -> int:
        return ESTADO.desconexiones

    @property
    def abiertas(self) -> int:
        return ESTADO.abiertas


FALSO_ACTUAL: ProveedorFalso | None = None
