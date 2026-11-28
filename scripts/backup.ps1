# Sauvegarde horodatee de la base sae_supervision.
# Garde les 7 derniers dumps, supprime les plus vieux.
# Usage : $env:PGPASSWORD="admin"; .\scripts\backup.ps1

$ErrorActionPreference = "Stop"

$DbName    = "sae_supervision"
$Retention = 7

$PgDump = (Get-Command pg_dump -ErrorAction SilentlyContinue).Source
if (-not $PgDump) {
    foreach ($v in 18, 17, 16, 15, 14) {
        $c = "C:\Program Files\PostgreSQL\$v\bin\pg_dump.exe"
        if (Test-Path $c) { $PgDump = $c; break }
    }
}
if (-not $PgDump) { throw "pg_dump introuvable (PATH ou C:\Program Files\PostgreSQL\*)" }

$BackupDir = Join-Path (Split-Path -Parent $PSScriptRoot) "backups"
New-Item -ItemType Directory -Force -Path $BackupDir | Out-Null

$OutFile = Join-Path $BackupDir "${DbName}_$(Get-Date -Format 'yyyy-MM-dd_HH-mm-ss').sql"
& $PgDump -h 127.0.0.1 -p 5432 -U sae_app -d $DbName -f $OutFile
if ($LASTEXITCODE -ne 0) { throw "pg_dump a echoue (code $LASTEXITCODE)" }
Write-Host "Sauvegarde OK : $OutFile"

Get-ChildItem $BackupDir -Filter "${DbName}_*.sql" |
    Sort-Object LastWriteTime -Descending | Select-Object -Skip $Retention | Remove-Item -Force
