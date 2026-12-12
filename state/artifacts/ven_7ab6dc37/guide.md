# DebateDuel User Playbook

DebateDuel is a professional-grade, offline-first debate training platform designed for individuals, competitive teams, and coaches. 

## Getting Started
1. **Launch**: Open `index.html` in any modern web browser. No internet connection is required.
2. **Select Topic**: Choose from 12 curated topics ranging from AI in schools to space funding. 
3. **Modes**: 
   - **Pass-and-Play**: Challenge a teammate locally on one device.
   - **Offline Bot Mode**: Practice against a lexicon-based analysis bot (no live AI, no network activity). 

## Scoring Rubric
Your arguments are scored out of 100:
- **Evidence (40)**: Uses citations [1], named sources (WHO, Pew, etc.), statistics, and years.
- **Reasoning (30)**: Uses logical connectors like 'therefore', 'however', or 'because'.
- **Clarity (20)**: Ideal length is 40-180 words. Penalties for fragments and extreme length.
- **Civility (10)**: Deductions for fallacies like *ad hominem*, *strawman*, or *slippery slope*.

## Data & Privacy
DebateDuel respects your privacy. All state (history, scores, settings) is saved locally to your browser's `localStorage` (key: `debateduel.v1`). No data is ever uploaded or transmitted. You can clear all session data at any time using the 'Clear Session' button. 

## Exports
Use the export buttons (CSV, JSON, HTML) or print directly to PDF for team reviews. The Report ID is generated via SHA-256 for integrity validation.
