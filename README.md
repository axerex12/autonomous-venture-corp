# Autonomous Venture Corp (`avc`)

A self-funded, 5-role autonomous venture studio designed to run on **GitHub Actions** (or a 24/7 VPS) using a **free-tier multi-provider LLM pool** (**Gemini** `gemini-4-hydrogen` / `gemini-3.6-flash` → **Groq** `openai/gpt-oss-120b` → **OpenRouter** → **Cloudflare** `gpt-oss-120b` → `gemini-3.1-flash-lite`), **Polar.sh** for Merchant-of-Record `bundle.zip` fulfillment, **Modal** serverless media rendering, and **GitHub Pages** for live product storefronts and the command center.

## Architecture
- **5-Role Boardroom**: `RESEARCHER`, `CEO`, `BUILDER`, `GROWTH`, and `QA_CRITIC` (hard veto power before any auto-publish), plus dynamic specialist agents (`update_company_config`).
- **Smart Multi-Provider Routing & Multi-Phase Sprints**: Cloud sprints route strategic reasoning, demand judging, building, and QA to smart models (`AVC_MODEL=gemini-4-hydrogen`, `AVC_FALLBACK_MODEL=gemini-3.6-flash`, Groq `openai/gpt-oss-120b`, OpenRouter, Cloudflare) with transient smart retries, 2-strike exhaustion, and **cross-family QA routing** (so QA prefers a different model family than the builder). Fast copy steps use `AVC_FAST_MODEL` (`gemini-3.1-flash-lite`). `AVC_PHASES_PER_SPRINT=2`, `AVC_MULTI_SPRINT_MODE`, and `AVC_MAX_REPAIR_PASSES` advance builds cleanly across sprints.
- **Live Market Research**: Scrapes and corroborates pain signals across **Ask HN + top threads**, **GitHub Issues + comments**, **Reddit OAuth**, **StackExchange**, **Lobsters**, **5 Discourse forums** (Obsidian, Cursor, OpenAI, n8n, Logseq), **Product Hunt**, and **Google Trends**, plus Playwright JS fallback in `CompetitorVerifier`.
- **Iterative Builder, Visual QA & Sandbox Isolation**:
  - `AVC_ENABLE_ITERATIVE_BUILDER=true` runs a test/fix loop (`BuilderToolAction`) during `build_core` / `build_polish`.
  - `AVC_ENABLE_PLAYWRIGHT_CHECK=true` runs headless Chromium smoke checks, input focus-retention verification, and captures `.avc_previews/preview_desktop.png` for multimodal Visual QA and `og:image` social previews.
  - On local PCs and VPS hosts, `AVC_SANDBOX_BACKEND=docker` (`deploy/sandbox/Dockerfile`) runs generated-app checks inside an isolated `--network=none`, `--read-only`, non-root container.
- **Pluggable Venture Engine & Real Fulfillment**:
  - `digital_product`: Builds offline HTML/JS/CSS toolkits + Markdown playbooks (`bundle.zip`), deploys gated interactive browser previews (`AVC_DEMO_MODE`) + SEO landing pages to `docs/products/<slug>/`, and sells the full offline bundle via **Polar.sh** (Merchant of Record with file upload + downloadable benefit + checkout link; Stripe / Lemon Squeezy also supported).
  - `ecosystem_pack`: Builds and validates Chrome MV3 extensions, n8n workflow packs, and Python CLI tools.
  - `micro_saas`: Builds static + API-backed micro-SaaS bundles with offline demo fallbacks.
  - `wildcard_experiment`: Targets ~30% of the venture portfolio for high-upside moonshot experiments, publishing interactive prototypes to `docs/experiments/<venture_id>/`.
  - `short_video`: Generates script/SRT/render specs and renders MP4s via **Modal** (`modal_workers/media_worker.py` — ffmpeg + Edge-TTS + Pillow) or **Colab GPU** bursts (`state/gpu_queue.json`), with optional **YouTube Data API v3** upload.
- **Automated Marketing & Closed-Loop CRO (`src/avc/marketing/`)**:
  - Generates per-product SEO comparison/how-to guides (`docs/products/<slug>/guides/`) and updates `docs/sitemap.xml` + `docs/robots.txt`.
  - Adds **Formspree** email capture (`AVC_EMAIL_CAPTURE_ENDPOINT`) to product landing pages.
  - Auto-publishes announcements/tutorials to **Dev.to** (`DEVTO_API_KEY`) and **Bluesky** (`BLUESKY_HANDLE`, `BLUESKY_APP_PASSWORD`) and generates `launch_kit.json` (Product Hunt, Show HN, Reddit, cold outreach DM).
  - **Buyer Radar** matches fresh research threads with ≥2 domain-keyword overlap to published products and sends deduplicated **Telegram** lead alerts.
  - **Closed-Loop CRO (`run_growth_experiment`)** reads **GoatCounter** traffic + conversion metrics and proposes/deploys updated headlines, copy, and pricing.
- **Strict Self-Funded Treasury & Telegram Control**: Starts at `$0.00`; agents can only spend verified earned profit (`available = earned - spent >= 0`) on allowlisted vendors. Stateless Telegram `getUpdates` polling supports `/pause`, `/resume`, `/resolve`, `/decline`, `/status`, `/budget`, and `/queue`.
- **GitHub Pages Command Center**: Static dashboard in `docs/` reading `docs/data/dashboard.json`, showing live/practice status, the 3-hour sprint countdown, office replay, demand-gate progress, ventures, playbook lessons, and treasury ledger.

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
- **Cloud fallback (opt-in via `company_config.use_gemini_free`)**: By default local mode uses only Ollama/LM Studio. When `use_gemini_free=true` and `GEMINI_API_KEY` is set, smart calls try Gemini (`gemini-4-hydrogen` → `gemini-3.6-flash`) and roll over to your local model (with `AVC_LOCAL_LLM_JUDGE_REASONING=on`) before `gemini-3.1-flash-lite`.
- **Isolated generated-code execution**: When `AVC_SANDBOX_BACKEND=docker`, Playwright render checks run inside the locked-down `avc-sandbox:latest` container (`--network=none`, `--read-only`, non-root, CPU/memory/PID limits). Without Docker (`none`), Playwright stays off in local mode (`node --check` only). Self-improvement is always skipped in local mode.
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

**Calibrating a new local judge (e.g. Qwen4-35B-A3B):** `scripts/calibrate_local_judge.py` runs the labelled Stage 7H pairs in `scripts/calibration_cases.json` (6 genuine, 5 different-problem, 3 unqualified; two different-problem pairings are marked RECONSTRUCTED, and 3 genuine pairs plus 1 cross-domain different pair were added 2026-12-16 from external evidence after the first Qwen4 run, which also replaced the questionable D03 pairing) through the real gate, with the configured local model answering source qualification and the same-problem comparison in both author orders. Product fit, competitor verification and owner approval are deterministic pass-throughs, so only judge behaviour is measured. It is local/dry-run only: loopback provider in a throwaway sandbox, no cloud credential read, no production state written, no model downloaded. Load the model first with context matching `AVC_LOCAL_LLM_CONTEXT_TOKENS` and `parallel` 1, then (PowerShell, LM Studio):

```powershell
$env:AVC_LLM_BACKEND = "local"
$env:AVC_LOCAL_LLM_SERVER = "lmstudio"
$env:AVC_LOCAL_LLM_BASE_URL = "http://127.0.0.1:1234/v1"
$env:AVC_LOCAL_LLM_MODEL = "qwen4-35b-a3b"   # the exact id LM Studio reports
$env:AVC_LOCAL_LLM_CONTEXT_TOKENS = "65536"  # must equal the loaded context_length
$env:AVC_LOCAL_LLM_GGUF_PATH = "<path to the served GGUF file>"
python scripts/calibrate_local_judge.py --json-out calibration-qwen4.json
```

`python scripts/calibrate_local_judge.py --mock` smoke-tests the script offline (the mock answers yes to everything, so false accepts there are expected). Reading the report: per-case verdicts with relations and rejection reasons, then genuine pairs passed (and how many with both author orders agreeing), false rejects, false accepts, unqualified correctly rejected, and total judge calls, against the qwen2.5:14b baseline above (0 pairs passed, 3/3 genuine false-rejected, 0 false accepts). Exit code is 1 if any different-problem pair passes. Proposed promotion criteria (owner decides, not yet policy): promote the local model to gate-judge duty only if every genuine pair passes, zero different-problem pairs pass, and unqualified sources are rejected; anything less keeps it fallback-only. Owner approval per match still applies either way, and routing is not changed by this script. Caveat: LM Studio pre-flight currently accepts only `gpt2`/`gemma4` GGUF tokenizers for the prompt-size bound, so a Qwen4 GGUF may be refused before calibration starts; that refusal is a guard gap to fix separately, not a judge result.

**Local pre-screen judge + persistent provider health (2026-12-16).** Qwen4-35B-A3B calibration (expanded fixture): 3/6 genuine pairs passed, 0/5 false accepts, 3/3 unqualified rejected — a safe judge with weak recall, not promotion-grade as sole judge. `AVC_PRESCREEN_LOCAL_ENABLED` (default off) uses that asymmetry: the local/self-hosted provider answers source-qualification and same-problem judge calls first, its accepts are trusted (no smart call spent, same deterministic checks and stored-judgement recheck as any judge), and every reject/uncertain/local failure escalates to the smart pool instead of killing the source. Verdicts are audited in `evidence.prescreen_audit` and the sprint's `research_sources.local_prescreen`; owner approval per match is unchanged. Enable it only where a local model runs (local backend, or `SELF_HOSTED_LLM_URL` tunnel in Actions — set the repo variable `AVC_PRESCREEN_LOCAL_ENABLED=true` then); with no local provider reachable it degrades to normal routing. Separately, provider failure/cooldown state now persists in `state/provider_health.json` (`AVC_PROVIDER_HEALTH_ENABLED`, on by default; cooldown doubles per consecutive failure from `AVC_PROVIDER_COOLDOWN_BASE_SECONDS`, capped at `AVC_PROVIDER_COOLDOWN_CAP_SECONDS`): providers in cooldown are skipped/demoted next sprint, success resets, and if every provider is cooling down the earliest-expiring is tried first — never skip all.

## Demand gate: probe tier, banked evidence, infra failures

The build gate above is strict, and a serial chain of LLM judges fails good opportunities multiplicatively, so a cheaper tier sits under it (2026-12-16). **Probe gate** (`AVC_PROBE_GATE_ENABLED`, on by default): an opportunity the build gate postpones still passes to the validation-landing-page stage — marked `probing`, with the evaluation stored in its evidence — with `AVC_PROBE_MIN_QUALIFIED_SOURCES` (default 1) qualified distinct-author pain quote, or 2+ verbatim distinct-author quotes. No competitor is required at this tier and a same-problem disagreement is recorded, not fatal; the waitlist (`AVC_PROBE_WAITLIST_TARGET`, default 5) is the demand test. Probing never builds, publishes a checkout or charges anyone: only the full build gate can launch a venture. **Banked evidence** (`AVC_GATE_BANK_EVIDENCE`, on by default): qualified quotes persist on the opportunity (`evidence.banked_pain_quotes`) and count toward the 2-distinct-author build requirement in later sprints, so one qualified source is not re-rolled away. **Infra failures** (`AVC_GATE_INFRA_FAILURES_COUNT`, off by default): postponements caused by timeouts, provider errors, off-schema judge replies or unavailable research are recorded but do not count toward the `AVC_GATE_MAX_DEMAND_POSTPONEMENTS` expiry limit. **Competitor check** (`AVC_GATE_COMPETITOR_REQUIRED`): set it to `false` to make the check advisory — a verified competitor is still recorded as confidence, but none named or verified no longer postpones a launch (stored approvals are rechecked under the same setting). It defaults to `true`, the pre-loosening hard requirement, because stored approvals treat a missing verified competitor as corrupted evidence; flipping it is an explicit owner policy change.

## Research: persistent corpus, wider corroboration, external evidence inbox

Corroboration (a second distinct author with the same problem) was the bottleneck: most postponements had exactly one qualified source. Fetching is plain HTTP and costs no LLM tokens; token spend is bounded by the prompt caps below, so search breadth can grow while the prompt stays flat. **Persistent corpus** (`AVC_RESEARCH_CORPUS_ENABLED`, on by default; `AVC_RESEARCH_CORPUS_MAX_RECORDS`, default 2000): every sprint's pain records are stored in `state/research_corpus.json` (deduped by source id, lowest pre-score/oldest evicted past the cap) and merged back into the next sprint's digest, so a singleton can meet its second person weeks later. Dry runs write only inside the sandbox state dir. **Wider second-person search**: watchlist lifetime `AVC_RESEARCH_WATCH_DAYS` and query count `AVC_RESEARCH_MAX_WATCH_QUERIES` (code defaults 7/4, the sprint workflow ships 30/12), deterministic query variants with `AVC_RESEARCH_QUERY_VARIANTS_ENABLED` (synonym swaps plus "workaround"/"alternative" templates, no LLM), corroboration across Discourse/GitHub/StackExchange/Lobsters with per-source request budgets that respect documented rate limits (GitHub search 10/min unauthenticated, StackExchange 300/day/IP). **Pile-on depth**: `AVC_RESEARCH_DISCOURSE_TOPICS_PER_FORUM` / `AVC_RESEARCH_DISCOURSE_POSTS_PER_TOPIC` (workflow ships 5/30; GitHub issues are already reaction-sorted). **Deterministic pre-scoring** ranks records before any prompt (willingness-to-pay and workaround-cost phrases, recency, popularity, vendor-internal penalty) with a per-author diversity cap, and **hard prompt caps** `AVC_RESEARCH_PROMPT_MAX_RECORDS` (48) / `AVC_RESEARCH_PROMPT_MAX_CHARS` (36000) bound prompt text regardless of corpus size. **Funnel metrics** (`AVC_RESEARCH_FUNNEL_METRICS_ENABLED`, on by default) record per-origin fetched/verbatim/need-stating/multi-author-thread counts in the sprint's `research_sources` and `state/research_funnel.json`.

**External evidence inbox** (`AVC_EXTERNAL_EVIDENCE_ENABLED`, on by default): an outside researcher (e.g. Muse on a weekly pass) can commit `state/external_evidence.json` — a JSON list of verbatim pain quotes — and each entry is merged into the sprint digest as an ordinary `pain_search` record, so every demand-gate check (verbatim sentence, distinct author, same problem, product fit) applies unchanged. Required fields: `quote` (verbatim, at least 20 chars), `url` (https), `author`, `source`, `fetched_at` (ISO timestamp). Optional: `problem_hint`, `opportunity_id` (stored as tags only, never credited to the author as a title). Malformed entries are skipped with the reason recorded in `research_sources.external_evidence`; duplicates of already-fetched records are dropped by source id. See `state/external_evidence.example.json` for the schema example.

## Demand gate: product fit
A launch passes the demand gate only if every counted author's problem is directly solved by the product. The CEO must list 1-8 concrete `product_capabilities`. A separate call per author judges the problem stated in that author's exact verified sentence; the post title and surrounding text are shown only to clarify it, and another problem elsewhere in the post is never judged. The judge copies the words of the verified sentence that state the problem (the gate checks they are in that sentence), then answers `directly_solves`, `partially_addresses`, `does_not_solve` or `uncertain` against the numbered capabilities only. A `directly_solves` verdict must cite the minimum capabilities needed, each with its own explanation that names what the capability does and words of the verified sentence. These checks are about form: they reject evidence taken from elsewhere in the post and explanations that tie a capability to nothing in the sentence, but an explanation that reuses the sentence's topic words can still cite an irrelevant capability. Whether a capability really removes the problem stays the model's judgment.

**Capability binding (implemented):** `ProductSpec.promised_capabilities` records the demand-gate capabilities, `QACriticAgent.review_spec` audits the spec before code is written, and final `QACriticAgent.review` verifies each promised capability against the generated files and Visual QA screenshots before approving publication.

## GitHub Actions & Live Setup
1. **Push this repository to GitHub** and enable **GitHub Pages** (`Settings -> Pages -> Source: Deploy from branch -> main /docs`).
2. **Add Repository Secrets & Variables** (`Settings -> Secrets and variables -> Actions`):
   - **LLM Pool Secrets**: `GEMINI_API_KEY` (required), plus optional free fallbacks `GROQ_API_KEY`, `OPENROUTER_API_KEY` (or `OPEN_ROUTER`), `CLOUDFLARE_API_TOKEN` + `CLOUDFLARE_ACCOUNT_ID`, `CEREBRAS_API_KEY`, `MISTRAL_API_KEY`, `HF_API_TOKEN`.
   - **Storefront & Fulfillment**: `POLAR_ACCESS_TOKEN` (primary Polar.sh Merchant of Record; `STRIPE_SECRET_KEY` / `LEMONSQUEEZY_API_KEY` + `LEMONSQUEEZY_STORE_ID` also supported).
   - **Research & Media**: `REDDIT_CLIENT_ID`, `REDDIT_CLIENT_SECRET`, `MODAL_ENDPOINT_URL`, `MODAL_AUTH_TOKEN`, plus optional `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, `YOUTUBE_REFRESH_TOKEN`.
   - **Telegram & Distribution**: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `DEVTO_API_KEY`, `BLUESKY_HANDLE`, `BLUESKY_APP_PASSWORD`, `GOATCOUNTER_API_TOKEN`.
   - **Variables**: `AVC_MODEL` (e.g. `gemini-4-hydrogen`), `AVC_GOATCOUNTER_CODE`, `AVC_GOATCOUNTER_VERIFIED`, `AVC_EMAIL_CAPTURE_ENDPOINT`, `AVC_USE_SEARCH_GROUNDING` (`false` recommended), `AVC_DRY_RUN`.
3. **Dry-Run First**: Leave `AVC_DRY_RUN=true` until you have checked a dry-run's outputs. A dry-run copies `state/` and `docs/` into `.avc-dryrun/<timestamp>/`, writes only there, sends nothing (Telegram, Dev.to, Bluesky, Polar, Stripe, Modal, YouTube), spends no treasury money, opens no PR, and in Actions skips the commit/push (so GitHub Pages is not redeployed). Set repository variable `AVC_DRY_RUN=false` (or dispatch with `dry_run=false`) when ready for full auto-publish.
4. **Scheduled Sprints (Every 3 Hours)**: `.github/workflows/sprint.yml` triggers via `workflow_dispatch` (manual or external scheduler such as `cron-job.org` sending `{"ref": "main", "inputs": {"dry_run": "false"}}` on `49 */3 * * *`).
5. **24/7 VPS Deployment (Optional)**: See [`deploy/README_VPS.md`](deploy/README_VPS.md) for running `avc` in Docker + systemd + Tailscale on an OVH/Hetzner VPS.
