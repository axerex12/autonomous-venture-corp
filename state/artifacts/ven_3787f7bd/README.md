# AutoDocWriter

Deterministic, offline-first documentation generator for developers who value privacy and speed.

## Core Philosophy
- **Offline-First:** No cloud, no API keys, no tracking.
- **Deterministic:** Same input always yields the same output.
- **Secure:** Every string is sanitized; no dynamic script execution.

## Architecture
- **Engine:** Python core (src/avc/autodocwriter/core.py) using stdlib `ast` and `re` for parsing.
- **UI:** Persistent, non-recreating DOM elements for title, language, and source.
- **Mirroring:** `window.AutoDocWriterParser` in `app.js` provides exact regex/logic parity with Python.
- **Storage:** Guarded `localStorage` handles state recovery without side effects.

## Installation & Testing
1. Clone the repository.
2. Open `index.html` in any modern browser or host with a local server (`python3 -m http.server`).
3. Run tests using `pytest` from the root directory to verify parser parity and security escaping.

## Pricing
- **Free:** First successful export and basic documentation generation.
- **Solo Pro:** $19 one-time payment for unlimited exports and advanced project management tools.

## Security Note
All user-provided content is processed via `html.escape` (Python) and a browser-side equivalent in JS, ensuring that preview and export buffers remain safe from injection attacks.