# Changelog

All notable changes to Plan B are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Security
- The installer now downloads the pinned `uv` 0.13.9 release zip from GitHub and verifies its SHA256 before extracting it (no remote script is executed), instead of piping the moving latest script to `iex`; and the README says how to install `uv` yourself with `winget`.

### Docs
- README (EN/ES) states plainly that the Windows CI job is experimental (green on its latest run, installer not tried on a real Windows machine).
- Fix: the lock used for chat and project files is now an operating-system lock (flock / msvcrt), released automatically if the owner dies, so there are no orphan locks and two processes can no longer both recover the same stale lock.

## [0.1.2] - 2026-12-06

### Security
- The command validator now blocks shell wildcards that reach secret files (`cat .e*`, `cat .en?`, `cat * .*`, `cp .e* /tmp/x`, `curl -F f=@.e* ...`) the same way it blocks `cat .env`, and rates recursive searches (`grep -r`, `rg`, `ag`, `ack`) as dangerous in a project that contains secret files.
- Instructions found inside a project folder (`.planb/INSTRUCCIONES.md` of a cloned repository) are passed to the model as untrusted notes, no longer as the user's own instructions. Only instructions stored in Plan B's own data folder keep that priority.
- Continuous integration now audits the locked dependencies with `pip-audit`.

### Added
- A `planb` console command (`[project.scripts]`), so `uvx`/`pipx` can launch it.

### Fixed
- The ICO generator test compares the decoded images instead of the raw PNG bytes, so it no longer depends on the zlib or Pillow version.
- Test fixtures no longer use the author's first name; the installer no longer searches your disk for a `.env` (use `-ImportarClaves <path>`).

## [0.1.1] - 2026-12-05

### Added
- "Add your own AI": any OpenAI-compatible API (OpenAI, DeepSeek, Together AI, Fireworks, xAI, LM Studio, vLLM, LiteLLM, remote Ollama, proxies) can be added from Settings, Keys with the **＋ Agregar IA** form, with templates, "Detectar modelos" and "Probar y guardar", or from the command line with `python -m planb agregar-ia` and `python -m planb quitar-ia`. They join the model selector, failover, health and Compare like the built-in providers.
- New API routes: `GET` and `POST /api/proveedores-propios`, `POST /api/proveedores-propios/detectar` and `DELETE /api/proveedores-propios/<id>`.
- Up to 20 own providers, stored without their key in `proveedores_propios.json`; keys go to the usual key store as `PLANB_KEY_<ID>`.
- New tests: `tests/test_propios.py` and `tests/test_ataques_propios.py` (credentials in the URL, `file:`, `ftp:`, `javascript:` and non-loopback `http:` schemes, SSRF to cloud metadata addresses in every spelling, hostile ids, corrupt JSON, key leaks into logs, audit and responses, sensitive projects).
- README badges and a Linux/macOS quick start.

### Security
- Dependencies bumped for known advisories (pypdf, certifi, opentelemetry-api).
- An own provider counts as local, and so usable in sensitive projects, only if you mark it local and its address is `localhost`, `127.0.0.1` or `::1`. Environment variables cannot redirect it, and a stored "local" flag on a non-loopback address is ignored at load time and refused at connection time.
- `redactar` and every error now also mask the keys of your own providers.

### Changed
- The hostile-input redaction timing test now measures CPU time, so a stalled shared CI runner no longer fails it.
- Docs: attack table rows that were only checked by hand in a browser are now marked as such.
- The service worker cache is now `planb-shell-v4` and includes `js/propios.js`.

## [0.1.0] - 2026-12-05

First public release.

### Added
- Local chat and agent server on `127.0.0.1:8765`, installable as an app (PWA) and pinnable to the taskbar.
- Provider failover across Groq, Gemini, Mistral, Cohere, Cloudflare Workers AI, OpenRouter, NVIDIA and local Ollama, with per-model health indicators.
- Chat, Agent and Compare modes; per-project instructions, chats and full-text search.
- Approval cards for every write, edit and command, with signed details, diffs, risk levels and a hard blocklist.
- Connectors: local office files, Google (Gmail, Calendar, Drive, Sheets, with the user's own OAuth client) and MCP servers.
- "Sensitive" projects that only talk to local Ollama models.
- Full English and Spanish documentation, including the security threat model with 15 documented attacks and their tests.
- Windows installer scripts, uninstaller and reproducible packaging script.

### Known limits
- Not yet tested on a real Windows machine, with real Google accounts or with real MCP servers; see [SECURITY.md](SECURITY.md).
- The user interface is in Spanish only.

[Unreleased]: https://github.com/TomasArancibia1/planb-ia/compare/v0.1.2...HEAD
[0.1.2]: https://github.com/TomasArancibia1/planb-ia/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/TomasArancibia1/planb-ia/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/TomasArancibia1/planb-ia/releases/tag/v0.1.0
