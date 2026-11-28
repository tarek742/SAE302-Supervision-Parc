# Sauvegarde horodatee de la base sae_supervision.
# Garde les 7 derniers dumps, supprime les plus vieux.
#
# Prerequis : la variable d'environnement PGPASSWORD doit etre definie.
# Usage manuel : $env:PGPASSWORD="admin"; .\scripts\backup.ps1
#
# Recherche pg_dump dans cet ordre :
#   1. $env:PG_DUMP (chemin complet fourni par l'utilisateur)
#   2. PATH (Get-Command pg_dump)
#   3. Dossiers standards C:\Program Files\PostgreSQL\{18,17,16,15,14}\bin\
#   4. WSL (wsl pg_dump) en dernier recours

$ErrorActionPreference = "Stop"

$DbHost    = "127.0.0.1"
$DbPort    = "5432"
$DbName    = "sae_supervision"
$DbUser    = "sae_app"
$Retention = 7

function Find-PgDump {
    if ($env:PG_DUMP -and (Test-Path $env:PG_DUMP)) {
        return @{ Exe = $env:PG_DUMP; UseWsl = $false }
    }
    $cmd = Get-Command pg_dump -ErrorAction SilentlyContinue
    if ($cmd) {
        return @{ Exe = $cmd.Source; UseWsl = $false }
    }
    foreach ($version in 18, 17, 16, 15, 14) {
        $candidate = "C:\Program Files\PostgreSQL\$version\bin\pg_dump.exe"
        if (Test-Path $candidate) {
            return @{ Exe = $candidate; UseWsl = $false }
        }
    }
    $wsl = Get-Command wsl -ErrorAction SilentlyContinue
    if ($wsl) {
        $check = wsl -e sh -c "command -v pg_dump" 2>$null
        if ($LASTEXITCODE -eq 0 -and $check) {
            return @{ Exe = "wsl"; UseWsl = $true }
        }
    }
    throw "pg_dump introuvable. Definis `$env:PG_DUMP ou ajoute pg_dump au PATH."
}

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$BackupDir   = Join-Path $ProjectRoot "backups"
New-Item -ItemType Directory -Force -Path $BackupDir | Out-Null

$Stamp   = Get-Date -Format "yyyy-MM-dd_HH-mm-ss"
$OutFile = Join-Path $BackupDir "$DbName`_$Stamp.sql"

$pg = Find-PgDump

if ($pg.UseWsl) {
    $wslOut = (wsl wslpath -a $OutFile).Trim()
    wsl -e sh -c "PGPASSWORD='$($env:PGPASSWORD)' pg_dump -h $DbHost -p $DbPort -U $DbUser -d $DbName -f '$wslOut'"
} else {
    & $pg.Exe -h $DbHost -p $DbPort -U $DbUser -d $DbName -f $OutFile
}

if ($LASTEXITCODE -ne 0) {
    throw "pg_dump a echoue (code $LASTEXITCODE)"
}

Write-Host "Sauvegarde OK : $OutFile"

Get-ChildItem -Path $BackupDir -Filter "$DbName`_*.sql" |
    Sort-Object LastWriteTime -Descending |
    Select-Object -Skip $Retention |
    Remove-Item -Force
