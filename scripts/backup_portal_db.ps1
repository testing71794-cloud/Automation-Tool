# Timestamped copy of portal.db → data/backups/
param(
    [string]$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
)

$ErrorActionPreference = "Stop"
$envFile = Join-Path $RepoRoot "data\config\.env"
$dbRel = "data\portal.db"
if (Test-Path $envFile) {
    Get-Content $envFile | ForEach-Object {
        if ($_ -match '^\s*PORTAL_DB_PATH\s*=\s*(.+)\s*$') { $dbRel = $matches[1].Trim().Trim('"') }
        elseif ($_ -match '^\s*DATABASE_URL\s*=\s*sqlite:///(.*)\s*$') { $dbRel = $matches[1].Trim().Trim('"') }
    }
}
$dbPath = if ([System.IO.Path]::IsPathRooted($dbRel)) { $dbRel } else { Join-Path $RepoRoot $dbRel }
$backups = Join-Path $RepoRoot "data\backups"
if (-not (Test-Path $dbPath)) { throw "Database not found: $dbPath" }
New-Item -ItemType Directory -Force -Path $backups | Out-Null
$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$dest = Join-Path $backups "portal_$stamp.db"
Copy-Item -LiteralPath $dbPath -Destination $dest
Write-Host "Backed up to $dest"