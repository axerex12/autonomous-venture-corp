# PromptForge User Guide

## Getting Started
PromptForge allows you to turn any text into a structured AI prompt instantly. 

1. **Capture**: Paste your content into the 'Source Text' box. If using the Chrome extension, highlight text on any webpage and click the icon to auto-populate.
2. **Template Selection**: Choose from our preset templates (e.g., Summary, Code Review, Brainstorming) or define your own.
3. **Variable Injection**: Use the double-brace syntax `{{variable}}` in your templates. PromptForge detects these automatically, allowing you to fill in details like 'tone', 'length', or 'target audience' in real-time.
4. **Persistence**: Your custom templates and variables are saved to your browser's local storage automatically.
5. **Exporting**: Click 'Copy' for quick usage or 'Download' to save your prompt as a structured Markdown file.

## Advanced Tips
- Create custom templates in `data.js` or via the UI input fields.
- Use the `{{source}}` placeholder to mark exactly where the pasted content should appear in your final prompt string.
