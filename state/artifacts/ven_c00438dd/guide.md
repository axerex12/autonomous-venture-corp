# FocusSynth Comprehensive Guide

FocusSynth is a high-fidelity, offline-first Web Audio soundscape generator designed for deep work. It utilizes a deterministic Linear Congruential Generator (LCG) combined with FNV-1a hashing to ensure that audio synthesis is identical across different browsers and sessions given the same seed. 

## Core Features
1. **Deterministic Synthesis**: Presets are generated via a seeded LCG, ensuring high-quality, repeatable audio output.
2. **Adaptive Soundscapes**: Users can modulate filters and LFOs based on manual slider input or real-time ambient noise captured via local browser APIs.
3. **Persistence**: All user settings, including preferred presets and energy levels, are stored locally using browser localStorage. This ensures your workspace remains consistent every time you return.
4. **Data Privacy**: No audio data is transmitted. All analysis occurs entirely within the client-side Web Audio context.
5. **Portability**: Users can export their current session configuration as a JSON file, allowing for easy migration or sharing of settings between devices.

## Usage Instructions
- Adjust the sliders to modulate parameters in real-time.
- Enable the microphone to allow the application to dynamically shift sound output based on environmental volume.
- Use the Export button to save your configuration locally.