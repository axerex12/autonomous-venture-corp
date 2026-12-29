# Lets Windows start a live sprint every 2 hours at night. Run it once, from the clone that is only for live sprints. -Remove takes it away again.
param([switch]$Remove)
$name = "AVC live sprint"
if ($Remove) { Unregister-ScheduledTask -TaskName $name -Confirm:$false; "Removed."; exit 0 }
$script = Join-Path $PSScriptRoot "live_sprint.ps1"
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$script`"" -WorkingDirectory (Split-Path -Parent $PSScriptRoot)
# seven daily triggers instead of one repeating trigger: repetition limits differ between Windows versions
$trigger = 20, 22, 0, 2, 4, 6, 8 | ForEach-Object { New-ScheduledTaskTrigger -Daily -At ([datetime]::Today.AddHours($_).AddMinutes(5)) }
# no -StartWhenAvailable: a start that was missed at night must not come during the day
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 2) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
"Windows starts a live sprint every 2 hours at night, at 5 past 20, 22, 0, 2, 4, 6 and 8, while you are signed in. Stop it with: $PSCommandPath -Remove"
