# AVC

A small studio run by a few AI agents. They talk with each other, look things up on the web, decide together what to make,
make it, let a teammate try it like a buyer, and put it online, free or for sale. Nobody tells them what to make.

How it works and why: [DESIGN.md](DESIGN.md). The studio at work: `docs/office/` (served by GitHub Pages).

## Run it
```powershell
.venv\Scripts\python -m pytest -q                    # tests
avc sprint --dry-run --mock-llm                      # a whole sprint without a model or network, to check for crashes
avc sprint --dry-run                                 # practice: real models, on a copy of state/ and docs/, nothing leaves
```
A live sprint needs `AVC_DRY_RUN=false`. It runs in the workflow `.github/workflows/sprint.yml` (input `dry_run: false`), which
then commits `state/` and `docs/`; GitHub Pages serves `docs/`.

A practice sprint prints its "Outputs" folder. To go on from it, set `AVC_STATE_DIR` and `AVC_DOCS_DIR` to the `state` and `docs` in there.

## Settings
All in [src/avc/config.py](src/avc/config.py); an example is [.env.example](.env.example).
- **Models:** `AVC_LLM_BACKEND=local` uses one model on this PC (LM Studio, `AVC_LOCAL_LLM_BASE_URL`) and only practises. Otherwise every free
  cloud model whose key is set, best first, and the owner's PC through its tunnel (`SELF_HOSTED_LLM_URL`).
- **Selling:** `POLAR_ACCESS_TOKEN`, and `AVC_ARTIFACT_KEY` (encrypts the files of paid products, because the repository is public).
- **Posting:** `BLUESKY_HANDLE` + `BLUESKY_APP_PASSWORD`, `DEVTO_API_KEY`. Without them the agents just cannot post.
- **Visitors:** `AVC_GOATCOUNTER_CODE` + `GOATCOUNTER_API_TOKEN`.
- **Browser:** any Chrome, Chromium or Edge; `AVC_BROWSER` names one.

## The owner
Telegram (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`) gets a short report after each live sprint and the agents' requests. `/yes r3 note`, `/no r3 note`,
`/requests`, `/status`, `/pause`, `/resume`. The same as commands: `avc yes r3 "note"`. The agents never wait for an answer. Do not send keys in a note.

## What is kept
`state/sales.jsonl` (every payment and refund, only ever added to), `state/projects.json` (with the shop's product numbers, so buyers keep their downloads),
`state/artifacts/` (project files), `state/talks/` (every conversation), `state/studio.json` (team, notes, diary).
