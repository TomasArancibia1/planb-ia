> 🇨🇱 Versión en español: [README.es.md](README.es.md) · 🇬🇧 This is the English version.

[![CI](https://github.com/TomasArancibia1/planb-ia/actions/workflows/ci.yml/badge.svg)](https://github.com/TomasArancibia1/planb-ia/actions/workflows/ci.yml) [![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE) ![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)

# Plan B

**A local, free-model fallback for when your Claude tokens run out.** Plan B is a chat and coding agent that runs entirely on your own computer, uses free and open models, works on your project folders, and asks for your permission before it touches a file or runs a command.

It runs only on your machine, at `127.0.0.1:8765`, and opens as its own app that you can pin to the taskbar.

**Quick start (Linux / macOS):** `git clone https://github.com/TomasArancibia1/planb-ia && cd planb-ia && uv sync && uv run python -m planb`, then open the printed link. Windows has a one-click installer (below).

Status: 2,600+ automated tests on Linux with fake providers (see `tests/`); browser behaviour was checked by hand in Chromium. Anything that could not be tested without a real Windows machine or real API keys is marked "(verify on Windows)" or "(verify)" below. We say so explicitly instead of claiming more than we measured. A Windows CI job runs the same suite (about 40 POSIX-only tests are skipped there) and was green on its latest run, but it is kept marked experimental because only a few runs back it and the installer itself has not been tried on a real Windows machine; Windows is the target platform, so treat the installer as beta.

## Why it exists

Premium coding assistants have usage limits. When you hit one in the middle of a task, you either stop or you start pasting code into a free chat that can neither see your project nor change it. Plan B closes that gap:

- **Automatic failover across providers.** If a model fails before answering, Plan B moves to the next one on your list (Groq, Gemini, Mistral, Cohere, Cloudflare Workers AI, OpenRouter, NVIDIA, or a local Ollama model). A green, amber or red dot next to each model shows its recent health.
- **An agent you can trust with your files.** The model proposes, you approve. Every write, edit and command shows the exact diff or command, the reason the model gave, and the risk level. Nothing runs without a click.
- **Security treated as the main feature.** The threat model assumes that the model is untrusted, that the files it reads are untrusted, and that only you give orders. See [SECURITY.md](SECURITY.md) for what it protects, what it does not, and how each claim is tested.
- **Sensitive projects stay local.** A project marked "sensitive" only talks to Ollama, on your own PC.

## Install

Requirements: Windows 11 (64-bit x64), internet access and about 500 MB of free disk space. You do not need to be an administrator. On ARM64 Windows, install `uv` yourself first (`winget install --id=astral-sh.uv -e`); the installer only downloads `uv` automatically for x64.

1. Download the source zip from the Releases page (or clone the repository) and unzip it into a folder you will not move, for example `C:\Users\your-name\PlanB`.
2. Double-click `Instalar Plan B.bat` ("Install Plan B"). If Windows shows a blue warning, click "More info" and then "Run anyway".

Do not open `instalar.ps1` by double-clicking it: Windows opens it in Notepad instead of running it. If you prefer the terminal, open PowerShell in that folder and run:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\instalar.ps1
```

The script installs `uv` if it is missing (downloading Astral's pinned release 0.13.9 from GitHub and checking its SHA256 before extracting it, with no remote script executed; or install it yourself first with `winget install --id=astral-sh.uv -e`), creates the Python 3.12 environment, prepares your data folder `%USERPROFILE%\.planb`, and creates the "Plan B" shortcut on the desktop and in the Start menu. It does not search for `.env` files on its own: to copy keys, run it with `-ImportarClaves C:\path\to\.env` (it never prints them). At the end it asks whether Plan B should start automatically when you sign in (default: no). (verify on Windows)

If you prefer to copy your keys by hand: `.\.venv\Scripts\python.exe -m planb importar-claves C:\path\to\.env`. It only copies the variables that Plan B knows.

On Linux the core also runs, and it is what the test suite exercises (`uv sync`, then `uv run python -m planb`); macOS is untested. The installer, the shortcuts and DPAPI secret encryption are Windows-specific.

## Open

Double-click "Plan B" on the desktop. That starts the server without a console window and opens the browser already signed in. The first time, Plan B walks you through three steps: paste a free API key, check that it answers, and pick a folder as your project.

If it was already running, the shortcut just opens the browser. If port 8765 is used by another program, Plan B says so and stops; it never switches ports on its own.

## Install it as an app and pin it to the taskbar

Once installed as an app, Plan B opens in its own window, with no address bar. The server must be running: open it first with the shortcut, or enable start-on-sign-in.

- Edge: "Settings and more" menu, "More tools", "Apps", "Install this site as an app" (verified in Microsoft's help).
- Chrome: three-dot menu, "Cast, save, and share", "Install page as app" (verified in Google's help).
- Pin: with the app open, right-click its icon in the taskbar and choose "Pin to taskbar" (verify on Windows). In Edge you can also open `edge://apps`, click "Details" on the Plan B card and choose "Pin to taskbar" (verified in Microsoft's help).

If you open the app and see "Plan B is not responding" (the app's message is in Spanish: «Plan B no responde»), the server is not running: use the "Plan B" shortcut.

## Use

- **Keys:** Settings, Keys. You type them once and they are never shown again. Cloudflare also needs the account ID. You can also [add your own AI](#add-your-own-ai).
- **Modes:** *Chat* converses; *Agent* reads your project and proposes changes; *Compare* sends the same question to 2 or 3 models and you pick the answer.
- **Automatic failover:** if a model fails before answering, Plan B moves to the next one on your list. The green, amber or red dot next to the model shows its recent health.
- **Projects:** a folder on your disk. Plan B does not copy or move your files; it keeps chats and instructions in the `.planb` subfolder of that folder. With "sensitive", the project only talks to Ollama, on your PC.
- **Approvals:** writing, editing and running commands ask for permission every time. The card shows the exact diff or command, the reason the model gave, and the risk. Deny is what happens if you press Esc or if 5 minutes pass.
- **Shortcuts:** `Ctrl+K` searches files and chats across all projects, `Ctrl+Enter` sends, `Esc` closes.

Before approving anything big, read [SECURITY.md](SECURITY.md): it explains what Plan B protects and what it does not.

> The user interface is currently in Spanish. The documentation, the code comments and the security model are being maintained in both languages; translations of the interface are welcome (see [CONTRIBUTING.md](CONTRIBUTING.md)).

## Add your own AI

Plan B works with any API compatible with OpenAI: OpenAI, DeepSeek, Together AI, Fireworks, xAI, LM Studio, vLLM, LiteLLM, Ollama on another computer, a proxy of your own, and so on. You do not touch any code.

1. Open **Settings, Keys** and press **＋ Agregar IA** ("Add AI").
2. Pick a template (it fills in the address when it is known for sure: OpenAI, DeepSeek, Together AI, Fireworks, xAI, LM Studio) or choose "Otro compatible con OpenAI" and type the base URL your provider gives you, without `/chat/completions`.
3. Type a name, paste the key (leave it empty if the server needs none) and write the model name, or press **Detectar modelos** to choose it from the server's own list. Plan B does not guess model names.
4. Press **Probar y guardar**. Plan B saves it, sends one minimal request and shows green (it answered) or red (the exact reason). You can fix the form and press it again. The AI then appears in the model selector, in the failover list and in Compare, like the built-in ones. **Quitar** deletes it together with its key.

From the command line (the key is read from standard input or typed hidden, never as an argument):

```powershell
"sk-your-key" | python -m planb agregar-ia --id deepseek --nombre "DeepSeek" --url https://api.deepseek.com --modelo MODEL_NAME --clave-stdin
python -m planb agregar-ia --id lmstudio --nombre "LM Studio" --url http://127.0.0.1:1234/v1 --modelo MODEL_NAME --sin-clave --local
python -m planb quitar-ia deepseek
```

What to know:

- The data (without the key) lives in `proveedores_propios.json` in the data folder; the key lives where all keys live, in the variable `PLANB_KEY_<ID>` (for example `PLANB_KEY_DEEPSEEK`). Up to 20 AIs.
- The address must be `https://`. `http://` is accepted only for `localhost`, `127.0.0.1` or `::1`. Addresses with user and password inside, with `?` or `#`, link-local addresses and cloud metadata addresses (such as `169.254.169.254`) are rejected.
- **The address you type receives everything you send and your key.** Plan B cannot tell what that server does with your data. Add only services you trust.
- **Sensitive projects never use your own AIs**, except one that you mark "Corre en mi PC" and whose address is `localhost`, `127.0.0.1` or `::1`. Do not mark as local a program that forwards to the cloud.
- If Plan B is already open, an AI added from the command line shows up when you reload the page.

## Connectors

"Connectors" screen (sidebar, or Settings). A connector gives the model tools from a service; in Agent mode they appear as `<connector>_<tool>`.

- **Included:** Local office (Excel, CSV, Word, PDF and PowerPoint files in the project folder; no account needed) and Google (Gmail, Calendar, Drive, Sheets; needs your own OAuth client ID and secret, see [docs/GOOGLE_GUIDE.md](docs/GOOGLE_GUIDE.md)). **MCP servers** can be added on the same screen, and each one appears as a connector.
- **Permissions:** a connector only exists for the model if it is connected and active. Reading follows your per-connector policy (automatic only for local office; the others ask by default). Writing and sending ask for your permission every time, with the exact content (recipients, subject, body, cells before and after).
- **Secrets:** tokens and keys live in `%USERPROFILE%\.planb\secretos`, encrypted with DPAPI on Windows. Outside Windows they are stored as plain text with 0600 permissions and Plan B warns about it in the log. Disconnecting deletes them.
- **What it does not do:** it deletes nothing in your external services (that tool does not exist), it does not use a disabled connector, and in a "sensitive" project only local office works.
- Tested with fake services; real Google, DPAPI on Windows and real MCP servers were not tested in the development environment (verify on Windows with your own accounts).

## If something fails

| What you see | Why it happens | How to fix it |
|---|---|---|
| "Plan B is not responding" | The server is not running | Open the "Plan B" shortcut |
| "Your session was closed" | The browser cookie was deleted | Open Plan B with the shortcut: it signs you in automatically |
| "Port 8765 is busy" | Another program uses that port | Close it; in PowerShell, `Get-NetTCPConnection -LocalPort 8765` tells you which one it is |
| A provider shows red | 3 failures in a row: it rests for 5 minutes | Wait, or use Settings, "Test all configured" |
| "rejected the key" | Key copied wrong, expired or revoked | Create another one at the provider and paste it in Settings |
| Nothing happens when you open it | The server could not start | Look at the end of `%USERPROFILE%\.planb\planb.log` |

Useful commands, from the Plan B folder:

```powershell
.\.venv\Scripts\python.exe -m planb salud        # tests every provider that has a key
.\.venv\Scripts\python.exe -m planb reindexar    # rebuilds the search index
.\.venv\Scripts\python.exe -m planb detener      # stops the server
.\.venv\Scripts\python.exe -m planb abrir        # opens the browser if it is already running
```

## Uninstall

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\desinstalar.ps1
```

It stops the server, removes the shortcuts and deletes the `.venv` environment. It does not touch your projects. Your data (`%USERPROFILE%\.planb`, which holds the keys) stays unless you add `-BorrarDatos` and type `BORRAR` when it asks. To remove the installed app, do it from the browser: in Edge, `edge://apps`; in Chrome, `chrome://apps` (verify).

## For developers

```powershell
uv sync                    # includes the development dependencies
uv run pytest              # the whole suite, with fake providers
uv run ruff check . ; uv run ruff format --check .
python scripts/empaquetar.py   # builds planb-ia-entrega.zip and its .sha256
```

The app's data lives in `%USERPROFILE%\.planb` (on Linux, `~/.planb`); `PLANB_HOME` changes that folder. `PLANB_PUERTO` changes the port and exists only for tests: the installed app remembers the origin `127.0.0.1:8765`.

See [CONTRIBUTING.md](CONTRIBUTING.md) for how to contribute, [SECURITY.md](SECURITY.md) for the threat model and how to report a vulnerability, and [LICENSE](LICENSE) (MIT).
