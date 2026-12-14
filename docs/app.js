function fmtMoney(cents) {
  return `$${((cents || 0) / 100).toFixed(2)}`;
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

let dashboardData = null;
let sprintsList = [];
let activeSprint = null;
let officeEngine = null;
let selectedCharacterProfile = null;

async function loadDashboard() {
  try {
    const res = await fetch("./data/dashboard.json", { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    dashboardData = data;
    render(data);
    initOfficeFromData(data);
  } catch (err) {
    document.getElementById("meta-line").textContent =
      "No dashboard.json snapshot found yet. Run `avc sprint --dry-run --mock-llm` to generate one.";
    if (window.AVCRoster && officeEngine) {
      const demo = window.AVCRoster.buildOfflineDemoSprint();
      loadSprintIntoOffice(demo, []);
    }
  }
}

function ensureOfficeEngine() {
  if (officeEngine) return officeEngine;
  const canvas = document.getElementById("office-canvas");
  const labelLayer = document.getElementById("label-layer");
  const bubbleLayer = document.getElementById("bubble-layer");
  const captionEl = document.getElementById("office-caption");
  if (!canvas || !window.AVCOffice) return null;

  officeEngine = window.AVCOffice.create({
    canvas,
    labelLayer,
    bubbleLayer,
    captionEl,
    onStepChange: (idx, ev, events) => {
      syncTransportUI(idx, events);
      renderDialogueTab(events, idx);
      renderTraceTab(events, idx);
    },
    onPlayStateChange: (playing) => {
      const btn = document.getElementById("btn-play");
      if (btn) btn.textContent = playing ? "⏸ Pause" : "▶ Play";
    },
    onSelectCharacter: (profile) => {
      openCharacterCard(profile);
    },
    onSelectWhiteboard: () => {
      activateInspectorTab("plans");
    },
    onSelectGpuRack: () => {
      activateInspectorTab("trace");
    },
  });
  return officeEngine;
}

function initOfficeFromData(data) {
  const engine = ensureOfficeEngine();
  if (!engine) return;

  const recent = Array.isArray(data.recent_sprints) && data.recent_sprints.length > 0
    ? data.recent_sprints.slice().reverse()
    : (data.latest_sprint ? [data.latest_sprint] : []);

  sprintsList = recent;
  const sel = document.getElementById("sprint-select");
  if (sel) {
    sel.innerHTML = "";
    if (recent.length === 0) {
      const opt = el("option", "", "No sprints yet (try Demo)");
      opt.value = "";
      sel.appendChild(opt);
    } else {
      recent.forEach((sp, idx) => {
        const title = sp.decision && sp.decision.title ? ` — ${sp.decision.title}` : "";
        const opt = el("option", "", `${sp.sprint_id}${title}`);
        opt.value = String(idx);
        sel.appendChild(opt);
      });
    }
  }

  if (recent.length > 0) {
    loadSprintIntoOffice(recent[0], data.ventures || []);
  } else if (window.AVCRoster) {
    loadSprintIntoOffice(window.AVCRoster.buildOfflineDemoSprint(), []);
  }
}

function loadSprintIntoOffice(sprint, ventures) {
  const engine = ensureOfficeEngine();
  if (!engine || !sprint) return;
  activeSprint = sprint;
  const cfg = (dashboardData && dashboardData.company_config) || {};
  const gpuQ = (dashboardData && dashboardData.gpu_queue) || [];
  engine.loadSprint(sprint, ventures || (dashboardData ? dashboardData.ventures : []), cfg, gpuQ);
  renderPlansTab(sprint, ventures || (dashboardData ? dashboardData.ventures : []));
}

function syncTransportUI(idx, events) {
  const total = (events || []).length;
  const scrubber = document.getElementById("step-scrubber");
  const counter = document.getElementById("step-counter");
  if (scrubber) {
    scrubber.max = String(Math.max(0, total - 1));
    scrubber.value = String(Math.max(0, idx));
  }
  if (counter) {
    counter.textContent = total > 0 ? `${idx + 1}/${total}` : "0/0";
  }
}

function activateInspectorTab(tabName) {
  document.querySelectorAll(".tab-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === tabName);
  });
  document.querySelectorAll(".tab-panel").forEach((p) => {
    p.classList.toggle("active", p.id === `tab-${tabName}`);
  });
}

function renderDialogueTab(events, activeIdx) {
  const panel = document.getElementById("tab-dialogue");
  if (!panel) return;
  panel.innerHTML = "";
  if (!events || events.length === 0) {
    panel.appendChild(el("div", "meta", "No sprint events yet."));
    return;
  }

  events.forEach((ev, idx) => {
    const profile = window.AVCRoster.resolveCharacter(ev.actor_role, ev.specialist_name, null);
    const card = el("div", `feed-item${idx === activeIdx ? " active" : ""}`);
    card.style.borderLeftColor = profile.look.accent || "#38bdf8";

    const head = el("div", "feed-head");
    head.appendChild(el("span", "", `${profile.name} (${profile.title})`));
    head.appendChild(el("span", "", `#${idx + 1} · ${ev.kind}`));
    card.appendChild(head);

    card.appendChild(el("div", "", ev.text || ev.title));
    card.addEventListener("click", () => {
      if (officeEngine) {
        officeEngine.pause();
        officeEngine.seekTo(idx);
      }
    });
    panel.appendChild(card);
    if (idx === activeIdx) {
      card.scrollIntoView({ block: "nearest", behavior: "smooth" });
    }
  });
}

function renderPlansTab(sprint, ventures) {
  const panel = document.getElementById("tab-plans");
  if (!panel) return;
  panel.innerHTML = "";

  if (!sprint) {
    panel.appendChild(el("div", "meta", "Select a sprint to inspect plans & specs."));
    return;
  }

  if (sprint.decision) {
    const d = sprint.decision;
    const decBox = el("div", "item");
    decBox.appendChild(el("div", "item-head", `CEO PLAN · ${d.action.toUpperCase()}`));
    decBox.appendChild(el("strong", "", d.title || d.improve_title || d.action));
    if (d.thesis) decBox.appendChild(el("div", "meta", `Thesis: ${d.thesis}`));
    if (d.rationale) decBox.appendChild(el("div", "meta", `Rationale: ${d.rationale}`));
    panel.appendChild(decBox);
  }

  if (sprint.research_brief) {
    const resBox = el("div", "item");
    resBox.appendChild(el("div", "item-head", "RESEARCH BRIEF"));
    resBox.appendChild(el("div", "", sprint.research_brief.slice(0, 650) + (sprint.research_brief.length > 650 ? "..." : "")));
    panel.appendChild(resBox);
  }

  // Venture Phase Kanban
  const vList = ventures || [];
  if (vList.length > 0) {
    const phases = ["spec", "build_core", "build_polish", "launch_page", "published"];
    const kanban = el("div", "kanban-row");
    phases.forEach((ph) => {
      const col = el("div", "kanban-col");
      col.appendChild(el("h4", "", ph.replace("_", " ")));
      vList
        .filter((v) => (v.status === "published" ? "published" : v.phase) === ph)
        .slice(-4)
        .forEach((v) => {
          col.appendChild(el("div", "kanban-pill", v.title));
        });
      kanban.appendChild(col);
    });
    panel.appendChild(kanban);
  }

  if (Array.isArray(sprint.market_signals) && sprint.market_signals.length > 0) {
    const sigBox = el("div", "item");
    sigBox.appendChild(el("div", "item-head", `MARKET SIGNALS (${sprint.market_signals.length})`));
    sprint.market_signals.slice(0, 5).forEach((s) => {
      const row = el("div", "meta", `• [${s.source}] ${s.title}`);
      sigBox.appendChild(row);
    });
    panel.appendChild(sigBox);
  }
}

function renderTraceTab(events, activeIdx) {
  const panel = document.getElementById("tab-trace");
  if (!panel) return;
  panel.innerHTML = "";
  if (!events || events.length === 0) {
    panel.appendChild(el("div", "meta", "No execution trace recorded."));
    return;
  }

  const maxMs = Math.max(100, ...events.map((e) => e.duration_ms || 0));
  events.forEach((ev, idx) => {
    const profile = window.AVCRoster.resolveCharacter(ev.actor_role, ev.specialist_name, null);
    const card = el("div", `feed-item${idx === activeIdx ? " active" : ""}`);
    const head = el("div", "feed-head");
    head.appendChild(el("span", "", `${ev.kind} · ${profile.name}`));
    head.appendChild(el("span", "", `${ev.duration_ms || 0} ms${ev.model ? ` · ${ev.model}` : ""}`));
    card.appendChild(head);
    card.appendChild(el("div", "", ev.title));

    const barWrap = el("div", "trace-bar-wrap");
    const bar = el("div", "trace-bar");
    const pct = ev.duration_ms > 0 ? Math.max(6, Math.round((ev.duration_ms / maxMs) * 100)) : 8;
    bar.style.width = `${pct}%`;
    bar.style.background = profile.look.accent || "#38bdf8";
    barWrap.appendChild(bar);
    card.appendChild(barWrap);

    if (ev.detail && idx === activeIdx) {
      card.appendChild(el("div", "meta", ev.detail.slice(0, 320)));
    }
    card.addEventListener("click", () => {
      if (officeEngine) {
        officeEngine.pause();
        officeEngine.seekTo(idx);
      }
    });
    panel.appendChild(card);
  });
}

function openCharacterCard(profile) {
  selectedCharacterProfile = profile;
  const card = document.getElementById("character-card");
  if (!card || !profile) return;
  document.getElementById("char-name").textContent = profile.name;
  document.getElementById("char-title").textContent = `${profile.title} (${profile.gender === "M" ? "Boy" : "Girl"} Voice)`;
  document.getElementById("char-bio").textContent = profile.bio || "";

  const latestBox = document.getElementById("char-latest");
  const events = officeEngine ? officeEngine.events : [];
  const match = events.slice().reverse().find((e) => {
    if (profile.specialistKey) return e.specialist_name === profile.specialistKey;
    return e.actor_role === profile.role && !e.specialist_name;
  });
  latestBox.textContent = match ? `Latest: "${match.text || match.title}"` : "Currently at workstation.";
  card.classList.remove("hidden");
}

function setupControls() {
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => activateInspectorTab(btn.dataset.tab));
  });

  const sprintSel = document.getElementById("sprint-select");
  if (sprintSel) {
    sprintSel.addEventListener("change", () => {
      const idx = Number(sprintSel.value);
      if (!Number.isNaN(idx) && sprintsList[idx]) {
        loadSprintIntoOffice(sprintsList[idx], dashboardData ? dashboardData.ventures : []);
      }
    });
  }

  document.getElementById("btn-play")?.addEventListener("click", () => {
    const engine = ensureOfficeEngine();
    if (!engine) return;
    if (engine.playing) engine.pause();
    else engine.play();
  });
  document.getElementById("btn-prev")?.addEventListener("click", () => {
    officeEngine?.pause();
    officeEngine?.stepPrev();
  });
  document.getElementById("btn-next")?.addEventListener("click", () => {
    officeEngine?.pause();
    officeEngine?.stepNext();
  });
  document.getElementById("speed-select")?.addEventListener("change", (e) => {
    officeEngine?.setSpeed(e.target.value);
  });
  document.getElementById("step-scrubber")?.addEventListener("input", (e) => {
    officeEngine?.pause();
    officeEngine?.seekTo(Number(e.target.value));
  });

  const voiceBtn = document.getElementById("btn-voice");
  voiceBtn?.addEventListener("click", () => {
    if (!window.AVCOkamiVoice) return;
    const next = window.AVCOkamiVoice.setEnabled(!window.AVCOkamiVoice.isEnabled());
    voiceBtn.textContent = next ? "🔊 Voice ON" : "🔇 Voice OFF";
    voiceBtn.classList.toggle("active", next);
    if (next) window.AVCOkamiVoice.playSfx("click");
  });

  document.getElementById("voice-volume")?.addEventListener("input", (e) => {
    window.AVCOkamiVoice?.setVolume(e.target.value);
  });

  const ecoBtn = document.getElementById("btn-eco");
  ecoBtn?.addEventListener("click", () => {
    if (!officeEngine) return;
    const next = !officeEngine.ecoPaused;
    officeEngine.setEcoPaused(next);
    ecoBtn.textContent = next ? "⚡ Eco ON (Paused)" : "⚡ Eco";
    ecoBtn.classList.toggle("active", next);
  });

  document.getElementById("btn-demo-sprint")?.addEventListener("click", () => {
    if (window.AVCRoster) {
      const demo = window.AVCRoster.buildOfflineDemoSprint();
      loadSprintIntoOffice(demo, []);
      officeEngine?.play();
    }
  });

  document.getElementById("btn-close-char")?.addEventListener("click", () => {
    document.getElementById("character-card")?.classList.add("hidden");
  });
  document.getElementById("btn-hear-voice")?.addEventListener("click", () => {
    if (selectedCharacterProfile && window.AVCOkamiVoice) {
      window.AVCOkamiVoice.previewVoice(selectedCharacterProfile.voice, `Hi, I am ${selectedCharacterProfile.name}!`);
    }
  });
}

function render(data) {
  const modeBadge = document.getElementById("mode-badge");
  modeBadge.textContent = data.dry_run ? "DRY-RUN" : "LIVE";
  modeBadge.className = `badge ${data.dry_run ? "warn" : "ok"}`;

  const statusBadge = document.getElementById("status-badge");
  statusBadge.textContent = data.company.paused ? "PAUSED" : "ACTIVE";
  statusBadge.className = `badge ${data.company.paused ? "err" : "ok"}`;

  const t = data.treasury || {};
  document.getElementById("kpi-balance").textContent = fmtMoney(t.available_balance_cents);
  document.getElementById("kpi-earned").textContent = fmtMoney(t.total_revenue_cents);
  document.getElementById("kpi-spent").textContent = fmtMoney(t.total_expense_cents);
  document.getElementById("kpi-cu").textContent =
    `${(data.company.colab_cu_estimated_used || 0).toFixed(1)} / ${data.company.colab_cu_monthly_budget || 200}`;
  const smartCalls = data.company.smart_model_calls_today || 0;
  const fastCalls = data.company.fast_model_calls_today || 0;
  const totalCalls = data.company.llm_calls_today || 0;
  document.getElementById("kpi-llm-calls").textContent =
    `${smartCalls} / ${fastCalls} / ${totalCalls}`;

  document.getElementById("meta-line").textContent =
    `Sprints: ${data.company.sprint_count} | Last Sprint: ${data.company.last_sprint_id || "none"} | Updated: ${data.generated_at}`;

  const colabLink = document.getElementById("colab-link");
  if (data.colab_notebook_url) {
    colabLink.href = data.colab_notebook_url;
    colabLink.classList.remove("hidden");
  }

  // GPU Queue
  const gpuList = document.getElementById("gpu-queue-list");
  gpuList.innerHTML = "";
  const jobs = data.gpu_queue || [];
  if (jobs.length === 0) {
    gpuList.appendChild(el("div", "item", "No Colab GPU jobs queued."));
  } else {
    jobs.slice().reverse().slice(0, 8).forEach((j) => {
      const box = el("div", "item");
      box.appendChild(el("div", "item-head", `${j.job_id} (${j.job_type}) — ${j.status.toUpperCase()}`));
      box.appendChild(el("div", "", `Venture: ${j.venture_id} | Est CU: ${j.estimated_cu}`));
      gpuList.appendChild(box);
    });
  }

  // Company Scaling & Specialist Roster
  const cfg = data.company_config || {};
  const modelTier = cfg.model_tier || "free";
  const scalingBadge = document.getElementById("scaling-tier-badge");
  scalingBadge.textContent = modelTier.toUpperCase();
  scalingBadge.className = `badge ${modelTier === "free" ? "" : "ok"}`;
  document.getElementById("scaling-model-tier").textContent = modelTier;
  document.getElementById("scaling-max-ventures").textContent =
    cfg.max_active_ventures !== undefined && cfg.max_active_ventures !== null
      ? String(cfg.max_active_ventures)
      : "3";
  document.getElementById("scaling-gemini-prepaid").textContent = fmtMoney(cfg.gemini_prepaid_cents);
  document.getElementById("scaling-colab-prepaid").textContent = fmtMoney(cfg.colab_prepaid_cents);
  document.getElementById("scaling-runpod-credit").textContent = fmtMoney(cfg.runpod_credit_cents);

  const rosterList = document.getElementById("specialist-roster-list");
  rosterList.innerHTML = "";
  const activeSpecialists = (cfg.specialists || []).filter((s) => s && s.active !== false);
  if (activeSpecialists.length === 0) {
    rosterList.appendChild(
      el("div", "item", "No active specialist agents hired yet (running core 5-agent boardroom).")
    );
  } else {
    activeSpecialists.forEach((s) => {
      const box = el("div", "item");
      const stage = (s.specialty_stage || "general").toUpperCase();
      const persona = window.AVCRoster ? window.AVCRoster.resolveCharacter("SPECIALIST", s.name, s.specialty_stage) : null;
      const label = persona ? `${persona.name} — ${s.name}` : (s.name || "Specialist");
      box.appendChild(el("div", "item-head", `${label} [${stage}]`));
      box.appendChild(el("div", "", s.focus ? `Focus: ${s.focus}` : "Generalist specialist support"));
      box.appendChild(
        el(
          "div",
          "meta",
          `Sprints: ${s.sprints_participated || 0} · Shipped: ${s.ventures_shipped || 0} · QA Rejected: ${s.ventures_qa_rejected || 0} · Revenue: ${fmtMoney(s.revenue_cents || 0)}`
        )
      );
      rosterList.appendChild(box);
    });
  }

  // Agent Requests (Action Needed from Owner)
  const reqList = document.getElementById("human-requests-list");
  const reqBadge = document.getElementById("requests-badge");
  reqList.innerHTML = "";
  const reqs = data.human_requests || [];
  const openCount = reqs.filter((r) => r.status === "open").length;
  reqBadge.textContent = `${openCount} OPEN`;
  reqBadge.className = `badge ${openCount > 0 ? "warn" : "ok"}`;
  if (reqs.length === 0) {
    reqList.appendChild(el("div", "item", "No owner requests right now — agents are operating autonomously."));
  } else {
    reqs.slice().reverse().slice(0, 10).forEach((r) => {
      const box = el("div", "item");
      box.appendChild(
        el("div", "item-head", `${r.request_id} [${r.category.toUpperCase()}] — ${r.status.toUpperCase()}`)
      );
      box.appendChild(el("div", "", `${r.title}: ${r.why_needed}`));
      box.appendChild(el("div", "meta", `Steps: ${r.instructions}`));
      // a same-problem match: show each person's own words and post, so the owner can judge them here. Only the
      // demand gate creates these requests (verified sentences, fetched URLs); model-written requests never get links
      const gateMatch = String(r.dedupe_key || "").startsWith("same_problem_match:");
      const sentences = gateMatch && r.metadata && Array.isArray(r.metadata.sentences) ? r.metadata.sentences : [];
      sentences.slice(0, 5).forEach((s) => {
        const row = el("div", "meta", `"${String((s && s.quote) || "").slice(0, 300)}" `);
        const sourceUrl = String((s && s.url) || "");
        if (/^https:\/\//.test(sourceUrl)) {
          const link = el("a", "", "open post");
          link.href = sourceUrl;
          link.target = "_blank";
          link.rel = "noopener noreferrer";
          row.appendChild(link);
        }
        box.appendChild(row);
      });
      if (r.required_secrets && r.required_secrets.length > 0) {
        box.appendChild(el("div", "meta", `Secrets: ${r.required_secrets.join(", ")}`));
      }
      if (r.status === "open") {
        box.appendChild(
          el("div", "meta", `Telegram: /resolve ${r.request_id} [note]  |  /decline ${r.request_id} [reason]`)
        );
      } else if (r.human_reply) {
        box.appendChild(el("div", "meta", `Owner reply: ${r.human_reply}`));
      }
      reqList.appendChild(box);
    });
  }

  // Ventures
  const vBody = document.getElementById("ventures-body");
  vBody.innerHTML = "";
  (data.ventures || []).slice().reverse().forEach((v) => {
    const tr = document.createElement("tr");
    tr.appendChild(el("td", "", v.title));
    tr.appendChild(el("td", "", v.venture_type));
    tr.appendChild(el("td", "", v.phase || "-"));
    tr.appendChild(el("td", "", v.status));
    tr.appendChild(el("td", "", v.qa_score !== null && v.qa_score !== undefined ? `${v.qa_score}/100` : "-"));
    tr.appendChild(el("td", "", fmtMoney(v.price_cents)));
    tr.appendChild(el("td", "", fmtMoney(v.revenue_cents)));
    const linkTd = document.createElement("td");
    const links = [];
    if (v.demo_url) {
      const demoA = el("a", "", "Live Demo");
      demoA.href = v.demo_url;
      demoA.target = "_blank";
      demoA.rel = "noopener noreferrer";
      links.push(demoA);
    }
    if (v.published_url) {
      const storeA = el("a", "", v.dry_run ? "Dry-Run Storefront" : "Storefront");
      storeA.href = v.published_url;
      storeA.target = "_blank";
      storeA.rel = "noopener noreferrer";
      links.push(storeA);
    }
    const checkoutUrl = v.metadata && v.metadata.checkout_url;
    if (checkoutUrl && checkoutUrl !== v.published_url) {
      const chkA = el("a", "", "Checkout");
      chkA.href = checkoutUrl;
      chkA.target = "_blank";
      chkA.rel = "noopener noreferrer";
      links.push(chkA);
    }
    if (links.length === 0) {
      linkTd.textContent = "-";
    } else {
      links.forEach((a, idx) => {
        if (idx > 0) linkTd.appendChild(document.createTextNode(" · "));
        linkTd.appendChild(a);
      });
    }
    tr.appendChild(linkTd);
    vBody.appendChild(tr);
  });

  // Playbook & Lessons Learned
  const playbook = data.playbook || {};
  const patternsEl = document.getElementById("playbook-patterns");
  const lessonsEl = document.getElementById("playbook-lessons");
  patternsEl.innerHTML = "";
  lessonsEl.innerHTML = "";

  const playbookSections = [
    { title: "Winning Patterns", items: playbook.winning_patterns || [] },
    { title: "Saturated Niches", items: playbook.saturated_niches || [] },
    { title: "Rejected Patterns", items: playbook.rejected_patterns || [] },
  ];
  playbookSections.forEach((sec) => {
    const box = el("div", "item");
    box.appendChild(el("div", "item-head", sec.title));
    if (sec.items.length === 0) {
      box.appendChild(el("div", "meta", "None recorded yet."));
    } else {
      const ul = document.createElement("ul");
      ul.className = "playbook-list";
      sec.items.forEach((val) => {
        const text = typeof val === "string" ? val : JSON.stringify(val);
        ul.appendChild(el("li", "", text));
      });
      box.appendChild(ul);
    }
    patternsEl.appendChild(box);
  });

  const lessons = playbook.lessons || [];
  if (lessons.length === 0) {
    lessonsEl.appendChild(el("div", "item", "No lessons learned recorded yet."));
  } else {
    lessons.slice().reverse().slice(0, 10).forEach((lesson) => {
      const box = el("div", "item");
      if (typeof lesson === "string") {
        box.appendChild(el("div", "", lesson));
      } else {
        const headParts = [lesson.category || lesson.role || "LESSON", lesson.created_at || lesson.sprint_id || ""].filter(Boolean);
        box.appendChild(el("div", "item-head", headParts.join(" | ")));
        box.appendChild(el("div", "", lesson.summary || lesson.lesson || lesson.text || JSON.stringify(lesson)));
      }
      lessonsEl.appendChild(box);
    });
  }

  // Boardroom
  const summaryEl = document.getElementById("boardroom-summary");
  const msgList = document.getElementById("boardroom-messages");
  msgList.innerHTML = "";
  const sprint = data.latest_sprint;
  if (!sprint) {
    summaryEl.textContent = "No boardroom transcript recorded yet.";
  } else {
    summaryEl.textContent = `[${sprint.sprint_id}] ${sprint.outcome_summary}`;
    (sprint.messages || []).forEach((m) => {
      const box = el("div", "item");
      const persona = window.AVCRoster ? window.AVCRoster.resolveCharacter(m.role, m.specialist_name, null) : null;
      const who = persona ? `${persona.name} (${m.specialist_name ? `${m.specialist_name} / ${m.role}` : m.role})` : (m.specialist_name ? `${m.specialist_name} (${m.role})` : m.role);
      box.appendChild(el("div", "item-head", `${who} — Round ${m.round_number}`));
      box.appendChild(el("div", "", m.proposal_or_critique));
      msgList.appendChild(box);
    });
  }

  // Ledger
  const ledgerList = document.getElementById("ledger-list");
  ledgerList.innerHTML = "";
  const entries = data.recent_ledger || [];
  if (entries.length === 0) {
    ledgerList.appendChild(el("div", "item", "No ledger transactions yet ($0.00 starting budget)."));
  } else {
    entries.slice().reverse().forEach((e) => {
      const box = el("div", "item");
      const sign = e.entry_type === "revenue" ? "+" : "-";
      box.appendChild(el("div", "item-head", `${e.entry_type.toUpperCase()} | ${e.vendor} | ${e.created_at}`));
      box.appendChild(el("div", "", `${sign}${fmtMoney(e.amount_cents)} — ${e.description}`));
      ledgerList.appendChild(box);
    });
  }
}

function startNextSprintTimer() {
  const timerEl = document.getElementById("next-sprint-timer");
  if (!timerEl) return;

  let lastPollAt = 0;

  async function pollForNewSprint() {
    try {
      const res = await fetch("./data/dashboard.json", { cache: "no-store" });
      if (!res.ok) return;
      const fresh = await res.json();
      const prevId = dashboardData && dashboardData.company ? dashboardData.company.last_sprint_id : null;
      const nextId = fresh && fresh.company ? fresh.company.last_sprint_id : null;
      if (nextId && nextId !== prevId) {
        dashboardData = fresh;
        render(fresh);
        initOfficeFromData(fresh);
      }
    } catch (err) {
      // Ignore transient fetch errors while polling
    }
  }

  // Practice runs: Windows task "AVC watch sprint" every 3 hours (00:00, 03:00 ... 21:00) on the PC's clock.
  // The hourly GitHub schedule is gone (2026-12-14); a sprint may take up to 45 minutes.
  const SLOT_HOURS = 3;
  const SLOT_TIME_ZONE = "Europe/Helsinki";
  const RUN_WINDOW_MIN = 45;
  const pcHourFormat = new Intl.DateTimeFormat("en-GB", { timeZone: SLOT_TIME_ZONE, hour: "numeric", hourCycle: "h23" });

  function sprintSlots(now) {
    // the zone is a whole number of hours from UTC, so its minutes are UTC minutes
    const pcHour = Number(pcHourFormat.format(now));
    const intoSlotMs =
      ((pcHour % SLOT_HOURS) * 3600 + now.getUTCMinutes() * 60 + now.getUTCSeconds()) * 1000 + now.getUTCMilliseconds();
    const lastSlotMs = now.getTime() - intoSlotMs;
    return { lastSlotMs, nextSlotMs: lastSlotMs + SLOT_HOURS * 3600 * 1000 };
  }

  function updateTimer(force) {
    if (document.hidden && !force) return;
    if (dashboardData && dashboardData.company && dashboardData.company.paused) {
      timerEl.textContent = "⏱ PAUSED";
      timerEl.className = "badge warn";
      return;
    }

    const now = new Date();
    const { lastSlotMs, nextSlotMs } = sprintSlots(now);
    const lastSprintMs =
      dashboardData && dashboardData.company && dashboardData.company.last_sprint_at
        ? Date.parse(dashboardData.company.last_sprint_at)
        : 0;

    const minsSinceSlot = (now.getTime() - lastSlotMs) / 60000;
    const dueForCurrentSlot =
      minsSinceSlot >= 0 && minsSinceSlot < RUN_WINDOW_MIN && (!lastSprintMs || lastSprintMs < lastSlotMs);

    if (dueForCurrentSlot) {
      timerEl.textContent = "⏱ Sprint Due / Running...";
      timerEl.className = "badge live";
      if (Date.now() - lastPollAt >= 30000) {
        lastPollAt = Date.now();
        pollForNewSprint();
      }
      return;
    }

    const remainingSec = Math.max(0, Math.floor((nextSlotMs - now.getTime()) / 1000));
    const hh = Math.floor(remainingSec / 3600);
    const mm = String(Math.floor((remainingSec % 3600) / 60)).padStart(2, "0");
    const ss = String(remainingSec % 60).padStart(2, "0");
    timerEl.textContent = `⏱ Next Sprint: ${hh}:${mm}:${ss}`;
    timerEl.className = "badge";
  }

  updateTimer(true);
  setInterval(() => updateTimer(false), 1000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) updateTimer(true);
  });
}

setupControls();
loadDashboard();
startNextSprintTimer();
