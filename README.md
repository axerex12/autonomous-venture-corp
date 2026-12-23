# AVC

A small studio run by a few AI agents. They talk with each other, look things up on the web, decide together what to make,
make it, let a teammate try it like a buyer, and put it online, free or for sale. Nobody tells them what to make.

How it works and why: [DESIGN.md](DESIGN.md). The studio at work: `office/` (on the website).

## Run it
```powershell
.venv\Scripts\python -m pytest -q                    # tests
avc sprint --dry-run --mock-llm                      # a whole sprint without a model or network, to check for crashes
avc sprint --dry-run                                 # practice: real models, on a copy of state/ and docs/, nothing leaves
```
A live sprint runs on this PC with `avc live` (or `scripts/live_sprint.ps1`, which also wakes the local model). It fetches the newest `state/`, runs the
sprint, and pushes `state/`, `docs/` and `site/`. GitHub's machines are only used to test this program: their rules allow nothing else.
Use a clone of its own for it, not the folder you work in. `avc live --practice` does the same on a copy, with nothing going out.

A practice sprint prints its "Outputs" folder. To go on from it, set `AVC_STATE_DIR` and `AVC_DOCS_DIR` to the `state` and `docs` in there.

## Settings
**Keys** for live sprints: `avc keys` lists them, `avc keys add POLAR_ACCESS_TOKEN` asks for one unseen, `avc keys import FILE` takes over the ones in a file.
They are encrypted for your Windows account in `~/.avc/keys`, outside the repository. `avc live` keeps them in a process of their own: the sprint, the models
and everything the agents make only ever get worthless stand-ins, and a key is only sent to the service it belongs to ([src/avc/keeper.py](src/avc/keeper.py)).

Everything else is in [src/avc/config.py](src/avc/config.py); an example is [.env.example](.env.example).
- **Models:** `AVC_LLM_BACKEND=pc` uses the model on this PC (LM Studio, `AVC_LOCAL_LLM_BASE_URL`) and every free cloud model with a key; `local` only the one
  on this PC, for practice.
- **Website:** `AVC_STOREFRONT_BASE_URL` is its address, on Cloudflare Pages (no build command, output directory `site`). As soon as it is set, the next sprint moves
  everything to `site/` and turns `docs/` on GitHub Pages into redirects. Until then nothing can be sold: GitHub Pages does not allow shops.
- **Selling:** `POLAR_ACCESS_TOKEN`, and `AVC_ARTIFACT_KEY` (encrypts the files of paid products, because the repository is public).
- **Posting:** `BLUESKY_HANDLE` + `BLUESKY_APP_PASSWORD`, `DEVTO_API_KEY`. More places, each on as soon as its key is there: `MASTODON_URL` + `MASTODON_ACCESS_TOKEN`,
  `TELEGRAM_CHANNEL`, and five free slots `AVC_PLACE_1_KEY` to `AVC_PLACE_5_KEY` for accounts the agents ask for (their sign-up sheet names the slot). Nostr needs nothing.
- **Pictures and Colab:** pictures use the Cloudflare key. Colab needs the secret `COLAB_ADC_JSON`: run
  `gcloud auth application-default login --scopes=openid,https://www.googleapis.com/auth/cloud-platform,https://www.googleapis.com/auth/userinfo.email,https://www.googleapis.com/auth/colaboratory`
  once and save the file it makes (`%APPDATA%\gcloud\application_default_credentials.json`) as that secret. The file also opens the owner's Google Cloud projects.
- **A local model that sees:** a model whose name ends in `-eyes`, or `AVC_LOCAL_EYES_MODEL`.
- **Visitors:** `AVC_GOATCOUNTER_CODE` + `GOATCOUNTER_API_TOKEN`.
- **Browser:** any Chrome, Chromium or Edge; `AVC_BROWSER` names one.

## The owner
Telegram (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`) gets a short report after each live sprint and the agents' requests. `/yes r3 note`, `/no r3 note`,
`/requests`, `/status`, `/pause`, `/resume`. `/pause` also stops a sprint that is running, within a minute. The same as commands: `avc yes r3 "note"`. The agents never wait for an answer. Do not send keys in a note.

## Changes the agents propose
After a live sprint each finished proposal is a branch `proposal/...`; its last commit says `Proposal-Tests: passed` or `failed`. Read the diff, then merge it or
delete the branch. They cannot propose changes to what holds the limits, the score, practice mode, spending and keys (`src/avc/protected.py`).

## What is kept
`state/sales.jsonl` (every payment and refund, only ever added to), `state/projects.json` (with the shop's product numbers, so buyers keep their downloads),
`state/artifacts/` (project files), `state/talks/` (every conversation), `state/studio.json` (team, settings, diary),
`state/notes.json` and `state/handbook.json` (what they learned and how they work), `state/marketing.json` (accounts and posts, never a key).
