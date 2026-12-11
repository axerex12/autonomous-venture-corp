# Learning-Path AI User Guide

## Overview
Learning-Path AI transforms your list of scattered educational links (videos, articles, books) into an ordered, dated, and structured study plan. 

## Quick Start
1. **Input:** Paste up to 10 free URLs into the text box. Separate multiple URLs with commas.
2. **Goal:** Enter a descriptive name for your learning objective.
3. **Pacing:** Select your daily commitment (15, 30, or 60 minutes).
4. **Generate:** Click 'Generate Plan'. Your plan will be created using a deterministic offline process.

## Features
- **Quota:** You are allowed 1 plan generation per calendar day to ensure quality usage. The progress bar tracks this limit.
- **Offline First:** The system works entirely locally using `localStorage`. No data is sent to external servers unless you choose to provide a custom API key.
- **BYOK (Bring Your Own Key):** Advanced users can input an OpenAI-compatible API key. This is never stored persistently; it is kept in `sessionStorage` and cleared when you close your browser tab.
- **Export:** Save your generated plan as a JSON file or a formatted Markdown document for use in other apps.

## Limitations
- **Not a Tutor:** This tool creates an *organizational framework* for your studies. It does not provide mastery, job guarantees, or interactive LMS features. You are responsible for completing the actual coursework at the provided URLs.
- **Data:** All plan history is stored locally in your browser. Clearing browser data will remove your saved history.