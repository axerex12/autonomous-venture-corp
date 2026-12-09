(function () {
  const STORAGE_KEY = "avc_roster_overrides_v1";

  const DEFAULT_CORE_CAST = {
    CEO: {
      id: "CEO",
      role: "CEO",
      name: "Elena Vance",
      title: "Chief Executive",
      gender: "F",
      bio: "Decisive strategist who guards the $0 treasury floor and greenlights bold moonshots.",
      voice: { baseHz: 252, formantHz: 1380, tractScale: 1.08, jitter: 0.07, wave: "triangle", rateMs: 52, breath: 0.032, liveliness: 0.9 },
      look: {
        skin: "#e8b490",
        hair: "#3b2314",
        hairStyle: "bob",
        outfit: "#1e3a5f",
        accent: "#fbbf24",
        accessory: "pin",
      },
      homeRoom: "boardroom",
    },
    RESEARCHER: {
      id: "RESEARCHER",
      role: "RESEARCHER",
      name: "Maya Lin",
      title: "Market Researcher",
      gender: "F",
      bio: "Hunts Hacker News & GitHub signals for emerging niches before they saturate.",
      voice: { baseHz: 322, formantHz: 1760, tractScale: 1.18, jitter: 0.13, wave: "triangle", rateMs: 36, breath: 0.04, liveliness: 1.25 },
      look: {
        skin: "#f0c29e",
        hair: "#171717",
        hairStyle: "ponytail",
        outfit: "#0f766e",
        accent: "#5eead4",
        accessory: "glasses",
      },
      homeRoom: "research_desk",
    },
    BUILDER: {
      id: "BUILDER",
      role: "BUILDER",
      name: "Devon Brooks",
      title: "Lead Builder",
      gender: "M",
      bio: "Ships multi-file web apps, games, and self-improvement PRs with zero placeholders.",
      voice: { baseHz: 128, formantHz: 810, tractScale: 0.86, jitter: 0.06, wave: "triangle", rateMs: 54, breath: 0.028, liveliness: 0.85 },
      look: {
        skin: "#c6865c",
        hair: "#1f1a17",
        hairStyle: "messy",
        outfit: "#4338ca",
        accent: "#38bdf8",
        accessory: "headphones",
      },
      homeRoom: "builder_desk",
    },
    GROWTH: {
      id: "GROWTH",
      role: "GROWTH",
      name: "Marcus Cole",
      title: "Growth & Launch",
      gender: "M",
      bio: "Crafts crisp positioning, SEO hooks, and launch copy that converts without spam.",
      voice: { baseHz: 160, formantHz: 1020, tractScale: 0.94, jitter: 0.11, wave: "triangle", rateMs: 42, breath: 0.035, liveliness: 1.18 },
      look: {
        skin: "#8d5524",
        hair: "#18181b",
        hairStyle: "fade",
        outfit: "#d97706",
        accent: "#fde68a",
        accessory: "collar",
      },
      homeRoom: "growth_desk",
    },
    QA_CRITIC: {
      id: "QA_CRITIC",
      role: "QA_CRITIC",
      name: "Nadia Okafor",
      title: "QA Critic",
      gender: "F",
      bio: "Holds hard veto power; rejects broken builds, thin templates, and policy risks.",
      voice: { baseHz: 282, formantHz: 1520, tractScale: 1.12, jitter: 0.07, wave: "triangle", rateMs: 44, breath: 0.026, liveliness: 1.0 },
      look: {
        skin: "#6b3e26",
        hair: "#111827",
        hairStyle: "updo",
        outfit: "#be123c",
        accent: "#fda4af",
        accessory: "clipboard",
      },
      homeRoom: "qa_lab",
    },
  };

  const SPECIALIST_PERSONAS = [
    { name: "Liam Park", gender: "M", skin: "#f0c29e", hair: "#1f2937", hairStyle: "messy", outfit: "#0369a1", accent: "#7dd3fc" },
    { name: "Priya Nair", gender: "F", skin: "#b87a56", hair: "#111827", hairStyle: "ponytail", outfit: "#7c3aed", accent: "#ddd6fe" },
    { name: "Carlos Vega", gender: "M", skin: "#c6865c", hair: "#271c19", hairStyle: "fade", outfit: "#15803d", accent: "#86efac" },
    { name: "Hana Sato", gender: "F", skin: "#f3cfb3", hair: "#18181b", hairStyle: "bob", outfit: "#db2777", accent: "#fbcfe8" },
    { name: "Owen Reid", gender: "M", skin: "#e8b490", hair: "#7c2d12", hairStyle: "messy", outfit: "#475569", accent: "#cbd5e1" },
    { name: "Amara Mensah", gender: "F", skin: "#6b3e26", hair: "#171717", hairStyle: "updo", outfit: "#b45309", accent: "#fde68a" },
    { name: "Tomas Novak", gender: "M", skin: "#e5b899", hair: "#451a03", hairStyle: "fade", outfit: "#0f766e", accent: "#5eead4" },
    { name: "Chloe Dupont", gender: "F", skin: "#f2c6a5", hair: "#92400e", hairStyle: "bob", outfit: "#4f46e5", accent: "#a5b4fc" },
    { name: "Noah Kim", gender: "M", skin: "#eab996", hair: "#111827", hairStyle: "messy", outfit: "#9333ea", accent: "#e9d5ff" },
    { name: "Sofia Reyes", gender: "F", skin: "#d1936b", hair: "#291d19", hairStyle: "ponytail", outfit: "#0284c7", accent: "#bae6fd" },
  ];

  function hashString(str) {
    let h = 2166136261;
    for (let i = 0; i < str.length; i += 1) {
      h ^= str.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    return h >>> 0;
  }

  function loadOverrides() {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      return raw ? JSON.parse(raw) : {};
    } catch (err) {
      return {};
    }
  }

  function saveOverrides(overrides) {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(overrides || {}));
    } catch (err) {
      // Ignore storage quota issues
    }
  }

  function resetOverrides() {
    try {
      localStorage.removeItem(STORAGE_KEY);
    } catch (err) {
      // Ignore
    }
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
    const base = DEFAULT_CORE_CAST[key] || DEFAULT_CORE_CAST.CEO;
    const overrides = loadOverrides();
    const ov = overrides[key];
    if (!ov) return base;
    const gender = ov.gender === "M" || ov.gender === "F" ? ov.gender : base.gender;
    const voice = ov.gender && ov.gender !== base.gender
      ? buildVoiceForGender(gender, key.charCodeAt(0))
      : { ...base.voice };
    if (typeof ov.pitchDelta === "number" && !Number.isNaN(ov.pitchDelta)) {
      voice.baseHz = Math.max(95, Math.min(440, voice.baseHz + ov.pitchDelta));
    }
    return {
      ...base,
      name: (ov.name && ov.name.trim()) ? ov.name.trim() : base.name,
      gender,
      voice,
    };
  }

  function getAllCoreCharacters() {
    return ["CEO", "RESEARCHER", "BUILDER", "GROWTH", "QA_CRITIC"].map(getCoreCharacter);
  }

  function resolveCharacter(actorRole, specialistName, specialistStage) {
    if (specialistName) {
      const h = hashString(specialistName.toLowerCase());
      const persona = SPECIALIST_PERSONAS[h % SPECIALIST_PERSONAS.length];
      const stageRoomMap = {
        research: "research_desk",
        build: "builder_desk",
        growth: "growth_desk",
        qa: "qa_lab",
        self_improve: "builder_desk",
        general: "boardroom",
      };
      return {
        id: `SPEC:${specialistName}`,
        role: "SPECIALIST",
        specialistKey: specialistName,
        name: persona.name,
        title: `${specialistName} Specialist`,
        gender: persona.gender,
        bio: `Hired ${specialistName} specialist supporting ${specialistStage || "company"} operations.`,
        voice: buildVoiceForGender(persona.gender, h),
        look: {
          skin: persona.skin,
          hair: persona.hair,
          hairStyle: persona.hairStyle,
          outfit: persona.outfit,
          accent: persona.accent,
          accessory: "badge",
        },
        homeRoom: stageRoomMap[specialistStage] || "boardroom",
      };
    }
    const roleKey = String(actorRole || "CEO").toUpperCase();
    return getCoreCharacter(roleKey);
  }

  function synthesizeSprintEvents(sprint, ventures) {
    if (!sprint) return [];
    if (Array.isArray(sprint.events) && sprint.events.length > 0) {
      return sprint.events;
    }

    const events = [];
    let seq = 0;
    const push = (ev) => {
      seq += 1;
      events.push({
        event_id: `syn_${seq}`,
        seq,
        timestamp: sprint.started_at || new Date().toISOString(),
        sprint_id: sprint.sprint_id || "sprint",
        duration_ms: 0,
        model: "",
        detail: "",
        metadata: {},
        ...ev,
      });
    };

    push({
      actor_role: "CEO",
      kind: "sprint_start",
      bubble_type: "action",
      room: "whiteboard",
      mood: "neutral",
      title: `Sprint Started: ${sprint.sprint_id}`,
      text: "Gathering the team for a new autonomous sprint.",
    });

    if (Array.isArray(sprint.market_signals) && sprint.market_signals.length > 0) {
      push({
        actor_role: "RESEARCHER",
        kind: "research_signals",
        bubble_type: "thought",
        room: "research_desk",
        mood: "thinking",
        title: "Scanned Live Market Signals",
        text: `Reviewing ${sprint.market_signals.length} fresh Hacker News & GitHub signals...`,
        detail: sprint.market_signals.map((s) => `- ${s.title} (${s.source})`).join("\n"),
        metadata: { signals_count: sprint.market_signals.length },
      });
    }

    if (sprint.research_brief) {
      const cleanBrief = sprint.research_brief.replace(/[#*`]/g, "").trim();
      push({
        actor_role: "RESEARCHER",
        kind: "research_brief",
        bubble_type: "speech",
        room: "whiteboard",
        mood: "talking",
        title: "Research Brief Presented",
        text: cleanBrief.slice(0, 220) + (cleanBrief.length > 220 ? "..." : ""),
        detail: sprint.research_brief,
      });
    }

    (sprint.messages || []).forEach((m) => {
      push({
        actor_role: m.specialist_name ? "SPECIALIST" : m.role,
        specialist_name: m.specialist_name || null,
        kind: "debate_turn",
        bubble_type: "speech",
        room: "boardroom",
        mood: "talking",
        title: `Boardroom R${m.round_number}: ${m.specialist_name || m.role}`,
        text: m.proposal_or_critique || m.summary,
        detail: `Summary: ${m.summary}\nRecommended: ${m.recommended_action}`,
        metadata: { round: m.round_number, summary: m.summary, recommended_action: m.recommended_action },
      });
    });

    if (sprint.decision) {
      const d = sprint.decision;
      push({
        actor_role: "CEO",
        kind: "decision",
        bubble_type: "speech",
        room: "boardroom",
        mood: "excited",
        title: `CEO Decision: ${d.action}`,
        text: d.rationale || `Greenlighting ${d.action}: ${d.title || d.improve_title}`,
        detail: JSON.stringify(d, null, 2),
        metadata: { action: d.action, title: d.title || d.improve_title, thesis: d.thesis },
      });
      if (d.hire_specialist_name) {
        push({
          actor_role: "SPECIALIST",
          specialist_name: d.hire_specialist_name,
          kind: "roster_hire",
          bubble_type: "speech",
          room: "entrance",
          mood: "excited",
          title: `Joined Team: ${d.hire_specialist_name}`,
          text: `Excited to join the team and focus on ${d.hire_specialist_focus || "delivery"}!`,
        });
      }
      if (d.action === "launch_venture" || d.action === "advance_venture") {
        const matched = (ventures || []).find(
          (v) => v.venture_id === d.target_venture_id || (d.title && v.title === d.title)
        );
        push({
          actor_role: "BUILDER",
          kind: "plan_spec",
          bubble_type: "thought",
          room: "builder_desk",
          mood: "thinking",
          title: `Building ${d.title || "Venture"}`,
          text: `Drafting architecture & writing code for ${d.title || "the selected venture"}...`,
          venture_id: matched ? matched.venture_id : d.target_venture_id || null,
          metadata: matched && matched.spec ? { spec: matched.spec } : {},
        });
      }
    }

    if (sprint.qa_result) {
      const qa = sprint.qa_result;
      push({
        actor_role: "QA_CRITIC",
        kind: qa.approved ? "qa_pass" : "qa_veto",
        bubble_type: "speech",
        room: "qa_lab",
        mood: qa.approved ? "celebrating" : "veto",
        title: qa.approved ? `QA Approved (${qa.score}/100)` : `QA Veto (${qa.score}/100)`,
        text: qa.feedback || (qa.approved ? "Passed all QA checks!" : "Quality bar not met."),
        detail: JSON.stringify(qa, null, 2),
        metadata: { score: qa.score, blocking_issues: qa.blocking_issues || [] },
      });
    }

    push({
      actor_role: "CEO",
      kind: "sprint_end",
      bubble_type: "speech",
      room: "boardroom",
      mood: sprint.status === "completed" ? "celebrating" : "alert",
      title: `Sprint Finished (${sprint.status})`,
      text: sprint.outcome_summary || "Sprint wrapped up.",
      metadata: { llm_calls_used: sprint.llm_calls_used || 0, model_usage: sprint.model_usage || {} },
    });

    return events;
  }

  function buildOfflineDemoSprint() {
    const now = new Date().toISOString();
    return {
      sprint_id: "demo_live_preview",
      started_at: now,
      finished_at: now,
      status: "completed",
      research_brief: "Spotted rising demand for offline-first developer focus & sprint timers.",
      market_signals: [
        { source: "hacker_news", title: "Show HN: Local-first Pomodoro + Timeblock Studio", url: "https://news.ycombinator.com/", score: 42 },
        { source: "github", title: "Offline-first browser productivity tools trending", url: "https://github.com/trending", score: 88 },
      ],
      messages: [
        {
          role: "BUILDER",
          round_number: 1,
          summary: "Build a crisp offline-first Focus Circuit Timer with localStorage stats.",
          proposal_or_critique: "I can ship a multi-file HTML5/CSS/JS focus timer with CSV export and zero dependencies.",
          recommended_action: "launch_venture",
        },
        {
          role: "GROWTH",
          round_number: 1,
          summary: "Position for remote engineers & indie hackers at $12.",
          proposal_or_critique: "Angle it as 'Zero-Telemetry Deep Work Studio' for devs tired of bloated SaaS subscriptions.",
          recommended_action: "launch_venture",
        },
        {
          role: "QA_CRITIC",
          round_number: 1,
          summary: "Verify keyboard shortcuts, persistence, and zero TODOs.",
          proposal_or_critique: "Approved to prototype, but I will veto immediately if any placeholder text or broken buttons appear.",
          recommended_action: "launch_venture",
        },
      ],
      decision: {
        action: "launch_venture",
        venture_type: "wildcard_experiment",
        title: "Deep Work Circuit Studio",
        thesis: "Offline-first focus & timeblock studio with instant CSV session export.",
        price_cents: 1200,
        hire_specialist_name: "UXDesigner",
        hire_specialist_focus: "Keyboard shortcuts & responsive dark UI",
        rationale: "Strong developer signal, fast build, and clear differentiation.",
      },
      qa_result: {
        approved: true,
        score: 91,
        policy_violations: [],
        blocking_issues: [],
        feedback: "Clean interactive controls, verified repair pass, ready to ship!",
      },
      outcome_summary: "Shipped Deep Work Circuit Studio (DRY-RUN) -> QA 91/100 after 1 repair pass.",
      llm_calls_used: 0,
      repair_passes: 1,
      model_usage: { "demo-replay": 1 },
      events: [
        { event_id: "d1", seq: 1, actor_role: "CEO", kind: "sprint_start", bubble_type: "action", room: "whiteboard", mood: "neutral", title: "Demo Sprint Started", text: "Team assembling for a full end-to-end sprint preview." },
        { event_id: "d2", seq: 2, actor_role: "RESEARCHER", kind: "research_signals", bubble_type: "thought", room: "research_desk", mood: "thinking", title: "Scanning Market Signals", text: "Checking Hacker News & GitHub Trending for high-intent developer niches..." },
        { event_id: "d3", seq: 3, actor_role: "RESEARCHER", kind: "research_brief", bubble_type: "speech", room: "whiteboard", mood: "talking", title: "Research Brief Ready", text: "Devs want an offline-first Deep Work Circuit Studio with zero subscriptions or telemetry!" },
        { event_id: "d4", seq: 4, actor_role: "BUILDER", kind: "debate_turn", bubble_type: "speech", room: "boardroom", mood: "talking", title: "Boardroom R1: Builder", text: "I can build a snappy multi-file Canvas + localStorage app with CSV export right away." },
        { event_id: "d5", seq: 5, actor_role: "GROWTH", kind: "debate_turn", bubble_type: "speech", room: "boardroom", mood: "talking", title: "Boardroom R1: Growth", text: "Let's price it at $12 and position it for indie hackers and solo engineers." },
        { event_id: "d6", seq: 6, actor_role: "QA_CRITIC", kind: "debate_turn", bubble_type: "speech", room: "boardroom", mood: "talking", title: "Boardroom R1: QA Critic", text: "Deal—just make sure there are zero placeholders and every export button actually works." },
        { event_id: "d7", seq: 7, actor_role: "CEO", kind: "decision", bubble_type: "speech", room: "boardroom", mood: "excited", title: "CEO Decision: launch_venture", text: "Let's ship Deep Work Circuit Studio! Also bringing on a UX specialist to polish the layout." },
        { event_id: "d8", seq: 8, actor_role: "SPECIALIST", specialist_name: "UXDesigner", kind: "roster_hire", bubble_type: "speech", room: "entrance", mood: "excited", title: "Joined Team: UXDesigner", text: "Happy to be here! I'll tune the keyboard shortcuts and contrast." },
        { event_id: "d9", seq: 9, actor_role: "BUILDER", kind: "build_step", bubble_type: "thought", room: "builder_desk", mood: "thinking", title: "Building Core Files", text: "Writing index.html, styles.css, app.js, and preset templates..." },
        { event_id: "d10", seq: 10, actor_role: "QA_CRITIC", kind: "qa_veto", bubble_type: "speech", room: "qa_lab", mood: "veto", title: "QA Veto (62/100)", text: "Hold it! Missing input placeholder and keyboard shortcut handler on Reset." },
        { event_id: "d11", seq: 11, actor_role: "BUILDER", kind: "repair_pass", bubble_type: "thought", room: "builder_desk", mood: "alert", title: "Repair Pass #1", text: "Got it—fixing the placeholder attribute and wiring the Reset shortcut now..." },
        { event_id: "d12", seq: 12, actor_role: "QA_CRITIC", kind: "qa_pass", bubble_type: "speech", room: "qa_lab", mood: "celebrating", title: "QA Approved (91/100)", text: "Much better! Zero errors, smooth UX, and clean CSV export. Approved!" },
        { event_id: "d13", seq: 13, actor_role: "GROWTH", kind: "publish", bubble_type: "speech", room: "whiteboard", mood: "celebrating", title: "Shipped: Deep Work Circuit Studio", text: "Published Deep Work Circuit Studio with launch copy & live demo!" },
        { event_id: "d14", seq: 14, actor_role: "CEO", kind: "sprint_end", bubble_type: "speech", room: "boardroom", mood: "celebrating", title: "Demo Sprint Complete", text: "Shipped Deep Work Circuit Studio (QA 91/100) after 1 repair pass. Great teamwork!" },
      ],
    };
  }

  window.AVCRoster = {
    DEFAULT_CORE_CAST,
    getCoreCharacter,
    getAllCoreCharacters,
    resolveCharacter,
    loadOverrides,
    saveOverrides,
    resetOverrides,
    synthesizeSprintEvents,
    buildOfflineDemoSprint,
  };
})();
