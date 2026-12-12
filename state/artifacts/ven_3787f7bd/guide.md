AutoDocWriter User Guide

1. Overview: Generate clean documentation from raw code inputs. The system uses a deterministic, offline-first approach.
2. Paste: Simply paste your code into the primary input area. The UI will update the live preview instantaneously.
3. Upload: Utilize the file picker to select .py, .js, .md, or .txt files. The reader processes these via standard browser FileReader APIs without external requests.
4. Sample: Click 'Load Sample' to populate the workspace with a verified, sanitized code module. This serves as the benchmark for local documentation styling.
5. Export: Generate output files using the provided buttons. All outputs (Markdown, HTML, JSON) are generated as memory-backed Blobs, ensuring true offline functionality. Files are served with correct MIME types for direct download to your local machine.
6. Persistence: All work is saved to localStorage. Refreshing your browser will not clear your current draft. Use the 'Clear' button to reset the state.
7. Security: Every input string is passed through a strict HTML-escaping sequence, mitigating injection vulnerabilities and ensuring raw code displays safely in the browser preview container.
8. Ollama: Optional local integrations allow for advanced analysis. The system is designed to fallback to internal deterministic logic if your local instance is offline or misconfigured.
9. Pricing: Basic usage and standard exports are completely free. Access to Pro features, such as advanced template management and project-wide exports, is provided via a $19 one-time license. Your first successful project export is always free, and we guarantee no hidden paywalls or subscription traps for standard utility.