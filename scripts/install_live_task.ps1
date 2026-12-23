# Lets Windows start a live sprint every 4 hours. Run it once, from the clone that is only for live sprints. -Remove takes it away again.
param([switch]$Remove)
$name = "AVC live sprint"
if ($Remove) { Unregister-ScheduledTask -TaskName $name -Confirm:$false; "Removed."; exit 0 }
$script = Join-Path $PSScriptRoot "live_sprint.ps1"
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$script`"" -WorkingDirectory (Split-Path -Parent $PSScriptRoot)
# six daily triggers instead of one repeating trigger: repetition limits differ between Windows versions
$trigger = 0..5 | ForEach-Object { New-ScheduledTaskTrigger -Daily -At ([datetime]::Today.AddHours(4 * $_).AddMinutes(5)) }
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 2) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
"Windows starts a live sprint every 4 hours, at 5 past 0, 4, 8, 12, 16 and 20, while you are signed in. Stop it with: $PSCommandPath -Remove"
