<#
.SYNOPSIS
Crea o quita los accesos directos de Plan B (escritorio, menú Inicio, arranque con Windows).

.EXAMPLE
.\crear-acceso-directo.ps1 -Tipo Escritorio
.\crear-acceso-directo.ps1 -Tipo Arranque
.\crear-acceso-directo.ps1 -Tipo Todos -Quitar
#>
[CmdletBinding()]
param(
    [ValidateSet('Escritorio', 'MenuInicio', 'Arranque', 'Todos')]
    [string]$Tipo = 'Todos',
    [switch]$Quitar,
    # Solo para pruebas: carpeta que sustituye a las tres carpetas reales de Windows.
    [string]$CarpetaDestino
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$Raiz = Split-Path -Parent $PSScriptRoot
$Iniciar = Join-Path $PSScriptRoot 'iniciar.bat'
$Nombre = 'Plan B.lnk'

function Obtener-Icono {
    # El .ico viene en el repositorio. Si falta, se envuelve el PNG de 192 px en un contenedor ICO.
    $ico = Join-Path $PSScriptRoot 'planb.ico'
    if (Test-Path -LiteralPath $ico) { return $ico }
    $png = Join-Path $Raiz 'planb\web\iconos\icono-192.png'
    if (-not (Test-Path -LiteralPath $png)) { return $null }
    $datos = [System.IO.File]::ReadAllBytes($png)
    $destino = Join-Path $env:TEMP 'planb.ico'
    $ms = New-Object System.IO.MemoryStream
    $bw = New-Object System.IO.BinaryWriter($ms)
    $bw.Write([uint16]0); $bw.Write([uint16]1); $bw.Write([uint16]1)
    $bw.Write([byte]192); $bw.Write([byte]192); $bw.Write([byte]0); $bw.Write([byte]0)
    $bw.Write([uint16]1); $bw.Write([uint16]32); $bw.Write([uint32]$datos.Length); $bw.Write([uint32]22)
    $bw.Write($datos)
    $bw.Flush()
    [System.IO.File]::WriteAllBytes($destino, $ms.ToArray())
    return $destino
}

function Carpeta-De($tipo) {
    if ($CarpetaDestino) { return $CarpetaDestino }
    switch ($tipo) {
        'Escritorio' { return [Environment]::GetFolderPath('Desktop') }
        'MenuInicio' { return [Environment]::GetFolderPath('Programs') }
        'Arranque' { return [Environment]::GetFolderPath('Startup') }
    }
}

function Crear($tipo) {
    $carpeta = Carpeta-De $tipo
    if (-not $carpeta) { throw "Windows no devolvió la carpeta de $tipo." }
    New-Item -ItemType Directory -Force -Path $carpeta | Out-Null
    $ruta = Join-Path $carpeta $Nombre
    $ws = New-Object -ComObject WScript.Shell
    $lnk = $ws.CreateShortcut($ruta)
    $lnk.TargetPath = $Iniciar
    # Al arrancar con Windows el servidor sube sin abrir ninguna ventana.
    $lnk.Arguments = $(if ($tipo -eq 'Arranque') { '/silencioso' } else { '' })
    $lnk.WorkingDirectory = $Raiz
    $lnk.WindowStyle = 7
    $lnk.Description = 'Plan B: tu respaldo local con IAs gratuitas'
    $icono = Obtener-Icono
    if ($icono) { $lnk.IconLocation = "$icono,0" }
    $lnk.Save()
    Write-Host "Acceso directo creado: $ruta"
}

function Borrar($tipo) {
    $ruta = Join-Path (Carpeta-De $tipo) $Nombre
    if (Test-Path -LiteralPath $ruta) {
        Remove-Item -LiteralPath $ruta -Force
        Write-Host "Acceso directo quitado: $ruta"
    }
}

$tipos = if ($Tipo -eq 'Todos') { @('Escritorio', 'MenuInicio') } else { @($Tipo) }
if ($Quitar -and $Tipo -eq 'Todos') { $tipos = @('Escritorio', 'MenuInicio', 'Arranque') }
foreach ($t in $tipos) {
    if ($Quitar) { Borrar $t } else { Crear $t }
}
