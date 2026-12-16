# One watch-mode sprint on this PC with the local model (Task Scheduler runs it; see install_watch_task.ps1).
# Watch mode is a dry-run: nothing is published, sold or spent. Only two things leave this PC:
#   1. Telegram messages to the owner (token and chat id from .env)
#   2. docs/data/ (the dashboard), pushed to main so GitHub Pages shows the sprint
param([switch]$NoPush)
$ErrorActionPreference = "Continue"  # PS 5.1 turns native stderr into errors under Stop; exit codes are checked instead
# runs unattended: an expired GitHub login must fail the push, not open a login window that hangs the run all night
$env:GCM_INTERACTIVE = "never"; $env:GIT_TERMINAL_PROMPT = "0"
$repo = Split-Path -Parent $PSScriptRoot
$lms = Join-Path $env:USERPROFILE ".lmstudio\bin\lms.exe"
$model = "qwen4-35b-a3b"
$work = Join-Path $repo ".avc-dryrun"
$pub = Join-Path $repo ".avc-publish"  # a separate git worktree on main: the owner's checkout is never touched
New-Item -ItemType Directory -Force (Join-Path $work "watch-logs") | Out-Null
Start-Transcript -Path (Join-Path $work ("watch-logs\" + (Get-Date -Format "yyyyMMdd-HHmmss") + ".log")) | Out-Null

function Invoke-Git { & git -C $pub @args; if ($LASTEXITCODE -ne 0) { throw "git $args failed ($LASTEXITCODE)" } }
. (Join-Path $PSScriptRoot "clipforge_pause.ps1")
$clipForgePause = Join-Path $env:USERPROFILE "Desktop\AutoClipProject\clipforge\work\pause.json"

$lock = Join-Path $work "watch.lock"
if ((Test-Path $lock) -and ((Get-Date) - (Get-Item $lock).LastWriteTime).TotalHours -lt 2) {
  "Another watch sprint is running; skipping."; Stop-Transcript | Out-Null; exit 0
}
New-Item -ItemType File -Force $lock | Out-Null
$loadedHere = $false
$pausedClipForge = $false
$stoppedClipForge = $false
try {
  # production for watch mode = main as GitHub has it (state/ and docs/), read only
  & git -C $repo fetch -q origin main
  if (-not (Test-Path (Join-Path $pub ".git"))) {
    if (Test-Path $pub) { throw "$pub exists but is not a git worktree; delete it and run again" }
    & git -C $repo worktree prune
    & git -C $repo worktree add --detach $pub origin/main; if ($LASTEXITCODE) { throw "worktree add failed" }
  }
  # never reset anything but the publish worktree: a half-deleted folder would make git find the owner's checkout
  $top = (& git -C $pub rev-parse --show-toplevel | Out-String).Trim()
  if ([IO.Path]::GetFullPath($top) -ne [IO.Path]::GetFullPath($pub)) { throw "publish worktree check failed ($top)" }
  Invoke-Git reset -q --hard origin/main

  # pause ClipForge first: it frees its GPU memory, and its "lms unload --all" must be done before our model loads
  $pausedClipForge = Suspend-ClipForge $clipForgePause
  if ($pausedClipForge -and (Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -match "clipforge" })) {
    # shortcut: its watcher checks every 15 s and unloads within seconds; 45 s covers that unless ClipForge hangs
    "Paused ClipForge; waiting 45 s for it to free the GPU."; Start-Sleep -Seconds 45
    $stoppedClipForge = (Stop-ClipForge) -gt 0
    if ($stoppedClipForge) { "Stopped ClipForge to free its memory; it starts again after the sprint." }
  }

  # the model needs ~18 of 24 GB video memory: skip while a game or another model holds the GPU
  try { $gpu = ((Get-Counter "\GPU Adapter Memory(*)\Dedicated Usage" -ErrorAction Stop).CounterSamples | Measure-Object CookedValue -Sum).Sum / 1GB }
  catch { "Cannot read GPU memory use; skipping this sprint to be safe."; return }
  $running = (& $lms ps 2>&1 | Out-String) -match [regex]::Escape($model)
  if (-not $running -and $gpu -gt 5) { "GPU busy ({0:N1} GB in use); skipping this sprint." -f $gpu; return }
  $serverWasUp = (& $lms server status 2>&1 | Out-String) -match "server is running"
  if (-not $serverWasUp) { & $lms server start --port 1234 --bind 127.0.0.1 2>&1 | Out-Null }
  if (-not $running) {
    & $lms load $model -c 98304 --parallel 1 --gpu max --identifier $model --ttl 7200 -y 2>&1 | Out-Null
    if ($LASTEXITCODE) { throw "model load failed" }
    $loadedHere = $true
  }

  $env:AVC_LLM_BACKEND = "local"
  $env:AVC_LOCAL_WATCH_MODE = "true"
  $env:AVC_DRY_RUN = "true"
  $env:AVC_STATE_DIR = Join-Path $pub "state"
  $env:AVC_DOCS_DIR = Join-Path $pub "docs"
  $env:AVC_LOCAL_LLM_SERVER = "lmstudio"
  $env:AVC_LOCAL_LLM_MODEL = $model
  $env:AVC_LOCAL_LLM_BASE_URL = "http://127.0.0.1:1234/v1"
  $env:AVC_LOCAL_LLM_GGUF_PATH = Join-Path $env:USERPROFILE ".lmstudio\models\unsloth\Qwen4-35B-A3B-GGUF\Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf"  # shard 1 holds the tokenizer metadata
  $env:AVC_LOCAL_LLM_REASONING = "off"
  $env:AVC_LOCAL_LLM_JUDGE_REASONING = "on"
  $env:AVC_SKIP_DEBATE_WHEN_UNLAUNCHABLE = "true"
  $env:AVC_LOCAL_LLM_CONTEXT_TOKENS = "98304"  # 65536 was ~800 tokens short for the CEO decision (2026-12-13)
  $env:AVC_LOCAL_SPRINT_DEADLINE_SECONDS = "2700"  # ends well inside the task's 1-hour limit, so cleanup still runs
  $env:PYTHONIOENCODING = "utf-8"
  $env:GITHUB_REPO_SLUG = ((& git -C $repo remote get-url origin) -replace "^.*github\.com[:/]", "" -replace "\.git$", "")  # for the dashboard link
  $sprintLog = Join-Path $work ("watch-logs\sprint-" + (Get-Date -Format "yyyyMMdd-HHmmss") + ".log")
  $p = Start-Process -FilePath (Join-Path $repo ".venv\Scripts\avc.exe") -ArgumentList "sprint" -WorkingDirectory $repo `
    -RedirectStandardOutput $sprintLog -RedirectStandardError "$sprintLog.err" -NoNewWindow -PassThru
  $null = $p.Handle  # PS 5.1: without the cached handle ExitCode can come back empty
  $p.WaitForExit(); $code = $p.ExitCode
  Get-Content $sprintLog -Tail 6
  "avc sprint exit code: $code"

  # publish only the dashboard data the sprint wrote into the persistent watch sandbox
  $data = Join-Path $work "watch\docs\data"
  if ($NoPush -or -not (Test-Path (Join-Path $data "dashboard.json"))) { "Not pushing (NoPush or no dashboard)."; return }
  & robocopy $data (Join-Path $pub "docs\data") /E /NFL /NDL /NJH /NJS /NP | Out-Null
  if ($LASTEXITCODE -ge 8) { throw "copying the dashboard failed ($LASTEXITCODE)" }
  Invoke-Git add docs/data
  & git -C $pub diff --cached --quiet
  if ($LASTEXITCODE -eq 0) { "Dashboard unchanged; nothing to push."; return }
  # unattended: a signing passphrase prompt would time out and nothing gets pushed (owner's choice, 2026-12-13)
  Invoke-Git -c user.name=avc-watch -c user.email=avc-watch@users.noreply.github.com -c commit.gpgsign=false commit -q -m "chore(watch): local sprint dashboard"
  try {
    Invoke-Git push -q origin HEAD:main
  }
  catch { "Push failed: the GitHub login may have expired. Run git push once in the AVC folder to sign in again."; throw }
  "Pushed the dashboard to main."
} finally {
  if ($loadedHere) { & $lms unload $model 2>&1 | Out-Null }
  if ($loadedHere -and -not $serverWasUp) { & $lms server stop 2>&1 | Out-Null }
  if ($pausedClipForge) { Resume-ClipForge $clipForgePause; "ClipForge resumed." }
  if ($stoppedClipForge) { Start-ClipForge; "ClipForge restarted." }  # after the resume, so it starts unpaused
  Remove-Item -Force $lock -ErrorAction SilentlyContinue
  Stop-Transcript | Out-Null
}
exit $(if ($code) { $code } else { 0 })  # the task shows the sprint's own result
