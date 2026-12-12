# ClipForge (the owner's clip app on this PC) shares the GPU and the LM Studio server with AVC. Its own Pause button
# writes work\pause.json; while that says paused, ClipForge unloads its models ("lms unload --all" plus Ollama) and
# puts renders to sleep. watch_sprint.ps1 dot-sources these two functions to pause it around a sprint.

function Suspend-ClipForge([string]$File) {
  # returns $true when AVC set the pause (and must undo it); the owner's own pause is left alone
  if (-not (Test-Path $File)) { return $false }  # ClipForge not installed here
  try { $state = Get-Content $File -Raw | ConvertFrom-Json } catch { $state = $null }
  if ($state -and $state.paused -and $state.by -ne "avc") { return $false }
  $since = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
  Set-Content -Path $File -Value ('{"paused": true, "since": ' + $since + ', "by": "avc"}') -Encoding ascii
  return $true
}

function Resume-ClipForge([string]$File) {
  # undo only AVC's own pause: if the owner paused or resumed it meanwhile, their choice stays
  try { $state = Get-Content $File -Raw | ConvertFrom-Json } catch { return }
  if ($state.by -eq "avc") { Set-Content -Path $File -Value '{"paused": false}' -Encoding ascii }
}
