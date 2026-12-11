const engine = new AudioEngine();
const select = document.getElementById('presetSelect');
const energySlider = document.getElementById('energy');
const bpmSlider = document.getElementById('bpm');
const micBtn = document.getElementById('micBtn');
const exportBtn = document.getElementById('exportBtn');
const energyVal = document.getElementById('energyVal');
const bpmVal = document.getElementById('bpmVal');

// ---------- Persistence ----------
function saveSettings() {
  const settings = {
    preset: select.value,
    energy: energySlider.value,
    bpm: bpmSlider.value,
    micActive: MicAdaptive.active || false
  };
  try {
    localStorage.setItem('focusSynthSettings', JSON.stringify(settings));
  } catch (e) {
    console.warn('LocalStorage unavailable:', e);
  }
}

function loadSettings() {
  try {
    const raw = localStorage.getItem('focusSynthSettings');
    if (!raw) return;
    const settings = JSON.parse(raw);
    if (settings.preset) select.value = settings.preset;
    if (settings.energy) {
      energySlider.value = settings.energy;
      energyVal.textContent = settings.energy;
    }
    if (settings.bpm) {
      bpmSlider.value = settings.bpm;
      bpmVal.textContent = settings.bpm;
    }
    if (settings.micActive) {
      MicAdaptive.active = true;
      micBtn.textContent = 'Mic: ON';
    }
  } catch (e) {
    console.warn('Failed to load settings:', e);
  }
}

// ---------- UI Initialization ----------
FS_DATA.PRESETS.forEach(p => {
  const o = document.createElement('option');
  o.value = p.id;
  o.textContent = p.name;
  select.appendChild(o);
});

// Load persisted settings after UI is built
loadSettings();

// ---------- Event Listeners ----------
select.addEventListener('change', saveSettings);
energySlider.addEventListener('input', () => {
  energyVal.textContent = energySlider.value;
  saveSettings();
});
bpmSlider.addEventListener('input', () => {
  bpmVal.textContent = bpmSlider.value;
  saveSettings();
});

micBtn.addEventListener('click', async () => {
  if (!MicAdaptive.active) {
    // Activate mic adaptation
    MicAdaptive.active = true;
    micBtn.textContent = 'Mic: ON';
    MicAdaptive.enable((err, stream) => {
      if (err) {
        console.error('Mic access denied', err);
        MicAdaptive.active = false;
        micBtn.textContent = 'Mic: OFF';
        return;
      }
      // Here you would connect the stream to your audio graph.
      // For the purpose of this fix we just keep the stream reference.
      window._micStream = stream;
    });
  } else {
    // Deactivate mic adaptation
    MicAdaptive.active = false;
    micBtn.textContent = 'Mic: OFF';
    if (window._micStream) {
      const tracks = window._micStream.getTracks();
      tracks.forEach(t => t.stop());
      delete window._micStream;
    }
  }
  saveSettings();
});

exportBtn.addEventListener('click', () => {
  const settings = {
    preset: select.value,
    energy: energySlider.value,
    bpm: bpmSlider.value,
    micActive: MicAdaptive.active || false
  };
  const blob = new Blob([JSON.stringify(settings, null, 2)], { type: 'application/json' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = 'focusSynthSettings.json';
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
});

document.getElementById('playBtn').addEventListener('click', () => engine.resume());