# ClipForge (the owner's clip app on this PC) shares the GPU and the LM Studio server with AVC. Its own Pause button
# writes work\pause.json; while that says paused, ClipForge unloads its models ("lms unload --all" plus Ollama) and
# puts renders to sleep. llm_tunnel_proxy.py uses these two functions to pause it while the model is needed.

function Suspend-ClipForge([string]$File) {
  # returns $true when AVC set the pause (and must undo it); the owner's own pause is left alone
  if (-not (Test-Path $File)) { return $false }  # ClipForge not installed here
  try { $state = Get-Content $File -Raw | ConvertFrom-Json } catch { $state = $null }
  if ($state -and $state.paused -and $state.by -ne "avc") { return $false }
  $since = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
  Set-Content -Path $File -Value ('{"paused": true, "since": ' + $since + ', "by": "avc"}') -Encoding ascii
  return $true
}

function Get-ClipForgeAutopilot {
  # the launcher window and its autopilot (same match as start_clipforge.ps1); never the dashboard or clipforge-app
  @(Get-CimInstance Win32_Process | Where-Object {
    $_.CommandLine -and $_.CommandLine -notmatch 'clipforge-app' -and ($_.CommandLine -match '-m clipforge cycle' -or
      ($_.Name -eq 'powershell.exe' -and $_.CommandLine -match '[\\" ]start_clipforge\.ps1' -and $_.CommandLine -notmatch '-Watchdog')) })
}

function Stop-ClipForge {
  # pausing frees ClipForge's GPU, not its RAM: its autopilot held 24 GB and crashed LM Studio (2026-12-13).
  # Its 10-min watchdog task goes off first: a restart runs "lms server start", which restarted LM Studio's server
  # and dropped AVC's request mid-answer (2026-12-13 12:08). The launcher goes before the autopilot, or it restarts
  # the autopilot after 60 s.
  try { Disable-ScheduledTask -TaskName "ClipForge" -ErrorAction Stop | Out-Null } catch {}
  $procs = Get-ClipForgeAutopilot
  $procs | Sort-Object { $_.Name -ne 'powershell.exe' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
  return $procs.Count
}

function Start-ClipForge {
  # its own watchdog task, switched back on, starts the launcher unless one already runs
  try { Enable-ScheduledTask -TaskName "ClipForge" -ErrorAction Stop | Out-Null; Start-ScheduledTask -TaskName "ClipForge" -ErrorAction Stop }
  catch { "Could not restart ClipForge: $_" }
}

function Resume-ClipForge([string]$File) {
  # undo only AVC's own pause: if the owner paused or resumed it meanwhile, their choice stays
  try { $state = Get-Content $File -Raw | ConvertFrom-Json } catch { return }
  if ($state.by -eq "avc") { Set-Content -Path $File -Value '{"paused": false}' -Encoding ascii }
}
