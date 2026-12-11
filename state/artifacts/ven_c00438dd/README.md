# FocusSynth

Deterministic, offline-first Web Audio soundscapes that adapt to your room.

## Architecture
- **RNG**: Custom LCG/FNV-1a implementation ensuring identical audio generation across sessions.
- **Audio Graph**: Buffers -> GainNodes -> BiquadFilter -> DynamicsCompressor -> Destination.
- **PWA**: Service Worker provides a cache-first shell. No audio assets = fast load.
- **Parity**: Python mirror (`src/avc/focussynth_presets.py`) provides test parity for seed generation.

## File Layout
- `index.html`: Shell/UI
- `seeded-rng.js`: Global math/hashing
- `audio-engine.js`: Web Audio node management
- `mic-adaptive.js`: Local stream analysis
- `data.js`: Catalog/Pricing
- `app.js`: Logic/Persistence

## Development
1. Run static server: `python3 -m http.server`
2. Run JS tests: `node tests/test_lcg.js && node tests/test_adaptation.js`
3. Run Python tests: `pytest tests/test_focussynth_presets.py`