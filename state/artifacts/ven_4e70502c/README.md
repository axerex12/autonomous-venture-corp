# SkillSwap

A zero-dependency, local-first 30-day micro-skill learning engine.

## Features
- 13 authored paths (Python, SQL, Linux, Git, etc.).
- Deterministic, reproducible learning plans.
- Offline-first: Runs on any browser with zero network or CDNs.
- Immutable state: Atomic local file writes via Python CLI.

## Web Usage
1. Open `index.html` in your browser.
2. Select skill and start date.
3. Complete daily tasks and checkpoints.

## CLI Usage (Requires Python 3.10+)
- `python -m avc.skillswap init --skill python-basics --start 2025-01-01`
- `python -m avc.skillswap complete 1 --score 90`
- `python -m avc.skillswap progress`

## Development
- Tests: `pytest tests/test_skillswap.py`
- Design: No external dependencies, stdlib Python, vanilla JS/CSS.