# CommitGenie

Instant, deterministic release notes and changelogs directly from real GitHub and GitLab commit diffs and pull requests.

## Features
- **Real API Integration** – Uses official GitHub v3 and GitLab v4 REST endpoints with OAuth/PAT bearer headers.
- **Manifest‑V3 Chrome Extension** – Detects PR/MR pages, fetches diffs, and presents formatted notes.
- **Deterministic Diff Parser** – Classifies conventional commits into `Added`, `Changed`, `Fixed`, `Breaking`, `Security` sections.
- **Zero‑cost Web Companion** – Works offline or via `file://` and HTTPS, offering live fetch, latency measurement, and export to Markdown/JSON/Slack.
- **Serverless OpenAPI Spec** – `/api/v1/changelog` endpoint ready for AWS Lambda or Cloudflare Workers.
- **Reusable Python Connector** – `src/avc/commitgenie` package with full pytest suite.
- **Freemium → Pro Model** – Free tier for public repos (20 runs/month), Pro tier unlocks private‑repo OAuth, custom templates, and unlimited exports.

## Quick Start
1. **Web Companion**
   ```bash
   # Clone the repo and open the UI
   git clone <repo-url>
   cd commitgenie
   open index.html   # or serve with python -m http.server
   ```
   Fill in `owner/repo`, PR/MR number, choose the provider, and click **Generate Notes**.

2. **Chrome Extension**
   - Open `chrome://extensions/` → *Enable Developer mode* → *Load unpacked* → select `extension/`.
   - Visit a GitHub PR or GitLab MR page; click the extension icon to view the generated changelog.

3. **Python Connector**
   ```bash
   pip install -e .   # installs src/avc/commitgenie as a package
   python - <<'PY'
   from avc.commitgenie import client
   cg = client.CommitGenieClient(token='YOUR_TOKEN')
   notes = cg.get_changelog(provider='github', repo='octocat/Hello-World', pr=1)
   print(notes)
   PY
   ```

4. **Serverless API**
   Deploy `api/openapi.yaml` and `api/changelog_handler.ts` to your preferred platform. Send a POST request:
   ```bash
   curl -X POST https://your-endpoint/api/v1/changelog \
        -H 'Authorization: Bearer YOUR_TOKEN' \
        -d '{"provider":"github","repo":"octocat/Hello-World","pr":1}'
   ```

## Development
- **Run tests**: `pytest -q`
- **Lint**: `ruff .` (or any linter of your choice)
- **Build extension**: `npm run build` (TypeScript compiles to `extension/*.js`).

## License
MIT © 2024 Autonomous Venture Corp.

---
For detailed documentation, see `guide.md`.
