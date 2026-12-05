param(
    [Parameter(Mandatory=$true)][string]$ProjectRoot,
    [Parameter(Mandatory=$true)][string]$PythonPath,
    [Parameter(Mandatory=$true)][string]$BackupDirectory
)
$ErrorActionPreference = 'Stop'
if ($BackupDirectory -notmatch '^\\\\') {
    throw 'Workforce 360 backups must target an off-host UNC share.'
}
Set-Location -LiteralPath $ProjectRoot
$env:WIR_BACKUP_DIR = $BackupDirectory
& $PythonPath -m backend.backup
if ($LASTEXITCODE -ne 0) { throw "Backup failed with exit code $LASTEXITCODE" }
