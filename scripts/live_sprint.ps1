# One live sprint on this PC. Task Scheduler runs it (install_live_task.ps1). It uses no GitHub machines: it fetches the newest state,
# runs the sprint and pushes state/, docs/ and site/. Run it from a clone of its own, never from the folder you work in.
# The keys come from `avc keys` and stay in a process of their own. -Practice: the same on a copy; nothing goes out and nothing is pushed.
param([switch]$Practice)
$ErrorActionPreference = "Continue"  # PS 5.1 turns native stderr into errors under Stop; exit codes are checked instead
# unattended: an expired GitHub login must fail the push, not open a window that hangs all night
$env:GCM_INTERACTIVE = "never"; $env:GIT_TERMINAL_PROMPT = "0"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$logs = Join-Path $root ".avc-dryrun\live-logs"
New-Item -ItemType Directory -Force $logs | Out-Null
$log = Join-Path $logs ((Get-Date -Format "yyyyMMdd-HHmmss") + ".log")

$env:AVC_LLM_BACKEND = "pc"  # the model on this PC and every free cloud model with a key
$env:AVC_LOCAL_LLM_MODEL = if ($env:AVC_LOCAL_LLM_MODEL) { $env:AVC_LOCAL_LLM_MODEL } else { "qwen4-35b-a3b" }
$env:AVC_LOCAL_LLM_BASE_URL = "http://127.0.0.1:1235/v1"  # llm_tunnel_proxy.py: pauses ClipForge, starts it again 10 minutes after the last request
$env:AVC_LOCAL_LLM_CONTEXT_TOKENS = "98304"
$env:PYTHONIOENCODING = "utf-8"; $env:PYTHONPATH = Join-Path $root "src"

# the owner plays: no sprint, and the model stays off the graphics card; the next one comes at the next planned time
$game = & (Join-Path $root ".venv\Scripts\python.exe") -m avc.gaming
if ($game) { "Skipped: $game is running." | Add-Content $log; "Skipped: $game is running."; exit 0 }

# wake the model; without it the sprint goes on with the cloud models, if there are keys for them
$hello = @{ model = $env:AVC_LOCAL_LLM_MODEL; messages = @(@{ role = "user"; content = "Say OK." }); max_tokens = 3; reasoning_effort = "none" } | ConvertTo-Json -Depth 4
foreach ($try in 1..3) {
  try { Invoke-RestMethod "$($env:AVC_LOCAL_LLM_BASE_URL)/chat/completions" -Method Post -ContentType "application/json" -Body $hello -TimeoutSec 170 | Out-Null; "The model is awake." | Add-Content $log; break }
  catch { "The model does not answer yet (try $try)." | Add-Content $log; if ($try -lt 3) { Start-Sleep -Seconds 60 } }
}
$arguments = @("-m", "avc.cli", "live") + $(if ($Practice) { "--practice" })
$p = Start-Process -FilePath (Join-Path $root ".venv\Scripts\python.exe") -ArgumentList $arguments -WorkingDirectory $root -NoNewWindow -PassThru -RedirectStandardOutput "$log.out" -RedirectStandardError "$log.err"
$null = $p.Handle  # PS 5.1: without the cached handle ExitCode can come back empty
$p.WaitForExit(); $code = $p.ExitCode
"exit code $code" | Add-Content $log
Get-Content "$log.out" -Tail 6
Get-ChildItem $logs | Sort-Object LastWriteTime -Descending | Select-Object -Skip 90 | Remove-Item -Force -Confirm:$false
exit $code
