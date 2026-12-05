"""Línea de comandos de Plan B: `python -m planb` inicia el servidor y abre el navegador."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import logging.handlers
import os
import socket
import sys
import threading
import urllib.error
import urllib.request
import webbrowser

from . import __version__, config, seguridad
from .config import ErrorTresPartes

AYUDA = """\
Plan B {version}: tu respaldo local con IAs gratuitas y abiertas.

  python -m planb                       inicia el servidor y abre el navegador
  python -m planb --no-abrir            inicia el servidor sin abrir el navegador
  python -m planb abrir [--enlace]      abre Plan B si ya está corriendo
  python -m planb detener               cierra el servidor que está corriendo
  python -m planb importar-claves RUTA  copia solo las claves conocidas de un archivo .env
  python -m planb agregar-ia --id x --nombre "X" --url https://... --modelo m [--clave-stdin]
                                        agrega tu propia IA compatible con OpenAI (la clave por stdin)
  python -m planb quitar-ia ID          quita una IA propia y su clave
  python -m planb salud [proveedor...]  prueba los proveedores con claves y muestra el resultado
  python -m planb reindexar [ID] [--completo]  rehace el índice de búsqueda
  python -m planb medir [opciones]      mide velocidad y capacidades de los modelos (gasta cupo gratis)
  python -m planb version               muestra la versión

El servidor escucha solo en 127.0.0.1, puerto {puerto}."""


# ---------------------------------------------------------------- salida


def _decir(texto: str = "") -> None:
    # Con pythonw no hay consola: stdout es None y un print rompería el arranque.
    if sys.stdout is None:
        return
    with contextlib.suppress(OSError, ValueError):
        print(texto)


def _decir_error(que: str, por_que: str, como: str) -> None:
    for linea in (que, f"Por qué: {por_que}", f"Cómo se arregla: {como}"):
        if sys.stderr is not None:
            with contextlib.suppress(OSError, ValueError):
                print(linea, file=sys.stderr)


def _preparar_consola() -> None:
    # Las consolas heredadas de Windows no codifican todo el español: mejor un «?» que una traza.
    for flujo in (sys.stdout, sys.stderr):
        if flujo is not None and hasattr(flujo, "reconfigure"):
            with contextlib.suppress(Exception):
                flujo.reconfigure(errors="replace")


class _FiltroSecretos(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = seguridad.redactar(record.getMessage())
        record.args = ()
        return True


def _configurar_registro(*, servidor: bool) -> None:
    raiz = logging.getLogger()
    raiz.setLevel(logging.INFO)
    for h in list(raiz.handlers):
        raiz.removeHandler(h)
    formato = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    handlers: list[logging.Handler] = []
    if servidor:
        with contextlib.suppress(OSError):
            carpeta = config.home()
            carpeta.mkdir(parents=True, exist_ok=True)
            archivo = logging.handlers.RotatingFileHandler(
                carpeta / "planb.log", maxBytes=512_000, backupCount=2, encoding="utf-8"
            )
            handlers.append(archivo)
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler(sys.stderr))
    for h in handlers:
        h.setFormatter(formato)
        h.addFilter(_FiltroSecretos())
        raiz.addHandler(h)
    for ruidoso in ("httpx", "httpcore", "asyncio"):
        logging.getLogger(ruidoso).setLevel(logging.WARNING)


# ---------------------------------------------------------------- red


def _enlazar(puerto: int) -> socket.socket:
    """Reserva 127.0.0.1:puerto. Falla con OSError si otro programa ya lo usa."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == "nt":
            # En Windows SO_REUSEADDR deja que otro programa robe el puerto; esto lo cierra
            # (verificar en Windows).
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", puerto))
        sock.listen(64)
    except OSError:
        sock.close()
        raise
    return sock


def _abrir_url(url: str, *, metodo: str = "GET", datos: bytes | None = None, cabeceras=None):
    # Sin proxy: una variable HTTP_PROXY no debe desviar una llamada a la propia máquina.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, data=datos, method=metodo, headers=cabeceras or {})
    return opener.open(req, timeout=3)


def hay_planb(puerto: int) -> bool:
    """True si en ese puerto responde una instancia de Plan B (el manifest dice «Plan B»)."""
    try:
        with _abrir_url(f"http://127.0.0.1:{puerto}/manifest.webmanifest") as r:
            return json.loads(r.read(20_000)).get("name") == "Plan B"
    except (OSError, ValueError, urllib.error.URLError, AttributeError):
        return False


def _error_puerto(puerto: int) -> int:
    _decir_error(
        f"El puerto {puerto} está ocupado por otro programa.",
        "Plan B usa siempre el mismo puerto para que la app instalada siga funcionando, "
        "y ese puerto ya lo tiene algo que no es Plan B.",
        "Cierra el programa que lo usa (en PowerShell: `Get-NetTCPConnection -LocalPort "
        f"{puerto}`) y abre Plan B otra vez.",
    )
    return 1


def _abrir_navegador(puerto: int, *, mostrar_enlace: bool = False) -> bool:
    auth = seguridad.crear_auth(config.home(), puerto)
    enlace = auth.enlace_de_entrada()
    if mostrar_enlace:
        _decir(enlace)
    try:
        return bool(webbrowser.open(enlace))
    except Exception:
        return False


# ---------------------------------------------------------------- comandos


def _servir(*, abrir: bool) -> int:
    import uvicorn

    from . import servidor

    puerto = servidor.puerto_configurado()
    _configurar_registro(servidor=True)
    try:
        sock = _enlazar(puerto)
    except OSError:
        if hay_planb(puerto):
            _decir("Plan B ya está corriendo.")
            if abrir and not _abrir_navegador(puerto):
                _decir(f"No pude abrir el navegador. Abre http://127.0.0.1:{puerto} a mano.")
            return 0
        return _error_puerto(puerto)

    app = servidor.crear_app(puerto=puerto)
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            log_config=None,
            log_level="warning",
            access_log=False,
            server_header=False,
            proxy_headers=False,
            ws="none",
            http="h11",
            timeout_graceful_shutdown=5,
            timeout_keep_alive=5,
        )
    )
    app.state.planb.apagar = lambda: setattr(server, "should_exit", True)

    def abrir_cuando_este_listo() -> None:
        for _ in range(200):
            if server.started:
                break
            if server.should_exit:
                return
            threading.Event().wait(0.05)
        if abrir and not _abrir_navegador(puerto):
            logging.getLogger("planb").warning("No se pudo abrir el navegador.")

    threading.Thread(target=abrir_cuando_este_listo, daemon=True).start()
    _decir(f"Plan B corre en http://127.0.0.1:{puerto}. Ciérralo con Ctrl+C.")

    async def principal() -> None:
        tarea = asyncio.create_task(server.serve(sockets=[sock]))
        cerrado = False
        while not tarea.done():
            # Ctrl+C también debe soltar las aprobaciones pendientes antes de esperar a las conexiones.
            if server.should_exit and not cerrado:
                app.state.planb.cerrar()
                cerrado = True
            await asyncio.wait({tarea}, timeout=0.2)
        await tarea

    try:
        asyncio.run(principal())
    finally:
        sock.close()
    return 0


def _abrir(argv: list[str]) -> int:
    from . import servidor

    puerto = servidor.puerto_configurado()
    if not hay_planb(puerto):
        _decir_error(
            "Plan B no está corriendo.",
            f"No responde nada en 127.0.0.1:{puerto}.",
            "Inícialo con `python -m planb` o con el acceso directo «Plan B».",
        )
        return 1
    if not _abrir_navegador(puerto, mostrar_enlace="--enlace" in argv):
        _decir_error(
            "No pude abrir el navegador.",
            "El sistema no tiene un navegador predeterminado configurado.",
            "Ejecuta `python -m planb abrir --enlace` y pega el enlace en Edge o Chrome.",
        )
        return 1
    return 0


def _detener() -> int:
    from . import servidor

    puerto = servidor.puerto_configurado()
    if not hay_planb(puerto):
        _decir("Plan B no estaba corriendo.")
        return 0
    auth = seguridad.crear_auth(config.home(), puerto)
    cookie = auth.valor_cookie()
    cabeceras = {
        "Cookie": f"{seguridad.NOMBRE_COOKIE}={cookie}",
        seguridad.CABECERA_CSRF: auth.csrf_para(cookie),
        "Origin": f"http://127.0.0.1:{puerto}",
        "Content-Type": "application/json",
    }
    try:
        with _abrir_url(
            f"http://127.0.0.1:{puerto}/api/apagar", metodo="POST", datos=b"{}", cabeceras=cabeceras
        ):
            pass
    except (OSError, urllib.error.URLError):
        _decir_error(
            "Plan B no aceptó la orden de cerrarse.",
            "El servidor respondió con un error o ya se estaba cerrando.",
            "Si sigue abierto, ciérralo desde el Administrador de tareas (proceso pythonw.exe).",
        )
        return 1
    _decir("Plan B se está cerrando.")
    return 0


def _importar_claves(argv: list[str]) -> int:
    if len(argv) != 1:
        _decir_error(
            "Falta la ruta del archivo .env.",
            "El comando necesita saber de dónde copiar las claves.",
            "Ejemplo: python -m planb importar-claves C:\\ruta\\al\\.env",
        )
        return 1
    r = config.importar_claves(argv[0])
    if r["importadas"]:
        _decir("Importadas (solo nombres, nunca valores): " + ", ".join(r["importadas"]))
    else:
        _decir("No había ninguna clave conocida en ese archivo.")
    if r["invalidas"]:
        _decir(
            "No se copiaron por tener caracteres que una clave no lleva: "
            + ", ".join(r["invalidas"])
        )
    _decir(f"Se ignoraron {r['ignoradas']} variables que Plan B no usa.")
    _decir("Guardadas en la carpeta de datos de Plan B.")
    return 0


_OPCIONES_IA = {
    "--id": "id",
    "--nombre": "nombre",
    "--url": "base",
    "--modelo": "modelo",
    "--nota": "nota",
    "--tools": "tools",
}


def _leer_opciones_ia(argv: list[str]) -> tuple[dict[str, str], set[str]]:
    """Separa `--opcion valor` y `--opcion=valor` de las marcas sueltas. Nunca acepta la clave."""
    valores: dict[str, str] = {}
    marcas: set[str] = set()
    i = 0
    while i < len(argv):
        a = argv[i]
        nombre, igual, valor = a.partition("=")
        if nombre in ("--clave", "--key", "--api-key", "--token"):
            raise ErrorConfigCli(
                "La clave no se acepta como argumento.",
                "Quedaría en el historial de la terminal y en la lista de procesos.",
                "Usa --clave-stdin y escríbela o canalízala por la entrada estándar.",
            )
        if nombre in ("--clave-stdin", "--local", "--sin-clave"):
            if igual:
                raise ErrorConfigCli(
                    f"{nombre} no lleva valor.", "Es una marca.", f"Escribe solo {nombre}."
                )
            marcas.add(nombre)
        elif nombre in _OPCIONES_IA:
            if not igual:
                i += 1
                if i >= len(argv):
                    raise ErrorConfigCli(
                        f"Falta el valor de {nombre}.",
                        "La opción lo necesita.",
                        f"Escribe {nombre} VALOR.",
                    )
                valor = argv[i]
            valores[_OPCIONES_IA[nombre]] = valor
        else:
            raise ErrorConfigCli(
                f"No conozco «{a[:40]}».",
                "No es una opción de agregar-ia.",
                "Opciones: --id --nombre --url --modelo [--nota] [--tools si|no] "
                "[--local] [--sin-clave] [--clave-stdin].",
            )
        i += 1
    return valores, marcas


class ErrorConfigCli(config.ErrorConfig):
    """Error de uso de la línea de comandos, en tres partes."""


def _agregar_ia(argv: list[str]) -> int:
    from . import propios

    valores, marcas = _leer_opciones_ia(argv)
    faltan = [
        o
        for o, c in (("--id", "id"), ("--url", "base"), ("--modelo", "modelo"))
        if c not in valores
    ]
    if faltan:
        raise ErrorConfigCli(
            "Faltan datos para agregar la IA.",
            "Hacen falta " + ", ".join(faltan) + ".",
            'Ejemplo: python -m planb agregar-ia --id deepseek --nombre "DeepSeek" '
            "--url https://api.deepseek.com --modelo NOMBRE_DEL_MODELO --clave-stdin",
        )
    tools = valores.pop("tools", None)
    datos: dict = {
        **valores,
        "local": "--local" in marcas,
        "sin_clave": "--sin-clave" in marcas,
        "tools": {"si": True, "no": False, None: None}.get(tools, "?"),
    }
    datos.setdefault("nombre", valores["id"])
    if datos["tools"] == "?":
        raise ErrorConfigCli(
            "--tools no se entiende.", "Solo vale si o no.", "Escribe --tools si o --tools no."
        )
    clave = None
    if "--clave-stdin" in marcas:
        if "--sin-clave" in marcas:
            raise ErrorConfigCli(
                "--clave-stdin y --sin-clave se contradicen.",
                "Una IA sin clave no la guarda.",
                "Quita una.",
            )
        import getpass

        if sys.stdin is not None and sys.stdin.isatty():
            clave = getpass.getpass("Clave de la IA (no se muestra): ")
        else:
            clave = (sys.stdin.readline() if sys.stdin is not None else "").strip()
        if not clave.strip():
            raise ErrorConfigCli(
                "No llegó ninguna clave por la entrada estándar.",
                "Se pidió --clave-stdin pero la entrada estaba vacía.",
                "Canaliza la clave (por ejemplo desde un archivo) o escríbela cuando se pida.",
            )
    propios.cargar()
    ficha = propios.agregar(datos, clave)
    _decir(f"IA «{ficha['nombre']}» guardada ({ficha['id']}, {ficha['base']}).")
    if ficha["sin_clave"]:
        _decir("No usa clave.")
    elif clave:
        _decir("Clave guardada en la carpeta de datos de Plan B (nunca se muestra).")
    else:
        _decir(
            f"Falta la clave: pégala en Ajustes > Claves, o repite con --clave-stdin. "
            f"Se guarda en la variable {ficha['variable']}."
        )
    _decir("Si Plan B ya está abierto, recarga la página; verás la IA en Ajustes > Claves.")
    return 0


def _quitar_ia(argv: list[str]) -> int:
    from . import propios

    if len(argv) != 1:
        raise ErrorConfigCli(
            "Falta el identificador de la IA.",
            "El comando necesita saber cuál quitar.",
            "Ejemplo: python -m planb quitar-ia deepseek",
        )
    propios.cargar()
    propios.quitar(argv[0])
    _decir(f"IA «{argv[0][:40]}» quitada, con su clave.")
    return 0


def _salud(argv: list[str]) -> int:
    from . import propios, proveedores

    propios.cargar()

    ids = argv or [p for p in config.PROVEEDORES if config.configurada(p)]
    for i in ids:
        if i not in config.PROVEEDORES:
            _decir_error(
                f"Plan B no conoce el proveedor «{i[:40]}».",
                "Solo existen: " + ", ".join(config.PROVEEDORES) + ".",
                "Escribe uno de esos nombres.",
            )
            return 1
    if not ids:
        _decir("No hay ningún proveedor con clave. Pega una en Ajustes o con importar-claves.")
        return 1

    async def probar() -> list[dict]:
        return list(await asyncio.gather(*(proveedores.probar(i) for i in ids)))

    fallos = 0
    for r in asyncio.run(probar()):
        estado = "bien " if r["ok"] else "falló"
        fallos += not r["ok"]
        detalle = "" if r["ok"] else " - " + str(r["detalle"])[:160]
        _decir(f"{r['provider']:<11} {estado} {r['segundos']:>6.1f} s{detalle}")
    return 1 if fallos == len(ids) else 0


def _reindexar(argv: list[str]) -> int:
    from . import indice

    completo = "--completo" in argv
    ids = [a for a in argv if not a.startswith("--")]
    resultados = (
        {i: indice.reindexar(i, completo=completo) for i in ids}
        if ids
        else indice.reindexar_todos(completo=completo)
    )
    for pid, r in resultados.items():
        _decir(
            f"{pid}: {r['archivos']} archivos, {r['actualizados']} actualizados, "
            f"{r['borrados']} borrados, {r['segundos']} s"
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    _preparar_consola()
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        if args and args[0] in ("-h", "--help", "--ayuda", "ayuda"):
            from . import servidor

            _decir(AYUDA.format(version=__version__, puerto=servidor.puerto_configurado()))
            return 0
        if not args or args[0] in ("servir", "--no-abrir"):
            resto = args[1:] if args and args[0] == "servir" else args
            return _servir(abrir="--no-abrir" not in resto and not os.environ.get("PLANB_NO_ABRIR"))
        orden, resto = args[0], args[1:]
        if orden == "version":
            _decir(f"Plan B {__version__}")
            return 0
        if orden == "abrir":
            return _abrir(resto)
        if orden == "detener":
            return _detener()
        if orden == "importar-claves":
            return _importar_claves(resto)
        if orden == "agregar-ia":
            return _agregar_ia(resto)
        if orden == "quitar-ia":
            return _quitar_ia(resto)
        if orden == "salud":
            return _salud(resto)
        if orden == "reindexar":
            return _reindexar(resto)
        if orden == "medir":
            from . import catalogo

            return catalogo.cli_medir(resto)
    except ErrorTresPartes as e:
        _decir_error(e.que, e.por_que, e.como)
        return 1
    except Exception as e:
        if hasattr(e, "como_dict"):
            d = e.como_dict()
            _decir_error(d["que"], d["por_que"], d["como"])
            return 1
        logging.getLogger("planb").exception("Falló el comando %s.", args[0] if args else "servir")
        _decir_error(
            "Plan B se detuvo por un error inesperado.",
            f"Python informó {type(e).__name__}.",
            "Mira el final de planb.log en la carpeta de datos de Plan B y vuelve a abrirlo.",
        )
        return 1
    _decir_error(
        f"No conozco el comando «{args[0][:40]}».",
        "No es uno de los comandos de Plan B.",
        "Ejecuta `python -m planb ayuda` para ver la lista.",
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
