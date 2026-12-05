@echo off
rem Inicia el servidor de Plan B sin ventana de consola y abre el navegador.
rem Con /silencioso solo inicia el servidor (lo usa el arranque con Windows).
setlocal
set "RAIZ=%~dp0.."
set "PYW=%RAIZ%\.venv\Scripts\pythonw.exe"
if not exist "%PYW%" (
    echo Plan B no esta instalado en esta carpeta.
    echo Por que: falta el entorno de Python en %RAIZ%\.venv
    echo Como se arregla: haz doble clic en Instalar Plan B.bat, en la carpeta principal.
    pause
    exit /b 1
)
cd /d "%RAIZ%"
rem Mantiene las dependencias al dia tras actualizar Plan B (sin red y sin cambios no hace nada).
set "UV=%USERPROFILE%\.local\bin\uv.exe"
if exist "%UV%" "%UV%" sync --no-dev --frozen --quiet --python "%RAIZ%\.venv\Scripts\python.exe" >nul 2>&1
if /i "%~1"=="/silencioso" (
    start "" /b "%PYW%" -m planb --no-abrir
) else (
    start "" /b "%PYW%" -m planb
)
exit /b 0
