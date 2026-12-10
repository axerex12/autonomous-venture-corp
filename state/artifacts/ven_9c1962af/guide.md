# CommitGenie User Playbook

## Prerequisites
- Modern browser (Chrome, Edge, Firefox) with JavaScript enabled.
- A GitHub personal access token **or** a GitLab private token **only** if you intend to query private repositories. Public repositories work without authentication but are rate‑limited.
- Optional: Chrome / Edge for the Manifest‑V3 extension (see the *Extension* section below).

## 1️⃣ Open the Web Companion
1. Open `index.html` from the repository root. It works both from a local `file://` URL and when served over HTTPS.
2. Verify that the page loads without any console errors – you should see the header *CommitGenie – Deterministic release notes from GitHub & GitLab*.

## 2️⃣ Configure a Request
1. In the **Repository** field, type the *owner/repo* identifier for GitHub (e.g. `octocat/Hello-World`) **or** the *namespace/project* identifier for GitLab (e.g. `gitlab-org/gitlab`).
2. Enter the Pull‑Request (GitHub) or Merge‑Request (GitLab) number in the **PR/MR number** box.
3. Choose the appropriate **Provider** from the dropdown.
4. (Optional) If you are hitting a private repo, click the small lock icon that appears next to the **Generate Notes** button, paste your PAT, and press **Enter**. The token is stored for the session only.

## 3️⃣ Generate the Changelog
- Press **Generate Notes**. The UI will:
  - Show a *Fetching…* status.
  - Measure request latency with `performance.now()` and display it once the call completes.
  - Retrieve the list of commits for the selected PR/MR via the live GitHub or GitLab REST API.
  - Convert each commit message into the conventional‑commit category defined in `data.js` (`feat → Added`, `fix → Fixed`, …).
  - Render a formatted JSON view of the extracted messages inside the **output** `<pre>` element.

## 4️⃣ Export the Results
- **Copy** the JSON directly from the output pane.
- Click the **Export Markdown** button that appears after a successful fetch (the button is injected dynamically). The generated markdown follows the structure:
  ```markdown
  ## Added
  - Feature description
  ## Fixed
  - Bug description
  ```
- For Slack/Discord, click **Export Slack** to receive a pre‑formatted snippet ready for copy‑paste.

## 5️⃣ Using the Chrome Extension (Optional)
1. Open `chrome://extensions/` (or the Edge equivalent) and enable *Developer mode*.
2. Click **Load unpacked** and select the `extension/` folder.
3. Navigate to any open GitHub PR or GitLab MR page. The extension’s background service worker will automatically detect the page, fetch the diff, parse it with `diff_parser.ts`, and display a popup with the same markdown output as the web companion.

## 6️⃣ Advanced – Serverless API
- Deploy the `api/openapi.yaml` contract to your preferred serverless platform (AWS Lambda, Cloudflare Workers, etc.).
- POST a JSON payload containing `provider`, `repo`, and `pr` to `/api/v1/changelog`. The response mirrors the web companion’s markdown output and includes rate‑limit headers.

## 7️⃣ Troubleshooting
- **CORS errors**: Ensure you are running the page from an HTTPS origin or use a local development server (e.g., `python -m http.server`).
- **Rate‑limit**: The UI displays the `X-RateLimit-Remaining` header when present. If you hit the limit, wait the `Retry-After` interval or provide an authenticated token.
- **Missing commits**: Verify the PR/MR number exists and that the repository identifier is correct.

---
By following these steps, you can produce accurate, deterministic release notes without manual copy‑pasting, integrate them into CI pipelines, or share them directly with your team.
