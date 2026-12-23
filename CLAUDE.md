# AVC (autonomous-venture-corp)

Python 3.11 package in `src/avc/` (about 2,000 lines), tests in `tests/`, CLI `avc` (`src/avc/cli.py`). How it works: DESIGN.md.
Live sprints run on this PC with `avc live` (`scripts/live_sprint.ps1`); GitHub's machines only test the program.

## Commands
- Tests: `.venv/Scripts/python -m pytest -q` (one file: append `tests/test_x.py`)
- Safe local run: `avc sprint --dry-run --mock-llm`

## Rules
- The agents decide everything themselves. Prompts say what they can do, never what to make: no ideas, target prices, banned types or owner preferences.
- Anything that publishes, sells or sends goes through `protected.py`, which is shut in practice mode (`tests/test_dry_run_safety.py` proves it).
- `state/` and `docs/` belong to the agents: change them only when the task is about them. Never delete `state/sales.jsonl` or a project's `shop` numbers.
- Free LLM providers and the local model only. No paid API without the owner's yes; ask before adding a key. Never read or print `.env`.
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
