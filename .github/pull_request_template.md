## What and why

## How it was tested
- [ ] `uv run ruff check .` and `uv run ruff format --check .`
- [ ] `uv run pytest -q` (new test for new behavior)
- Not tested (say so, for example "real Windows"):

## Checklist
- [ ] No secrets, personal data or personal paths in the diff
- [ ] Docs updated in both languages, or noted that a translation is needed
- [ ] Security-relevant code (`seguridad`, `herramientas`, `aprobaciones`, `agente`, `conectores`) has a test that fails without the change
