# PromptForge User Guide

Welcome to **PromptForge**, the zero‑budget, client‑side Chrome extension that turns any highlighted or pasted text into a fully‑customizable AI prompt. This guide walks you through every feature, from loading your source text to exporting the final prompt in your preferred format.

## 1. Load Your Source Text
- Open the PromptForge popup (click the extension icon) or navigate to the web‑tool interface.
- In the **Source Text** area, paste or type the text you want to base the prompt on. This can be a paragraph, code snippet, or any block of content.
- The text you provide is stored locally for the session, ensuring offline‑first operation.

## 2. Choose a Template
- Use the **Template** dropdown to select a pre‑defined prompt structure. Templates include:
  - **Basic** – General purpose assistant prompt.
  - **Summary** – Generates a concise summary.
  - **Code Review** – Reviews code for bugs and security risks.
  - **Brainstorm**, **Rewrite**, **Q&A**, **Explain Like I am 5**, **Translate**, and more.
- You can also add custom templates later via the extension’s settings (future enhancement).

## 3. Fill Variable Fields
- When a template contains placeholders such as `{{task}}`, `{{tone}}`, or `{{language}}`, PromptForge automatically creates input fields under **Variable Inputs**.
- Enter the appropriate values for each placeholder. If you leave a field blank, PromptForge will insert a placeholder like `[Value]` in the preview.

## 4. Preview the Prompt
- The **Preview Area** updates in real‑time as you edit the source text or variable fields.
- Review the generated prompt to ensure it meets your expectations before exporting.

## 5. Export the Prompt
- Choose an export format from the **Download Format** selector:
  - **Markdown (md)** – Plain text suitable for most editors.
  - **JSON** – Structured format for programmatic consumption.
- Click the **Export** button. PromptForge creates a downloadable file named `prompt.md` or `prompt.json` based on your selection.

## 6. Offline‑First Operation
- All processing happens locally in the browser; no network requests are made. This guarantees privacy and fast response times, even without an internet connection.

## 7. Extending PromptForge
- Templates are stored in `localStorage` under the key `forge_templates`. Advanced users can edit this storage directly via the browser’s developer console to add or modify templates.
- Future versions will include a UI for managing templates within the extension.

---

**Tip:** For the best results, keep your source text concise and clearly define variable values. Experiment with different templates to discover the most effective prompts for your AI tasks.
