# Autonomous Venture Corp (`avc`)

A self-funded, 5-agent autonomous venture company designed to run on **GitHub Actions** + **Free-Tier Gemini API** (`google-genai >= 3.5.0` Interactions API), reserving your **200 Google Colab Compute Units/month** strictly for on-demand GPU burst jobs.

## Architecture
- **5-Role Boardroom**: `RESEARCHER`, `CEO`, `BUILDER`, `GROWTH`, and `QA_CRITIC` (hard veto power before any auto-publish).
- **Smart/Fast Model Routing & Multi-Sprint Loop (v2)**: Hourly externally triggered GitHub Actions sprints route strategic reasoning to `AVC_MODEL` (`gemini-2.5-flash`, capped by `AVC_SMART_MODEL_DAILY_CAP`) and high-volume steps to `AVC_FAST_MODEL` (`gemini-3.1-flash-lite`) within `AVC_DAILY_CALL_BUDGET`, with `AVC_MULTI_SPRINT_MODE` and `AVC_MAX_REPAIR_PASSES` auto-repair loops.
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

## GitHub Actions & Live Setup
1. **Push this repository to GitHub** and enable **GitHub Pages** (`Settings -> Pages -> Source: Deploy from branch -> main /docs`).
2. **Add Repository Secrets** (`Settings -> Secrets and variables -> Actions`):
   - `GEMINI_API_KEY` (required for live agent reasoning)
   - `LEMONSQUEEZY_API_KEY`, `LEMONSQUEEZY_STORE_ID`
   - `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, `YOUTUBE_REFRESH_TOKEN`
   - `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`
   - `DEVTO_API_KEY`, `BLUESKY_HANDLE`, `BLUESKY_APP_PASSWORD` (optional growth distribution)
3. **Dry-Run First**: Leave `AVC_DRY_RUN=true` until you verify generated artifacts in `state/artifacts/` and `docs/data/dashboard.json`. Set repository variable `AVC_DRY_RUN=false` when ready for full auto-publish.
4. **Colab GPU Bursts**: When Telegram alerts you of a queued video render, open `colab/gpu_burst_worker.ipynb` in Google Colab, run all cells, and it will render the MP4, push state back to GitHub, and call `runtime.unassign()` automatically.
5. **Hourly Sprints**: The repository's native GitHub Actions schedule is disabled because GitHub has not been delivering schedule events. Configure an external scheduler (for example, cron-job.org) to send an hourly `POST` request at minute `22` UTC:
   - URL: `https://api.github.com/repos/axerex12/autonomous-venture-corp/actions/workflows/sprint.yml/dispatches`
   - Header `Accept`: `application/vnd.github+json`
   - Header `Authorization`: `Bearer <FINE_GRAINED_GITHUB_TOKEN>`
   - Header `X-GitHub-Api-Version`: `2022-11-28`
   - Header `Content-Type`: `application/json`
   - JSON body: `{"ref":"main"}`
   - Create a fine-grained token scoped only to this repository with **Actions: Read and write** permission. Store it only in the scheduler's protected request headers, never in the repository or a commit, and rotate it if exposed. The scheduler provider will hold this token.
