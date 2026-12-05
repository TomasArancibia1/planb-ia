"""Google falso para las pruebas del conector: httpx.MockTransport con lo mínimo de cada API.

Qué simula (suficiente para los casos de prueba, no es Google):
- OAuth: canje de código con PKCE S256 (verifica code_verifier contra code_challenge, redirect_uri,
  client_id y, si `requiere_secreto`, client_secret), refresco, revocación y userinfo.
- Gmail (perfil, lista, lectura, borradores, envío), Calendar (calendarList, events), Drive
  (lista, metadatos, descarga, exportación, subida multipart) y Sheets (values get/put).
- Permisos por alcance, APIs deshabilitadas, tokens que vencen con un reloj controlable
  (`falso.t`, `falso.reloj`) y una cola de fallos inyectables (`falso.fallar`).

Todo lo que recibe queda en `falso.peticiones` para inspeccionarlo.
"""

from __future__ import annotations

import asyncio
import base64
import email
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx

A = "https://www.googleapis.com/auth/"

# Qué alcances aceptan los endpoints (cualquiera de la lista), según la referencia de cada API.
GMAIL_LEER = [A + "gmail.readonly", A + "gmail.modify", "https://mail.google.com/"]
GMAIL_REDACTAR = [A + "gmail.compose", A + "gmail.modify", "https://mail.google.com/"]
GMAIL_ENVIAR = [*GMAIL_REDACTAR, A + "gmail.send"]
CAL_EVENTOS = [A + "calendar", A + "calendar.events"]
CAL_LEER = [*CAL_EVENTOS, A + "calendar.events.readonly", A + "calendar.readonly"]
CAL_LISTA = [A + "calendar", A + "calendar.readonly", A + "calendar.calendarlist.readonly"]
DRIVE_LEER = [A + "drive", A + "drive.readonly"]
DRIVE_CREAR = [A + "drive", A + "drive.file"]
SHEETS_ALL = [A + "spreadsheets", A + "drive"]


def b64u(datos: bytes) -> str:
    return base64.urlsafe_b64encode(datos).decode("ascii").rstrip("=")


def json_resp(estado: int, cuerpo: Any, cabeceras: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(estado, json=cuerpo, headers=cabeceras)


def error_google(
    estado: int, mensaje: str, razon: str = "", extra: dict[str, Any] | None = None
) -> httpx.Response:
    cuerpo: dict[str, Any] = {
        "error": {
            "code": estado,
            "message": mensaje,
            "errors": [{"message": mensaje, "domain": "global", "reason": razon}] if razon else [],
        }
    }
    cuerpo["error"].update(extra or {})
    return json_resp(estado, cuerpo)


@dataclass
class Peticion:
    metodo: str
    host: str
    ruta: str
    consulta: dict[str, list[str]]
    cabeceras: dict[str, str]
    cuerpo: bytes

    def json(self) -> Any:
        return json.loads(self.cuerpo)

    def formulario(self) -> dict[str, str]:
        return {k: v[0] for k, v in parse_qs(self.cuerpo.decode()).items()}


@dataclass
class _Falla:
    fragmento: str
    respuesta: Any  # httpx.Response | Exception | callable(request) -> Response (puede ser async)
    veces: int = 1


@dataclass
class GoogleFalso:
    client_id: str = "cliente-de-prueba-1234"
    client_secret: str = "secreto-de-prueba-0123456789"
    email: str = "tomas@example.cl"
    requiere_secreto: bool = False
    ttl: int = 3600
    t: float = 1_800_000_000.0
    denegar_alcances: set[str] = field(default_factory=set)
    api_habilitadas: set[str] = field(
        default_factory=lambda: {"gmail", "calendar", "drive", "sheets"}
    )
    revocar_status: int = 200
    sin_refresh_token: bool = False

    def __post_init__(self) -> None:
        self.peticiones: list[Peticion] = []
        self.codigos: dict[str, dict[str, Any]] = {}
        self.accesos: dict[str, dict[str, Any]] = {}
        self.refrescos: dict[str, dict[str, Any]] = {}
        self.revocados: list[str] = []
        self.fallos: list[_Falla] = []
        self._n = 0
        self.correos: dict[str, dict[str, Any]] = {}
        self.enviados: list[dict[str, Any]] = []
        self.borradores: list[dict[str, Any]] = []
        self.calendarios: list[dict[str, Any]] = [
            {"id": "primary", "summary": "Tomás", "primary": True, "selected": True},
            {"id": "equipo@example.cl", "summary": "Equipo", "selected": True},
            {"id": "feriados@example.cl", "summary": "Feriados", "selected": False},
        ]
        self.eventos: dict[str, list[dict[str, Any]]] = {"primary": [], "equipo@example.cl": []}
        self.eventos_creados: list[dict[str, Any]] = []
        self.archivos: dict[str, dict[str, Any]] = {}
        self.subidos: list[dict[str, Any]] = []
        self.hojas: dict[str, dict[str, list[list[Any]]]] = {}
        self.escrituras: list[dict[str, Any]] = []

    # --- reloj ------------------------------------------------------------------------------
    def reloj(self) -> float:
        return self.t

    # --- fallos inyectables -----------------------------------------------------------------
    def fallar(self, fragmento: str, respuesta: Any, veces: int = 1) -> None:
        self.fallos.append(_Falla(fragmento, respuesta, veces))

    def llamadas(self, fragmento: str = "", metodo: str | None = None) -> list[Peticion]:
        return [
            p
            for p in self.peticiones
            if fragmento in f"{p.host}{p.ruta}" and (metodo is None or p.metodo == metodo)
        ]

    # --- navegador --------------------------------------------------------------------------
    def autorizar(self, url: str, *, state: str | None = None) -> dict[str, str]:
        """Hace de pantalla de consentimiento: valida la URL y devuelve los params del callback."""
        u = urlparse(url)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        assert u.scheme == "https" and u.netloc == "accounts.google.com", url
        assert u.path == "/o/oauth2/v2/auth"
        assert q["response_type"] == "code"
        assert q["client_id"] == self.client_id
        assert q["code_challenge_method"] == "S256"
        assert q["redirect_uri"].startswith("http://127.0.0.1")
        assert q["redirect_uri"].endswith("/api/conectores/google/callback")
        pedidos = q["scope"].split()
        assert "openid" in pedidos
        concedidos = [s for s in pedidos if s not in self.denegar_alcances]
        self._n += 1
        codigo = f"codigo-{self._n}"
        self.codigos[codigo] = {
            "challenge": q["code_challenge"],
            "redirect": q["redirect_uri"],
            "client_id": q["client_id"],
            "scopes": concedidos,
            "usado": False,
        }
        return {"code": codigo, "state": q["state"] if state is None else state}

    # --- fixtures de datos ----------------------------------------------------------------------
    def agregar_correo(
        self,
        mid: str,
        *,
        de: str = "Ana <ana@empresa.cl>",
        para: str = "tomas@example.cl",
        asunto: str = "Hola",
        fecha: str = "Mon, 12 Oct 2026 10:00:00 -0300",
        plano: str | None = None,
        html: str | None = None,
        adjuntos: list[tuple[str, str, int]] | None = None,
        message_id: str | None = None,
        references: str = "",
        hilo: str | None = None,
        reply_to: str = "",
        cc: str = "",
    ) -> None:
        cab = [
            {"name": "From", "value": de},
            {"name": "To", "value": para},
            {"name": "Subject", "value": asunto},
            {"name": "Date", "value": fecha},
            {"name": "Message-ID", "value": message_id or f"<{mid}@mail.example>"},
        ]
        if references:
            cab.append({"name": "References", "value": references})
        if reply_to:
            cab.append({"name": "Reply-To", "value": reply_to})
        if cc:
            cab.append({"name": "Cc", "value": cc})
        partes: list[dict[str, Any]] = []
        if plano is not None:
            partes.append(
                {
                    "mimeType": "text/plain",
                    "headers": [{"name": "Content-Type", "value": "text/plain; charset=UTF-8"}],
                    "body": {"data": b64u(plano.encode()), "size": len(plano)},
                }
            )
        if html is not None:
            partes.append(
                {
                    "mimeType": "text/html",
                    "headers": [{"name": "Content-Type", "value": "text/html; charset=UTF-8"}],
                    "body": {"data": b64u(html.encode()), "size": len(html)},
                }
            )
        cuerpo_texto: dict[str, Any] = (
            {"mimeType": "multipart/alternative", "parts": partes}
            if len(partes) != 1
            else partes[0]
        )
        raiz: dict[str, Any] = cuerpo_texto
        if adjuntos:
            raiz = {
                "mimeType": "multipart/mixed",
                "parts": [
                    cuerpo_texto,
                    *[
                        {
                            "mimeType": mime,
                            "filename": nombre,
                            "body": {"attachmentId": f"adj-{i}", "size": tam},
                        }
                        for i, (nombre, mime, tam) in enumerate(adjuntos)
                    ],
                ],
            }
        raiz["headers"] = cab
        self.correos[mid] = {
            "id": mid,
            "threadId": hilo or f"hilo-{mid}",
            "snippet": (plano or "")[:60].replace("'", "&#39;"),
            "payload": raiz,
            "_texto": f"{de} {asunto} {plano or ''} {html or ''}".lower(),
        }

    def agregar_evento(self, cal: str, titulo: str, inicio: str, fin: str, **extra: Any) -> None:
        self.eventos.setdefault(cal, []).append(
            {
                "id": f"ev{len(self.eventos[cal])}",
                "summary": titulo,
                "start": {"dateTime": inicio},
                "end": {"dateTime": fin},
                "status": "confirmed",
                **extra,
            }
        )

    def agregar_archivo(
        self,
        fid: str,
        nombre: str,
        mime: str,
        contenido: bytes | str = b"",
        exportado: dict[str, bytes | str] | None = None,
    ) -> None:
        if isinstance(contenido, str):
            contenido = contenido.encode()
        self.archivos[fid] = {
            "id": fid,
            "name": nombre,
            "mimeType": mime,
            "modifiedTime": "2026-10-01T12:00:00.000Z",
            "size": str(len(contenido)),
            "webViewLink": f"https://drive.google.com/file/d/{fid}/view",
            "_contenido": contenido,
            "_export": {
                k: v.encode() if isinstance(v, str) else v for k, v in (exportado or {}).items()
            },
        }

    # --- transporte ---------------------------------------------------------------------------
    def transporte(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._manejar)

    def fabrica(self) -> Callable[..., httpx.AsyncClient]:
        def crear(**kw: Any) -> httpx.AsyncClient:
            return httpx.AsyncClient(transport=self.transporte(), **kw)

        return crear

    async def _manejar(self, req: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0)  # cede el turno: deja que otras tareas se intercalen
        cuerpo = req.content
        p = Peticion(
            req.method,
            req.url.host,
            req.url.path,
            parse_qs(req.url.query.decode()),
            dict(req.headers),
            cuerpo,
        )
        self.peticiones.append(p)
        destino = f"{p.host}{p.ruta}"
        for f in self.fallos:
            if f.veces > 0 and f.fragmento in destino:
                f.veces -= 1
                r = f.respuesta
                if isinstance(r, Exception):
                    raise r
                if callable(r):
                    r = r(req)
                    if hasattr(r, "__await__"):
                        r = await r
                return r
        return self._enrutar(req, p)

    # --- OAuth ------------------------------------------------------------------------------
    def _enrutar(self, req: httpx.Request, p: Peticion) -> httpx.Response:
        if p.host == "oauth2.googleapis.com" and p.ruta == "/token":
            return self._token(p)
        if p.host == "oauth2.googleapis.com" and p.ruta == "/revoke":
            tok = p.formulario().get("token", "")
            self.revocados.append(tok)
            if self.revocar_status == 200:
                self.refrescos.pop(tok, None)
                self.accesos.pop(tok, None)
                return httpx.Response(200, json={})
            return error_google(self.revocar_status, "revocación fallida")
        # El resto exige token de acceso válido
        auth = p.cabeceras.get("authorization", "")
        info = self.accesos.get(auth.removeprefix("Bearer ").strip())
        if not auth.startswith("Bearer ") or info is None or info["exp"] <= self.t:
            return error_google(401, "Invalid Credentials", "authError")
        scopes = set(info["scopes"])
        if p.host == "openidconnect.googleapis.com":
            return json_resp(200, {"sub": "1234", "email": self.email, "email_verified": True})
        if p.host == "gmail.googleapis.com":
            return self._gmail(req, p, scopes)
        if p.host == "www.googleapis.com" and p.ruta.startswith("/calendar/v3"):
            return self._calendar(req, p, scopes)
        if p.host == "www.googleapis.com" and (
            p.ruta.startswith("/drive/v3") or p.ruta.startswith("/upload/drive/v3")
        ):
            return self._drive(req, p, scopes)
        if p.host == "sheets.googleapis.com":
            return self._sheets(req, p, scopes)
        return error_google(404, "ruta no simulada: " + destino_corto(p), "notFound")

    def _token(self, p: Peticion) -> httpx.Response:
        f = p.formulario()
        if f.get("client_id") != self.client_id:
            return json_resp(401, {"error": "invalid_client", "error_description": "Unauthorized"})
        if self.requiere_secreto and f.get("client_secret") != self.client_secret:
            return json_resp(
                400, {"error": "invalid_request", "error_description": "client_secret is missing."}
            )
        if f.get("grant_type") == "authorization_code":
            c = self.codigos.get(f.get("code", ""))
            if c is None or c["usado"]:
                return json_resp(
                    400, {"error": "invalid_grant", "error_description": "Bad Request"}
                )
            c["usado"] = True
            desafio = b64u(hashlib.sha256(f.get("code_verifier", "").encode()).digest())
            if desafio != c["challenge"] or f.get("redirect_uri") != c["redirect"]:
                return json_resp(
                    400, {"error": "invalid_grant", "error_description": "Bad Request"}
                )
            cuerpo = self._emitir(c["scopes"], None)
            if self.sin_refresh_token:
                cuerpo.pop("refresh_token", None)
            return json_resp(200, cuerpo)
        if f.get("grant_type") == "refresh_token":
            r = self.refrescos.get(f.get("refresh_token", ""))
            if r is None or not r["activo"]:
                return json_resp(
                    400,
                    {
                        "error": "invalid_grant",
                        "error_description": "Token has been expired or revoked.",
                    },
                )
            cuerpo = self._emitir(r["scopes"], f["refresh_token"])
            return json_resp(200, cuerpo)
        return json_resp(400, {"error": "unsupported_grant_type"})

    def _emitir(self, scopes: list[str], refresh: str | None) -> dict[str, Any]:
        self._n += 1
        acceso = f"ya29.acceso-falso-{self._n:04d}-ABCDEFGH"
        self.accesos[acceso] = {"exp": self.t + self.ttl, "scopes": list(scopes)}
        cuerpo: dict[str, Any] = {
            "access_token": acceso,
            "expires_in": self.ttl,
            "scope": " ".join(scopes),
            "token_type": "Bearer",
        }
        if refresh is None:
            refresh = f"1//refresco-falso-{self._n:04d}-ABCDEFGHIJKLMNOPQRSTUVWX"
            self.refrescos[refresh] = {"scopes": list(scopes), "activo": True}
            cuerpo["refresh_token"] = refresh
            cuerpo["id_token"] = "eyJ.id-token-falso.firma"
        return cuerpo

    # --- comprobaciones comunes -----------------------------------------------------------------
    def _guardia(self, api: str, aceptados: list[str], scopes: set[str]) -> httpx.Response | None:
        if api not in self.api_habilitadas:
            host = {
                "gmail": "gmail.googleapis.com",
                "calendar": "calendar-json.googleapis.com",
                "drive": "drive.googleapis.com",
                "sheets": "sheets.googleapis.com",
            }[api]
            return json_resp(
                403,
                {
                    "error": {
                        "code": 403,
                        "message": f"{api} API has not been used in project 123 before or it is disabled.",
                        "status": "PERMISSION_DENIED",
                        "details": [
                            {
                                "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                                "reason": "SERVICE_DISABLED",
                                "domain": "googleapis.com",
                                "metadata": {"service": host, "consumer": "projects/123"},
                            }
                        ],
                    }
                },
            )
        if not scopes & set(aceptados):
            return json_resp(
                403,
                {
                    "error": {
                        "code": 403,
                        "message": "Request had insufficient authentication scopes.",
                        "status": "PERMISSION_DENIED",
                        "details": [
                            {
                                "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                                "reason": "ACCESS_TOKEN_SCOPE_INSUFFICIENT",
                            }
                        ],
                    }
                },
            )
        return None

    # --- Gmail -------------------------------------------------------------------------------
    def _gmail(self, req: httpx.Request, p: Peticion, scopes: set[str]) -> httpx.Response:
        ruta = p.ruta.removeprefix("/gmail/v1/users/me")
        if ruta == "/profile":
            g = self._guardia("gmail", GMAIL_LEER, scopes)
            return g or json_resp(
                200, {"emailAddress": self.email, "messagesTotal": len(self.correos)}
            )
        if ruta == "/messages" and p.metodo == "GET":
            g = self._guardia("gmail", GMAIL_LEER, scopes)
            if g:
                return g
            q = p.consulta.get("q", [""])[0].lower()
            n = int(p.consulta.get("maxResults", ["100"])[0])
            ids = [
                {"id": m["id"], "threadId": m["threadId"]}
                for m in self.correos.values()
                if not q or q in m["_texto"]
            ][:n]
            return json_resp(
                200,
                {"messages": ids, "resultSizeEstimate": len(ids)}
                if ids
                else {"resultSizeEstimate": 0},
            )
        if ruta.startswith("/messages/") and ruta != "/messages/send" and p.metodo == "GET":
            g = self._guardia("gmail", GMAIL_LEER, scopes)
            if g:
                return g
            m = self.correos.get(ruta.removeprefix("/messages/"))
            if m is None:
                return error_google(404, "Requested entity was not found.", "notFound")
            salida = {k: v for k, v in m.items() if not k.startswith("_")}
            if p.consulta.get("format", ["full"])[0] == "metadata":
                pedidas = {h.lower() for h in p.consulta.get("metadataHeaders", [])}
                salida = dict(salida)
                salida["payload"] = {
                    "headers": [
                        h
                        for h in m["payload"]["headers"]
                        if not pedidas or h["name"].lower() in pedidas
                    ]
                }
            return json_resp(200, salida)
        if ruta == "/drafts" and p.metodo == "POST":
            g = self._guardia("gmail", GMAIL_REDACTAR, scopes)
            if g:
                return g
            raw = p.json()["message"]["raw"]
            self.borradores.append({"raw": base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))})
            return json_resp(200, {"id": f"draft-{len(self.borradores)}", "message": {"id": "m1"}})
        if ruta == "/drafts" and p.metodo == "GET":
            g = self._guardia("gmail", GMAIL_REDACTAR + GMAIL_LEER, scopes)
            return g or json_resp(200, {"drafts": []})
        if ruta == "/messages/send" and p.metodo == "POST":
            g = self._guardia("gmail", GMAIL_ENVIAR, scopes)
            if g:
                return g
            cuerpo = p.json()
            raw = cuerpo["raw"]
            self.enviados.append(
                {
                    "raw": base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)),
                    "threadId": cuerpo.get("threadId"),
                }
            )
            return json_resp(
                200,
                {
                    "id": f"sent-{len(self.enviados)}",
                    "threadId": cuerpo.get("threadId") or "hilo-nuevo",
                },
            )
        return error_google(404, "ruta no simulada: " + destino_corto(p), "notFound")

    def mensaje_enviado(self, i: int = -1) -> email.message.EmailMessage:
        from email import policy

        return email.message_from_bytes(self.enviados[i]["raw"], policy=policy.default)  # type: ignore[return-value]

    # --- Calendar ----------------------------------------------------------------------------
    def _calendar(self, req: httpx.Request, p: Peticion, scopes: set[str]) -> httpx.Response:
        ruta = p.ruta.removeprefix("/calendar/v3")
        if ruta == "/users/me/calendarList":
            g = self._guardia("calendar", CAL_LISTA, scopes)
            return g or json_resp(200, {"items": self.calendarios})
        partes = ruta.strip("/").split("/")
        if len(partes) == 3 and partes[0] == "calendars" and partes[2] == "events":
            cal = partes[1]
            if p.metodo == "GET":
                g = self._guardia("calendar", CAL_LEER, scopes)
                if g:
                    return g
                lista = self.eventos.get(cal, [])
                pagina = int(p.consulta.get("pageToken", ["0"])[0])
                tam = int(p.consulta.get("maxResults", ["250"])[0])
                trozo = lista[pagina : pagina + tam]
                cuerpo: dict[str, Any] = {"items": trozo}
                if pagina + tam < len(lista):
                    cuerpo["nextPageToken"] = str(pagina + tam)
                return json_resp(200, cuerpo)
            if p.metodo == "POST":
                g = self._guardia("calendar", CAL_EVENTOS, scopes)
                if g:
                    return g
                ev = p.json()
                self.eventos_creados.append(
                    {
                        "calendario": cal,
                        "evento": ev,
                        "sendUpdates": p.consulta.get("sendUpdates", [None])[0],
                    }
                )
                return json_resp(
                    200,
                    {
                        "id": f"nuevo-{len(self.eventos_creados)}",
                        "htmlLink": "https://calendar.google.com/x",
                        **ev,
                    },
                )
        return error_google(404, "ruta no simulada: " + destino_corto(p), "notFound")

    # --- Drive -------------------------------------------------------------------------------
    def _drive(self, req: httpx.Request, p: Peticion, scopes: set[str]) -> httpx.Response:
        if p.ruta == "/upload/drive/v3/files" and p.metodo == "POST":
            g = self._guardia("drive", DRIVE_CREAR, scopes)
            if g:
                return g
            tipo = p.cabeceras.get("content-type", "")
            msg = email.message_from_bytes(
                f"Content-Type: {tipo}\r\nMIME-Version: 1.0\r\n\r\n".encode() + p.cuerpo
            )
            partes = msg.get_payload()
            meta = json.loads(partes[0].get_payload(decode=True))
            contenido = partes[1].get_payload(decode=True)
            self.subidos.append(
                {
                    "meta": meta,
                    "contenido": contenido,
                    "tipo_meta": partes[0].get_content_type(),
                    "tipo_media": partes[1].get_content_type(),
                    "consulta": p.consulta,
                }
            )
            return json_resp(
                200,
                {
                    "id": f"subido-{len(self.subidos)}",
                    "name": meta["name"],
                    "mimeType": meta.get("mimeType", "text/plain"),
                    "webViewLink": "https://docs.google.com/x",
                },
            )
        ruta = p.ruta.removeprefix("/drive/v3")
        if ruta == "/files" and p.metodo == "GET":
            g = self._guardia("drive", [*DRIVE_LEER, A + "drive.file"], scopes)
            if g:
                return g
            q = p.consulta.get("q", [""])[0]
            n = int(p.consulta.get("pageSize", ["100"])[0])
            self.ultima_q = q
            lista = [
                {k: v for k, v in f.items() if not k.startswith("_")}
                for f in self.archivos.values()
            ][:n]
            return json_resp(200, {"files": lista})
        partes = ruta.strip("/").split("/")
        if partes[0] == "files" and len(partes) >= 2:
            f = self.archivos.get(partes[1])
            g = self._guardia("drive", DRIVE_LEER, scopes)
            if g:
                return g
            if f is None:
                return error_google(404, "File not found: " + partes[1], "notFound")
            if len(partes) == 3 and partes[2] == "export":
                mime = p.consulta.get("mimeType", [""])[0]
                if mime not in f["_export"]:
                    return error_google(
                        403, "Export only supports Docs Editors files.", "fileNotExportable"
                    )
                return httpx.Response(
                    200, content=f["_export"][mime], headers={"content-type": mime}
                )
            if p.consulta.get("alt") == ["media"]:
                return httpx.Response(
                    200, content=f["_contenido"], headers={"content-type": f["mimeType"]}
                )
            return json_resp(200, {k: v for k, v in f.items() if not k.startswith("_")})
        return error_google(404, "ruta no simulada: " + destino_corto(p), "notFound")

    # --- Sheets ------------------------------------------------------------------------------
    def _sheets(self, req: httpx.Request, p: Peticion, scopes: set[str]) -> httpx.Response:
        partes = p.ruta.removeprefix("/v4/spreadsheets/").split("/values/")
        if len(partes) != 2:
            return error_google(404, "ruta no simulada: " + destino_corto(p), "notFound")
        sid, rango = partes
        aceptados = [*SHEETS_ALL, A + "spreadsheets.readonly", A + "drive.readonly"]
        if p.metodo == "PUT":
            aceptados = SHEETS_ALL
        g = self._guardia("sheets", aceptados, scopes)
        if g:
            return g
        hoja = self.hojas.get(sid)
        if hoja is None:
            return error_google(404, "Requested entity was not found.", "notFound")
        if p.metodo == "GET":
            return json_resp(
                200,
                {"range": rango, "majorDimension": "ROWS", "values": self._leer_rango(hoja, rango)}
                if self._leer_rango(hoja, rango)
                else {"range": rango, "majorDimension": "ROWS"},
            )
        if p.metodo == "PUT":
            modo = p.consulta.get("valueInputOption", [""])[0]
            if modo not in ("RAW", "USER_ENTERED"):
                return error_google(
                    400, "'valueInputOption' is required but not specified", "badRequest"
                )
            cuerpo = p.json()
            self.escrituras.append(
                {"sid": sid, "rango": rango, "modo": modo, "valores": cuerpo["values"]}
            )
            self._escribir_rango(hoja, rango, cuerpo["values"])
            n = sum(len(f) for f in cuerpo["values"])
            return json_resp(200, {"spreadsheetId": sid, "updatedRange": rango, "updatedCells": n})
        return error_google(405, "método no simulado", "badRequest")

    @staticmethod
    def _caja(rango: str) -> tuple[str, int, int, int, int]:
        import re

        hoja, _, celdas = rango.rpartition("!")
        hoja = hoja.strip("'")
        m = re.fullmatch(r"([A-Z]+)(\d+)(?::([A-Z]+)(\d+))?", celdas)
        assert m, rango

        def col(s: str) -> int:
            n = 0
            for ch in s:
                n = n * 26 + ord(ch) - 64
            return n

        c0, f0 = col(m.group(1)), int(m.group(2))
        c1, f1 = (col(m.group(3)), int(m.group(4))) if m.group(3) else (c0, f0)
        return hoja, c0, f0, c1, f1

    def _leer_rango(self, hoja: dict[str, list[list[Any]]], rango: str) -> list[list[Any]]:
        nombre, c0, f0, c1, f1 = self._caja(rango)
        filas = hoja.get(nombre, [])
        salida = []
        for r in range(f0, f1 + 1):
            fila = filas[r - 1] if r - 1 < len(filas) else []
            salida.append([fila[c - 1] if c - 1 < len(fila) else "" for c in range(c0, c1 + 1)])
        while salida and all(c == "" for c in salida[-1]):
            salida.pop()
        return salida

    def _escribir_rango(
        self, hoja: dict[str, list[list[Any]]], rango: str, valores: list[list[Any]]
    ) -> None:
        nombre, c0, f0, _, _ = self._caja(rango)
        filas = hoja.setdefault(nombre, [])
        for i, fila in enumerate(valores):
            while len(filas) < f0 + i:
                filas.append([])
            destino = filas[f0 + i - 1]
            while len(destino) < c0 - 1 + len(fila):
                destino.append("")
            for j, v in enumerate(fila):
                destino[c0 - 1 + j] = v


def destino_corto(p: Peticion) -> str:
    return f"{p.metodo} {p.host}{p.ruta}"
