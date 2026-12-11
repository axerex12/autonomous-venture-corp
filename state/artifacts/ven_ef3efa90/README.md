# AI Bookmark Summarizer

Offline‑first bookmark summarization with local storage, Notion support, and daily quotas.

## Features
- Summarize any URL locally (no network request required for demo).
- Store summaries in `localStorage`.
- Export stored bookmarks as a JSON file directly from the UI.
- Quota tracking (default 20 summaries per session).
- Privacy‑first: all data stays in the browser; optional Notion/OpenAI integration via API key input.

## Usage
1. Open the extension popup or `index.html`.
2. (Optional) Paste your Notion/OpenAI personal access token – it is never sent anywhere unless you implement your own sync.
3. Enter a URL and click **Summarize Bookmark**.
4. View generated summaries below.
5. Click **Export Bookmarks** to download a `bookmarks_export.json` file.

## Development
Run a local server (e.g., `python -m http.server`) and open `index.html`.
The code is pure client‑side JavaScript; no backend is required.

## License
MIT © Autonomous Venture Corp.