"""Pruebas de config.py: carpeta de datos, registro, claves, config.json."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from planb import config
from planb.config import ErrorConfig

CENTINELA = "gsk_CENTINELA_9f3a1c77d2e84b60aa55"


# --- carpeta de datos ---------------------------------------------------------------------


def test_home_usa_planb_home(aislar_planb):
    assert config.home() == aislar_planb


def test_home_por_defecto_es_dot_planb_en_el_perfil(monkeypatch, tmp_path):
    monkeypatch.delenv("PLANB_HOME")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert config.home() == tmp_path / ".planb"


def test_home_expande_la_tilde(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("PLANB_HOME", "~/datos")
    assert config.home() == tmp_path / "datos"


# --- registro -----------------------------------------------------------------------------

SPEC = {
    "groq": ("https://api.groq.com/openai/v1", "GROQ_API_KEY", "openai/gpt-oss-120b"),
    "gemini": (
        "https://generativelanguage.googleapis.com/v1beta/openai/",
        "GEMINI_API_KEY",
        "gemini-3.5-flash-lite",
    ),
    "mistral": ("https://api.mistral.ai/v1", "MISTRAL_API_KEY", "ministral-8b-2512"),
    "cohere": ("https://api.cohere.ai/compatibility/v1", "COHERE_API_KEY", "command-a-03-2025"),
    "cloudflare": (
        "https://api.cloudflare.com/client/v4/accounts/{CLOUDFLARE_ACCOUNT_ID}/ai/v1",
        "CLOUDFLARE_API_TOKEN",
        "@cf/meta/llama-3.3-70b-instruct-fp8-fast",
    ),
    "openrouter": (
        "https://openrouter.ai/api/v1",
        "OPENROUTER_API_KEY",
        "apodex/apodex-1.1-mini:free",
    ),
    "nvidia": (
        "https://integrate.api.nvidia.com/v1",
        "NVIDIA_API_KEY",
        "nvidia/nemotron-3-super-120b-a12b",
    ),
    "ollama": ("http://localhost:11434/v1", None, "qwen3:4b"),
    "omniroute": ("http://localhost:20128/v1", "OMNIROUTE_API_KEY", "auto"),
}


def test_registro_tiene_los_nueve_proveedores_del_spec():
    assert list(config.PROVEEDORES) == list(SPEC)
    for pid, (base, var, modelo) in SPEC.items():
        p = config.PROVEEDORES[pid]
        assert (p.base, p.variable_clave, p.modelo) == (base, var, modelo)
        assert p.id == pid
        assert p.nombre
        assert p.modelo in p.modelos_sugeridos


def test_solo_ollama_es_local():
    assert [p.id for p in config.PROVEEDORES.values() if p.local] == ["ollama"]


def test_tools_solo_es_true_donde_la_documentacion_lo_confirma():
    tools = {pid: p.tools for pid, p in config.PROVEEDORES.items()}
    assert tools["groq"] is True and tools["gemini"] is True
    assert tools["cloudflare"] is None and tools["openrouter"] is None and tools["nvidia"] is None
    assert all(v in (True, False, None) for v in tools.values())


def test_nota_de_datos_es_prudente_y_trae_url_oficial():
    for p in config.PROVEEDORES.values():
        assert p.nota_datos
        if p.local:
            assert "no sale" in p.nota_datos
            continue
        assert "pueden usar" in p.nota_datos and "verificar en" in p.nota_datos
        assert p.datos_url and p.datos_url.startswith("https://") and p.datos_url in p.nota_datos


def test_nvidia_queda_marcada_como_no_verificada():
    p = config.PROVEEDORES["nvidia"]
    assert p.datos_revisado is None and "(verificar)" in p.nota_datos


def test_limites_solo_donde_hay_fuente_oficial():
    con_limite = {pid for pid, p in config.PROVEEDORES.items() if p.limites}
    assert con_limite == {"cloudflare", "openrouter"}
    for pid in con_limite:
        assert "https://" in config.PROVEEDORES[pid].limites
        assert "2026-10-07" in config.PROVEEDORES[pid].limites


def test_variables_conocidas_coinciden_con_las_del_conector():
    assert set(config.VARIABLES_CONOCIDAS) == {
        "GROQ_API_KEY",
        "GEMINI_API_KEY",
        "MISTRAL_API_KEY",
        "COHERE_API_KEY",
        "CLOUDFLARE_API_TOKEN",
        "CLOUDFLARE_ACCOUNT_ID",
        "OPENROUTER_API_KEY",
        "NVIDIA_API_KEY",
        "OMNIROUTE_API_KEY",
    }


# --- orden de búsqueda de claves ----------------------------------------------------------


def test_orden_entorno_luego_home_luego_local(monkeypatch, aislar_planb, tmp_path):
    monkeypatch.delenv("PLANB_IGNORAR_ENV_LOCAL")
    local = tmp_path / "proyecto"
    local.mkdir()
    monkeypatch.chdir(local)
    aislar_planb.mkdir()
    (aislar_planb / ".env").write_text("GROQ_API_KEY=desde_home\nGEMINI_API_KEY=gem_home\n")
    (local / ".env").write_text("GROQ_API_KEY=desde_local\nMISTRAL_API_KEY=mis_local\n")

    assert config._valor("GROQ_API_KEY") == "desde_home"
    assert config._valor("MISTRAL_API_KEY") == "mis_local"
    monkeypatch.setenv("GROQ_API_KEY", "desde_entorno")
    assert config._valor("GROQ_API_KEY") == "desde_entorno"
    assert config.origen_clave("groq") == "entorno"
    assert config.origen_clave("gemini") == "planb"
    assert config.origen_clave("mistral") == "local"
    assert config.origen_clave("cohere") is None


def test_el_env_local_se_ignora_con_la_variable_de_pruebas(monkeypatch, aislar_planb, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("GROQ_API_KEY=local\n")
    assert config.configurada("groq") is False


def test_valores_vacios_no_cuentan(monkeypatch, aislar_planb):
    aislar_planb.mkdir()
    (aislar_planb / ".env").write_text("GROQ_API_KEY=\nGEMINI_API_KEY=   \n")
    monkeypatch.setenv("MISTRAL_API_KEY", "  ")
    assert not any(config.configurada(p) for p in ("groq", "gemini", "mistral"))


def test_env_con_bom_y_comillas(aislar_planb):
    aislar_planb.mkdir()
    (aislar_planb / ".env").write_bytes('﻿GROQ_API_KEY="con_comillas"\n'.encode())
    assert config._leer_clave("groq").revelar() == "con_comillas"


def test_el_env_no_interpola_variables(aislar_planb):
    aislar_planb.mkdir()
    (aislar_planb / ".env").write_text("GROQ_API_KEY=abc${HOME}def\n")
    assert config._leer_clave("groq").revelar() == "abc${HOME}def"


def test_configurada_exige_todo_lo_necesario(monkeypatch):
    assert config.configurada("ollama") is True
    assert config.configurada("groq") is False
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "tok_cloudflare_123456")
    assert config.configurada("cloudflare") is False
    assert config.variables_faltantes("cloudflare") == ["CLOUDFLARE_ACCOUNT_ID"]
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "0123456789abcdef")
    assert config.configurada("cloudflare") is True


def test_proveedor_desconocido_da_error_de_tres_partes():
    with pytest.raises(ErrorConfig) as e:
        config.configurada("openai")
    assert e.value.que and e.value.por_que and e.value.como


# --- escritura segura de claves -----------------------------------------------------------


def leer_env() -> str:
    return (config.home() / ".env").read_text(encoding="utf-8")


def test_guardar_crea_el_archivo_y_la_clave_se_lee(monkeypatch):
    config.guardar_variable("GROQ_API_KEY", CENTINELA)
    assert leer_env() == f"GROQ_API_KEY={CENTINELA}\n"
    assert config.configurada("groq")
    assert config._leer_clave("groq").revelar() == CENTINELA


@pytest.mark.skipif(
    os.name == "nt", reason="chmod no restringe lectura en Windows (verificar en Windows)"
)
def test_permisos_restringidos():
    config.guardar_variable("GROQ_API_KEY", CENTINELA)
    modo_archivo = stat.S_IMODE((config.home() / ".env").stat().st_mode)
    modo_carpeta = stat.S_IMODE(config.home().stat().st_mode)
    assert modo_archivo == 0o600
    assert modo_carpeta == 0o700


def test_conserva_comentarios_variables_ajenas_y_orden(aislar_planb):
    aislar_planb.mkdir()
    original = (
        "# mis claves\n"
        "OTRA_COSA=hola mundo\n"
        "\n"
        "GROQ_API_KEY=vieja\n"
        "# GEMINI_API_KEY=comentada_no_se_toca\n"
        "ZZZ=1\n"
    )
    (aislar_planb / ".env").write_text(original)
    config.guardar_variable("GROQ_API_KEY", "nueva_clave_123")
    config.guardar_variable("GEMINI_API_KEY", "gem_clave_456")
    assert leer_env() == (
        "# mis claves\n"
        "OTRA_COSA=hola mundo\n"
        "\n"
        "GROQ_API_KEY=nueva_clave_123\n"
        "# GEMINI_API_KEY=comentada_no_se_toca\n"
        "ZZZ=1\n"
        "GEMINI_API_KEY=gem_clave_456\n"
    )


def test_agrega_salto_de_linea_si_el_archivo_no_lo_tenia(aislar_planb):
    aislar_planb.mkdir()
    (aislar_planb / ".env").write_text("A=1")
    config.guardar_variable("GROQ_API_KEY", "clave_larga_123")
    assert leer_env() == "A=1\nGROQ_API_KEY=clave_larga_123\n"


def test_conserva_crlf_y_bom(aislar_planb):
    aislar_planb.mkdir()
    (aislar_planb / ".env").write_bytes("﻿A=1\r\nGROQ_API_KEY=vieja\r\n".encode())
    config.guardar_variable("GROQ_API_KEY", "nueva_clave_1")
    config.guardar_variable("GEMINI_API_KEY", "gem_clave_2")
    crudo = (config.home() / ".env").read_bytes().decode("utf-8")
    assert crudo == "A=1\r\nGROQ_API_KEY=nueva_clave_1\r\nGEMINI_API_KEY=gem_clave_2\r\n"


def test_reemplaza_la_linea_con_export_y_quita_duplicados(aislar_planb):
    aislar_planb.mkdir()
    (aislar_planb / ".env").write_text("export GROQ_API_KEY=a\nX=1\nGROQ_API_KEY=b\n")
    config.guardar_variable("GROQ_API_KEY", "unica_clave_9")
    assert leer_env() == "export GROQ_API_KEY=unica_clave_9\nX=1\n"


def test_valor_con_simbolos_se_entrecomilla_y_se_relee_igual():
    valor = "ab#cd$ef(gh)&ij;kl|mn%"
    config.guardar_variable("GROQ_API_KEY", valor)
    assert leer_env() == f"GROQ_API_KEY='{valor}'\n"
    assert config._leer_clave("groq").revelar() == valor


@pytest.mark.parametrize(
    "malo",
    [
        "",
        "   ",
        "con espacio",
        "salto\nde linea",
        "tab\tx",
        "comilla'simple",
        "barra\\invertida",
        "x" * 3000,
        "nul\x00",
    ],
)
def test_rechaza_valores_que_no_son_una_clave(malo):
    with pytest.raises(ErrorConfig) as e:
        config.guardar_variable("GROQ_API_KEY", malo)
    assert e.value.que and e.value.por_que and e.value.como
    assert not (config.home() / ".env").exists()


def test_rechaza_variables_desconocidas():
    for var in ("PATH", "OPENAI_API_KEY", "groq_api_key", ""):
        with pytest.raises(ErrorConfig):
            config.guardar_variable(var, "valor_largo_123")
        with pytest.raises(ErrorConfig):
            config.borrar_variable(var)


def test_borrar_quita_todas_las_lineas_y_conserva_el_resto(aislar_planb):
    aislar_planb.mkdir()
    (aislar_planb / ".env").write_text("# c\nGROQ_API_KEY=a\nB=2\nGROQ_API_KEY=b\n")
    config.borrar_variable("GROQ_API_KEY")
    assert leer_env() == "# c\nB=2\n"
    assert not config.configurada("groq")


def test_borrar_sin_archivo_no_falla():
    config.borrar_variable("GROQ_API_KEY")
    assert not (config.home() / ".env").exists()


def test_escritura_atomica_no_deja_temporales_ni_pierde_el_original(monkeypatch, aislar_planb):
    aislar_planb.mkdir()
    (aislar_planb / ".env").write_text("GROQ_API_KEY=original_123\n")

    def falla(*a, **k):
        raise OSError("disco lleno simulado")

    monkeypatch.setattr(Path, "replace", falla)
    with pytest.raises(OSError):
        config.guardar_variable("GROQ_API_KEY", "nueva_clave_456")
    assert leer_env() == "GROQ_API_KEY=original_123\n"
    assert [p.name for p in aislar_planb.iterdir()] == [".env"]


def test_escritura_sigue_el_enlace_simbolico_del_env(aislar_planb, tmp_path):
    aislar_planb.mkdir()
    real = tmp_path / "real.env"
    real.write_text("A=1\n")
    try:
        (aislar_planb / ".env").symlink_to(real)
    except (OSError, NotImplementedError):
        pytest.skip("este sistema no permite enlaces simbólicos")
    config.guardar_variable("GROQ_API_KEY", "clave_por_enlace_1")
    assert (aislar_planb / ".env").is_symlink()
    assert real.read_text() == "A=1\nGROQ_API_KEY=clave_por_enlace_1\n"


def test_la_carpeta_de_datos_imposible_da_error_de_tres_partes(monkeypatch, tmp_path):
    archivo = tmp_path / "no_es_carpeta"
    archivo.write_text("x")
    monkeypatch.setenv("PLANB_HOME", str(archivo / "dentro"))
    with pytest.raises(ErrorConfig) as e:
        config.guardar_variable("GROQ_API_KEY", "clave_larga_123")
    assert "PLANB_HOME" in e.value.como


# --- importar claves ----------------------------------------------------------------------


def test_importar_copia_solo_las_conocidas(tmp_path):
    origen = tmp_path / "viejo.env"
    origen.write_text(
        f"GROQ_API_KEY={CENTINELA}\nGEMINI_API_KEY=\nOPENAI_API_KEY=sk-no-se-copia\n"
        "SECRETO=tampoco\nCLOUDFLARE_ACCOUNT_ID=0123456789abcdef\nMISTRAL_API_KEY='con espacio'\n"
    )
    r = config.importar_claves(origen)
    assert r["importadas"] == ["GROQ_API_KEY", "CLOUDFLARE_ACCOUNT_ID"]
    assert r["invalidas"] == ["MISTRAL_API_KEY"]
    assert r["ignoradas"] == 2
    assert CENTINELA not in json.dumps(r)
    destino = leer_env()
    assert "OPENAI" not in destino and "SECRETO" not in destino and "MISTRAL" not in destino
    assert config.configurada("groq")


def test_importar_preserva_lo_que_ya_habia(aislar_planb, tmp_path):
    aislar_planb.mkdir()
    (aislar_planb / ".env").write_text(
        "# mío\nGEMINI_API_KEY=ya_estaba_123\n", encoding="utf-8", newline="\n"
    )
    origen = tmp_path / "o.env"
    origen.write_text("GROQ_API_KEY=otra_clave_999\n", encoding="utf-8", newline="\n")
    config.importar_claves(str(origen))
    assert leer_env() == "# mío\nGEMINI_API_KEY=ya_estaba_123\nGROQ_API_KEY=otra_clave_999\n"


def test_importar_archivo_inexistente_da_tres_partes(tmp_path):
    with pytest.raises(ErrorConfig) as e:
        config.importar_claves(tmp_path / "no_existe.env")
    assert e.value.que and e.value.por_que and e.value.como


# --- las claves no salen ------------------------------------------------------------------


def test_secreto_no_se_deja_imprimir():
    s = config._leer_clave("groq")
    assert s is None
    config.guardar_variable("GROQ_API_KEY", CENTINELA)
    s = config._leer_clave("groq")
    for texto in (repr(s), str(s), f"{s}", f"{s!r}", "%s" % s, format(s, ">20")):  # noqa: UP031
        assert CENTINELA not in texto
    with pytest.raises(TypeError):
        import pickle

        pickle.dumps(s)


def test_ninguna_funcion_publica_devuelve_la_clave(monkeypatch):
    config.guardar_variable("GROQ_API_KEY", CENTINELA)
    monkeypatch.setenv("COHERE_API_KEY", CENTINELA + "_c")
    config.guardar_config({"modelos": {"groq": "x"}})
    publicas = {
        "configurada": [config.configurada(p) for p in config.PROVEEDORES],
        "origen": [config.origen_clave(p) for p in config.PROVEEDORES],
        "faltan": [config.variables_faltantes(p) for p in config.PROVEEDORES],
        "config": config.cargar_config(),
        "registro": [repr(p) for p in config.PROVEEDORES.values()],
        "modelo": [config.modelo_elegido(p) for p in config.PROVEEDORES],
        "importar": None,
    }
    assert CENTINELA not in json.dumps(publicas, default=str)
    privadas_exportadas = [n for n in config.__all__ if n.startswith("_")]
    assert privadas_exportadas == []


def test_los_errores_borran_la_clave_si_el_servidor_la_repite(monkeypatch):
    config.guardar_variable("GROQ_API_KEY", CENTINELA)
    e = ErrorConfig("Falló", f"El servidor dijo: clave {CENTINELA} inválida", "Cámbiala")
    assert CENTINELA not in str(e) and CENTINELA not in repr(e) and CENTINELA not in e.por_que
    assert "***" in e.por_que


# --- config.json --------------------------------------------------------------------------


def test_config_por_defecto():
    cfg = config.cargar_config()
    assert cfg == {
        "prioridad": list(config.PROVEEDORES),
        "salto_automatico": True,
        "modelos": {},
        "tema": "auto",
        "comando_timeout_s": 60,
    }
    assert cfg["prioridad"][-2:] == ["ollama", "omniroute"]


def test_guardar_config_parcial_y_persistencia():
    r = config.guardar_config({"tema": "oscuro", "comando_timeout_s": 120})
    assert r["tema"] == "oscuro" and r["comando_timeout_s"] == 120 and r["salto_automatico"] is True
    assert json.loads((config.home() / "config.json").read_text())["tema"] == "oscuro"
    assert config.cargar_config() == r


def test_prioridad_se_completa_y_quita_repetidos():
    r = config.guardar_config({"prioridad": ["nvidia", "groq", "nvidia"]})
    assert r["prioridad"][:2] == ["nvidia", "groq"]
    assert sorted(r["prioridad"]) == sorted(config.PROVEEDORES)
    assert len(r["prioridad"]) == len(config.PROVEEDORES)


def test_modelo_elegido_cae_al_de_partida():
    assert config.modelo_elegido("groq") == "openai/gpt-oss-120b"
    config.guardar_config({"modelos": {"groq": "llama-3.3-70b-versatile"}})
    assert config.modelo_elegido("groq") == "llama-3.3-70b-versatile"
    assert config.modelo_elegido("gemini") == "gemini-3.5-flash-lite"


@pytest.mark.parametrize(
    "parcial",
    [
        {"prioridad": "groq"},
        {"prioridad": ["groq", "openai"]},
        {"prioridad": [1, 2]},
        {"salto_automatico": "si"},
        {"salto_automatico": 1},
        {"modelos": ["groq"]},
        {"modelos": {"openai": "gpt"}},
        {"modelos": {"groq": ""}},
        {"modelos": {"groq": "con espacio"}},
        {"modelos": {"groq": "x" * 300}},
        {"modelos": {"groq": 5}},
        {"tema": "rojo"},
        {"comando_timeout_s": 0},
        {"comando_timeout_s": 301},
        {"comando_timeout_s": True},
        {"comando_timeout_s": "60"},
        {"desconocido": 1},
    ],
)
def test_guardar_config_rechaza_lo_invalido_y_no_toca_el_archivo(parcial):
    config.guardar_config({"tema": "claro"})
    antes = (config.home() / "config.json").read_text()
    with pytest.raises(ErrorConfig) as e:
        config.guardar_config(parcial)
    assert e.value.que and e.value.por_que and e.value.como
    assert (config.home() / "config.json").read_text() == antes


def test_guardar_config_no_atomico_no_deja_temporales():
    config.guardar_config({"tema": "claro"})
    assert sorted(p.name for p in config.home().iterdir()) == ["config.json"]


def test_config_json_danado_se_respalda_y_se_usan_valores_por_defecto():
    config.home().mkdir(parents=True)
    (config.home() / "config.json").write_text("{esto no es json")
    assert config.cargar_config()["tema"] == "auto"
    assert (config.home() / "config.json.corrupto").read_text() == "{esto no es json"
    assert config.guardar_config({"tema": "claro"})["tema"] == "claro"


def test_config_json_con_un_campo_dañado_conserva_los_demas():
    config.home().mkdir(parents=True)
    (config.home() / "config.json").write_text(
        json.dumps({"tema": "rojo", "salto_automatico": False})
    )
    cfg = config.cargar_config()
    assert cfg["tema"] == "auto" and cfg["salto_automatico"] is False


def test_guardar_config_conserva_las_claves_ajenas_como_la_salud():
    config._escribir_salud({"groq": [{"t": 1.0, "ok": True, "s": 0.5, "k": None}]})
    config.guardar_config({"tema": "oscuro"})
    datos = json.loads((config.home() / "config.json").read_text())
    assert datos["salud"]["groq"][0]["ok"] is True and datos["tema"] == "oscuro"


def test_salud_leida_se_valida_y_se_recorta_a_veinte():
    entradas = [
        {"t": float(i), "ok": i % 2 == 0, "s": 0.1, "k": None if i % 2 == 0 else "server"}
        for i in range(30)
    ]
    entradas.append({"t": "mal", "ok": True})
    entradas.append("basura")
    config._escribir_salud({"groq": entradas, "openai": entradas})
    salud = config._leer_salud()
    assert list(salud) == ["groq"]
    assert len(salud["groq"]) == 20
    assert salud["groq"][-1]["t"] == 29.0


def test_ruta_de_config_respeta_pathlib():
    assert isinstance(config.home(), Path)
