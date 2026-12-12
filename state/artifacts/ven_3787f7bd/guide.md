AutoDocWriter User Guide

1. Overview: AutoDocWriter is a robust, client-side tool designed to parse source files and generate high-quality technical documentation without relying on external servers, APIs, or AI models. Every calculation is deterministic and executed directly in your browser.

2. Quick Start: Simply paste your code into the text area. The real-time preview refreshes as you type. Alternatively, use the 'Upload' button to select a file (.py, .js, .md, .txt) from your local machine. We support files up to 500 KB to maintain optimal performance.

3. Loading Samples: If you want to test the tool, click 'Load Sample' to populate the workspace with a pre-configured Python module. This module demonstrates how we parse classes, functions, and docstrings.

4. Language Handling: Select your language explicitly from the dropdown, or leave it on 'Auto-detect' to let our parser identify the file structure. Our engine is optimized for Python (via AST-like regex) and JavaScript (via declaration scanning).

5. Exporting: Use the export buttons at the bottom to download your generated documentation as Markdown (.md), HTML (.html), or JSON (.json). These are generated as local Blobs; no data is ever sent to a server. Your first export is free. Subsequent use may prompt a one-time Solo Pro upgrade to unlock advanced multi-project features.

6. Persistence: Your input is automatically saved to your browser's local storage. If you navigate away or refresh, your work remains. To start fresh, click 'Clear'.

7. Advanced: For local users running Ollama, you can enable a guarded bridge to your localhost instance. Note: If the bridge fails, the app automatically falls back to our internal, deterministic, high-speed parsing engine.

8. Troubleshooting: If you see 'Unsupported or oversized file', please verify your file extension and size. If the preview looks malformed, ensure your code syntax is valid. Our engine is designed for clarity and safety, stripping potential HTML injection risks using secure character escaping.