# EchoQuest User Playbook

## Getting Started
1. **Environment Setup**: Load `index.html` in a modern browser. The app auto-detects existing local storage.
2. **AI Integration**: Enter your OpenAI API Key into the side panel for live, LLM-powered NPC interactions. If you do not provide a key, the system defaults to offline local-narrative mode.
3. **City Generation**: Click "Generate City" to create a unique grid. The seed is persistent via hash.

## Quest Management
- **Interaction**: Click on building blocks in the canvas to trigger NPC dialogue.
- **Storage**: Quests are saved automatically to `localStorage`.
- **Export**: Use the "Export Logs" button to download your full history as a JSON file.

## Usage Limits
- The free tier tracks your session quota. Once 20 requests/day are hit, API calls are restricted until the cycle resets.