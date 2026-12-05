# Contributing to Plan B

Thanks for helping. Plan B is a local, security-first fallback assistant, so the bar for changes that touch files, commands, secrets or the network is high. Contributions in English or Spanish are both welcome.

## Quick start

```bash
git clone https://github.com/TomasArancibia1/planb-ia.git
cd planb-ia
uv sync --frozen          # Python 3.12+, installs runtime and dev dependencies
uv run ruff check .
uv run ruff format --check .
uv run pytest -q          # fake providers, no real keys needed
```

The browser end-to-end tests (`tests/test_e2e_conectores.py`) skip themselves when Playwright or Chromium is not available. Set `PLANB_CHROMIUM` to a Chromium folder to run them.

## What we care about most

1. **Security regressions.** Anything in `planb/seguridad.py`, `planb/herramientas.py`, `planb/aprobaciones.py`, `planb/agente.py` or `planb/conectores/` needs a test that fails without your change. Read [SECURITY.md](SECURITY.md) first: it lists what is enforced and what is deliberately out of scope.
2. **Honesty about what was tested.** If you could not test something (for example on real Windows), say so in the pull request and mark it "(verify)" in the docs, as the existing docs do.
3. **No real secrets, ever.** Tests use obviously fake values (`gsk_CENTINELA...`). Do not paste real keys, tokens, personal emails or machine paths into code, tests, issues or logs.
4. **Small, reviewable changes.** One concern per pull request; touch only the lines the change needs.

## Good first contributions

- Translating the user interface (currently Spanish) into English or other languages.
- New providers or updated model lists in `planb/data/catalogo_modelos.json` (include the provider's official source for the free-tier terms).
- More MCP presets in `planb/data/mcp_presets.json`, with an honest `advertencia` (warning) field.
- Windows testing and fixes: the suite runs on Linux; every report from a real Windows machine is valuable.
- New attack tests in the style of `tests/test_ataques.py`.

## Pull request checklist

- [ ] `uv run ruff check .` and `uv run ruff format --check .` pass.
- [ ] `uv run pytest -q` passes, with a new test for new behavior.
- [ ] Docs updated in both languages when user-facing behavior changes (`README.md` / `README.es.md`, `SECURITY.md` / `SEGURIDAD.md`, `docs/GOOGLE_GUIDE.md` / `docs/GUIA_GOOGLE.md`). If you only write one language, say so and a maintainer will translate.
- [ ] No secrets, personal data or absolute personal paths in the diff.

## Reporting vulnerabilities

Do not open a public issue. See "Reporting a vulnerability" in [SECURITY.md](SECURITY.md).

## Code style

Python 3.12, `ruff` with the rules in `pyproject.toml`, line length 100. Identifiers and user-facing messages are in Spanish for historical reasons; new code may use either, but keep each module consistent.
