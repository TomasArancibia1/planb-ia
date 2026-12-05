<#
.SYNOPSIS
Instala Plan B en este equipo: entorno de Python con uv, carpeta de datos y accesos directos.

.DESCRIPTION
No pide permisos de administrador y no toca nada fuera de esta carpeta, de tu carpeta de datos
(%USERPROFILE%\.planb) y de los accesos directos que tú aceptes. No imprime nunca una clave.

.EXAMPLE
.\scripts\instalar.ps1
.\scripts\instalar.ps1 -SinPreguntas
#>
[CmdletBinding()]
param(
    # Acepta los valores por defecto sin preguntar: instala uv si falta, no importa claves, crea los
    # accesos directos y no arranca con Windows.
    [switch]$SinPreguntas,
    # Ruta de un .env del que copiar las claves conocidas, sin preguntar.
    [string]$ImportarClaves,
    [switch]$IniciarConWindows,
    [switch]$SinAccesoDirecto,
    # Solo para pruebas.
    [string]$CarpetaDestinoAccesos
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$Raiz = Split-Path -Parent $PSScriptRoot

function Decir($texto) { Write-Host $texto }

function Fallar($que, $porQue, $como) {
    Write-Host ''
    Write-Host $que -ForegroundColor Red
    Write-Host "Por qué: $porQue"
    Write-Host "Cómo se arregla: $como"
    exit 1
}

function Preguntar($texto, [bool]$defecto) {
    if ($SinPreguntas) { return $defecto }
    $marca = if ($defecto) { 'S/n' } else { 's/N' }
    $r = (Read-Host "$texto [$marca]").Trim().ToLower()
    if (-not $r) { return $defecto }
    return $r.StartsWith('s') -or $r.StartsWith('y')
}

function Buscar-Uv {
    $cmd = Get-Command uv -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $local = Join-Path $env:USERPROFILE '.local\bin\uv.exe'
    if (Test-Path -LiteralPath $local) { return $local }
    return $null
}

# 1. uv
Decir 'Paso 1 de 5: uv, el gestor de Python que usa Plan B.'
$uv = Buscar-Uv
if (-not $uv) {
    if (-not (Preguntar 'uv no está instalado. ¿Lo instalo con el instalador oficial de Astral?' $true)) {
        Fallar 'Plan B necesita uv para instalarse.',
            'uv crea el entorno de Python y descarga la versión 3.12 si hace falta.',
            'Instálalo tú con: winget install --id=astral-sh.uv -e   y vuelve a ejecutar este script.'
    }
    try {
        # Comando oficial de docs.astral.sh/uv/getting-started/installation
        powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
    } catch {
        Fallar 'No se pudo instalar uv.',
            "El instalador de Astral falló: $($_.Exception.Message)",
            'Revisa tu conexión a internet o instálalo con: winget install --id=astral-sh.uv -e'
    }
    $uv = Buscar-Uv
    if (-not $uv) {
        Fallar 'uv se instaló pero esta ventana no lo encuentra.',
            'El instalador lo deja en %USERPROFILE%\.local\bin y esta ventana no recarga el PATH.',
            'Cierra PowerShell, ábrelo de nuevo y repite este script.'
    }
}
Decir "uv listo: $uv"

# 2. entorno
Decir 'Paso 2 de 5: entorno de Python y dependencias (puede tardar un par de minutos).'
Push-Location $Raiz
try {
    # El Python que descarga uv no lleva firma y el control de aplicaciones de Windows puede
    # bloquearlo. Se prefiere el Python 3.12 instalado en el sistema (python.org) y, si no hay, el de uv.
    $env:UV_PYTHON_PREFERENCE = 'only-system'
    & $uv sync --no-dev --frozen 2>$null
    if ($LASTEXITCODE -ne 0) {
        Decir 'No encontré Python 3.12 en el sistema; uso el que descarga uv.'
        $env:UV_PYTHON_PREFERENCE = 'managed'
        & $uv sync --no-dev --frozen
    }
    if ($LASTEXITCODE -ne 0) { throw "uv sync terminó con el código $LASTEXITCODE" }
} catch {
    Pop-Location
    Fallar 'No se pudo crear el entorno de Python.',
        $_.Exception.Message,
        'Comprueba que hay internet y espacio en disco, y repite el script. Si falla igual, ejecuta `uv sync --no-dev --frozen` dentro de esta carpeta y lee el error.'
}
Pop-Location
$Pythonw = Join-Path $Raiz '.venv\Scripts\pythonw.exe'
$Python = Join-Path $Raiz '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $Python)) {
    Fallar 'El entorno quedó incompleto.', "No existe $Python.", 'Borra la carpeta .venv de esta carpeta y repite el script.'
}

# 3. carpeta de datos
Decir 'Paso 3 de 5: carpeta de datos.'
$Datos = if ($env:PLANB_HOME) { $env:PLANB_HOME } else { Join-Path $env:USERPROFILE '.planb' }
New-Item -ItemType Directory -Force -Path $Datos | Out-Null
Decir "Tus chats de proyectos viven dentro de cada proyecto; aquí quedan claves, ajustes e índice: $Datos"

# 4. claves del conector multi-llm
Decir 'Paso 4 de 5: claves.'
function Buscar-EnvMultiLlm {
    $bases = @(
        [Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('MyDocuments'),
        (Join-Path $env:USERPROFILE 'Downloads'), $env:USERPROFILE,
        (Join-Path $env:USERPROFILE 'OneDrive'), (Join-Path $env:USERPROFILE 'OneDrive\Desktop'),
        (Join-Path $env:USERPROFILE 'OneDrive\Documents'), 'C:\'
    ) | Where-Object { $_ -and (Test-Path -LiteralPath $_) } | Select-Object -Unique
    foreach ($b in $bases) {
        $carpeta = Join-Path $b 'Configurar-IAs'
        if (Test-Path -LiteralPath $carpeta) {
            $env_ = Get-ChildItem -LiteralPath $carpeta -Filter '.env' -Recurse -Depth 2 -Force -File -ErrorAction SilentlyContinue | Select-Object -First 1
            if ($env_) { return $env_.FullName }
        }
    }
    return $null
}
$origen = $ImportarClaves
if (-not $origen) {
    $hallado = Buscar-EnvMultiLlm
    if ($hallado) {
        Decir "Encontré el .env del conector multi-llm en: $hallado"
        if (Preguntar '¿Copio de ahí solo las claves de los proveedores de Plan B?' $false) { $origen = $hallado }
    } else {
        Decir 'No encontré el .env del conector multi-llm. Puedes pegar las claves después en Ajustes.'
    }
}
if ($origen) {
    & $Python -m planb importar-claves $origen
    if ($LASTEXITCODE -ne 0) {
        Decir 'No se copiaron las claves (el motivo está arriba). Puedes pegarlas en Ajustes.'
    }
}

# 5. accesos directos
Decir 'Paso 5 de 5: accesos directos.'
$acceso = Join-Path $PSScriptRoot 'crear-acceso-directo.ps1'
if (-not $SinAccesoDirecto) {
    $extra = @{}
    if ($CarpetaDestinoAccesos) { $extra.CarpetaDestino = $CarpetaDestinoAccesos }
    & $acceso -Tipo Todos @extra
    if ($IniciarConWindows -or (Preguntar '¿Quieres que Plan B arranque solo al iniciar sesión en Windows?' $false)) {
        & $acceso -Tipo Arranque @extra
    }
}

Decir ''
Decir 'Plan B quedó instalado.'
Decir 'Ábrelo con el acceso directo «Plan B» del escritorio. Para instalarlo como app y anclarlo a la barra de tareas, sigue el README.'
if (-not (Test-Path -LiteralPath $Pythonw)) {
    Decir 'Aviso: no existe pythonw.exe en el entorno; el acceso directo abrirá una ventana de consola.'
}
exit 0
