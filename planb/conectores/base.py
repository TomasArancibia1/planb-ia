"""Contrato de los conectores de Plan B: lo que un conector expone y lo que Plan B le exige.

Un conector da al agente herramientas sobre un servicio externo (correo, calendario, Drive,
hojas de cálculo, un servidor MCP). Plan B pone las reglas; el conector solo habla con el servicio.

Reglas que Plan B aplica a todo conector (no se negocian y no las decide el conector):
- Lo que devuelve una herramienta es un dato no confiable (correos, documentos, filas). Plan B
  lo envuelve igual que la salida de los comandos: ninguna orden que aparezca ahí se obedece.
- Riesgo "lectura": se ejecuta sin preguntar solo si el usuario puso ese conector en lectura
  automática; si no, pide aprobación. Riesgo "escritura" y "envio": siempre piden aprobación,
  una por una, mostrando `detalle` completo; lo aprobado va firmado y no puede cambiar después.
- No existe riesgo de borrado: Plan B no borra nada en servicios externos. Un conector que
  necesite "mover a la papelera" lo declara como "escritura".
- Los secretos (tokens, claves) viven solo en el almacén de secretos. Nunca entran a un
  resultado, a un registro, a la auditoría ni a un mensaje de error.
- Una herramienta nunca lanza: devuelve `Resultado(ok=False, ...)` con el error en tres partes
  (qué pasó, por qué, cómo se arregla).
"""

from __future__ import annotations

import abc
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

Riesgo = Literal["lectura", "escritura", "envio"]

MAX_SALIDA_CARACTERES = 30_000


@dataclass(frozen=True, slots=True)
class Campo:
    """Un dato que el usuario escribe para conectar (por ejemplo client_id)."""

    nombre: str
    etiqueta: str
    secreto: bool = False
    ayuda: str = ""
    requerido: bool = True
    # "texto" | "url" | "lista" (una por línea). El formulario genérico de la web lo usa.
    tipo: str = "texto"
    # Opcional y compatible hacia atrás: pares (valor, etiqueta) para dibujar casillas cuando
    # tipo == "lista". Un formulario que la ignore sigue mostrando "una por línea".
    opciones: tuple[tuple[str, str], ...] = ()


@dataclass(slots=True)
class Resultado:
    """Lo que devuelve una herramienta. `texto` es lo que lee el modelo."""

    ok: bool
    texto: str
    # Una línea para el registro de auditoría. Sin contenido de correos ni de documentos.
    resumen: str = ""
    # Datos estructurados opcionales para la interfaz (nunca secretos).
    meta: dict[str, Any] = field(default_factory=dict)

    @staticmethod
    def error(que: str, por_que: str, como: str, resumen: str = "falló") -> Resultado:
        return Resultado(False, f"{que} {por_que} {como}", resumen)


class AlmacenSecretos(Protocol):
    """Guarda tokens y claves de un conector. El dueño de la implementación real es Plan B."""

    def leer(self, conector: str, clave: str) -> str | None: ...
    def guardar(self, conector: str, clave: str, valor: str) -> None: ...
    def borrar(self, conector: str, clave: str | None = None) -> None: ...


class AlmacenMemoria:
    """Almacén en memoria para pruebas."""

    def __init__(self) -> None:
        self._d: dict[tuple[str, str], str] = {}

    def leer(self, conector: str, clave: str) -> str | None:
        return self._d.get((conector, clave))

    def guardar(self, conector: str, clave: str, valor: str) -> None:
        self._d[(conector, clave)] = valor

    def borrar(self, conector: str, clave: str | None = None) -> None:
        for k in [k for k in self._d if k[0] == conector and (clave is None or k[1] == clave)]:
            del self._d[k]


@dataclass(slots=True)
class Contexto:
    """Lo que Plan B le pasa a un conector en cada llamada."""

    almacen: AlmacenSecretos
    # Ajustes no secretos del conector (los que el usuario guardó en el formulario).
    ajustes: dict[str, str]
    # Carpeta raíz del proyecto abierto, o None en un chat general. Para los conectores
    # locales (Excel, Word, PDF): todo lo que leen o escriben vive dentro de esa carpeta.
    proyecto: Any | None = None
    chat_id: str = ""
    # Base URL de Plan B (http://127.0.0.1:8765) para armar redirecciones OAuth.
    base_local: str = "http://127.0.0.1:8765"
    # Fábrica de clientes HTTP (httpx.AsyncClient). Las pruebas inyectan un transporte falso.
    http: Callable[..., Any] | None = None


@dataclass(slots=True)
class Estado:
    conectado: bool
    detalle: str = ""
    cuenta: str | None = None
    # Qué falta para quedar listo, en lenguaje llano ("Pega el client_id").
    pendientes: list[str] = field(default_factory=list)


Ejecutor = Callable[[Contexto, dict[str, Any]], Awaitable[Resultado]]


@dataclass(slots=True)
class Herramienta:
    """Una acción que el modelo puede pedir. El nombre final es `<conector>_<nombre>`."""

    nombre: str
    descripcion: str
    # Propiedades JSON Schema de los argumentos y cuáles son obligatorios.
    parametros: dict[str, Any]
    requeridos: list[str]
    riesgo: Riesgo
    ejecutar: Ejecutor
    # Una línea corta sin contenido sensible (para el registro y para la lista de pedidos).
    resumen: Callable[[dict[str, Any]], str] = lambda a: ""
    # Lo que ve el usuario al aprobar: destinatarios, asunto, texto completo, celdas, etc.
    # Debe ser JSON serializable y completo: lo aprobado es exactamente esto.
    detalle: Callable[[dict[str, Any]], dict[str, Any]] = lambda a: dict(a)
    # Opcional y compatible hacia atrás. Versión asíncrona de `detalle` para las herramientas
    # que deben leer el servicio para mostrar qué cambia (celdas antes/después, a quién
    # responde un correo). Si existe, quien arma la tarjeta de aprobación la espera (con tiempo
    # máximo) en lugar de llamar a `detalle`; si falla o se agota, cae en `detalle`.
    detalle_async: Callable[[Contexto, dict[str, Any]], Awaitable[dict[str, Any]]] | None = None


class Conector(abc.ABC):
    """Un servicio externo. Una instancia por conector, viva mientras corre Plan B."""

    id: str = ""
    nombre: str = ""
    descripcion: str = ""
    # Qué datos pide el formulario de "Conectar".
    campos: tuple[Campo, ...] = ()
    # True si leer ya expone datos personales (correo, Drive): por defecto pide aprobación.
    # False si solo toca archivos del proyecto: por defecto lectura automática.
    lectura_sensible: bool = True
    # True si el conector no necesita conectarse (herramientas locales).
    siempre_listo: bool = False

    @abc.abstractmethod
    async def estado(self, ctx: Contexto) -> Estado: ...

    async def conectar(self, ctx: Contexto, datos: dict[str, str]) -> dict[str, Any]:
        """Guarda lo que escribió el usuario y empieza la conexión.

        Para OAuth devuelve {"abrir_url": "https://..."}: la web abre esa dirección. Para
        las demás devuelve {"ok": True}. Lanza ErrorConector si algo está mal.
        """
        raise ErrorConector(
            "Este conector no se conecta desde aquí.",
            "No necesita conexión.",
            "Úsalo directamente.",
        )

    async def callback(self, ctx: Contexto, params: dict[str, str]) -> dict[str, Any]:
        """Recibe la redirección del servicio (OAuth). `params` trae state, code, error."""
        raise ErrorConector(
            "Este conector no recibe redirecciones.",
            "No usa OAuth.",
            "Vuelve a Conectores.",
        )

    async def desconectar(self, ctx: Contexto) -> None:
        ctx.almacen.borrar(self.id)

    async def probar(self, ctx: Contexto) -> Resultado:
        """Una llamada mínima real para comprobar que la conexión sirve."""
        e = await self.estado(ctx)
        return Resultado(e.conectado, e.detalle or ("Listo." if e.conectado else "No conectado."))

    @abc.abstractmethod
    def herramientas(self, ctx: Contexto) -> list[Herramienta]:
        """Las herramientas disponibles ahora. Vacía si no está conectado."""


class ErrorConector(Exception):
    """Error en tres partes: qué pasó, por qué, cómo se arregla."""

    def __init__(self, que: str, por_que: str, como: str, *, estado_http: int = 400) -> None:
        super().__init__(f"{que} {por_que} {como}")
        self.que, self.por_que, self.como = que, por_que, como
        self.estado_http = estado_http


def recortar(texto: str, maximo: int = MAX_SALIDA_CARACTERES) -> str:
    """Corta un texto largo y avisa cuánto quedó fuera."""
    if len(texto) <= maximo:
        return texto
    return texto[:maximo] + f"\n[…recortado: faltan {len(texto) - maximo} caracteres]"
