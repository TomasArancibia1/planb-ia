> 🇬🇧 English version: [README.md](README.md) · 🇨🇱 Esta es la versión en español.

[![CI](https://github.com/TomasArancibia1/planb-ia/actions/workflows/ci.yml/badge.svg)](https://github.com/TomasArancibia1/planb-ia/actions/workflows/ci.yml) [![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE) ![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)

# Plan B

**Un respaldo local con modelos gratuitos para cuando se acaban tus tokens de Claude.** Plan B es un chat y agente de programación que corre por completo en tu computador, usa modelos gratuitos y abiertos, trabaja sobre las carpetas de tus proyectos y te pide permiso antes de tocar un archivo o correr un comando.

Corre solo en tu máquina, en `127.0.0.1:8765`, y se abre como una app propia que puedes anclar a la barra de tareas.

**Inicio rápido (Linux / macOS):** `git clone https://github.com/TomasArancibia1/planb-ia && cd planb-ia && uv sync && uv run python -m planb`, y abre el enlace que imprime. En Windows hay un instalador de un clic (más abajo).

Estado: más de 2.600 pruebas automáticas en Linux con proveedores falsos (mira `tests/`); el comportamiento en el navegador se comprobó a mano en Chromium. Lo que no se pudo probar sin un Windows real ni claves reales está marcado «(verificar en Windows)» o «(verificar)» más abajo. Un job de CI en Windows ejecuta la misma suite (unas 40 pruebas solo-POSIX se omiten allí) y salió verde en su última corrida, pero se mantiene como experimental porque lo respaldan pocas corridas y el instalador no se ha probado en un Windows real; Windows es la plataforma objetivo, así que trata el instalador como beta.

## Por qué existe

Los asistentes de programación premium tienen límites de uso. Cuando llegas al límite en medio de una tarea, o paras, o empiezas a pegar código en un chat gratuito que no ve tu proyecto ni puede cambiarlo. Plan B cierra esa brecha:

- **Salto automático entre proveedores.** Si un modelo falla antes de responder, Plan B pasa al siguiente de tu lista (Groq, Gemini, Mistral, Cohere, Cloudflare Workers AI, OpenRouter, NVIDIA o un modelo local de Ollama). Un punto verde, ámbar o rojo junto a cada modelo muestra su salud reciente.
- **Un agente al que le puedes confiar tus archivos.** El modelo propone, tú apruebas. Cada escritura, edición y comando muestra el diff o el comando exacto, la razón que dio el modelo y el nivel de riesgo. Nada corre sin un clic.
- **La seguridad como función principal.** El modelo de amenazas supone que el modelo no es de fiar, que los archivos que lee tampoco, y que solo tú das órdenes. Mira [SEGURIDAD.md](SEGURIDAD.md) para saber qué protege, qué no y cómo se prueba cada afirmación.
- **Los proyectos sensibles se quedan en local.** Un proyecto marcado «sensible» solo habla con Ollama, en tu propio PC.

## Instalar

Necesitas Windows 11 (64 bits, x64), internet y unos 500 MB libres. No hace falta ser administrador. En Windows ARM64, instala `uv` tú antes (`winget install --id=astral-sh.uv -e`); el instalador solo descarga `uv` automáticamente para x64.

1. Descomprime la versión publicada (o clona el repositorio) en una carpeta que no vayas a mover, por ejemplo `C:\Users\tu-nombre\PlanB`.
2. Haz doble clic en `Instalar Plan B.bat`. Si Windows muestra un aviso azul, pulsa «Más información» y «Ejecutar de todas formas».

No abras `instalar.ps1` con doble clic: Windows lo abre en el Bloc de notas en vez de ejecutarlo. Si prefieres la terminal, abre PowerShell en esa carpeta y ejecuta:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\instalar.ps1
```

El script instala `uv` si falta (descarga el release fijado 0.13.9 de Astral desde GitHub y verifica su SHA256 antes de extraerlo, sin ejecutar ningún script remoto; o instálalo tú antes con `winget install --id=astral-sh.uv -e`), crea el entorno de Python 3.12, prepara tu carpeta de datos `%USERPROFILE%\.planb` y crea el acceso directo «Plan B» en el escritorio y en el menú Inicio. No busca archivos `.env` por su cuenta: para copiar claves, ejecútalo con `-ImportarClaves C:\ruta\al\.env` (nunca las imprime). Al final pregunta si Plan B debe arrancar solo al iniciar sesión (por defecto, no). (verificar en Windows)

Si prefieres copiar las claves a mano: `.\.venv\Scripts\python.exe -m planb importar-claves C:\ruta\al\.env`. Solo copia las variables que Plan B conoce.

En Linux el núcleo también funciona y es lo que ejercita la batería de pruebas (`uv sync`, luego `uv run python -m planb`); macOS no se ha probado. El instalador, los accesos directos y el cifrado de secretos con DPAPI son solo de Windows.

## Abrir

Haz doble clic en «Plan B» del escritorio. Eso inicia el servidor sin ventana de consola y abre el navegador ya con tu sesión. La primera vez, Plan B te lleva por tres pasos: pegar una clave gratuita, probar que responde y elegir una carpeta como proyecto.

Si ya estaba corriendo, el acceso directo solo abre el navegador. Si el puerto 8765 lo usa otro programa, Plan B lo dice y se detiene; nunca cambia de puerto por su cuenta.

## Instalar como app y anclar a la barra de tareas

Con la app instalada, Plan B se abre en su propia ventana, sin barra de direcciones. El servidor tiene que estar corriendo: ábrelo antes con el acceso directo, o activa el arranque con Windows.

- Edge: menú «Configuración y más», «Más herramientas», «Aplicaciones», «Instalar este sitio como una aplicación». Los nombres en inglés son «Settings and more > More tools > Apps > Install this site as an app» (verificados en la ayuda de Microsoft). Los nombres exactos en español (verificar).
- Chrome: menú de tres puntos, «Transmitir, guardar y compartir», «Instalar página como app». En inglés es «Cast, save, and share > Install page as app» (verificado en la ayuda de Google). El nombre en español (verificar).
- Anclar: con la app abierta, clic derecho sobre su icono en la barra de tareas y «Anclar a la barra de tareas» (verificar en Windows). En Edge también sirve abrir `edge://apps`, pulsar «Details» en la tarjeta de Plan B y elegir «Pin to taskbar» (verificado en la ayuda de Microsoft).

Si abres la app y ves «Plan B no responde», el servidor no está corriendo: usa el acceso directo «Plan B».

## Usar

- Claves: Ajustes, Claves. Se escriben una vez y no se vuelven a mostrar. Cloudflare pide además el ID de cuenta. También puedes [agregar tu propia IA](#agregar-tu-propia-ia).
- Modos: Chat conversa; Agente lee tu proyecto y propone cambios; Comparar manda la misma pregunta a 2 o 3 modelos y tú eliges la respuesta.
- Salto automático: si un modelo falla antes de responder, Plan B pasa al siguiente de tu lista. El punto verde, ámbar o rojo junto al modelo muestra su salud reciente.
- Proyectos: una carpeta de tu disco. Plan B no copia ni mueve tus archivos; guarda chats e instrucciones en la subcarpeta `.planb` de esa carpeta. Con «sensible» el proyecto solo habla con Ollama, en tu PC.
- Aprobaciones: escribir, editar y ejecutar comandos pide permiso cada vez. La tarjeta muestra el diff o el comando exacto, la razón que dio el modelo y el riesgo. Denegar es lo que ocurre con Esc o si pasan 5 minutos.
- Atajos: `Ctrl+K` busca en archivos y chats de todos los proyectos, `Ctrl+Enter` envía, `Esc` cierra.

Antes de dar permiso a algo grande, lee [SEGURIDAD.md](SEGURIDAD.md): explica qué protege Plan B y qué no.

> La interfaz está por ahora en español. La documentación, los comentarios del código y el modelo de seguridad se mantienen en ambos idiomas; las traducciones de la interfaz son bienvenidas (mira [CONTRIBUTING.md](CONTRIBUTING.md)).

## Agregar tu propia IA

Plan B funciona con cualquier API compatible con OpenAI: OpenAI, DeepSeek, Together AI, Fireworks, xAI, LM Studio, vLLM, LiteLLM, Ollama en otro computador, un proxy tuyo, etc. No tocas código.

1. Abre **Ajustes, Claves** y pulsa **＋ Agregar IA**.
2. Elige una plantilla (rellena la dirección cuando se conoce con certeza: OpenAI, DeepSeek, Together AI, Fireworks, xAI, LM Studio) o elige «Otro compatible con OpenAI» y escribe la URL base que te da tu proveedor, sin `/chat/completions`.
3. Escribe un nombre, pega la clave (déjala vacía si el servidor no pide) y escribe el nombre del modelo, o pulsa **Detectar modelos** para elegirlo de la lista del propio servidor. Plan B no adivina nombres de modelos.
4. Pulsa **Probar y guardar**. Plan B la guarda, hace una petición mínima y muestra verde (respondió) o rojo (la razón exacta). Puedes corregir el formulario y volver a pulsar. Después la IA aparece en el selector de modelos, en la lista del salto automático y en Comparar, igual que las integradas. **Quitar** la borra junto con su clave.

Por línea de comandos (la clave se lee de la entrada estándar o se escribe oculta, nunca como argumento):

```powershell
"sk-tu-clave" | python -m planb agregar-ia --id deepseek --nombre "DeepSeek" --url https://api.deepseek.com --modelo NOMBRE_DEL_MODELO --clave-stdin
python -m planb agregar-ia --id lmstudio --nombre "LM Studio" --url http://127.0.0.1:1234/v1 --modelo NOMBRE_DEL_MODELO --sin-clave --local
python -m planb quitar-ia deepseek
```

Lo que debes saber:

- Los datos (sin la clave) viven en `proveedores_propios.json` en la carpeta de datos; la clave vive donde viven todas las claves, en la variable `PLANB_KEY_<ID>` (por ejemplo `PLANB_KEY_DEEPSEEK`). Hasta 20 IAs.
- La dirección debe ser `https://`. `http://` solo se acepta para `localhost`, `127.0.0.1` o `::1`. Se rechazan direcciones con usuario y clave adentro, con `?` o `#`, direcciones link-local y las de metadatos de nube (como `169.254.169.254`).
- **La dirección que escribes recibe todo lo que envías y tu clave.** Plan B no puede saber qué hace ese servidor con tus datos. Agrega solo servicios en los que confíes.
- **Los proyectos sensibles nunca usan tus IAs propias**, salvo una que marques «Corre en mi PC» y cuya dirección sea `localhost`, `127.0.0.1` o `::1`. No marques como local un programa que reenvía a la nube.
- Si Plan B ya está abierto, una IA agregada por la línea de comandos aparece al recargar la página.

## Conectores

Pantalla «Conectores» (barra lateral, o Ajustes). Un conector le da al modelo herramientas de un servicio; en modo Agente las ve como `<conector>_<herramienta>`.

- Incluidos: Oficina local (Excel, CSV, Word, PDF y PowerPoint de la carpeta del proyecto; no necesita cuenta) y Google (Gmail, Calendar, Drive, Sheets; necesita tu propio ID y secreto de cliente OAuth, mira [docs/GUIA_GOOGLE.md](docs/GUIA_GOOGLE.md)). Servidores MCP: se agregan en la misma pantalla y cada uno aparece como un conector.
- Permisos: un conector solo existe para el modelo si está conectado y activo. Leer sigue tu política por conector (automática solo en Oficina local; en los demás pregunta por defecto). Escribir y enviar piden tu permiso cada vez, con el contenido exacto (destinatarios, asunto, cuerpo, celdas antes y después).
- Secretos: tokens y claves viven en `%USERPROFILE%\.planb\secretos`, cifrados con DPAPI en Windows. Fuera de Windows quedan en texto con permisos 0600 y Plan B lo avisa en el registro. Desconectar los borra.
- Qué no hace: no borra nada en tus servicios externos (no existe esa herramienta), no usa un conector desactivado y en un proyecto «sensible» solo funciona la oficina local.
- Probado con servicios falsos; Google, DPAPI en Windows y servidores MCP reales no se probaron en este entorno (verificar en Windows con tus cuentas).

## Si algo falla

| Qué ves | Por qué pasa | Cómo se arregla |
|---|---|---|
| «Plan B no responde» | El servidor no está corriendo | Abre el acceso directo «Plan B» |
| «Tu sesión se cerró» | Se borró la cookie del navegador | Abre Plan B con el acceso directo: entra solo |
| «El puerto 8765 está ocupado» | Otro programa usa ese puerto | Ciérralo; en PowerShell, `Get-NetTCPConnection -LocalPort 8765` dice cuál es |
| Un proveedor sale en rojo | 3 fallos seguidos: descansa 5 minutos | Espera, o usa Ajustes, «Probar todos los configurados» |
| «rechazó la clave» | Clave mal copiada, vencida o revocada | Crea otra en el proveedor y pégala en Ajustes |
| No pasa nada al abrir | El servidor no pudo arrancar | Mira el final de `%USERPROFILE%\.planb\planb.log` |

Comandos útiles, desde la carpeta de Plan B:

```powershell
.\.venv\Scripts\python.exe -m planb salud        # prueba cada proveedor con clave
.\.venv\Scripts\python.exe -m planb reindexar    # rehace el índice de búsqueda
.\.venv\Scripts\python.exe -m planb detener      # cierra el servidor
.\.venv\Scripts\python.exe -m planb abrir        # abre el navegador si ya está corriendo
```

## Desinstalar

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\desinstalar.ps1
```

Cierra el servidor, quita los accesos directos y borra el entorno `.venv`. No toca tus proyectos. Tus datos (`%USERPROFILE%\.planb`, con las claves) se quedan salvo que añadas `-BorrarDatos` y escribas `BORRAR` cuando te lo pida. Para quitar la app instalada, hazlo desde el navegador: en Edge, `edge://apps`; en Chrome, `chrome://apps` (verificar).

## Para quien programe

```powershell
uv sync                    # incluye las dependencias de desarrollo
uv run pytest              # toda la batería, con proveedores falsos
uv run ruff check . ; uv run ruff format --check .
python scripts/empaquetar.py   # genera planb-ia-entrega.zip y su .sha256
```

Los datos de la app están en `%USERPROFILE%\.planb` (en Linux, `~/.planb`); `PLANB_HOME` cambia esa carpeta. `PLANB_PUERTO` cambia el puerto y existe solo para pruebas: la app instalada recuerda el origen `127.0.0.1:8765`.

Mira [CONTRIBUTING.md](CONTRIBUTING.md) para saber cómo contribuir, [SEGURIDAD.md](SEGURIDAD.md) para el modelo de amenazas y cómo reportar una vulnerabilidad, y [LICENSE](LICENSE) (MIT).
