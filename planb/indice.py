"""Índice de búsqueda de Plan B: SQLite FTS5 en ``PLANB_HOME/indice.db``.

El índice es derivado. La fuente de verdad son los archivos del usuario y los
JSON de chats; borrar ``indice.db`` y reindexar reproduce los mismos resultados.
"""

from __future__ import annotations

import contextlib
import html
import re
import sqlite3
import threading
import time
import unicodedata
from pathlib import Path

from . import chats, proyectos
from .proyectos import ErrorAlmacen, Proyecto

ESQUEMA = 1
TROZO = 1500
SOLAPE = 200
# rowid de cada trozo = doc_id * MULT + n: borrar un documento es un rango de rowids (rápido),
# mientras que borrar por una columna UNINDEXED recorrería toda la tabla FTS.
MULT = 100_000
LOTE = 200
MAX_TOKENS_CONSULTA = 16

_MARCA_ABRE, _MARCA_CIERRA = "\x02", "\x03"
_DDL = (
    """CREATE TABLE IF NOT EXISTS docs(
        id INTEGER PRIMARY KEY,
        tipo TEXT NOT NULL,
        proyecto_id TEXT NOT NULL,
        clave TEXT NOT NULL,
        titulo TEXT NOT NULL,
        tamano INTEGER NOT NULL,
        mtime_ns INTEGER NOT NULL,
        estado TEXT NOT NULL DEFAULT 'ok',
        UNIQUE(tipo, proyecto_id, clave))""",
    "CREATE INDEX IF NOT EXISTS docs_proyecto ON docs(proyecto_id, tipo)",
    """CREATE VIRTUAL TABLE IF NOT EXISTS trozos USING fts5(
        texto, titulo, tokenize='unicode61 remove_diacritics 2')""",
)


# ---------------------------------------------------------------- base de datos


def _ruta_db() -> Path:
    return proyectos.planb_home() / "indice.db"


def _crear_esquema(con: sqlite3.Connection) -> None:
    con.execute("BEGIN IMMEDIATE")
    try:
        version = con.execute("PRAGMA user_version").fetchone()[0]
        if version != ESQUEMA:
            # Esquema distinto o base vacía: al ser derivada, se descarta y se reconstruye.
            con.execute("DROP TABLE IF EXISTS trozos")
            con.execute("DROP TABLE IF EXISTS docs")
            for sentencia in _DDL:
                con.execute(sentencia)
            con.execute(f"PRAGMA user_version = {ESQUEMA}")
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise


def _conectar() -> sqlite3.Connection:
    ruta = _ruta_db()
    ruta.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(ruta, timeout=30, isolation_level=None)
    try:
        con.execute("PRAGMA journal_mode = WAL")
        con.execute("PRAGMA synchronous = NORMAL")
        con.execute("PRAGMA busy_timeout = 30000")
        if con.execute("PRAGMA user_version").fetchone()[0] != ESQUEMA:
            _crear_esquema(con)
        con.execute("SELECT count(*) FROM docs").fetchone()
    except BaseException:
        con.close()
        raise
    return con


def _abrir() -> sqlite3.Connection:
    try:
        return _conectar()
    except sqlite3.OperationalError as e:
        if "fts5" in str(e).lower():
            raise ErrorAlmacen(
                "No puedo crear el índice de búsqueda.",
                "Esta instalación de Python trae SQLite sin la extensión FTS5.",
                "Instala Python 3.12 desde python.org o con uv; trae FTS5.",
            ) from e
        if "locked" in str(e).lower():
            raise ErrorAlmacen(
                "El índice está ocupado.",
                "Otra operación lo mantiene bloqueado.",
                "Espera unos segundos y reintenta.",
            ) from e
        raise
    except sqlite3.DatabaseError:
        # Archivo dañado: es derivado, se aparta y se rehace en vez de dejar la búsqueda muerta.
        ruta = _ruta_db()
        with contextlib.suppress(OSError):
            ruta.replace(ruta.with_name(f"indice.corrupto-{int(time.time())}.db"))
        for sufijo in ("-wal", "-shm"):
            with contextlib.suppress(OSError):
                ruta.with_name(ruta.name + sufijo).unlink()
        return _conectar()


# ---------------------------------------------------------------- texto


def _limpiar(texto: str) -> str:
    texto = texto.replace("\r\n", "\n").replace("\r", "\n")
    # Los separadores del fragmento resaltado no pueden venir en el contenido.
    return texto.replace("\x00", "").replace(_MARCA_ABRE, " ").replace(_MARCA_CIERRA, " ")


def _ventanas(parrafo: str) -> list[str]:
    salida, i, n = [], 0, len(parrafo)
    while i < n:
        fin = min(i + TROZO, n)
        if fin < n:
            corte = max(
                parrafo.rfind(" ", i + TROZO // 2, fin), parrafo.rfind("\n", i + TROZO // 2, fin)
            )
            if corte > i:
                fin = corte
        pedazo = parrafo[i:fin].strip()
        if pedazo:
            salida.append(pedazo)
        if fin >= n:
            break
        # El solape arranca en un límite de palabra para no dejar fragmentos de palabras en el índice.
        i = max(fin - SOLAPE, i + 1)
        corte = min(
            (j for j in (parrafo.find(" ", i, fin), parrafo.find("\n", i, fin)) if j != -1),
            default=-1,
        )
        if corte != -1:
            i = corte + 1
    return salida


def trocear(texto: str) -> list[str]:
    """Agrupa párrafos hasta ~1.500 caracteres; un párrafo mayor se parte en ventanas con solape."""
    trozos: list[str] = []
    grupo: list[str] = []
    largo = 0
    for parrafo in re.split(r"\n\s*\n", _limpiar(texto)):
        parrafo = parrafo.strip()
        if not parrafo:
            continue
        if len(parrafo) > TROZO:
            if grupo:
                trozos.append("\n\n".join(grupo))
                grupo, largo = [], 0
            trozos.extend(_ventanas(parrafo))
            continue
        if grupo and largo + len(parrafo) + 2 > TROZO:
            trozos.append("\n\n".join(grupo))
            grupo, largo = [], 0
        grupo.append(parrafo)
        largo += len(parrafo) + 2
    if grupo:
        trozos.append("\n\n".join(grupo))
    return trozos[: MULT - 1]


def _decodificar(datos: bytes) -> str:
    if datos.startswith((b"\xff\xfe", b"\xfe\xff")):
        return datos.decode("utf-16", errors="replace")
    try:
        return datos.decode("utf-8-sig")
    except UnicodeDecodeError:
        # Archivos de Windows antiguos: cp1252 nunca falla salvo cinco bytes sin asignar, que se reemplazan.
        return datos.decode("cp1252", errors="replace")


def _leer_texto(ruta: Path, raiz: Path) -> str | None:
    """Texto del archivo o None si es binario, creció sobre el límite o salió de la raíz."""
    if not proyectos._destino_permitido(raiz, ruta, False):
        return None
    try:
        with ruta.open("rb") as f:
            datos = f.read(proyectos.MAX_ARCHIVO_INDEXABLE + 1)
    except OSError:
        return None
    if len(datos) > proyectos.MAX_ARCHIVO_INDEXABLE or proyectos.es_binario(datos[:8192]):
        return None
    return _decodificar(datos)


# ---------------------------------------------------------------- escritura


def _borrar_doc(con: sqlite3.Connection, doc_id: int) -> None:
    con.execute(
        "DELETE FROM trozos WHERE rowid >= ? AND rowid < ?", (doc_id * MULT, (doc_id + 1) * MULT)
    )
    con.execute("DELETE FROM docs WHERE id = ?", (doc_id,))


def _guardar_doc(
    con: sqlite3.Connection,
    tipo: str,
    pid: str,
    clave: str,
    titulo: str,
    tam: int,
    mtime_ns: int,
    estado: str,
    trozos: list[str],
) -> None:
    fila = con.execute(
        "SELECT id FROM docs WHERE tipo=? AND proyecto_id=? AND clave=?", (tipo, pid, clave)
    ).fetchone()
    if fila:
        doc_id = fila[0]
        con.execute(
            "DELETE FROM trozos WHERE rowid >= ? AND rowid < ?",
            (doc_id * MULT, (doc_id + 1) * MULT),
        )
        con.execute(
            "UPDATE docs SET titulo=?, tamano=?, mtime_ns=?, estado=? WHERE id=?",
            (titulo, tam, mtime_ns, estado, doc_id),
        )
    else:
        doc_id = con.execute(
            "INSERT INTO docs(tipo, proyecto_id, clave, titulo, tamano, mtime_ns, estado) VALUES(?,?,?,?,?,?,?)",
            (tipo, pid, clave, titulo, tam, mtime_ns, estado),
        ).lastrowid
    con.executemany(
        "INSERT INTO trozos(rowid, texto, titulo) VALUES(?,?,?)",
        [(doc_id * MULT + n, t, titulo) for n, t in enumerate(trozos)],
    )


def _texto_chat(chat: dict) -> str:
    # Los mensajes de herramientas llevan salidas de comandos y lecturas de archivos: no se indexan.
    return "\n\n".join(
        m.get("contenido", "")
        for m in chat["mensajes"]
        if m.get("rol") in ("user", "assistant") and m.get("contenido")
    )


def _indexar_chat_ruta(con: sqlite3.Connection, p: Proyecto, ruta: Path) -> None:
    st = ruta.stat()
    chat = chats._leer(ruta)
    titulo = str(chat.get("titulo") or chats.TITULO_NUEVO)
    _guardar_doc(
        con,
        "chat",
        p.id,
        ruta.stem,
        titulo,
        st.st_size,
        st.st_mtime_ns,
        "ok",
        trocear(_texto_chat(chat)),
    )


def indexar_chat(chat_id: str) -> None:
    p, ruta = chats._ubicar(chat_id)
    con = _abrir()
    try:
        con.execute("BEGIN IMMEDIATE")
        try:
            _indexar_chat_ruta(con, p, ruta)
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise
    finally:
        con.close()


def olvidar_chat(chat_id: str) -> None:
    con = _abrir()
    try:
        con.execute("BEGIN IMMEDIATE")
        for (doc_id,) in con.execute(
            "SELECT id FROM docs WHERE tipo='chat' AND clave=?", (chat_id,)
        ).fetchall():
            _borrar_doc(con, doc_id)
        con.execute("COMMIT")
    finally:
        con.close()


def olvidar_proyecto(proyecto_id: str) -> None:
    con = _abrir()
    try:
        con.execute("BEGIN IMMEDIATE")
        _borrar_proyecto(con, proyecto_id)
        con.execute("COMMIT")
    finally:
        con.close()


def _borrar_proyecto(con: sqlite3.Connection, proyecto_id: str) -> int:
    ids = [
        r[0]
        for r in con.execute("SELECT id FROM docs WHERE proyecto_id=?", (proyecto_id,)).fetchall()
    ]
    for doc_id in ids:
        _borrar_doc(con, doc_id)
    return len(ids)


# Crear un proyecto lanza una indexación en segundo plano; si el usuario pulsa Reindexar a la vez,
# dos transacciones BEGIN IMMEDIATE chocaban («database is locked»). Se hacen una tras otra.
_CERROJO_INDEXAR = threading.Lock()


def reindexar(proyecto_id: str, *, completo: bool = False) -> dict:
    """Pone al día el índice de un proyecto (archivos y chats). Incremental por mtime y tamaño."""
    with _CERROJO_INDEXAR:
        return _reindexar(proyecto_id, completo=completo)


def _reindexar(proyecto_id: str, *, completo: bool = False) -> dict:
    t0 = time.perf_counter()
    p = proyectos.obtener_proyecto(proyecto_id)
    proyectos._exigir_disponible(p)
    raiz = p.raiz.resolve()
    con = _abrir()
    actualizados = borrados = 0
    try:
        con.execute("BEGIN IMMEDIATE")
        if completo:
            _borrar_proyecto(con, p.id)
        previos = {
            (t, c): (i, tam, m)
            for i, t, c, tam, m in con.execute(
                "SELECT id, tipo, clave, tamano, mtime_ns FROM docs WHERE proyecto_id=?", (p.id,)
            )
        }
        vistos: set[tuple[str, str]] = set()
        pendientes = 0

        def lote() -> None:
            nonlocal pendientes
            pendientes += 1
            if pendientes >= LOTE:
                con.execute("COMMIT")
                con.execute("BEGIN IMMEDIATE")
                pendientes = 0

        for ruta, st in proyectos.recorrer_indexables(p):
            rel = ruta.relative_to(raiz).as_posix() if ruta.is_relative_to(raiz) else None
            if rel is None:
                try:
                    rel = ruta.resolve().relative_to(raiz).as_posix()
                except ValueError:
                    continue
            clave = ("archivo", rel)
            vistos.add(clave)
            antes = previos.get(clave)
            if antes and antes[1] == st.st_size and antes[2] == st.st_mtime_ns:
                continue
            texto = _leer_texto(ruta, raiz)
            if texto is None:
                # Se anota como omitido para no releerlo en cada pasada, pero sin trozos ni resultados.
                _guardar_doc(
                    con, "archivo", p.id, rel, rel, st.st_size, st.st_mtime_ns, "omitido", []
                )
            else:
                _guardar_doc(
                    con, "archivo", p.id, rel, rel, st.st_size, st.st_mtime_ns, "ok", trocear(texto)
                )
                actualizados += 1
            lote()
        for ruta in chats.archivos_de(p):
            clave = ("chat", ruta.stem)
            vistos.add(clave)
            try:
                st = ruta.stat()
            except OSError:
                continue
            antes = previos.get(clave)
            if antes and antes[1] == st.st_size and antes[2] == st.st_mtime_ns:
                continue
            try:
                _indexar_chat_ruta(con, p, ruta)
            except (OSError, ErrorAlmacen):
                continue  # chat dañado: se conserva lo indexado antes
            actualizados += 1
            lote()
        for clave, (doc_id, _, _) in previos.items():
            if clave not in vistos:
                _borrar_doc(con, doc_id)
                borrados += 1
        archivos = con.execute(
            "SELECT count(*) FROM docs WHERE proyecto_id=? AND tipo='archivo' AND estado='ok'",
            (p.id,),
        ).fetchone()[0]
        con.execute("COMMIT")
    except BaseException:
        with contextlib.suppress(sqlite3.Error):
            con.execute("ROLLBACK")
        raise
    finally:
        con.close()
    return {
        "archivos": archivos,
        "actualizados": actualizados,
        "borrados": borrados,
        "segundos": round(time.perf_counter() - t0, 3),
    }


def reindexar_todos(*, completo: bool = False) -> dict[str, dict]:
    """Reindexa todos los proyectos disponibles (y «general»); útil tras borrar indice.db."""
    return {
        p.id: reindexar(p.id, completo=completo)
        for p in proyectos.listar_proyectos()
        if p.disponible
    }


# ---------------------------------------------------------------- búsqueda


def consulta_fts(q: str) -> str | None:
    """Convierte lo que escribe el usuario en una consulta FTS5 inofensiva.

    Solo sobreviven letras y números, cada uno entre comillas: así AND, OR, NOT, NEAR, paréntesis,
    comillas, ``-``, ``:``, ``^`` y ``*`` del usuario pierden todo significado. Solo el último término
    recibe prefijo, para que escribir «accio» ya encuentre «acción».
    """
    if not isinstance(q, str):
        return None
    tokens = re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", q))[:MAX_TOKENS_CONSULTA]
    if not tokens:
        return None
    partes = [f'"{t}"' for t in tokens]
    if len(tokens[-1]) >= 2:
        partes[-1] += "*"
    return " ".join(partes)


def _fragmento(crudo: str) -> str:
    # Primero se escapa el texto del archivo y solo después se insertan las marcas propias.
    seguro = html.escape(" ".join(crudo.split()), quote=True)
    return seguro.replace(_MARCA_ABRE, "<mark>").replace(_MARCA_CIERRA, "</mark>")


def buscar(q: str, *, proyecto_id: str | None = None, limite: int = 20) -> list[dict]:
    match = consulta_fts(q)
    if match is None:
        return []
    limite = max(1, min(int(limite), 100))
    if not _ruta_db().exists():
        return []
    ocultos = proyectos.ids_no_disponibles()
    sql = f"""
        SELECT d.tipo, d.proyecto_id, d.clave, d.titulo, d.id,
               snippet(trozos, -1, '{_MARCA_ABRE}', '{_MARCA_CIERRA}', '…', 32) AS frag,
               bm25(trozos, 1.0, 2.0) AS r
        FROM trozos JOIN docs d ON d.id = trozos.rowid / {MULT}
        WHERE trozos MATCH ?{" AND d.proyecto_id = ?" if proyecto_id else ""}
        ORDER BY r, d.tipo, d.clave
        LIMIT ?"""
    con = _abrir()
    try:
        tope = limite * 6
        while True:
            args: list = [match]
            if proyecto_id:
                args.append(proyecto_id)
            args.append(tope)
            try:
                filas = con.execute(sql, args).fetchall()
            except sqlite3.OperationalError:
                return []  # la consulta ya está saneada; si aun así falla, mejor sin resultados que un error 500
            resultados: list[dict] = []
            vistos: set[int] = set()
            for tipo, pid, clave, titulo, doc_id, frag, r in filas:
                if doc_id in vistos or pid in ocultos:
                    continue
                vistos.add(doc_id)
                item = {
                    "tipo": tipo,
                    "proyecto_id": pid,
                    "titulo": titulo,
                    "fragmento": _fragmento(frag),
                    "puntaje": round(-r, 6),
                }
                if tipo == "archivo":
                    item["ruta"] = clave
                    item["titulo"] = clave.rsplit("/", 1)[-1]
                else:
                    item["chat_id"] = clave
                resultados.append(item)
                if len(resultados) >= limite:
                    return resultados
            if len(filas) < tope or tope >= 3000:
                return resultados
            tope *= 4
    finally:
        con.close()
