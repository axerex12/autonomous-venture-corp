(function () {
  const DEFAULT_CORE_CAST = {
    CEO: {
      id: "CEO",
      role: "CEO",
      name: "Elena Vance",
      title: "Chief Executive",
      gender: "F",
      bio: "Picks the team's next move in every sprint, hires specialists and lets them go, and asks the owner when a decision is theirs.",
      voice: { baseHz: 252, formantHz: 1380, tractScale: 1.08, jitter: 0.07, wave: "triangle", rateMs: 52, breath: 0.032, liveliness: 0.9 },
      look: {
        skin: "#e8b490",
        hair: "#a8482f",
        hairStyle: "bob",
        outfit: "#e8627c",
        accessory: "pin",
      },
    },
    RESEARCHER: {
      id: "RESEARCHER",
      role: "RESEARCHER",
      name: "Maya Lin",
      title: "Market Researcher",
      gender: "F",
      bio: "Picks an audience, then reads what people write on Hacker News, Reddit, GitHub, Stack Exchange, Lobsters, forums and review sites to find real problems.",
      voice: { baseHz: 322, formantHz: 1760, tractScale: 1.18, jitter: 0.13, wave: "triangle", rateMs: 36, breath: 0.04, liveliness: 1.25 },
      look: {
        skin: "#f0c29e",
        hair: "#2b2a45",
        hairStyle: "ponytail",
        outfit: "#25a994",
        accessory: "glasses",
      },
    },
    BUILDER: {
      id: "BUILDER",
      role: "BUILDER",
      name: "Devon Brooks",
      title: "Builder",
      gender: "M",
      bio: "Plans and builds the product in five steps: plan, core, polish, launch page and fixes after launch.",
      voice: { baseHz: 128, formantHz: 810, tractScale: 0.86, jitter: 0.06, wave: "triangle", rateMs: 54, breath: 0.028, liveliness: 0.85 },
      look: {
        skin: "#c6865c",
        hair: "#d9882f",
        hairStyle: "messy",
        outfit: "#3f82e8",
        accessory: "headphones",
      },
    },
    GROWTH: {
      id: "GROWTH",
      role: "GROWTH",
      name: "Marcus Cole",
      title: "Growth",
      gender: "M",
      bio: "Works out who a product is for and what to say about it, and prepares its launch page and posts.",
      voice: { baseHz: 160, formantHz: 1020, tractScale: 0.94, jitter: 0.11, wave: "triangle", rateMs: 42, breath: 0.035, liveliness: 1.18 },
      look: {
        skin: "#8d5524",
        hair: "#28243a",
        hairStyle: "fade",
        outfit: "#eba53c",
        accessory: "collar",
      },
    },
    QA_CRITIC: {
      id: "QA_CRITIC",
      role: "QA_CRITIC",
      name: "Nadia Okafor",
      title: "QA Critic",
      gender: "F",
      bio: "Tests every build and can stop a product that is broken, unfinished or breaks the rules.",
      voice: { baseHz: 282, formantHz: 1520, tractScale: 1.12, jitter: 0.07, wave: "triangle", rateMs: 44, breath: 0.026, liveliness: 1.0 },
      look: {
        skin: "#6b3e26",
        hair: "#b8457f",
        hairStyle: "updo",
        outfit: "#8a63e0",
        accessory: "clipboard",
      },
    },
  };

  const SPECIALIST_PERSONAS = [
    { name: "Liam Park", gender: "M", skin: "#f0c29e", hair: "#33415c", hairStyle: "messy", outfit: "#4a90d9" },
    { name: "Priya Nair", gender: "F", skin: "#b87a56", hair: "#3a2a55", hairStyle: "ponytail", outfit: "#d05fa8" },
    { name: "Carlos Vega", gender: "M", skin: "#c6865c", hair: "#4a2f28", hairStyle: "fade", outfit: "#3fae80" },
    { name: "Hana Sato", gender: "F", skin: "#f3cfb3", hair: "#d2568f", hairStyle: "bob", outfit: "#f08a5d" },
    { name: "Owen Reid", gender: "M", skin: "#e8b490", hair: "#d0602c", hairStyle: "messy", outfit: "#6f86a8" },
    { name: "Amara Mensah", gender: "F", skin: "#6b3e26", hair: "#33264d", hairStyle: "updo", outfit: "#e2b13c" },
    { name: "Tomas Novak", gender: "M", skin: "#e5b899", hair: "#a8622d", hairStyle: "fade", outfit: "#2aa198" },
    { name: "Chloe Dupont", gender: "F", skin: "#f2c6a5", hair: "#e0ae4a", hairStyle: "bob", outfit: "#6b7fe3" },
    { name: "Noah Kim", gender: "M", skin: "#eab996", hair: "#2c3150", hairStyle: "messy", outfit: "#a071d6" },
    { name: "Sofia Reyes", gender: "F", skin: "#d1936b", hair: "#7a3d2a", hairStyle: "ponytail", outfit: "#4fb3d9" },
  ];

  const SYSTEM_NOTICE_PREFIXES = [
    "AVC launch check",
    "AVC action check",
    "AVC model check",
    "AVC practice-run check",
  ];

  function isSystemNoticeEvent(ev) {
    if (!ev || typeof ev !== "object") return false;
    const text = String(ev.text || "").trim();
    const title = String(ev.title || "").trim();
    if (title === "Not enough people for a launch") return true;
    return SYSTEM_NOTICE_PREFIXES.some((prefix) => text.startsWith(prefix));
  }

  function hashString(str) {
    let h = 2166136261;
    for (let i = 0; i < str.length; i += 1) {
      h ^= str.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    return h >>> 0;
  }

  function buildVoiceForGender(gender, seed) {
    const offset = ((seed % 5) - 2) * 7;
    if (gender === "M") {
      return {
        baseHz: 142 + offset,
        formantHz: 860 + offset * 4,
        tractScale: 0.88 + (seed % 4) * 0.02,
        jitter: 0.08,
        wave: "triangle",
        rateMs: 48,
        breath: 0.03,
        liveliness: 0.95,
      };
    }
    return {
      baseHz: 286 + offset * 1.4,
      formantHz: 1560 + offset * 6,
      tractScale: 1.1 + (seed % 4) * 0.02,
      jitter: 0.09,
      wave: "triangle",
      rateMs: 42,
      breath: 0.034,
      liveliness: 1.08,
    };
  }

  function getCoreCharacter(role) {
    const key = String(role || "CEO").toUpperCase();
    return DEFAULT_CORE_CAST[key] || DEFAULT_CORE_CAST.CEO;
  }

  function getAllCoreCharacters() {
    return ["CEO", "RESEARCHER", "BUILDER", "GROWTH", "QA_CRITIC"].map(getCoreCharacter);
  }

  // two specialists never share a name: a taken persona passes on to the next free one, and once all are taken
  // the names get a number
  const personaOf = new Map();

  function specialistPersona(specialistName, seed) {
    if (!personaOf.has(specialistName)) {
      const total = SPECIALIST_PERSONAS.length;
      const round = Math.floor(personaOf.size / total);
      const uses = (slot) => [...personaOf.values()].filter((p) => p.slot === slot).length;
      let slot = seed % total;
      while (uses(slot) > round) slot = (slot + 1) % total;
      const base = SPECIALIST_PERSONAS[slot];
      personaOf.set(specialistName, { ...base, slot, name: round ? `${base.name} ${round + 1}` : base.name });
    }
    return personaOf.get(specialistName);
  }

  function resolveCharacter(actorRole, specialistName) {
    if (specialistName) {
      const h = hashString(String(specialistName).toLowerCase());
      const persona = specialistPersona(specialistName, h);
      return {
        id: `SPEC:${specialistName}`,
        role: "SPECIALIST",
        specialistKey: specialistName,
        name: persona.name,
        title: "Specialist",
        gender: persona.gender,
        bio: "",
        voice: buildVoiceForGender(persona.gender, h),
        look: {
          skin: persona.skin,
          hair: persona.hair,
          hairStyle: persona.hairStyle,
          outfit: persona.outfit,
          accessory: "badge",
        },
      };
    }
    const roleKey = String(actorRole || "CEO").toUpperCase();
    return getCoreCharacter(roleKey);
  }

  window.AVCRoster = {
    getAllCoreCharacters,
    resolveCharacter,
    isSystemNoticeEvent,
  };
})();
