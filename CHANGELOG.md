# Changelog

All notable changes to Plan B are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

## [0.1.1] - 2026-12-05

### Security
- Dependencies bumped for known advisories (pypdf, certifi, opentelemetry-api).

### Changed
- Test: the hostile-input redaction timing test now measures CPU time, so a stalled shared CI runner no longer fails it.
- Docs: attack table rows that were only checked by hand in a browser are now marked as such; README badges and a Linux/macOS quick start.

### Added

- "Add your own AI": any OpenAI-compatible API (OpenAI, DeepSeek, Together AI, Fireworks, xAI, LM Studio, vLLM, LiteLLM, remote Ollama, proxies) can be added from Settings, Keys with the **＋ Agregar IA** form, with templates, "Detectar modelos" and "Probar y guardar", or from the command line with `python -m planb agregar-ia` and `python -m planb quitar-ia`. They join the model selector, failover, health and Compare like the built-in providers.
- New API routes: `GET` and `POST /api/proveedores-propios`, `POST /api/proveedores-propios/detectar` and `DELETE /api/proveedores-propios/<id>`.
- Up to 20 own providers, stored without their key in `proveedores_propios.json`; keys go to the usual key store as `PLANB_KEY_<ID>`.
- New tests: `tests/test_propios.py` and `tests/test_ataques_propios.py` (credentials in the URL, `file:`, `ftp:`, `javascript:` and non-loopback `http:` schemes, SSRF to cloud metadata addresses in every spelling, hostile ids, corrupt JSON, key leaks into logs, audit and responses, sensitive projects).

### Security
- An own provider counts as local, and so usable in sensitive projects, only if you mark it local and its address is `localhost`, `127.0.0.1` or `::1`. Environment variables cannot redirect it, and a stored "local" flag on a non-loopback address is ignored at load time and refused at connection time.
- `redactar` and every error now also mask the keys of your own providers.

### Changed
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
