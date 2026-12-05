<#
.SYNOPSIS
Quita Plan B de este equipo: cierra el servidor, borra los accesos directos y el entorno de Python.

.DESCRIPTION
Nunca toca tus proyectos. Tampoco toca tu carpeta de datos (%USERPROFILE%\.planb, con las claves,
los ajustes y el índice) salvo que pases -BorrarDatos y escribas la confirmación que se te pide.
Los chats de cada proyecto viven en la carpeta .planb de ese proyecto y este script no los borra.
#>
[CmdletBinding()]
param(
    [switch]$BorrarDatos,
    # Solo para pruebas.
    [string]$CarpetaDestinoAccesos
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$Raiz = Split-Path -Parent $PSScriptRoot
$Datos = if ($env:PLANB_HOME) { $env:PLANB_HOME } else { Join-Path $env:USERPROFILE '.planb' }
$Python = Join-Path $Raiz '.venv\Scripts\python.exe'

Write-Host 'Cerrando Plan B si está corriendo...'
if (Test-Path -LiteralPath $Python) {
    try { & $Python -m planb detener 2>&1 | Out-Null } catch { }
    Start-Sleep -Seconds 2
}

Write-Host 'Quitando accesos directos...'
$extra = @{}
if ($CarpetaDestinoAccesos) { $extra.CarpetaDestino = $CarpetaDestinoAccesos }
& (Join-Path $PSScriptRoot 'crear-acceso-directo.ps1') -Tipo Todos -Quitar @extra

$venv = Join-Path $Raiz '.venv'
if (Test-Path -LiteralPath $venv) {
    Write-Host 'Borrando el entorno de Python (.venv)...'
    try {
        Remove-Item -LiteralPath $venv -Recurse -Force
    } catch {
        Write-Host 'No se pudo borrar .venv.'
        Write-Host 'Por qué: algún programa lo está usando, casi siempre Plan B todavía abierto.'
        Write-Host 'Cómo se arregla: cierra Plan B (ventana y proceso pythonw.exe en el Administrador de tareas) y repite.'
        exit 1
    }
}

if ($BorrarDatos) {
    if (-not (Test-Path -LiteralPath $Datos)) {
        Write-Host "No hay carpeta de datos en $Datos."
    } else {
        Write-Host ''
        Write-Host "Vas a borrar tus datos de Plan B: $Datos"
        Write-Host 'Eso incluye tus claves guardadas, los ajustes, el índice y los chats sin proyecto.'
        Write-Host 'Tus proyectos y sus chats (carpeta .planb dentro de cada proyecto) no se borran.'
        $r = Read-Host 'Para confirmar escribe BORRAR en mayúsculas (cualquier otra cosa cancela)'
        if ($r -ceq 'BORRAR') {
            Remove-Item -LiteralPath $Datos -Recurse -Force
            Write-Host 'Datos borrados.'
        } else {
            Write-Host 'No se borró nada de tus datos.'
        }
    }
} else {
    Write-Host "Tus datos siguen en $Datos (claves, ajustes, índice). Para borrarlos, repite con -BorrarDatos."
}
Write-Host 'Tus proyectos no se tocaron.'
exit 0
