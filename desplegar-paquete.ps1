# Despliega un paquete MTAR del Monitor de jobs en la subcuenta a la que apunta `cf`.
# No se usa directo: lo llaman desplegar-modificaciones.cmd y desplegar-principal.cmd.
#
#   -Copia      modificaciones | principal   A cuál de las dos apps va el paquete.
#   -Version    Por defecto, la de mta.yaml. Indicar otra para volver a una versión anterior.
#   -Simular    Muestra a dónde iría y el comando, sin desplegar nada.
#   -Confirmar  No pregunta antes de desplegar.
param(
    [Parameter(Mandatory = $true)][ValidateSet('modificaciones', 'principal')][string]$Copia,
    [string]$Version,
    [switch]$Simular,
    [switch]$Confirmar
)

$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

# Subcuentas preparadas para paquetes: org de Cloud Foundry -> nombre de sus archivos en subcuentas\.
$Subcuentas = @{
    'ips-dev' = 'ips-dev'
    'IPS - Instituto de Prevision Social_ips-des' = 'ips-qas'
    'IPS - Instituto de Prevision Social_ips-wsje9mxl' = 'ips-prd'
    'infocenter-test-f6pc1wdy' = 'infocenter'
}

function Detener([string]$Mensaje) {
    Write-Host ""
    Write-Host "No se desplegó nada. $Mensaje" -ForegroundColor Red
    exit 1
}

# 1. A qué subcuenta apunta la sesión.
$destino = (& cf target) -join "`n"
if ($LASTEXITCODE -ne 0) { Detener "Primero iniciá sesión con cf login." }
$org = ([regex]::Match($destino, '(?m)^org:\s+(.+?)\s*$')).Groups[1].Value
$space = ([regex]::Match($destino, '(?m)^space:\s+(.+?)\s*$')).Groups[1].Value
if (-not $org -or -not $space) { Detener "La sesión de cf no tiene org y space elegidos." }
if (-not $Subcuentas.ContainsKey($org)) {
    Detener "La subcuenta '$org' todavía no está preparada para paquetes. Preparadas: $($Subcuentas.Keys -join ', ')."
}

# 2. Qué paquete.
if (-not $Version) {
    $Version = ([regex]::Match((Get-Content mta.yaml -Raw), '(?m)^version:\s*(\S+)')).Groups[1].Value
}
$paquete = "mta_archives/monitor-jobs_$Version.mtar"
if (-not (Test-Path $paquete)) {
    $hay = (Get-ChildItem mta_archives -Filter *.mtar -ErrorAction SilentlyContinue | ForEach-Object Name) -join ', '
    Detener "No existe $paquete. Armalo con 'mbt build'. Paquetes guardados: $hay"
}

# 3. A cuál de las dos copias.
$base = $Subcuentas[$org]
if ($Copia -eq 'modificaciones') {
    $app = 'monitor-jobs-modificaciones'
    $extension = "subcuentas/$base-modificaciones.mtaext"
    $opciones = @('--namespace', 'modificaciones', '--apply-namespace-as-suffix', 'true',
                  '--apply-namespace-service-names', 'false', '--apply-namespace-app-routes', 'false')
} else {
    $app = 'monitor-jobs'
    $extension = "subcuentas/$base.mtaext"
    $opciones = @()
}
if (-not (Test-Path $extension)) { Detener "Falta el archivo $extension." }
$comando = @('deploy', $paquete, '-e', $extension) + $opciones

# 4. Qué versión tiene hoy cada copia en esta subcuenta.
$actual = @{ principal = 'sin desplegar'; modificaciones = 'sin desplegar' }
foreach ($linea in (& cf mtas)) {
    if ($linea -match '^monitor-jobs\s+(\S+)\s*(\S*)\s*$') {
        if ($Matches[2] -eq 'modificaciones') { $actual.modificaciones = $Matches[1] }
        elseif (-not $Matches[2]) { $actual.principal = $Matches[1] }
    }
}

Write-Host ""
Write-Host "Subcuenta:  $org / $space"
Write-Host "Copia:      $Copia  (app $app)"
Write-Host "Paquete:    $paquete"
Write-Host "Hoy:        principal $($actual.principal), modificaciones $($actual.modificaciones)"
Write-Host "Comando:    cf $($comando -join ' ')"

if ($Copia -eq 'principal' -and $actual.modificaciones -ne $Version) {
    Write-Host ""
    Write-Host "Atención: la versión $Version no es la que está en modificaciones ($($actual.modificaciones))." -ForegroundColor Yellow
    Write-Host "Lo habitual es probarla ahí antes de pasarla a la principal." -ForegroundColor Yellow
}

if ($Simular) {
    Write-Host ""
    Write-Host "Simulación: no se desplegó nada."
    exit 0
}
if (-not $Confirmar) {
    Write-Host ""
    $respuesta = Read-Host "Escribí SI para desplegar la versión $Version en la copia $Copia de $org"
    if ($respuesta -cne 'SI') { Detener "No se confirmó." }
}

& cf @comando
if ($LASTEXITCODE -ne 0) { Detener "El despliegue terminó con error (ver arriba)." }

Write-Host ""
Write-Host "Versiones desplegadas en $org / ${space}:"
& cf mtas | Where-Object { $_ -match '^(mta id|monitor-jobs)\s' }
