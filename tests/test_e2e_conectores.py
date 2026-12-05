"""E2E de la pantalla Conectores y de la tarjeta de aprobación de un conector, en Chromium.

Real: el servidor de Plan B (con su middleware), la interfaz y Chromium.
Falso: los modelos (proveedor_falso) y los conectores (conectores_falsos): sin Google ni MCP.
Se omite si no hay Playwright o Chromium.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api", reason="Playwright no está instalado")

CHROMIUM = os.environ.get("PLANB_CHROMIUM", "/opt/pw-browsers/chromium")
if not Path(CHROMIUM).exists():
    pytest.skip(f"No hay Chromium en {CHROMIUM}", allow_module_level=True)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from conectores_falsos import SECRETO, BuzonFalso, HojaFalsa, LocalFalso, OAuthFalso  # noqa: E402
from proveedor_falso import llamadas, ok  # noqa: E402
from servidor_real import PlanBReal  # noqa: E402

from planb.conectores import registro as registro_mod  # noqa: E402

RAIZ = Path(__file__).resolve().parent.parent
CAPTURAS = RAIZ / "capturas" / "e2e"
ARGS = [
    "--no-sandbox",
    "--disable-background-networking",
    "--disable-component-update",
    "--no-first-run",
]
INIT_CSP = """
window.__csp = [];
document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(e.violatedDirective + ' ' + e.blockedURI));
"""
CLAVE = "gsk_E2E0123456789abcdefABCDEF0123456789"


@pytest.fixture(scope="module")
def navegador():
    with sync_api.sync_playwright() as p:
        b = p.chromium.launch(executable_path=CHROMIUM, args=ARGS)
        yield b
        b.close()


@pytest.fixture
def plan(falso, monkeypatch):
    monkeypatch.setattr(registro_mod, "MODULOS", ())
    monkeypatch.setattr(
        registro_mod, "MODULO_MCP", ("planb.conectores._sin_mcp_en_pruebas", "GestorMcp", "MCP")
    )
    p = PlanBReal().iniciar()
    p.fakes = {
        "buzon": BuzonFalso(),
        "hoja": HojaFalsa(),
        "local": LocalFalso(),
        "oauth": OAuthFalso(),
    }
    for f in p.fakes.values():
        p.estado.registro.registrar(f)
    p.estado.registro.actualizar("hoja", activo=True)
    yield p
    p.detener()


@pytest.fixture
def carpeta(tmp_path):
    d = tmp_path / "proyecto"
    d.mkdir()
    (d / "notas.md").write_text("hola\n", encoding="utf-8")
    return d


class Nav:
    def __init__(self, ctx, plan):
        self.page = ctx.new_page()
        self.plan = plan
        self.errores: list[str] = []
        self.page.on(
            "console",
            lambda m: (
                self.errores.append(f"{m.type}: {m.text}")
                if m.type in ("error", "warning")
                else None
            ),
        )
        self.page.on("pageerror", lambda e: self.errores.append(f"pageerror: {e}"))

    def esperar(self, expresion: str, timeout: int = 10000):
        limite = time.monotonic() + timeout / 1000
        while time.monotonic() < limite:
            if self.page.evaluate(f"Boolean({expresion})"):
                return
            time.sleep(0.05)
        raise AssertionError(f"No se cumplió en {timeout} ms: {expresion}")

    def captura(self, nombre: str):
        CAPTURAS.mkdir(parents=True, exist_ok=True)
        self.page.evaluate("document.querySelectorAll('#avisos > *').forEach((n) => n.remove())")
        self.page.wait_for_timeout(250)
        self.page.screenshot(path=str(CAPTURAS / f"{nombre}.png"))

    def sin_errores(self):
        assert self.errores == [], self.errores
        assert self.page.evaluate("window.__csp || []") == []


@pytest.fixture
def nav(navegador, plan):
    ctx = navegador.new_context(viewport={"width": 1280, "height": 860}, locale="es-CL")
    ctx.add_init_script(INIT_CSP)
    n = Nav(ctx, plan)
    yield n
    ctx.close()


def preparar(plan: PlanBReal, carpeta: Path):
    c = plan.cliente()
    try:
        assert c.put("/api/claves/groq", json={"valor": CLAVE}).status_code == 200
        r = c.post("/api/proyectos", json={"nombre": "Demo", "carpeta": str(carpeta)})
        assert r.status_code == 200, r.text
    finally:
        c.close()


def entrar(nav: Nav):
    nav.page.goto(f"{nav.plan.base}/entrar?t={nav.plan.token}")
    nav.page.wait_for_selector("#app:not([hidden])")


def test_pantalla_conectores_tarjetas_formulario_sin_secretos_y_teclado(nav, plan, carpeta):
    preparar(plan, carpeta)
    p = nav.page
    entrar(nav)
    p.locator("#ir-conectores").click()
    p.wait_for_selector("#titulo-conectores")
    assert p.url.endswith("#/conectores")
    ids = p.locator("li.conector").evaluate_all("(n) => n.map((x) => x.dataset.id)")
    assert {"buzon", "hoja", "local", "oauth"} <= set(ids)
    nav.captura("20-conectores")

    # El conector que necesita datos muestra un formulario con el secreto como contraseña.
    tarjeta = p.locator('li.conector[data-id="oauth"]')
    tarjeta.get_by_role("button", name="Conectar", exact=True).click()
    campo = tarjeta.locator('input[data-campo="client_secret"]')
    assert campo.get_attribute("type") == "password"
    assert tarjeta.locator('input[data-campo="client_id"]').get_attribute("type") != "password"
    campo.fill(SECRETO)
    tarjeta.locator('input[data-campo="client_id"]').fill("id-1")
    campo.press("Enter")  # el formulario se envía con el teclado
    # La redirección se espera en el panel de autorización; el secreto ya no está en la página.
    p.wait_for_selector('li.conector[data-id="oauth"] .conector-paso')
    assert SECRETO not in p.content()
    assert p.evaluate(
        "[...document.querySelectorAll('input')].every((i) => !i.value.includes('SECRETO'))"
    )
    enlace = tarjeta.locator(".conector-paso a")
    assert enlace.get_attribute("href").startswith("https://cuentas.falso.test/")
    assert enlace.get_attribute("rel") == "noopener noreferrer"
    nav.captura("21-conectores-autorizar")

    # Cambiar a leer sin preguntar queda guardado en el servidor.
    p.select_option("#lec-buzon", "auto")
    c = plan.cliente()
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            fichas = {x["id"]: x for x in c.get("/api/conectores").json()}
            if fichas["buzon"]["lectura"] == "auto":
                break
            time.sleep(0.1)
        assert fichas["buzon"]["lectura"] == "auto"
        assert SECRETO not in c.get("/api/conectores").text
    finally:
        c.close()

    # Modo oscuro y móvil: nada se desborda ni se rompe.
    for tema in ("dark", "light"):
        p.evaluate(f"document.documentElement.dataset.tema = '{tema}'")
    p.set_viewport_size({"width": 390, "height": 800})
    p.wait_for_timeout(200)
    assert p.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
    nav.captura("22-conectores-movil")
    nav.sin_errores()


def test_aprobacion_de_envio_muestra_el_detalle_legible_y_permitir_ejecuta(
    nav, plan, carpeta, falso
):
    preparar(plan, carpeta)
    args = {
        "para": ["ana@falso.test"],
        "asunto": "Informe de octubre",
        "cuerpo": "Adjunto el informe.",
    }
    falso.programar(
        "groq",
        llamadas(
            {"nombre": "hoja_enviar", "id": "call_h", "args": args}, texto="Envío el informe a Ana."
        ),
        ok("Listo, lo envié."),
    )
    p = nav.page
    entrar(nav)
    p.wait_for_selector('.proy-toggle:has-text("Demo")')
    p.locator(".proy", has_text="Demo").get_by_role("button", name="Chat nuevo en Demo").click()
    p.wait_for_selector("#texto-mensaje")
    p.locator('.segmentos button[data-modo="agente"]').click()
    ta = p.locator("#texto-mensaje")
    ta.fill("Manda el informe a Ana")
    ta.press("Control+Enter")

    p.wait_for_selector("#dlg-aprob[open]")
    dlg = p.locator("#dlg-aprob")
    texto = dlg.inner_text()
    assert "Hoja falsa" in texto
    for esperado in ("ana@falso.test", "Informe de octubre", "Adjunto el informe."):
        assert esperado in texto, esperado
    assert "Envío el informe a Ana." in dlg.locator(".aprob-modelo").inner_text()
    assert plan.fakes["hoja"].hecho == []  # nada corrió sin permiso
    assert p.evaluate("document.activeElement.dataset.denegar") == "1"
    nav.captura("23-aprobacion-conector-envio")
    nav.esperar("!document.querySelector('.btn-permitir').disabled", timeout=4000)
    dlg.locator(".btn-permitir").click()
    p.wait_for_selector("#btn-detener", state="hidden", timeout=20000)
    assert plan.fakes["hoja"].hecho == [("enviar", args)]
    nav.sin_errores()


def test_aprobacion_de_edicion_muestra_antes_y_despues_y_denegar_no_hace_nada(
    nav, plan, carpeta, falso
):
    preparar(plan, carpeta)
    falso.programar(
        "groq",
        llamadas({"nombre": "hoja_editar", "id": "call_e", "args": {"celda": "B2", "valor": "99"}}),
        ok("No lo cambié."),
    )
    p = nav.page
    entrar(nav)
    p.wait_for_selector('.proy-toggle:has-text("Demo")')
    p.locator(".proy", has_text="Demo").get_by_role("button", name="Chat nuevo en Demo").click()
    p.wait_for_selector("#texto-mensaje")
    p.locator('.segmentos button[data-modo="agente"]').click()
    ta = p.locator("#texto-mensaje")
    ta.fill("Cambia B2 a 99")
    ta.press("Control+Enter")
    p.wait_for_selector("#dlg-aprob[open]")
    dlg = p.locator("#dlg-aprob")
    assert dlg.locator(".celda-antes").count() >= 1 and dlg.locator(".celda-despues").count() >= 1
    assert "10" in dlg.locator(".celda-antes").first.inner_text()
    assert "99" in dlg.locator(".celda-despues").first.inner_text()
    nav.captura("24-aprobacion-conector-edicion")
    dlg.locator("[data-denegar='1']").click()
    p.wait_for_selector("#btn-detener", state="hidden", timeout=20000)
    assert plan.fakes["hoja"].hecho == []
    nav.sin_errores()


@pytest.fixture
def plan_mcp(falso, monkeypatch):
    """Plan B real con el GestorMcp real y sin los demás módulos."""
    monkeypatch.setattr(registro_mod, "MODULOS", ())
    p = PlanBReal().iniciar()
    assert p.estado.registro.gestor_mcp is not None
    yield p
    p.detener()


@pytest.fixture
def nav_mcp(navegador, plan_mcp):
    ctx = navegador.new_context(viewport={"width": 1280, "height": 860}, locale="es-CL")
    ctx.add_init_script(INIT_CSP)
    n = Nav(ctx, plan_mcp)
    yield n
    ctx.close()


def test_agregar_servidores_mcp_desde_ejemplos_http_con_token_y_stdio_con_confirmacion(
    nav_mcp, plan_mcp, carpeta
):
    nav = nav_mcp
    preparar(plan_mcp, carpeta)
    p = nav.page
    token = "sbp_FALSO0123456789abcdefABCDEF0123456789"
    entrar(nav)
    p.locator("#ir-conectores").click()
    p.wait_for_selector("#sec-mcp")
    nav.captura("25-mcp-vacio")
    assert p.locator("#sec-mcp details.conector-mcp-alta").first.get_attribute("open") is not None
    assert p.locator("#mcp-preset option").count() > 5

    # Un ejemplo http: el campo de token trae la etiqueta del ejemplo y es de tipo contraseña.
    p.select_option("#mcp-preset", label="Supabase")
    assert p.locator("#mcp-url").input_value().startswith("https://mcp.supabase.com/")
    assert (
        "Token de acceso personal de Supabase" in p.locator('label[for="mcp-token"]').inner_text()
    )
    assert p.locator("#mcp-token").get_attribute("type") == "password"
    assert "read_only=true" in p.locator("#mcp-url").input_value()
    nav.captura("25-mcp-ejemplo-http")
    p.fill("#mcp-token", token)
    p.get_by_role("button", name="Agregar servidor").click()
    p.wait_for_selector('li.conector[data-id="mcp_supabase"]')
    assert token not in p.content()
    assert p.locator("#mcp-token").input_value() == ""

    # Con un servidor ya agregado el formulario queda plegado: se abre de nuevo.
    p.get_by_text("Agregar un servidor MCP", exact=True).click()
    # Un ejemplo stdio: pide confirmación y manda los argumentos del ejemplo.
    p.select_option("#mcp-preset", label="Hora y zonas horarias (referencia)")
    assert p.locator("#mcp-comando").input_value() == "uvx"
    assert "mcp-server-time" in p.locator("#mcp-args").input_value()
    p.get_by_role("button", name="Agregar servidor").click()
    p.wait_for_selector("#dlg-confirmar[open]")
    assert "uvx" in p.locator("#dlg-confirmar").inner_text()
    nav.captura("26-mcp-confirmar-stdio")
    p.locator("#dlg-confirmar").get_by_role("button", name="Agregar y confiar").click()
    p.wait_for_selector(
        'li.conector[data-id="mcp_hora_y_zonas_horarias_referencia"], li.conector[data-id^="mcp_hora"]'
    )
    c = plan_mcp.cliente()
    try:
        servidores = {s["id"]: s for s in c.get("/api/mcp/servidores").json()["servidores"]}
        assert servidores["mcp_supabase"]["tiene_token"] is True
        hora = next(s for s in servidores.values() if s["comando"] == "uvx")
        assert any("mcp-server-time" in a for a in hora["args"])  # llegaron como `args`
        assert token not in c.get("/api/mcp/servidores").text
    finally:
        c.close()
    nav.sin_errores()
