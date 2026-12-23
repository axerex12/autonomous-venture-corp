(function () {
  let ctx = null;
  let masterLowpass = null;
  let masterGain = null;
  let noiseBuffer = null;
  let enabled = false;
  let volume = 0.35;
  let lastSyllableAt = 0;
  let prevVowel = { f1: 560, f2: 1200 };

  const VOWELS = [
    { id: "a", f1: 720, f2: 1180 }, // ah
    { id: "o", f1: 500, f2: 900 },  // oh
    { id: "e", f1: 560, f2: 1750 }, // eh
    { id: "u", f1: 350, f2: 780 },  // oo
    { id: "i", f1: 320, f2: 2050 }, // ee
  ];

  function ensureContext() {
    if (!ctx) {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtx) return null;
      ctx = new AudioCtx();

      // Master gentle low-pass (~2.4 kHz) to strip digital harshness
      masterLowpass = ctx.createBiquadFilter();
      masterLowpass.type = "lowpass";
      masterLowpass.frequency.setValueAtTime(2400, ctx.currentTime);
      masterLowpass.Q.setValueAtTime(0.7, ctx.currentTime);

      masterGain = ctx.createGain();
      masterGain.gain.setValueAtTime(1.0, ctx.currentTime);

      masterLowpass.connect(masterGain);
      masterGain.connect(ctx.destination);

      // Reusable 0.25s noise buffer for subtle breath puffs on syllable attack
      const len = Math.floor(ctx.sampleRate * 0.25);
      noiseBuffer = ctx.createBuffer(1, len, ctx.sampleRate);
      const data = noiseBuffer.getChannelData(0);
      for (let i = 0; i < len; i += 1) {
        data[i] = Math.random() * 2 - 1;
      }
    }
    if (ctx.state === "suspended") {
      ctx.resume().catch(() => {});
    }
    return ctx;
  }

  function setEnabled(next) {
    enabled = Boolean(next);
    if (enabled) {
      ensureContext();
    }
    return enabled;
  }

  function isEnabled() {
    return enabled;
  }

  function setVolume(v) {
    const num = Number(v);
    if (!Number.isNaN(num)) {
      volume = Math.max(0, Math.min(1, num));
    }
    return volume;
  }

  function getVolume() {
    return volume;
  }

  function pickVowel(ch, stepIndex) {
    const lower = ch.toLowerCase();
    const direct = VOWELS.find((v) => v.id === lower);
    if (direct) return direct;
    const idx = (ch.charCodeAt(0) + (stepIndex || 0)) % VOWELS.length;
    return VOWELS[idx];
  }

  function speakSyllable(voiceProfile, ch, stepIndex) {
    if (!enabled || document.hidden || volume <= 0.01) return;
    if (!ch || /\s/.test(ch)) return;

    const nowMs = performance.now();
    if (nowMs - lastSyllableAt < 46) return;
    lastSyllableAt = nowMs;

    const audio = ensureContext();
    if (!audio || !masterLowpass) return;

    const vp = voiceProfile || {
      baseHz: 220,
      tractScale: 1.0,
      jitter: 0.08,
      wave: "triangle",
      breath: 0.03,
      liveliness: 1.0,
    };

    const code = ch.charCodeAt(0);
    const isVowel = "aeiouyAEIOUY".includes(ch);
    const isQuestion = ch === "?";
    const isExclaim = ch === "!";
    const isPeriod = ch === "." || ch === ",";

    const liveliness = vp.liveliness || 1.0;
    const hashMod = ((code * 19 + (stepIndex || 0) * 11) % 13) - 6; // -6..+6
    const jitterRatio = 1 + (hashMod / 6) * (vp.jitter || 0.08) * liveliness;

    let basePitch = (vp.baseHz || 220) * jitterRatio * (isVowel ? 1.04 : 0.98);
    if (isQuestion) basePitch *= 1.12;
    if (isExclaim) basePitch *= 1.08;
    if (isPeriod) basePitch *= 0.9;
    basePitch = Math.max(85, Math.min(460, basePitch));

    const dur = isQuestion || isExclaim ? 0.085 : (0.058 + (code % 4) * 0.006);
    const now = audio.currentTime;

    // Smooth pitch scoop into natural tail
    const startPitch = basePitch * 0.94;
    const peakPitch = basePitch * (isQuestion ? 1.15 : 1.04);
    const endPitch = isQuestion
      ? basePitch * 1.18
      : isPeriod
      ? basePitch * 0.86
      : basePitch * 0.94;

    const osc1 = audio.createOscillator();
    osc1.type = vp.wave === "sine" ? "sine" : "triangle";
    osc1.frequency.setValueAtTime(startPitch, now);
    osc1.frequency.linearRampToValueAtTime(peakPitch, now + dur * 0.35);
    osc1.frequency.exponentialRampToValueAtTime(Math.max(70, endPitch), now + dur);

    // Subtle 2nd harmonic warmth
    const osc2 = audio.createOscillator();
    const h2Gain = audio.createGain();
    osc2.type = "sine";
    osc2.frequency.setValueAtTime(startPitch * 2, now);
    osc2.frequency.linearRampToValueAtTime(peakPitch * 2, now + dur * 0.35);
    osc2.frequency.exponentialRampToValueAtTime(Math.max(140, endPitch * 2), now + dur);
    h2Gain.gain.setValueAtTime(0.24, now);

    // Parallel F1 & F2 vowel formant bandpass filters
    const scale = vp.tractScale || 1.0;
    const targetV = pickVowel(ch, stepIndex);
    const f1Start = prevVowel.f1 * scale;
    const f2Start = prevVowel.f2 * scale;
    const f1End = targetV.f1 * scale;
    const f2End = targetV.f2 * scale;
    prevVowel = targetV;

    const f1Filter = audio.createBiquadFilter();
    f1Filter.type = "bandpass";
    f1Filter.frequency.setValueAtTime(f1Start, now);
    f1Filter.frequency.linearRampToValueAtTime(f1End, now + dur * 0.7);
    f1Filter.Q.setValueAtTime(3.8, now);

    const f2Filter = audio.createBiquadFilter();
    f2Filter.type = "bandpass";
    f2Filter.frequency.setValueAtTime(f2Start, now);
    f2Filter.frequency.linearRampToValueAtTime(f2End, now + dur * 0.7);
    f2Filter.Q.setValueAtTime(4.6, now);

    const f1Gain = audio.createGain();
    f1Gain.gain.setValueAtTime(0.78, now);
    const f2Gain = audio.createGain();
    f2Gain.gain.setValueAtTime(0.36, now);

    const env = audio.createGain();
    const peakAmp = Math.min(0.26, 0.19 * volume * (isExclaim ? 1.2 : 1.0));
    env.gain.setValueAtTime(0.0001, now);
    env.gain.linearRampToValueAtTime(peakAmp, now + 0.012);
    env.gain.exponentialRampToValueAtTime(0.0001, now + dur);

    osc1.connect(f1Filter);
    osc1.connect(f2Filter);
    osc2.connect(h2Gain);
    h2Gain.connect(f1Filter);
    h2Gain.connect(f2Filter);

    f1Filter.connect(f1Gain);
    f2Filter.connect(f2Gain);
    f1Gain.connect(env);
    f2Gain.connect(env);

    // Tiny filtered breath puff on syllable attack
    if (noiseBuffer && (vp.breath || 0) > 0) {
      const noiseSrc = audio.createBufferSource();
      noiseSrc.buffer = noiseBuffer;
      const breathFilter = audio.createBiquadFilter();
      breathFilter.type = "bandpass";
      breathFilter.frequency.setValueAtTime(Math.min(2200, f2End), now);
      breathFilter.Q.setValueAtTime(2.0, now);
      const breathGain = audio.createGain();
      const bAmp = Math.min(0.05, (vp.breath || 0.03) * volume);
      breathGain.gain.setValueAtTime(0.0001, now);
      breathGain.gain.linearRampToValueAtTime(bAmp, now + 0.006);
      breathGain.gain.exponentialRampToValueAtTime(0.0001, now + 0.028);
      noiseSrc.connect(breathFilter);
      breathFilter.connect(breathGain);
      breathGain.connect(masterLowpass);
      noiseSrc.start(now);
      noiseSrc.stop(now + 0.032);
    }

    env.connect(masterLowpass);

    osc1.start(now);
    osc2.start(now);
    osc1.stop(now + dur + 0.015);
    osc2.stop(now + dur + 0.015);
  }

  function previewVoice(voiceProfile, sampleText) {
    const prev = enabled;
    enabled = true;
    ensureContext();
    const text = sampleText || "Hey team, let's go!";
    let idx = 0;
    const timer = setInterval(() => {
      if (idx >= text.length) {
        clearInterval(timer);
        enabled = prev;
        return;
      }
      speakSyllable(voiceProfile, text[idx], idx);
      idx += 2;
    }, 82);
  }

  function playTone(freqStart, freqEnd, dur, wave, volScale) {
    if (!enabled || document.hidden || volume <= 0.01) return;
    const audio = ensureContext();
    if (!audio || !masterLowpass) return;
    const now = audio.currentTime;
    const osc = audio.createOscillator();
    const gain = audio.createGain();
    osc.type = wave || "triangle";
    osc.frequency.setValueAtTime(freqStart, now);
    osc.frequency.exponentialRampToValueAtTime(Math.max(40, freqEnd), now + dur);
    gain.gain.setValueAtTime(0.0001, now);
    gain.gain.linearRampToValueAtTime(0.14 * volume * (volScale || 1), now + 0.012);
    gain.gain.exponentialRampToValueAtTime(0.0001, now + dur);
    osc.connect(gain);
    gain.connect(masterLowpass);
    osc.start(now);
    osc.stop(now + dur + 0.015);
  }

  function playSfx(kind) {
    if (!enabled || document.hidden || volume <= 0.01) return;
    if (kind === "qa_veto") {
      // Deep taiko-like stamp thud
      playTone(170, 62, 0.2, "triangle", 1.25);
      setTimeout(() => playTone(125, 52, 0.22, "sine", 1.1), 85);
    } else if (kind === "qa_pass" || kind === "publish") {
      // Warm pentatonic chime
      playTone(392, 396, 0.14, "triangle", 0.9);
      setTimeout(() => playTone(493.88, 496, 0.14, "triangle", 0.9), 80);
      setTimeout(() => playTone(587.33, 592, 0.24, "sine", 1.0), 160);
    } else if (kind === "hire") {
      playTone(329.63, 392, 0.15, "triangle", 0.85);
      setTimeout(() => playTone(440, 523.25, 0.2, "sine", 0.9), 90);
    } else if (kind === "fire" || kind === "retire") {
      playTone(293.66, 220, 0.2, "sine", 0.75);
    } else if (kind === "decision") {
      playTone(440, 523.25, 0.14, "triangle", 0.8);
    } else {
      // Soft wooden tap
      playTone(520, 380, 0.055, "sine", 0.5);
    }
  }

  window.AVCOkamiVoice = {
    ensureContext,
    setEnabled,
    isEnabled,
    setVolume,
    getVolume,
    speakSyllable,
    previewVoice,
    playSfx,
  };
})();
