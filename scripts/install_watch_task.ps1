# Register the Windows task that runs scripts\watch_sprint.ps1 every 3 hours (00:00, 03:00, ... 21:00) while you
# are signed in. Re-running replaces the task. Remove it with:  Unregister-ScheduledTask "AVC watch sprint"
$name = "AVC watch sprint"
$runner = Join-Path $PSScriptRoot "watch_sprint.ps1"
$action = New-ScheduledTaskAction -Execute "powershell.exe" `
  -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$runner`"" -WorkingDirectory (Split-Path -Parent $PSScriptRoot)
# eight daily triggers instead of one repeating trigger: repetition limits differ between Windows versions
$triggers = 0..7 | ForEach-Object { New-ScheduledTaskTrigger -Daily -At ([datetime]::Today.AddHours(3 * $_)) }
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
  -ExecutionTimeLimit (New-TimeSpan -Hours 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName $name -Action $action -Trigger $triggers -Settings $settings -Force `
  -Description "AVC local watch-mode sprint (dry-run; updates the dashboard and Telegram). Toggle: scripts\watch_toggle.ps1" | Out-Null
& (Join-Path $PSScriptRoot "watch_toggle.ps1") status
