# Arma el paquete MTAR de la versión que figura en mta.yaml y lo deja en mta_archives\.
# Se niega a pisar un paquete que ya existe: cada cambio lleva un número de versión nuevo.
# Se usa con armar-paquete.cmd.
#
#   -Reemplazar  Rearma un paquete que ya existe. Solo si esa versión todavía no se desplegó.
param([switch]$Reemplazar)

$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
# Toma las herramientas recién instaladas (mbt, make) aunque la terminal sea anterior a la instalación.
$env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')

function Detener([string]$Mensaje) {
    Write-Host ""
    Write-Host "No se armó ningún paquete. $Mensaje" -ForegroundColor Red
    exit 1
}

function Paquetes {
    Get-ChildItem mta_archives -Filter *.mtar -ErrorAction SilentlyContinue | Sort-Object LastWriteTime |
        ForEach-Object { "  {0}   {1:dd/MM/yyyy HH:mm}   {2:N0} KB" -f $_.Name, $_.LastWriteTime, ($_.Length / 1KB) }
}

$version = ([regex]::Match((Get-Content mta.yaml -Raw), '(?m)^version:\s*(\S+)')).Groups[1].Value
if (-not $version) { Detener "No encontré el número de versión en mta.yaml." }
$paquete = "mta_archives\monitor-jobs_$version.mtar"

if ((Test-Path $paquete) -and -not $Reemplazar) {
    Write-Host ""
    Write-Host "Ya existe el paquete de la versión $version. Paquetes guardados:"
    Paquetes
    Detener "Subí el número de 'version' en mta.yaml (por ejemplo, de $version a la siguiente) y volvé a ejecutar."
}
foreach ($herramienta in 'mbt', 'make') {
    if (-not (Get-Command $herramienta -ErrorAction SilentlyContinue)) { Detener "Falta la herramienta '$herramienta'." }
}

Write-Host "Armando el paquete de la versión $version..."
# mbt escribe su avance por la salida de error: no es un fallo mientras termine con código 0.
$ErrorActionPreference = 'Continue'
$salida = & mbt build 2>&1 | ForEach-Object { "$_" }
$codigo = $LASTEXITCODE
$ErrorActionPreference = 'Stop'
if ($codigo -ne 0 -or -not (Test-Path $paquete)) {
    $salida | Select-Object -Last 15 | ForEach-Object { Write-Host $_ }
    Detener "mbt build terminó con error (ver arriba)."
}

Write-Host ""
Write-Host "Listo: $paquete"
Write-Host "Paquetes guardados:"
Paquetes
Write-Host ""
Write-Host "Siguiente paso: .\desplegar-modificaciones"
