# DebateDuel

Practice debating. See your score. Beat anyone.

## Features
- 12 Hand-authored debate topics.
- Deterministic lexicon-based scoring engine.
- Offline Bot Mode (No network calls).
- Privacy-first: 100% client-side.
- Exportable reports (CSV, JSON, HTML).

## Setup
1. Ensure Python 3.x is installed.
2. Run tests: `pytest -q tests/test_debateduel.py`
3. Open `index.html` in your browser.

## Development
- `src/avc/debateduel/core.py`: Scoring logic.
- `data.js`: Topic configuration.
- `app.js`: UI and localStorage management.
