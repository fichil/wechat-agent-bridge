# Run as the same user as the managed WeChatBridge-Run task. No secrets on the command line.
[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$base = Split-Path -Parent $PSScriptRoot
$root = Split-Path -Parent $base
$python = Join-Path $root 'controller\runtime\pythonw.exe'
$script = Join-Path $PSScriptRoot 'service.py'
$taskName = 'WeChatBridge-Vidu'
$account = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$bridge = Get-ScheduledTask -TaskName 'WeChatBridge-Run'
if ($bridge.Principal.UserId -notin @($account, $env:USERNAME)) { throw 'Bridge account mismatch' }
if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) { throw 'Task already exists' }
foreach ($file in @($python, $script, (Join-Path $base 'state\credentials.dpapi'))) {
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { throw 'Incomplete adapter installation' }
}
$action = New-ScheduledTaskAction -Execute $python -Argument ('-B -X utf8 "' + $script + '"') -WorkingDirectory $base
$principal = New-ScheduledTaskPrincipal -UserId $account -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $account
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings | Out-Null
Start-ScheduledTask -TaskName $taskName
$deadline = (Get-Date).AddSeconds(30)
do {
    Start-Sleep -Seconds 1
    try {
        $response = Invoke-RestMethod -Uri 'http://127.0.0.1:18769/health' -TimeoutSec 2
        if ($response.ready -and (Get-ScheduledTask -TaskName $taskName).State -eq 'Running') {
            Write-Output 'Vidu adapter ready'
            return
        }
    } catch {}
} while ((Get-Date) -lt $deadline)
throw 'Vidu task did not reach ready state'
