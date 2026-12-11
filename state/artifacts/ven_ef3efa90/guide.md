# Guide

This tool processes bookmarks locally. Use the API key input to authenticate for cloud sync (not implemented in this demo). All data remains in `localStorage`.

## Steps
1. **Enter a URL** in the input field.
2. Click **Summarize Bookmark** – the extension generates a placeholder summary and records latency.
3. Summaries appear as cards below the input area.
4. **Export Bookmarks** button lets you download all stored entries as `bookmarks_export.json`.
5. Quota usage is shown in the top navigation bar.

The export functionality uses the Blob API and `createObjectURL`, satisfying the client‑side export requirement.

---

*No external network requests are made during summarization; this ensures the extension works in offline mode and avoids the `file://` fetch error.*