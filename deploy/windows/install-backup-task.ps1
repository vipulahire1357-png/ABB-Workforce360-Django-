param(
    [Parameter(Mandatory=$true)][string]$ProjectRoot,
    [Parameter(Mandatory=$true)][string]$BackupDirectory,
    [Parameter(Mandatory=$true)][string]$ServiceAccount,
    [string]$PythonPath,
    [string]$TaskName = 'Workforce360 Daily Backup',
    [string]$Time = '02:00'
)
$ErrorActionPreference = 'Stop'
if ($BackupDirectory -notmatch '^\\\\') {
    throw 'BackupDirectory must be an off-host UNC path, such as \\backup-host\workforce360.'
}
if (-not $PythonPath) { $PythonPath = Join-Path $ProjectRoot '.venv\Scripts\python.exe' }
if (-not (Test-Path -LiteralPath $PythonPath)) { throw "Python not found: $PythonPath" }
$runner = Join-Path $ProjectRoot 'deploy\windows\run-backup.ps1'
$credential = Get-Credential -UserName $ServiceAccount -Message 'Credentials for the Workforce 360 backup task'
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$runner`" -ProjectRoot `"$ProjectRoot`" -PythonPath `"$PythonPath`" -BackupDirectory `"$BackupDirectory`""
$trigger = New-ScheduledTaskTrigger -Daily -At ([datetime]::ParseExact($Time, 'HH:mm', $null))
$principal = New-ScheduledTaskPrincipal -UserId $credential.UserName -LogonType Password -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 2)
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Password $credential.GetNetworkCredential().Password -Force | Out-Null
Write-Output "Registered '$TaskName'. Confirm the UNC share uses restricted ACLs and encryption in transit/at rest, then run the task once and verify the archive."
