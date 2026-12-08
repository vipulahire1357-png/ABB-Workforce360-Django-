param(
    [Parameter(Mandatory=$true)][string]$ProjectRoot,
    [Parameter(Mandatory=$true)][string]$PythonPath
)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $ProjectRoot
$logDirectory = Join-Path $ProjectRoot 'data\logs'
New-Item -ItemType Directory -Force -Path $logDirectory | Out-Null
$logPath = Join-Path $logDirectory 'system-exit.log'
$started = Get-Date -Format 'yyyy-MM-dd HH:mm:ss zzz'
"[$started] Starting System Exit" | Add-Content -LiteralPath $logPath
& $PythonPath manage.py run_system_exit *>> $logPath
$exitCode = $LASTEXITCODE
$finished = Get-Date -Format 'yyyy-MM-dd HH:mm:ss zzz'
"[$finished] System Exit process exit_code=$exitCode" | Add-Content -LiteralPath $logPath
if ($exitCode -ne 0) { throw "System Exit failed with exit code $exitCode. See $logPath" }
