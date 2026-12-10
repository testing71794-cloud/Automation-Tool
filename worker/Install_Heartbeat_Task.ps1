# Run as Administrator with explicit account permission. Requires prior one-time registration.
param([Parameter(Mandatory=$true)][string]$PythonExe,
      [Parameter(Mandatory=$true)][string]$ConfigPath)
$ErrorActionPreference = "Stop"
$agent = Join-Path $PSScriptRoot "agent.py"
$PythonExe = (Resolve-Path $PythonExe).Path
$ConfigPath = (Resolve-Path $ConfigPath).Path
if (-not (Test-Path (Join-Path (Split-Path $ConfigPath) "worker_credentials.json"))) { throw "Register worker first." }
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute $PythonExe -Argument ('"{0}" --config "{1}"' -f $agent,$ConfigPath)
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$settings = New-ScheduledTaskSettingsSet -RestartCount 10 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName "MobileAutomationPortal-Heartbeat" -Action $action -Trigger $trigger -Settings $settings -User $user -RunLevel Limited -Force
Start-ScheduledTask -TaskName "MobileAutomationPortal-Heartbeat"
