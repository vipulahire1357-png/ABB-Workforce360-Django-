param(
    [Parameter(Mandatory=$true)][string]$ProjectRoot,
    [Parameter(Mandatory=$true)][string]$ServiceAccount,
    [string]$PythonPath,
    [string]$TaskName = 'Workforce360 System Exit',
    [string]$Time = '03:05'
)
$ErrorActionPreference = 'Stop'
if (-not $PythonPath) { $PythonPath = Join-Path $ProjectRoot '.venv\Scripts\python.exe' }
if (-not (Test-Path -LiteralPath $PythonPath)) { throw "Python not found: $PythonPath" }
$runner = Join-Path $ProjectRoot 'deploy\windows\run-system-exit.ps1'
$credential = Get-Credential -UserName $ServiceAccount -Message 'Credentials for the Workforce 360 System Exit task'
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$runner`" -ProjectRoot `"$ProjectRoot`" -PythonPath `"$PythonPath`""
$trigger = New-ScheduledTaskTrigger -Daily -At ([datetime]::ParseExact($Time, 'HH:mm', $null))
$principal = New-ScheduledTaskPrincipal -UserId $credential.UserName -LogonType Password -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 30)
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Password $credential.GetNetworkCredential().Password -Force | Out-Null
Write-Output "Registered '$TaskName' for daily execution at $Time. Run it once after reviewing the dry-run count, then verify its log."
