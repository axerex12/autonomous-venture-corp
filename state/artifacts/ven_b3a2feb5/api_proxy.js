const APIProxy = {
  /**
   * Simulates a health‑check handshake for a given server ID.
   * Returns a promise that resolves with an object containing:
   *   - active: boolean indicating the server passed the latency threshold (<500 ms)
   *   - latency: string representation of the measured latency (e.g., "123ms")
   */
  verifyServer: (serverId) => new Promise(resolve => {
    // Simulate network latency between 50 ms and 450 ms
    const latencyMs = Math.floor(Math.random() * 400) + 50;
    setTimeout(() => {
      resolve({
        active: latencyMs < 500,
        latency: `${latencyMs}ms`
      });
    }, latencyMs);
  })
};