(function () {
  let ctx = null;
  let enabled = false;
  let volume = 0.35;
  let lastSyllableAt = 0;

  function ensureContext() {
    if (!ctx) {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtx) return null;
      ctx = new AudioCtx();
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

  function speakSyllable(voiceProfile, ch, stepIndex) {
    if (!enabled || document.hidden || volume <= 0.01) return;
    if (!ch || /\s/.test(ch)) return;

    const nowMs = performance.now();
    if (nowMs - lastSyllableAt < 34) return;
    lastSyllableAt = nowMs;

    const audio = ensureContext();
    if (!audio) return;

    const vp = voiceProfile || {
      baseHz: 220,
      formantHz: 1200,
      jitter: 0.09,
      wave: "triangle",
    };

    const code = ch.charCodeAt(0);
    const isVowel = "aeiouyAEIOUY".includes(ch);
    const isQuestion = ch === "?";
    const isExclaim = ch === "!";
    const isPeriod = ch === "." || ch === ",";

    // Melodic pitch contour inspired by Okami character babble
    const hashMod = ((code * 17 + (stepIndex || 0) * 7) % 11) - 5; // -5..+5
    const jitterRatio = 1 + (hashMod / 5) * (vp.jitter || 0.09);
    let pitch = vp.baseHz * jitterRatio * (isVowel ? 1.07 : 0.97);
    if (isQuestion) pitch *= 1.18;
    if (isExclaim) pitch *= 1.12;
    if (isPeriod) pitch *= 0.88;

    const now = audio.currentTime;
    const dur = isQuestion || isExclaim ? 0.075 : 0.052;

    const osc = audio.createOscillator();
    const subOsc = audio.createOscillator();
    const filter = audio.createBiquadFilter();
    const gain = audio.createGain();

    osc.type = vp.wave || "triangle";
    osc.frequency.setValueAtTime(pitch, now);
    osc.frequency.exponentialRampToValueAtTime(
      Math.max(70, pitch * (isQuestion ? 1.14 : 0.93)),
      now + dur
    );

    subOsc.type = "sine";
    subOsc.frequency.setValueAtTime(pitch * 0.5, now);

    filter.type = "bandpass";
    const formant = (vp.formantHz || 1200) * (isVowel ? 1.08 : 0.92);
    filter.frequency.setValueAtTime(formant, now);
    filter.Q.setValueAtTime(3.8, now);

    const peak = Math.min(0.24, 0.16 * volume * (isExclaim ? 1.25 : 1.0));
    gain.gain.setValueAtTime(0.0001, now);
    gain.gain.linearRampToValueAtTime(peak, now + 0.007);
    gain.gain.exponentialRampToValueAtTime(0.0001, now + dur);

    const subGain = audio.createGain();
    subGain.gain.setValueAtTime(0.35, now);

    osc.connect(filter);
    subOsc.connect(subGain);
    subGain.connect(filter);
    filter.connect(gain);
    gain.connect(audio.destination);

    osc.start(now);
    subOsc.start(now);
    osc.stop(now + dur + 0.01);
    subOsc.stop(now + dur + 0.01);
  }

  function previewVoice(voiceProfile, sampleText) {
    const prev = enabled;
    enabled = true;
    ensureContext();
    const text = sampleText || "Hey team!";
    let idx = 0;
    const timer = setInterval(() => {
      if (idx >= text.length) {
        clearInterval(timer);
        enabled = prev;
        return;
      }
      speakSyllable(voiceProfile, text[idx], idx);
      idx += 2;
    }, 65);
  }

  function playTone(freqStart, freqEnd, dur, wave, volScale) {
    if (!enabled || document.hidden || volume <= 0.01) return;
    const audio = ensureContext();
    if (!audio) return;
    const now = audio.currentTime;
    const osc = audio.createOscillator();
    const gain = audio.createGain();
    osc.type = wave || "triangle";
    osc.frequency.setValueAtTime(freqStart, now);
    osc.frequency.exponentialRampToValueAtTime(Math.max(40, freqEnd), now + dur);
    gain.gain.setValueAtTime(0.0001, now);
    gain.gain.linearRampToValueAtTime(0.14 * volume * (volScale || 1), now + 0.01);
    gain.gain.exponentialRampToValueAtTime(0.0001, now + dur);
    osc.connect(gain);
    gain.connect(audio.destination);
    osc.start(now);
    osc.stop(now + dur + 0.01);
  }

  function playSfx(kind) {
    if (!enabled || document.hidden || volume <= 0.01) return;
    if (kind === "qa_veto") {
      playTone(220, 110, 0.18, "sawtooth", 1.1);
      setTimeout(() => playTone(165, 88, 0.22, "sawtooth", 1.0), 90);
    } else if (kind === "qa_pass" || kind === "publish") {
      playTone(440, 554, 0.11, "triangle", 1.0);
      setTimeout(() => playTone(554, 659, 0.12, "triangle", 1.0), 85);
      setTimeout(() => playTone(659, 880, 0.22, "triangle", 1.1), 170);
    } else if (kind === "hire") {
      playTone(392, 523, 0.14, "triangle", 0.9);
      setTimeout(() => playTone(523, 659, 0.18, "triangle", 0.9), 90);
    } else if (kind === "fire" || kind === "retire") {
      playTone(330, 220, 0.18, "sine", 0.8);
    } else if (kind === "decision") {
      playTone(523, 587, 0.12, "triangle", 0.85);
    } else {
      playTone(480, 540, 0.05, "sine", 0.5);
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
