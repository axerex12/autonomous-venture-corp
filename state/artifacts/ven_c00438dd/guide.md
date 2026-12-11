# FocusSynth User Guide

FocusSynth is a deterministic, local-first soundscape generator designed for deep work. It runs entirely in your browser using the Web Audio API.

## How it Works
- **Synthesis**: We do not stream audio. All sound is synthesized locally using brown/pink noise buffers and pentatonic oscillators.
- **Adaptation**: When 'Toggle Mic' is enabled, FocusSynth uses your microphone to monitor ambient noise. It maps local RMS levels to your audio parameters, smoothing changes to avoid artifacts. **Audio is never recorded, stored, or transmitted.**
- **Determinism**: Every preset uses a seeded FNV-1a hash to ensure that if you share a preset name and seed, others get identical audio textures.

## Controls
- **Energy (0-100)**: Adjusts the brightness of the filters and noise mix. Higher energy introduces more agitation, lower energy promotes deeper calm.
- **BPM (40-120)**: Sets the base LFO subdivision rate for the oscillators, allowing you to sync the background pad's pulse with your preferred working tempo.
- **Mic Adaptation**: Uses local FFT analysis to adjust your experience based on room loudness. Privacy is guaranteed locally.

## Limits
- **Free**: Access to core presets (Deep, Calm, Rain). 
- **Pro ($4.99/mo)**: Access to the full suite of specialized focus presets. Cancel anytime.

## Troubleshooting
- **Mic Denied**: If you block microphone access, the app enters a safe 'manual' mode. You retain full control via the Energy and BPM sliders.
- **Offline**: This is a PWA. Once loaded once, you can work entirely offline.