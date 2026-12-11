# Learning-Path AI

Paste free resources. Leave with a finished study plan.

## Technical Specs
- **Local-first Architecture:** No external dependencies, no CDN, no modules. Classic browser scripts only.
- **Deterministic:** The plan generation uses a stable character-code hash of your inputs to ensure consistent, non-random output structure.
- **Pricing:** Free (1 generation/day). Pro/Team features are currently in the waitlist phase (no billing).
- **BYOK:** Optional API integration for power users via `sessionStorage` only.

## Development
- `index.html`: Main entry point.
- `app.js`: Core logic for plan generation, quota enforcement, and local storage.
- `data.js`: Quiz database and configuration constants.
- `src/avc/learning_path/`: Python parity package containing validators, parsers, and test suites for developers looking to extend the logic.