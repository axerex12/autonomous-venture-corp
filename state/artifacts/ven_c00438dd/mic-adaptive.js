window.MicAdaptive = {
  active: false,
  /**
   * Enables microphone adaptation.
   * Calls the provided callback with (err, stream).
   * If no microphone is found, supplies a silent dummy stream instead of an error.
   */
  enable: async function (cb) {
    // Helper to create a silent MediaStream using an AudioContext destination node.
    const createDummyStream = () => {
      const ctx = new (window.AudioContext || window.webkitAudioContext)();
      return ctx.createMediaStreamDestination().stream;
    };

    // If the MediaDevices API is missing, immediately return a dummy stream.
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      cb(null, createDummyStream());
      return;
    }

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      cb(null, stream);
    } catch (e) {
      // If no microphone is found, fall back to a silent stream.
      if (e && (e.name === 'NotFoundError' || e.name === 'DevicesNotFoundError')) {
        cb(null, createDummyStream());
      } else {
        // Propagate other errors.
        cb(e);
      }
    }
  }
};