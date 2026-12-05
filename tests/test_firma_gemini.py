"""Gemini 3 firma cada llamada de herramienta y exige recibirla de vuelta (verificado en vivo el
2026-10-08: sin ella responde HTTP 400 «Function call is missing a thought_signature»)."""

from __future__ import annotations

import json

from planb import config, proveedores


def _hist(extra=None):
    call = {
        "id": "c1",
        "type": "function",
        "function": {"name": "ejecutar_comando", "arguments": "{}"},
    }
    if extra is not None:
        call["extra_content"] = extra
    return [
        {"role": "user", "content": "hola"},
        {"role": "assistant", "content": None, "tool_calls": [call]},
        {"role": "tool", "tool_call_id": "c1", "content": "ok"},
    ]


def _prov(pid):
    return config.PROVEEDORES[pid]


def test_gemini_conserva_la_firma_real():
    real = {"google": {"thought_signature": "ABC"}}
    msgs = proveedores._mensajes_para(_prov("gemini"), _hist(real))
    assert msgs[1]["tool_calls"][0]["extra_content"] == real


def test_gemini_pone_firma_neutra_si_la_llamada_viene_de_otro_modelo():
    msgs = proveedores._mensajes_para(_prov("gemini"), _hist())
    assert (
        msgs[1]["tool_calls"][0]["extra_content"]["google"]["thought_signature"]
        == "skip_thought_signature_validator"
    )


def test_otros_proveedores_no_reciben_el_campo():
    real = {"google": {"thought_signature": "ABC"}}
    for pid in ("groq", "nvidia", "mistral"):
        msgs = proveedores._mensajes_para(_prov(pid), _hist(real))
        assert "extra_content" not in msgs[1]["tool_calls"][0]


def test_no_muta_el_historial_original():
    h = _hist()
    proveedores._mensajes_para(_prov("gemini"), h)
    assert "extra_content" not in h[1]["tool_calls"][0]


def test_el_lector_captura_la_firma_del_stream():
    ll = proveedores._Llamadas()
    ll.alimentar(
        [
            {
                "index": 0,
                "id": "x1",
                "function": {"name": "leer", "arguments": json.dumps({"a": 1})},
                "extra_content": {"google": {"thought_signature": "SIG"}},
            }
        ]
    )
    (c,) = ll.completas()
    assert c["extra_content"]["google"]["thought_signature"] == "SIG"
    assert c["args"] == {"a": 1}


def test_sin_firma_no_aparece_la_clave():
    ll = proveedores._Llamadas()
    ll.alimentar([{"index": 0, "id": "x", "function": {"name": "n", "arguments": "{}"}}])
    (c,) = ll.completas()
    assert "extra_content" not in c
