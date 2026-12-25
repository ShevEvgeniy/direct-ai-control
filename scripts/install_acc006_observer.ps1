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
$duplicates = @(Get-ScheduledTask | Where-Object {
    @($_.Actions | Where-Object { $_.Arguments -match 'packages\.bridge\.observe|acc006[_-]observer' }).Count -gt 0
})
if ($duplicates.Count -gt 0) { throw 'Another observer task exists. Inspect duplicates before installation.' }
if ($root -ne 'C:\DirectAI_Data\runtime\direct-ai-observer') {
    throw 'Install only from the dedicated permanent observer worktree'
}
if (-not (Test-Path -LiteralPath 'C:\DirectAI_Data\config\bridge.env' -PathType Leaf)) {
    throw 'Missing local Bridge configuration'
}
Push-Location -LiteralPath $root
try {
    & $exe -B -E -s -m packages.bridge.observe
    if ($LASTEXITCODE -ne 0) {
        $latest = Get-Content -LiteralPath 'C:\DirectAI_Data\reports\ACC-006.3.2\latest.json' -Encoding UTF8 -Raw | ConvertFrom-Json
        if ($latest.status -ne 'INCOMPLETE_LOGS') { throw 'Observer preflight failed. Check latest.json.' }
        Write-Warning 'Logs are pending; the hourly task will retry the complete cohort.'
    }
} finally {
    Pop-Location
}
$action = New-ScheduledTaskAction -Execute $exe -WorkingDirectory $root -Argument '-B -E -s -m packages.bridge.observe'
$login = New-ScheduledTaskTrigger -AtLogOn -User $user
$hourly = New-ScheduledTaskTrigger -Once -At (Get-Date).AddHours(1) -RepetitionInterval (New-TimeSpan -Hours 1)
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 50) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -WakeToRun:$false
Register-ScheduledTask -TaskName $name -Action $action -Trigger @($login,$hourly) -Principal $principal -Settings $settings
Get-ScheduledTaskInfo -TaskName $name
