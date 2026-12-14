# Autonomous Venture Corp (`avc`)

A self-funded, 5-agent autonomous venture company designed to run on **GitHub Actions** + **Free-Tier Gemini API** (`google-genai >= 3.5.0` Interactions API), reserving your **200 Google Colab Compute Units/month** strictly for on-demand GPU burst jobs.

## Architecture
- **5-Role Boardroom**: `RESEARCHER`, `CEO`, `BUILDER`, `GROWTH`, and `QA_CRITIC` (hard veto power before any auto-publish).
- **Smart/Fast Model Routing & Multi-Sprint Loop (v2)**: Hourly GitHub Actions sprints route strategic reasoning to `AVC_MODEL` (`gemini-2.5-flash`, capped by `AVC_SMART_MODEL_DAILY_CAP`) and high-volume steps to `AVC_FAST_MODEL` (`gemini-3.1-flash-lite`) within `AVC_DAILY_CALL_BUDGET`, with `AVC_MULTI_SPRINT_MODE` and `AVC_MAX_REPAIR_PASSES` auto-repair loops.
- **Live Research & Headless Render QA (v2)**: Optional live market research (`AVC_ENABLE_LIVE_RESEARCH`) and Playwright Chromium render checks (`AVC_ENABLE_PLAYWRIGHT_CHECK`) validate interactive products before publishing.
- **Pluggable Venture Engine & Live Demos**:
  - `digital_product`: Builds self-contained HTML/JS tools + Markdown playbooks (`bundle.zip`), publishes live interactive demos to `docs/products/`, and lists products via **Lemon Squeezy JSON:API**.
  - `wildcard_experiment`: Targets ~30% of the venture portfolio for high-upside moonshot experiments, publishing interactive prototypes to `docs/experiments/<venture_id>/`.
  - `short_video`: Generates script/SRT/render specs, queues a Colab GPU render job in `state/gpu_queue.json`, and uploads completed MP4s via **YouTube Data API v3**.
  - **Growth Distribution (v2)**: Optional automated publishing to **Dev.to** (`DEVTO_API_KEY`) and **Bluesky** (`BLUESKY_HANDLE`, `BLUESKY_APP_PASSWORD`).
- **Company Playbook & Lessons Learned (v2)**: Tracks winning patterns, saturated niches, rejected patterns, and sprint lessons across runs.
- **Self-Scaling & Specialist Roster**: Persists company scaling configuration in `state/company_config.json`. The CEO can self-scale via `update_company_config` (hiring/retiring dynamic specialist agents such as GameDev, SEOGrowth, Copywriter, UXDesigner, or DataAnalyst, and adjusting `max_active_ventures` or `model_tier`). Approved treasury reinvestments (`reinvest_treasury` for `gemini_api`, `colab_compute`, `runpod_api`) automatically upgrade model tiers (`free` → `paid_flash` / `paid_pro`), daily LLM call budgets, Colab CU budgets, and venture capacity once resolved.
- **Strict Self-Funded Treasury**: Starts at `$0.00`. Agents can only spend verified earned profit (`available = earned - spent >= 0`) and only with allowlisted API vendors (`gemini_api`, `colab_compute`, `cloudflare_registrar`, `namecheap_api`, `runpod_api`).
- **Telegram Control & Kill Switch**: Stateless `getUpdates` polling for `/pause`, `/resume`, `/status`, `/budget`, `/queue` plus sprint digests and GPU burst alerts.
- **GitHub Pages Command Center**: Static dashboard in `docs/` reading `docs/data/dashboard.json`, including LLM call counters, venture phases, live product demo and experiment links, and the company playbook. Sprint commits automatically trigger GitHub Pages rebuilds after every sprint.

## Quick Start (Local Dry-Run)
```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"

# Run a safe offline sprint using MockLLMClient
avc sprint --dry-run --mock-llm

# Inspect status or run tests
avc status
pytest -v
```

## Local LLM (experimental)
Runs sprint experiments against a model on your own PC through Ollama, at $0 API cost. **Experimental, local only.** It never runs production sprints: GitHub Actions runners cannot reach your PC, and the workflow never sets these variables (a test checks this). The hourly production sprint keeps using the cloud pool.

### Requirements
- Ollama running and listening on loopback only (`127.0.0.1:11434`). Never expose it to the network or through a tunnel.
- The model `qwen2.5:14b`, already pulled. AVC never downloads models.
- Ollama's context length set to exactly `AVC_LOCAL_LLM_CONTEXT_TOKENS` (default 32768), for example with `OLLAMA_CONTEXT_LENGTH=32768` on the Ollama server. Pre-flight reads the running value from `/api/ps` and stops on any difference. Ollama's own default is smaller (16384 was observed), so without this setting pre-flight fails.

Check that the model is served:
```powershell
Invoke-RestMethod http://127.0.0.1:11434/v1/models
```

### Run an experiment
```powershell
$env:AVC_LLM_BACKEND = "local"
$env:AVC_ENABLE_LIVE_RESEARCH = "false"   # optional: no market scraping (see "Network access" below)
avc sprint
```
Exit codes: `0` the sprint finished (or stopped cleanly at its time limit), `1` the sprint failed (for example a local LLM failure mid-sprint), `2` pre-flight failed before the sprint started.

### What local mode enforces
- **Always a dry-run in a sandbox.** Local mode forces dry-run, even with `--live` or `AVC_DRY_RUN=false`. Production `state/` and `docs/` are only read; every write goes to `.avc-dryrun/<timestamp>/` (git-ignored). `AVC_DRY_RUN_DIR` may move the sandbox, but never inside `state/` or `docs/`: that is refused. Artifact and video paths stored in the copied ventures (including absolute paths from this PC or an Actions runner) are pointed into the sandbox, so a resumed venture also writes only there. Nothing is published, committed, pushed, paid or sent to Telegram.
- **No cloud fallback.** Only the Ollama provider is built. No cloud LLM provider is constructed or called, and no cloud LLM credential is used. `Settings()` still loads any cloud key variables from the environment or `.env` into memory, as it always does, but the LLM path never reads them. An HTTP 400 from Ollama is a failure; it is never retried without JSON mode. Any Ollama failure stops the run and is recorded.
- **No generated-code execution.** The Playwright render check is forced off, so generated JavaScript is never run (`node --check` only parses it). Self-improvement is skipped. Running generated code locally needs its own isolation design (for example WSL2 or Docker with no network) before it may be enabled.
- **Local settings checked only in local mode.** Invalid `AVC_LOCAL_*` values are rejected when `AVC_LLM_BACKEND=local`; in cloud mode they are ignored and cannot break cloud sprints or other commands.
- **Loopback-only endpoint.** `AVC_LOCAL_LLM_BASE_URL` must be `http://<loopback IP>:<port>/v1`: `127.0.0.0/8` or `[::1]`, an explicit port, path `/v1`, no user info, query or fragment. Host names, including `localhost`, are rejected. Proxy settings from the environment and the Windows registry are ignored, and redirects are treated as failures.
- **Pre-flight before the sprint.** AVC checks that `/v1/models` lists the model, that `/api/show` reports a byte-level BPE (`gpt2`) tokenizer, a trained context at least as large as the configured one and a readable vocabulary, then sends one short warm-up request, then checks that `/api/ps` reports the model running with exactly the configured context. This time counts against `AVC_LOCAL_SPRINT_DEADLINE_SECONDS` (default 3600), which replaces `AVC_SPRINT_DEADLINE_SECONDS` in local mode. The warm-up is not counted in the sprint's LLM call statistics.

- **Pinned sampling for the three verification judges.** The source-qualification, same-problem and product-fit judges send `temperature: 0.0` and `seed: 42` to Ollama. No other local request sets them, and cloud requests never do. This reduces variation between runs; it does not make replies identical, even for the same request on the same model build (in a 7H.1a repeat the verdict matched but the wording differed), and it says nothing about other model versions, quantizations, hardware or Ollama releases. Treat every verdict as model output, not as a reproducible result.

### Prompt-size guard
Ollama has no token-counting endpoint, and it silently cuts prompts that exceed its context (truncation is on by default in Ollama's chat handler). AVC therefore checks every prompt before sending it:
- It counts the UTF-8 bytes of the final system and user messages. For a byte-level BPE tokenizer every token covers at least one byte, so this is a true upper bound on the token count. It is only proven for that tokenizer type, which is why pre-flight refuses any other.
- The bytes, plus 128 tokens for the chat template, plus `AVC_LOCAL_LLM_MAX_OUTPUT_TOKENS`, must fit in 85% of `AVC_LOCAL_LLM_CONTEXT_TOKENS`. With the defaults that leaves 19,532 bytes for the system and user messages.
- A prompt that does not fit is not sent and not cut: the run stops with a clear error. The bound is conservative: English text is about 4 bytes per real token, so prompts are refused well before the real limit.
- Special-token strings in prompts get a space after their first character before measuring and sending: anything starting with `<|` (`<|im_start|>` becomes `< |im_start|>`), plus every other special token in the served model's vocabulary, read at pre-flight (for Qwen2.5: `<tool_call>`, `</tool_call>` and the unused `[PADn]` tokens). Scraped text therefore cannot inject role markers or tool calls. Ordinary text is unchanged.

### Network access
Local mode keeps LLM traffic on loopback, but a local dry-run can still reach public websites:
- **Live research** scrapes public sources (Hacker News, Product Hunt, GitHub trending and others). Turn it off with `AVC_ENABLE_LIVE_RESEARCH=false`.
- **Competitor checks** fetch the HTTPS pricing pages the model names in its research brief. `AVC_ENABLE_LIVE_RESEARCH=false` does **not** turn these off.

- **GoatCounter stats** are read from `<code>.goatcounter.com` when `AVC_GOATCOUNTER_CODE` and `GOATCOUNTER_API_TOKEN` are set, using that token.

Text from these sources goes into prompts and can attempt prompt injection; the forced dry-run limits any effect to the sandbox.

### Inspect the results
Each run creates one folder; the newest is the last one listed:
```powershell
Get-ChildItem .avc-dryrun | Sort-Object Name | Select-Object -Last 1
```
Inside it:
- `dry_run_report.json`: sprint status, outcome, the actions that would have happened live, and the pre-flight record.
- `local_llm_preflight.json`: model, tokenizer, trained, configured and served context sizes, the number of model special tokens escaped, and how long the checks and warm-up took.
- `local_llm_error.json`: written only when pre-flight fails.
- `state/sprints/*.json`: the full sprint record, including `status` (`local_llm_error` when Ollama failed mid-sprint) and `provider_failures`.

All local settings and their defaults are listed in `.env.example` under "Local LLM backend".

### LM Studio instead of Ollama (opt-in)
Ollama with `qwen2.5:14b` stays the default. `AVC_LOCAL_LLM_SERVER=lmstudio` selects LM Studio's loopback server instead, with every guard above plus:
- **Explicit settings:** `AVC_LOCAL_LLM_BASE_URL=http://127.0.0.1:1234/v1`, `AVC_LOCAL_LLM_MODEL` = the id LM Studio reports, and `AVC_LOCAL_LLM_GGUF_PATH` = that model's GGUF file. LM Studio does not serve the vocabulary, so pre-flight reads the tokenizer type, trained context and special tokens from the file. The file must match the served model's architecture and trained context.
- **Load config:** pre-flight reads `/api/v1/models` before and after the warm-up and requires exactly one loaded instance with `context_length` equal to `AVC_LOCAL_LLM_CONTEXT_TOKENS` and `parallel` 1 (`lms load <id> -c 32768 --parallel 1`).
- **JSON mode:** LM Studio refuses `json_object`, so AVC sends a `json_schema` that only says "an object", the same constraint Ollama gets. The pydantic schema is still the only check that counts.
- **Reasoning:** `AVC_LOCAL_LLM_REASONING=off` (default) sends `reasoning_effort: none` and stops on a reply that used reasoning tokens. Reasoning text is never parsed: replies containing reasoning-channel markers stop the run.
- **Prompt size:** byte-level BPE (`gpt2`) and `gemma4` tokenizers are accepted. Every reply's reported `prompt_tokens` must stay within the byte bound, or the run stops.

Measured on an RX 7900 XTX with 32 GB RAM (Gemma 4 26B A4B QAT Q4_0, Vulkan runtime, 32K context): about 16.6 GB VRAM, but `llama-server` also holds about 17 GB of RAM. Its prompt cache (llama.cpp `--cache-ram`, default 8 GiB) added another 8.9 GB during the comparison run, leaving 0.3 GB free. `lms load` cannot lower that cache, so check free RAM before using this model on a 32 GB machine.

Qwen 3.6 27B (`qwen/qwen3.6-27b`, Q4_K_M, the model used for local sprints since 2026-12-12): full sprints need 64K context, `lms load qwen/qwen3.6-27b -c 65536 --parallel 1` with `AVC_LOCAL_LLM_CONTEXT_TOKENS=65536`. At 32K one sprint prompt (22 KB) is refused by the prompt-size guard. Measured peak: 22.5 to 23.1 GB of 24 GB VRAM. Most of `llama-server`'s RAM is memory-mapped weights that Windows can drop; its real growth is the prompt cache (up to about 9.3 GB private working set).

### Watch mode: automatic local sprints (since 2026-12-12)
`AVC_LOCAL_WATCH_MODE=true` (local backend only) is still a dry-run: nothing is published, sold or spent, Playwright stays off and `--live` cannot change that. Two things differ: one sandbox (`.avc-dryrun/watch/`) is kept between sprints, so each sprint builds on the last, and Telegram messages and commands (`/pause`, `/resume`, `/resolve`, `/decline`) really go to and from the owner.
- `scripts/watch_sprint.ps1` runs one sprint: it reads production from a separate worktree on `main` (`.avc-publish/`, never your checkout), loads Qwen in LM Studio unless the GPU is already busy (over 5 GB in use: the sprint is skipped), runs `avc sprint`, unloads the model, then pushes only `docs/data/` to `main` so GitHub Pages shows the sprint. `-NoPush` keeps it local. Logs: `.avc-dryrun/watch-logs/`.
- `scripts/install_watch_task.ps1` registers the Windows task "AVC watch sprint": every 3 hours (00:00, 03:00, ...) while you are signed in.
- `scripts/watch_toggle.ps1 on|off|status` turns it on or off. Telegram needs `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` in `.env`.
- Stop the cloud sprint first (the external cron that dispatches `sprint.yml`): two writers to `docs/data/` would overwrite each other.

## Demand gate: source qualification and same problem
Before any comparison, each cited sentence must pass on its own. AVC copies the exact sentence from the fetched record and rejects it without a model call if it starts with `>` (quoted) or also appears in another fetched record other than as a `>` quote of it (authorship unclear; the original author of a quoted sentence still counts). Across threads, a sentence under 7 words found only inside someone else's longer sentence is a common phrase, not a copy; inside one thread it is a copy, and so is a reply sentence that contains another record's sentence of 7+ words. Pain research also reads up to 80 replies under each of the 3 most-discussed Ask HN threads opened by a stated need: every reply is its own record by its own author and is never credited with the thread title, which someone else wrote. A separate call per sentence (`SourceQualification`) first copies two facts from the whole post (words where its author says they built, are building, sell or offer something for the problem; words saying it is solved), then says who the sentence itself says is affected (`the_author`, people in general, a company or product, nobody specific, unclear), then classifies the sentence as `own_unresolved_problem`, `already_solved`, `announcement_or_pitch`, `general_opinion`, `question_or_survey`, `promotion`, `quoted_from_someone_else` or `ambiguous`, copies the sentence words showing the author has the problem now, and describes actor, task, obstacle and wanted outcome. It counts only if the author is the one affected, it is `own_unresolved_problem`, no built/offered or solved words were reported and the experience words are in the fetched sentence. There is no word-overlap rule: a problem may be worded any way. English word lists (`states_need`, `record_disqualifier`) only rank records.

The same-problem judge reads each original record itself: title, exact cited sentence and up to 600 characters of surrounding text on each side, inside the untrusted-data fence. It never sees the qualification judge's descriptions (they stated mechanisms and steered the comparison in Stage 7H.5; they stay in the audit) or the proposed product. It answers in a fixed order: per author the copied evidence, actor, task, wanted result, obstacle and how the obstacle shows up; how the cases differ and whether that changes the need; `same_task`, `same_desired_outcome` and, as supporting evidence only, `same_obstacle` (different mechanisms can block the same need); a required `relation` (`same_specific_need`, `related_but_distinct`, `different_problem`, `insufficient_evidence`); the shared need; and only then `authors_with_shared_need`. The gate counts an author only with `same_specific_need`, yes on task and wanted result, the author listed with the need, evidence copied from that author's own sentence, a complete description and a shared need that is more than a broad category; any sentence id outside the evidence rejects the whole answer. Whether the product solves the need is decided only by the separate per-author product-fit check, which every launch must pass. Stored approvals recheck both answers. Source qualification also requires `specificity: concrete_task_blocked`: a feeling, mood or broad criticism is not a product opportunity.

**Unreliable judgements fail safely (Stage 7H.7).** The comparison is asked twice, once per author order (A then B, B then A), each a fresh call on copies of the same original records. An author counts only if at least one answer passes every check above on its own and the other answer does not call them `different_problem` (the owner's choice, 2026-12-12: requiring both orders to agree rejected 2 of 6 genuine pairs; the owner request then says the orders split). If the other answer names the same need but leaves an author out, that author does not count. When both pass they must name the same authors. The owner request always shows the latest readings. A passing answer must describe each author's task and wanted result from that author's own record: a description with no word from its own record, one that fits another author's record better, or the same task and wanted result written word for word for two authors (the copied descriptions Qwen gave in 7H.6) rejects that author. These checks only reject; agreement between two calls and shared words prove nothing. The exact title, sentence and surrounding text each call read, both author orders and both answers are stored and rechecked with every approval.

**The owner approves every same-problem match.** When every automated check passes (qualification, both comparisons, grounding, competitors, product fit), the launch is still postponed and the gate opens one owner request (`avc requests`, category `approval`) listing the exact sentences, URLs and authors, with the model's readings marked unverified. Only the owner's reply to that request counts: `avc resolve <id>` (or Telegram `/resolve`, owner chat only) approves those exact sentences, `avc decline <id>` refuses them, and a decline wins over any approval. A request the CEO model opens, any model text, confidence or agreement never approves a match. Every route that builds, resumes, iterates or publishes a venture rechecks the stored approval and looks the owner's answer up again in state, so a later decline stops them all. Offline mock runs on synthetic records use a synthetic stand-in that production never accepts. Limit: an approval covers one exact set of sentences; if research picks other sentences next sprint, a new request is opened.

**Calibration status (open):** on the Stage 7H.2 data (calibration only, 13 cases, 31 local calls), no pair passed the comparison, so no owner request was opened and nothing wrong was accepted. All three genuine-pair cases were false rejects: the two author orders disagreed (MFA vs SMS lock-out: `different_problem` one way, `related_but_distinct` with yes on task and wanted result the other way; freelance work: the reversed order described the authors from other parts of their posts). The labelled different pair (CVE review vs unreliable AI security tools) was rejected in both orders, though with yes on task and wanted result next to `related_but_distinct`. Over five designs (7H.3-7H.7) qwen2.5:14b has not given a reliable same-problem answer; the owner's approval is what makes a match trustworthy. No independent validation exists yet.

## Demand gate: product fit
A launch passes the demand gate only if every counted author's problem is directly solved by the product. The CEO must list 1-8 concrete `product_capabilities`. A separate call per author judges the problem stated in that author's exact verified sentence; the post title and surrounding text are shown only to clarify it, and another problem elsewhere in the post is never judged. The judge copies the words of the verified sentence that state the problem (the gate checks they are in that sentence), then answers `directly_solves`, `partially_addresses`, `does_not_solve` or `uncertain` against the numbered capabilities only. A `directly_solves` verdict must cite the minimum capabilities needed, each with its own explanation that names what the capability does and words of the verified sentence. These checks are about form: they reject evidence taken from elsewhere in the post and explanations that tie a capability to nothing in the sentence, but an explanation that reuses the sentence's topic words can still cite an irrelevant capability. Whether a capability really removes the problem stays the model's judgment.

**Production-readiness gap (open):** the capabilities are *proposed*, not implemented functionality. The builder and QA prompts see them only inside the fenced demand-evidence JSON, as information: they are not part of the `ProductSpec`, nothing instructs the builder to implement them, no QA criterion checks them, and the final QA approval does not cover them, so a built product may lack them. The evidence record says so (`product_fit.capabilities_status`). Before publication relies on this gate, final QA must verify each promised capability (at least every one a fit verdict cited) against the generated implementation, and the QA approval (already bound to the product fingerprint) must record that check.

## GitHub Actions & Live Setup
1. **Push this repository to GitHub** and enable **GitHub Pages** (`Settings -> Pages -> Source: Deploy from branch -> main /docs`).
2. **Add Repository Secrets** (`Settings -> Secrets and variables -> Actions`):
   - `GEMINI_API_KEY` (required for live agent reasoning)
   - `LEMONSQUEEZY_API_KEY`, `LEMONSQUEEZY_STORE_ID`
   - `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, `YOUTUBE_REFRESH_TOKEN`
   - `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`
   - `DEVTO_API_KEY`, `BLUESKY_HANDLE`, `BLUESKY_APP_PASSWORD` (optional growth distribution)
   - `GOATCOUNTER_API_TOKEN` secret + `AVC_GOATCOUNTER_CODE` variable (free visitor and checkout-click analytics; after `AVC_TRACTION_REVIEW_DAYS`=14 days each live product is classified as revenue / insufficient distribution / poor conversion / no demonstrated demand and a human-review task is filed; nothing is killed automatically). Visits and clicks are only used after you confirm one live response and set the variable `AVC_GOATCOUNTER_VERIFIED=true`; check with `python -c "from avc.funnel import fetch_goatcounter_visits as f; print(f('<code>', '<token>'))"` (expect a dict of path -> visitors)
3. **Dry-Run First**: Leave `AVC_DRY_RUN=true` until you have checked a dry-run's outputs. A dry-run copies `state/` and `docs/` into `.avc-dryrun/<timestamp>/`, writes only there, sends nothing (Telegram, Dev.to, Bluesky, Stripe, Lemon Squeezy, YouTube), spends no treasury money, opens no PR, and in Actions skips the commit/push (so GitHub Pages is not redeployed). It prints and saves `dry_run_report.json` listing what would have happened live. Set repository variable `AVC_DRY_RUN=false` (or dispatch with `dry_run=false`) when ready for full auto-publish.
4. **Colab GPU Bursts**: When Telegram alerts you of a queued video render, open `colab/gpu_burst_worker.ipynb` in Google Colab, run all cells, and it will render the MP4, push state back to GitHub, and call `runtime.unassign()` automatically.
5. **Hourly Sprints**: GitHub Actions schedules the sprint at the top of every hour UTC. Scheduled workflows run from the default branch and may start late during periods of GitHub Actions load.
