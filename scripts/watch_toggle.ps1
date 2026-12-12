# Turn the automatic watch sprints on or off, or show their state:  watch_toggle.ps1 on | off | status
# (From your phone, Telegram /pause and /resume do the same for the next sprint.)
param([ValidateSet("on", "off", "status")][string]$Action = "status")
$name = "AVC watch sprint"
$task = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
if (-not $task) { "Not installed yet: run scripts\install_watch_task.ps1 first."; exit 1 }
if ($Action -eq "on") { $task = Enable-ScheduledTask -TaskName $name }
if ($Action -eq "off") { $task = Disable-ScheduledTask -TaskName $name }
$info = Get-ScheduledTaskInfo -TaskName $name
$state = if ($task.State -eq "Disabled") { "OFF" } else { "ON" }
"Automatic sprints: $state"
if ($state -eq "ON") { "Next sprint: $($info.NextRunTime)" }
if ($info.LastRunTime -and $info.LastRunTime.Year -gt 2000) { "Last sprint: $($info.LastRunTime) (result code $($info.LastTaskResult))" }
