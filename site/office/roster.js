(function () {
  // How the agents sound in the office, and how somebody looks who is not in the team any more. The team chooses its own looks (src/avc/avatar.py).
  const LOOKS = [
    { voice: { baseHz: 322, formantHz: 1760, tractScale: 1.18, jitter: 0.13, wave: "triangle", rateMs: 36, breath: 0.04, liveliness: 1.25 }, look: { skin: "#f0c29e", hair: "#2b2a45", hairStyle: "ponytail", outfit: "#25a994", accessory: "glasses" } },
    { voice: { baseHz: 282, formantHz: 1520, tractScale: 1.12, jitter: 0.07, wave: "triangle", rateMs: 44, breath: 0.026, liveliness: 1.0 }, look: { skin: "#6b3e26", hair: "#b8457f", hairStyle: "updo", outfit: "#8a63e0", accessory: "clipboard" } },
    { voice: { baseHz: 128, formantHz: 810, tractScale: 0.86, jitter: 0.06, wave: "triangle", rateMs: 54, breath: 0.028, liveliness: 0.85 }, look: { skin: "#c6865c", hair: "#d9882f", hairStyle: "messy", outfit: "#3f82e8", accessory: "headphones" } },
    { voice: { baseHz: 160, formantHz: 1020, tractScale: 0.94, jitter: 0.11, wave: "triangle", rateMs: 42, breath: 0.035, liveliness: 1.18 }, look: { skin: "#8d5524", hair: "#28243a", hairStyle: "fade", outfit: "#eba53c", accessory: "collar" } },
    { voice: { baseHz: 252, formantHz: 1380, tractScale: 1.08, jitter: 0.07, wave: "triangle", rateMs: 52, breath: 0.032, liveliness: 0.9 }, look: { skin: "#e8b490", hair: "#a8482f", hairStyle: "bob", outfit: "#e8627c", accessory: "pin" } },
    { voice: { baseHz: 142, formantHz: 860, tractScale: 0.9, jitter: 0.08, wave: "triangle", rateMs: 48, breath: 0.03, liveliness: 0.95 }, look: { skin: "#f0c29e", hair: "#33415c", hairStyle: "messy", outfit: "#4a90d9", accessory: "badge" } },
    { voice: { baseHz: 286, formantHz: 1560, tractScale: 1.12, jitter: 0.09, wave: "triangle", rateMs: 42, breath: 0.034, liveliness: 1.08 }, look: { skin: "#b87a56", hair: "#3a2a55", hairStyle: "ponytail", outfit: "#d05fa8", accessory: "badge" } },
    { voice: { baseHz: 142, formantHz: 860, tractScale: 0.9, jitter: 0.08, wave: "triangle", rateMs: 48, breath: 0.03, liveliness: 0.95 }, look: { skin: "#c6865c", hair: "#4a2f28", hairStyle: "fade", outfit: "#3fae80", accessory: "badge" } },
    { voice: { baseHz: 286, formantHz: 1560, tractScale: 1.12, jitter: 0.09, wave: "triangle", rateMs: 42, breath: 0.034, liveliness: 1.08 }, look: { skin: "#f3cfb3", hair: "#d2568f", hairStyle: "bob", outfit: "#f08a5d", accessory: "badge" } },
    { voice: { baseHz: 142, formantHz: 860, tractScale: 0.9, jitter: 0.08, wave: "triangle", rateMs: 48, breath: 0.03, liveliness: 0.95 }, look: { skin: "#e8b490", hair: "#d0602c", hairStyle: "messy", outfit: "#6f86a8", accessory: "badge" } },
    { voice: { baseHz: 286, formantHz: 1560, tractScale: 1.12, jitter: 0.09, wave: "triangle", rateMs: 42, breath: 0.034, liveliness: 1.08 }, look: { skin: "#6b3e26", hair: "#33264d", hairStyle: "updo", outfit: "#e2b13c", accessory: "badge" } },
    { voice: { baseHz: 142, formantHz: 860, tractScale: 0.9, jitter: 0.08, wave: "triangle", rateMs: 48, breath: 0.03, liveliness: 0.95 }, look: { skin: "#e5b899", hair: "#a8622d", hairStyle: "fade", outfit: "#2aa198", accessory: "badge" } },
    { voice: { baseHz: 286, formantHz: 1560, tractScale: 1.12, jitter: 0.09, wave: "triangle", rateMs: 42, breath: 0.034, liveliness: 1.08 }, look: { skin: "#f2c6a5", hair: "#e0ae4a", hairStyle: "bob", outfit: "#6b7fe3", accessory: "badge" } },
    { voice: { baseHz: 142, formantHz: 860, tractScale: 0.9, jitter: 0.08, wave: "triangle", rateMs: 48, breath: 0.03, liveliness: 0.95 }, look: { skin: "#eab996", hair: "#2c3150", hairStyle: "messy", outfit: "#a071d6", accessory: "badge" } },
    { voice: { baseHz: 286, formantHz: 1560, tractScale: 1.12, jitter: 0.09, wave: "triangle", rateMs: 42, breath: 0.034, liveliness: 1.08 }, look: { skin: "#d1936b", hair: "#7a3d2a", hairStyle: "ponytail", outfit: "#4fb3d9", accessory: "badge" } },
  ];
  const people = new Map();

  function person(name) {
    const key = String(name || "?");
    if (!people.has(key)) {
      const base = LOOKS[people.size % LOOKS.length];
      people.set(key, { id: key, role: key, name: key, title: "", voice: base.voice, look: base.look });
    }
    return people.get(key);
  }

  window.AVCRoster = {
    person,
    meet(agent) {
      const known = person(agent.name);
      if (agent.look && agent.look.skin) known.look = agent.look;
    },
    resolveCharacter: (role) => person(role),
    isSystemNoticeEvent: (ev) => !!ev && ev.actor_role === "program",
  };
})();
