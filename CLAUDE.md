# AVC (autonomous-venture-corp)

Python 3.11 package in `src/avc/`, tests in `tests/`, CLI `avc` (`src/avc/cli.py`). Runs as a practice (dry-run) sprint every 3 hours on this PC: Windows task "AVC watch sprint" runs `scripts/watch_sprint.ps1` with a local model in LM Studio. The cloud workflow (`.github/workflows/sprint.yml`) is disabled.

## Commands
- Tests: `.venv/Scripts/python -m pytest -q` (one file: append `tests/test_x.py`)
- Safe local run: `avc sprint --dry-run --mock-llm`

## Safety (never trade these for tokens)
- `state/` and `docs/` are tracked and served by GitHub Pages: change them only when the task is about them.
- Dry-run must never publish, send, spend treasury money, open a PR or push. A change near `dryrun.py`, the publishers or `sprint.yml` gets a test in `tests/test_dry_run_safety.py` or `tests/test_workflow_safety.py`.
- Free LLM providers and the local model by default. No paid API without the owner's yes; free keys are fine, but ask the owner before adding a new one. Never read or print `.env`.
- No commit or push unless the user asks.

## Model and effort per task
The model does not switch by itself (only plan mode switches Sonnet to Opus). If the current model or effort clearly misfits the task, say so in one line at the start; never switch it yourself. Switch at a task boundary, not mid-task: a switch drops the prompt cache.
- Trivial edit or question: Haiku or Sonnet, `/effort low`
- Exploring the repo: Sonnet, medium, inline (no agent)
- Routine code and tests: Sonnet, medium (the default outside plan mode)
- Research or architecture: plan mode (Opus, high)
- Hard bug or risky multi-file change: `/model opus` (high). Multi-agent workflow mode only when the user turns it on with `/effort`; never turn it on yourself.
- Final review: run `git diff` and the tests yourself, then pass the full diff and new-file list to the `reviewer` subagent, once per finished change.

## Working efficiently
- Find code with Grep/Glob first, then read only the lines needed. Use the Explore agent only for sweeps across many unknown files, never to re-explore what is already in context.
- One agent unless the parts are large and truly independent. No agent for anything a few tool calls settle.
- Do not re-run a passing command or retry a failed one unchanged; find the cause first.
- At a task boundary with a long history, suggest `/clear` (unrelated next task) or `/compact` (related next task).
