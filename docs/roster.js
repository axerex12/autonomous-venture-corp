(function () {
  const DEFAULT_CORE_CAST = {
    CEO: {
      id: "CEO",
      role: "CEO",
      name: "Elena Vance",
      title: "Chief Executive",
      gender: "F",
      bio: "Reviews the research brief and team debate, picks each sprint's next move, hires or retires specialists, and decides whether to turn on the optional free Gemini key.",
      voice: { baseHz: 252, formantHz: 1380, tractScale: 1.08, jitter: 0.07, wave: "triangle", rateMs: 52, breath: 0.032, liveliness: 0.9 },
      look: {
        skin: "#e8b490",
        hair: "#3b2314",
        hairStyle: "bob",
        outfit: "#23395d",
        accent: "#b4532a",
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
      bio: "Reads Ask HN posts and replies, GitHub issues, Stack Exchange, Lobsters, HN front page, GitHub trending, Product Hunt, and Google Trends, and runs a second-person search across HN, GitHub issues and comments, Stack Exchange, and the Obsidian, Cursor, and OpenAI forums when only one person mentioned a problem.",
      voice: { baseHz: 322, formantHz: 1760, tractScale: 1.18, jitter: 0.13, wave: "triangle", rateMs: 36, breath: 0.04, liveliness: 1.25 },
      look: {
        skin: "#f0c29e",
        hair: "#171717",
        hairStyle: "ponytail",
        outfit: "#1b5e58",
        accent: "#2f6b55",
        accessory: "glasses",
      },
      homeRoom: "research_desk",
    },
    BUILDER: {
      id: "BUILDER",
      role: "BUILDER",
      name: "Devon Brooks",
      title: "Builder",
      gender: "M",
      bio: "Plans and writes web apps, tools, and repair passes across venture phases (spec, build_core, build_polish, launch_page, post_launch).",
      voice: { baseHz: 128, formantHz: 810, tractScale: 0.86, jitter: 0.06, wave: "triangle", rateMs: 54, breath: 0.028, liveliness: 0.85 },
      look: {
        skin: "#c6865c",
        hair: "#1f1a17",
        hairStyle: "messy",
        outfit: "#355c7d",
        accent: "#274762",
        accessory: "headphones",
      },
      homeRoom: "builder_desk",
    },
    GROWTH: {
      id: "GROWTH",
      role: "GROWTH",
      name: "Marcus Cole",
      title: "Growth",
      gender: "M",
      bio: "Shapes positioning, launch copy, and storefront pages once a venture clears research and build checks.",
      voice: { baseHz: 160, formantHz: 1020, tractScale: 0.94, jitter: 0.11, wave: "triangle", rateMs: 42, breath: 0.035, liveliness: 1.18 },
      look: {
        skin: "#8d5524",
        hair: "#18181b",
        hairStyle: "fade",
        outfit: "#9c6621",
        accent: "#7c4f17",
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
      bio: "Audits builds for broken flows, stub files, and policy risks, with veto power to send work back for a repair pass.",
      voice: { baseHz: 282, formantHz: 1520, tractScale: 1.12, jitter: 0.07, wave: "triangle", rateMs: 44, breath: 0.026, liveliness: 1.0 },
      look: {
        skin: "#6b3e26",
        hair: "#111827",
        hairStyle: "updo",
        outfit: "#8b2635",
        accent: "#9f2f2f",
        accessory: "clipboard",
      },
      homeRoom: "qa_lab",
    },
  };

  const SPECIALIST_PERSONAS = [
    { name: "Liam Park", gender: "M", skin: "#f0c29e", hair: "#1f2937", hairStyle: "messy", outfit: "#2c5282", accent: "#2b6cb0" },
    { name: "Priya Nair", gender: "F", skin: "#b87a56", hair: "#111827", hairStyle: "ponytail", outfit: "#5b4b8a", accent: "#4c3b7a" },
    { name: "Carlos Vega", gender: "M", skin: "#c6865c", hair: "#271c19", hairStyle: "fade", outfit: "#2f6b55", accent: "#235341" },
    { name: "Hana Sato", gender: "F", skin: "#f3cfb3", hair: "#18181b", hairStyle: "bob", outfit: "#8b4560", accent: "#73364e" },
    { name: "Owen Reid", gender: "M", skin: "#e8b490", hair: "#7c2d12", hairStyle: "messy", outfit: "#475569", accent: "#334155" },
    { name: "Amara Mensah", gender: "F", skin: "#6b3e26", hair: "#171717", hairStyle: "updo", outfit: "#9c6621", accent: "#7d5018" },
    { name: "Tomas Novak", gender: "M", skin: "#e5b899", hair: "#451a03", hairStyle: "fade", outfit: "#1f5f5b", accent: "#164946" },
    { name: "Chloe Dupont", gender: "F", skin: "#f2c6a5", hair: "#92400e", hairStyle: "bob", outfit: "#3f4f8c", accent: "#2f3d73" },
    { name: "Noah Kim", gender: "M", skin: "#eab996", hair: "#111827", hairStyle: "messy", outfit: "#6c4b75", accent: "#563a5e" },
    { name: "Sofia Reyes", gender: "F", skin: "#d1936b", hair: "#291d19", hairStyle: "ponytail", outfit: "#355c7d", accent: "#264661" },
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

  function resolveCharacter(actorRole, specialistName, specialistStage) {
    if (specialistName) {
      const h = hashString(String(specialistName).toLowerCase());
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
        bio: `Hired ${specialistName} specialist supporting ${specialistStage || "company"} work.`,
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
    if (!sprint || typeof sprint !== "object") return [];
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
      title: `Sprint Started: ${sprint.sprint_id || "sprint"}`,
      text: `Starting sprint ${sprint.sprint_id || ""}.`,
    });

    if (Array.isArray(sprint.market_signals) && sprint.market_signals.length > 0) {
      push({
        actor_role: "RESEARCHER",
        kind: "research_signals",
        bubble_type: "thought",
        room: "research_desk",
        mood: "thinking",
        title: "Scanned Market Signals",
        text: `Reviewing ${sprint.market_signals.length} fetched posts and signals.`,
        detail: sprint.market_signals.map((s) => `- ${s && s.title ? s.title : "Signal"} (${(s && s.source) || "web"})`).join("\n"),
        metadata: { signals_count: sprint.market_signals.length },
      });
    }

    if (sprint.research_brief) {
      const cleanBrief = String(sprint.research_brief).replace(/[#*`]/g, "").trim();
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

    (Array.isArray(sprint.messages) ? sprint.messages : []).forEach((m) => {
      if (!m) return;
      push({
        actor_role: m.specialist_name ? "SPECIALIST" : (m.role || "CEO"),
        specialist_name: m.specialist_name || null,
        kind: "debate_turn",
        bubble_type: "speech",
        room: "boardroom",
        mood: "talking",
        title: `Boardroom R${m.round_number || 1}: ${m.specialist_name || m.role || "Member"}`,
        text: m.proposal_or_critique || m.summary || "",
        detail: `Summary: ${m.summary || ""}\nRecommended: ${m.recommended_action || ""}`,
        metadata: { round: m.round_number || 1, summary: m.summary || "", recommended_action: m.recommended_action || "" },
      });
    });

    if (sprint.decision && typeof sprint.decision === "object") {
      const d = sprint.decision;
      push({
        actor_role: "CEO",
        kind: "decision",
        bubble_type: "speech",
        room: "boardroom",
        mood: "excited",
        title: `CEO Decision: ${d.action || "decision"}`,
        text: d.rationale || `Choosing ${d.action || "next step"}: ${d.title || d.improve_title || ""}`,
        detail: JSON.stringify(d, null, 2),
        metadata: { action: d.action || "", title: d.title || d.improve_title || "", thesis: d.thesis || "" },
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
          text: `Joining to focus on ${d.hire_specialist_focus || "team tasks"}.`,
        });
      }
      if (d.action === "launch_venture" || d.action === "advance_venture") {
        const matched = (Array.isArray(ventures) ? ventures : []).find(
          (v) => v && (v.venture_id === d.target_venture_id || (d.title && v.title === d.title))
        );
        push({
          actor_role: "BUILDER",
          kind: "plan_spec",
          bubble_type: "thought",
          room: "builder_desk",
          mood: "thinking",
          title: `Working on ${d.title || "Venture"}`,
          text: `Drafting files for ${d.title || "the selected venture"}.`,
          venture_id: matched ? matched.venture_id : d.target_venture_id || null,
          metadata: matched && matched.spec ? { spec: matched.spec } : {},
        });
      }
    }

    if (sprint.qa_result && typeof sprint.qa_result === "object") {
      const qa = sprint.qa_result;
      push({
        actor_role: "QA_CRITIC",
        kind: qa.approved ? "qa_pass" : "qa_veto",
        bubble_type: "speech",
        room: "qa_lab",
        mood: qa.approved ? "celebrating" : "veto",
        title: qa.approved ? `QA Approved (${qa.score ?? "-"}/100)` : `QA Veto (${qa.score ?? "-"}/100)`,
        text: qa.feedback || (qa.approved ? "Passed all QA checks." : "Quality bar not met."),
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
      title: `Sprint Finished (${sprint.status || "unknown"})`,
      text: sprint.outcome_summary || "Sprint finished.",
      metadata: { llm_calls_used: sprint.llm_calls_used || 0, model_usage: sprint.model_usage || {} },
    });

    return events;
  }

  function buildOfflineDemoSprint() {
    const now = new Date().toISOString();
    return {
      sprint_id: "sample_practice_sprint",
      started_at: now,
      finished_at: now,
      status: "completed",
      research_brief: "Sample practice run: found 1 person on Ask HN asking for an offline focus timer, and ran a second-person search to check if another person shares the exact same problem.",
      market_signals: [
        { source: "pain_search", title: "Ask HN: Lightweight offline focus timer without telemetry", url: "https://news.ycombinator.com/", score: 18 },
        { source: "github_trending", title: "Local-first browser utilities", url: "https://github.com/trending", score: 42 },
      ],
      messages: [
        {
          role: "BUILDER",
          round_number: 1,
          summary: "Ready to build a clean multi-file client-side timer if demand clears.",
          proposal_or_critique: "I can build the spec phase with localStorage stats and real file export once two people confirm the need.",
          recommended_action: "hold_and_monitor",
        },
        {
          role: "GROWTH",
          round_number: 1,
          summary: "Hold launch until the second person is confirmed.",
          proposal_or_critique: "We should wait for the second verified quote before drafting launch copy.",
          recommended_action: "hold_and_monitor",
        },
        {
          role: "QA_CRITIC",
          round_number: 1,
          summary: "Keep the bar strict: no placeholders and verified demand first.",
          proposal_or_critique: "Agreed. Do not start a venture until two different people state the same problem.",
          recommended_action: "hold_and_monitor",
        },
      ],
      decision: {
        action: "hold_and_monitor",
        title: "Wait for second person quote",
        rationale: "Only 1 of 2 people found so far. Waiting for a second verified quote before asking the owner to approve.",
      },
      outcome_summary: "Dry-run: sample preview complete (1 of 2 people found; no venture started).",
      llm_calls_used: 0,
      model_usage: { "sample-preview": 1 },
      provider_failures: [],
      research_sources: {
        pain_search: "ok",
        pain_github: "ok",
        second_person_search: "ok",
      },
      dry_run_actions: ["Practice run: nothing published, sold, or spent."],
      events: [
        { event_id: "d1", seq: 1, actor_role: "CEO", kind: "sprint_start", bubble_type: "action", room: "whiteboard", mood: "neutral", title: "Sample Practice Sprint Started", text: "Starting sample practice sprint." },
        { event_id: "d2", seq: 2, actor_role: "RESEARCHER", kind: "research_signals", bubble_type: "thought", room: "research_desk", mood: "thinking", title: "Scanned Market Signals", text: "Reading Ask HN, GitHub issues, Stack Exchange, and Lobsters." },
        { event_id: "d3", seq: 3, actor_role: "RESEARCHER", kind: "research_signals", bubble_type: "thought", room: "research_desk", mood: "thinking", title: "Searched for a second person", text: "Checking HN, GitHub comments, Stack Exchange, and forums for a second person with the same problem." },
        { event_id: "d4", seq: 4, actor_role: "RESEARCHER", kind: "research_brief", bubble_type: "speech", room: "whiteboard", mood: "talking", title: "Research Brief Presented", text: "Found 1 verified quote about an offline focus timer; searching for a second person." },
        { event_id: "d5", seq: 5, actor_role: "RESEARCHER", kind: "research_brief", bubble_type: "thought", room: "whiteboard", mood: "thinking", title: "Not enough people for a launch", text: "AVC launch check (written by AVC, not a model): the research brief has 1 verified quote(s) from different people, and a new venture needs at least 2." },
        { event_id: "d6", seq: 6, actor_role: "BUILDER", kind: "debate_turn", bubble_type: "speech", room: "boardroom", mood: "talking", title: "Boardroom R1: Builder", text: "I can start the spec phase as soon as a second verified quote lands." },
        { event_id: "d7", seq: 7, actor_role: "GROWTH", kind: "debate_turn", bubble_type: "speech", room: "boardroom", mood: "talking", title: "Boardroom R1: Growth", text: "Let's hold launch until the second person confirms the need." },
        { event_id: "d8", seq: 8, actor_role: "QA_CRITIC", kind: "debate_turn", bubble_type: "speech", room: "boardroom", mood: "talking", title: "Boardroom R1: QA Critic", text: "No launch without two independent people and owner /resolve approval." },
        { event_id: "d9", seq: 9, actor_role: "CEO", kind: "decision", bubble_type: "speech", room: "boardroom", mood: "neutral", title: "CEO Decision: hold_and_monitor", text: "Holding for now until we have 2 verified quotes from different people." },
        { event_id: "d10", seq: 10, actor_role: "CEO", kind: "sprint_end", bubble_type: "speech", room: "boardroom", mood: "neutral", title: "Sprint Finished (completed)", text: "Dry-run: sample preview complete (1 of 2 people found; no venture started)." },
      ],
    };
  }

  window.AVCRoster = {
    DEFAULT_CORE_CAST,
    getCoreCharacter,
    getAllCoreCharacters,
    resolveCharacter,
    synthesizeSprintEvents,
    buildOfflineDemoSprint,
    isSystemNoticeEvent,
  };
})();
