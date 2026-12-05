"""Ataques contra «agregar IA propia», con mentalidad de atacante y contra Plan B de verdad.

Qué demuestra cada uno se resume en SEGURIDAD.md, sección «IAs propias». Lo que NO cubren (y se
dice allí): que la IA que la persona agrega recibe sus prompts y su clave por diseño, y que un
nombre de servidor puede resolver por DNS a una dirección interna.
"""

from __future__ import annotations

import json
import logging
from urllib.parse import quote

import pytest
from conftest import CENTINELA
from proveedor_falso import error_http
from test_propios import CLAVE, archivo, datos
from test_servidor import crear_chat, crear_proyecto

from planb import __main__ as cli
from planb import config, propios, proveedores, seguridad
from planb.config import PROVEEDORES

URLS_PELIGROSAS = [
    # credenciales embebidas
    "https://usuario:clave@api.example.com/v1",
    "https://usuario@api.example.com/v1",
    "https://api.example.com@evil.example/v1",
    "http://:clave@127.0.0.1:1234/v1",
    # esquemas que no son http(s)
    "file:///etc/passwd",
    "file://localhost/etc/passwd",
    "ftp://api.example.com/v1",
    "javascript:alert(1)",
    "data:text/plain;base64,QQ==",
    "gopher://127.0.0.1:6379/_INFO",
    "ws://127.0.0.1:1234/v1",
    # http fuera de loopback
    "http://api.example.com/v1",
    "http://192.168.1.10:1234/v1",
    "http://10.0.0.5/v1",
    # SSRF: metadatos de nube y link-local, en todas sus formas
    "https://169.254.169.254/latest/meta-data",
    "http://169.254.169.254/latest/meta-data",
    "https://[fe80::1]/v1",
    "https://[::ffff:169.254.169.254]/v1",
    "https://[fd00:ec2::254]/latest",
    "https://0xa9fea9fe/",
    "https://2852039166/",
    "https://0251.0376.0251.0376/",
    "https://169.254.169.254.:80/",
    "https://100.100.100.200/latest/meta-data",
    "https://192.0.0.192/latest",
    "https://metadata.google.internal/computeMetadata/v1",
    "https://metadata/",
    "https://servicio.internal/v1",
    "https://0.0.0.0/v1",
    "https://[::]/v1",
    "https://224.0.0.1/v1",
    # loopback disfrazado
    "http://127.1/v1",
    "http://127.0.0.2/v1",
    "http://[0:0:0:0:0:0:0:1]/v1",
    "http://[::ffff:127.0.0.1]/v1",
    "http://2130706433/v1",
    "http://0x7f000001/v1",
    "http://app.localhost/v1",
]


@pytest.mark.parametrize("url", URLS_PELIGROSAS)
def test_url_peligrosa_se_rechaza_en_validacion(url):
    with pytest.raises(config.ErrorConfig) as e:
        propios.validar_base(url)
    assert e.value.que and e.value.por_que and e.value.como


def test_url_peligrosa_por_la_api_no_guarda_ni_registra_ni_conecta(c, falso):
    for url in URLS_PELIGROSAS:
        r = c.post("/api/proveedores-propios", json=datos(base=url))
        assert r.status_code == 400, url
        e = r.json()["error"]
        assert e["que"] and e["por_que"] and e["como"]
        assert "evil.example" not in r.text and "https://usuario" not in r.text
    assert "mio" not in PROVEEDORES and not archivo().exists()
    assert falso.peticiones() == []  # ni una conexión de salida


@pytest.mark.parametrize(
    "malo",
    [
        "../x",
        "..",
        "a/b",
        "a\\b",
        "Mayusculas",
        "MIO",
        "con espacio",
        "a",
        "x" * 25,
        "-empieza",
        "termina-",
        "ñandú",
        "a\x00b",
        "mio\n",
        "a_b",
        "a.b",
        "",
        None,
        7,
        ["mio"],
    ],
)
def test_id_malicioso_se_rechaza(malo, c):
    r = c.post("/api/proveedores-propios", json=datos(id=malo))
    assert r.status_code == 400 and "mio" not in PROVEEDORES
    assert not archivo().exists()
    if malo:
        ruta = "/api/proveedores-propios/" + quote(str(malo), safe="")
        assert c.delete(ruta).status_code in (400, 404, 405)


def test_no_se_puede_reemplazar_ni_borrar_un_proveedor_integrado(c):
    for pid in [p for p, v in PROVEEDORES.items() if not v.propio]:
        r = c.post("/api/proveedores-propios", json=datos(id=pid, base="http://127.0.0.1:9/v1"))
        assert r.status_code == 400, pid
        assert c.delete(f"/api/proveedores-propios/{pid}").status_code == 400
        assert PROVEEDORES[pid].propio is False
    assert config.PROVEEDORES["groq"].base == "https://api.groq.com/openai/v1"


def test_json_corrupto_o_manipulado_a_mano_no_abre_huecos():
    config._asegurar_home()
    for basura in (
        "",
        "null",
        "[]",
        '{"proveedores": 5}',
        "{no es json",
        "\x00\x01\x02",
        "[" * 5000,
    ):
        archivo().write_text(basura, "utf-8")
        assert propios.cargar() == [], basura[:20]
        assert not any(p.propio for p in PROVEEDORES.values())
        archivo().unlink(missing_ok=True)
        archivo().with_name(archivo().name + ".corrupto").unlink(missing_ok=True)
    # Editado a mano con una URL peligrosa, un «local» remoto o un id que choca: no entra o entra sin privilegios.
    lista = [
        datos(id="creds", base="https://u:p@api.example.com/v1"),
        datos(id="meta", base="https://169.254.169.254/v1"),
        datos(id="plano", base="http://api.example.com/v1"),
        datos(id="ollama", base="http://127.0.0.1:9/v1", local=True),
        datos(id="remoto", base="https://api.example.com/v1", local=True),
    ]
    archivo().write_text(json.dumps({"version": 1, "proveedores": lista}), "utf-8")
    assert [d["id"] for d in propios.cargar()] == ["remoto"]
    assert PROVEEDORES["remoto"].local is False
    assert PROVEEDORES["ollama"].propio is False and PROVEEDORES["ollama"].local is True


def test_la_clave_no_se_filtra_a_ningun_sitio(c, falso, caplog, carpeta):
    caplog.set_level(logging.DEBUG)
    cuerpo = {**datos(base=falso.base("mio"), modelo="m1"), "clave": CLAVE}
    visto = [c.post("/api/proveedores-propios", json=cuerpo).text]
    visto += [c.get(r).text for r in ("/api/proveedores-propios", "/api/estado", "/api/config")]
    # El servidor de la IA devuelve la clave dentro de su error (algunos lo hacen).
    falso.programar("mio", error_http(401, f"Clave inválida: {CLAVE}"))
    r = c.post("/api/salud", json={"proveedores": ["mio"]})
    visto.append(r.text)
    pid = crear_proyecto(c, carpeta)["id"]
    chat = crear_chat(c, pid)
    falso.programar("mio", error_http(401, f"Incorrect API key provided: {CLAVE}"))
    r = c.post(
        f"/api/chats/{chat}/mensajes",
        json={
            "texto": "hola",
            "modo": "chat",
            "modelos": [{"proveedor": "mio", "modelo": "m1"}],
            "salto": False,
            "adjuntos": [],
        },
    )
    visto.append(r.text)
    visto.append(c.get("/api/auditoria?limite=200").text)
    c.delete("/api/proveedores-propios/mio")
    visto.append(c.get("/api/auditoria?limite=200").text)
    for texto in visto:
        assert CLAVE not in texto
    home = config.home()
    for raiz in (home, carpeta / ".planb"):
        for f in raiz.rglob("*"):
            if f.is_file() and f.name != ".env":
                assert CLAVE.encode() not in f.read_bytes(), f.name
    assert CLAVE not in caplog.text
    assert CLAVE not in (home / ".env").read_text("utf-8")  # y la baja la borró del almacén


def test_el_filtro_de_logs_y_redactar_enmascaran_la_clave():
    propios.agregar(datos(), CLAVE)
    assert CLAVE not in seguridad.redactar(f"Authorization: Bearer {CLAVE} fallo")
    registro = logging.LogRecord("planb", logging.ERROR, __file__, 1, f"boom {CLAVE}", (), None)
    assert cli._FiltroSecretos().filter(registro) and CLAVE not in registro.getMessage()


def test_la_clave_pegada_con_basura_se_rechaza_sin_eco(c):
    for mala in ("con espacio", "con\nsalto", "con'comilla", "con\\barra", "x" * 5000):
        r = c.post("/api/proveedores-propios", json={**datos(), "clave": mala})
        assert r.status_code == 400, mala[:10]
    assert "mio" not in PROVEEDORES


def test_proyecto_sensible_con_ia_propia_remota_queda_bloqueado(c, falso, carpeta):
    c.post("/api/proveedores-propios", json={**datos(base=falso.base("mio")), "clave": CLAVE})
    # Aunque la declaren local, una IA no loopback no cuenta como local; y una loopback no declarada, tampoco.
    c.post(
        "/api/proveedores-propios",
        json=datos(id="falsa-local", base="https://api.example.com/v1", local=True),
    )
    c.post(
        "/api/proveedores-propios",
        json=datos(id="loopback-no-declarada", base=falso.base("lb"), sin_clave=True),
    )
    p = crear_proyecto(c, carpeta, sensible=True)
    chat = crear_chat(c, p["id"])
    for modo in ("chat", "comparar"):
        for pid in ("mio", "falsa-local", "loopback-no-declarada"):
            pedidos = [{"proveedor": pid, "modelo": "m"}]
            if modo == "comparar":
                pedidos.append({"proveedor": "ollama", "modelo": "qwen3:4b"})
            r = c.post(
                f"/api/chats/{chat}/mensajes",
                json={
                    "texto": "secreto del cliente",
                    "modo": modo,
                    "modelos": pedidos,
                    "salto": True,
                    "adjuntos": [],
                },
            )
            assert r.status_code == 400, (modo, pid, r.text)
            e = r.json()["error"]
            assert e["codigo"] == "sensible" and pid in e["que"], r.text
    assert falso.peticiones("mio") == [] and falso.peticiones("lb") == []
    # Sin modelo explícito, la cadena de un proyecto sensible tampoco incluye a ninguna de las tres.
    assert [p_ for p_, _ in proveedores.cadena_por_defecto(sensible=True)] == ["ollama"]


def test_proyecto_sensible_si_puede_usar_una_ia_propia_loopback_declarada(c, falso, carpeta):
    r = c.post(
        "/api/proveedores-propios",
        json=datos(id="lm", base=falso.base("lm"), local=True, sin_clave=True, modelo="m"),
    )
    assert r.json()["proveedor"]["local_efectivo"] is True
    p = crear_proyecto(c, carpeta, sensible=True)
    chat = crear_chat(c, p["id"])
    r = c.post(
        f"/api/chats/{chat}/mensajes",
        json={
            "texto": "hola",
            "modo": "chat",
            "modelos": [{"proveedor": "lm", "modelo": "m"}],
            "salto": False,
            "adjuntos": [],
        },
    )
    assert r.status_code == 200 and falso.peticiones("lm")


def test_la_clave_de_otro_proveedor_no_viaja_a_la_ia_propia(c, falso, monkeypatch):
    # La IA propia solo recibe SU clave: nunca la de Groq ni ninguna del entorno.
    c.post("/api/proveedores-propios", json={**datos(base=falso.base("mio")), "clave": CLAVE})
    chat = crear_chat(c)
    c.post(
        f"/api/chats/{chat}/mensajes",
        json={
            "texto": "hola",
            "modo": "chat",
            "modelos": [{"proveedor": "mio", "modelo": "m"}],
            "salto": False,
            "adjuntos": [],
        },
    )
    cabeceras = falso.peticiones("mio")[-1]["cabeceras"]
    assert cabeceras["authorization"] == f"Bearer {CLAVE}"
    assert "clave-falsa-groq" not in json.dumps(cabeceras) and CENTINELA not in json.dumps(
        cabeceras
    )


def test_la_baja_borra_el_archivo_de_la_ia_y_nada_mas(c):
    c.post("/api/proveedores-propios", json={**datos(), "clave": CLAVE})
    c.post("/api/proveedores-propios", json=datos(id="otro", sin_clave=True))
    c.delete("/api/proveedores-propios/mio")
    assert [d["id"] for d in propios.listar()] == ["otro"]
    assert PROVEEDORES["otro"].propio and "mio" not in PROVEEDORES
    assert (config.home() / ".env").read_text("utf-8").count("PLANB_KEY_") == 0
