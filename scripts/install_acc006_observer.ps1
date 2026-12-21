# Run from a dedicated, trusted checkout. No passwords or elevated principal.
[CmdletBinding()]
param([string]$Python = 'C:\CJM_Workbench\.venv\Scripts\python.exe')
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$exe = (Resolve-Path -LiteralPath $Python).Path
$name = 'DirectAI-ACC006-Observer'
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) {
    throw 'Task already exists. Inspect it before replacing.'
}
if (-not (Test-Path -LiteralPath 'C:\DirectAI_Data\config\bridge.env' -PathType Leaf)) {
    throw 'Missing local Bridge configuration'
}
Push-Location -LiteralPath $root
try {
    & $exe -B -E -s -m packages.bridge.observe
    if ($LASTEXITCODE -ne 0) { throw 'Observer preflight failed. Check latest.json.' }
} finally {
    Pop-Location
}
$action = New-ScheduledTaskAction -Execute $exe -WorkingDirectory $root -Argument '-B -E -s -m packages.bridge.observe'
$login = New-ScheduledTaskTrigger -AtLogOn -User $user
$hourly = New-ScheduledTaskTrigger -Once -At (Get-Date).AddHours(1) -RepetitionInterval (New-TimeSpan -Hours 1)
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 50) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName $name -Action $action -Trigger @($login,$hourly) -Principal $principal -Settings $settings
Get-ScheduledTaskInfo -TaskName $name
