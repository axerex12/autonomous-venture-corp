function fmtMoney(cents) {
  return `$${((Number(cents) || 0) / 100).toFixed(2)}`;
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function clear(node) {
  if (node) node.replaceChildren();
}

function setText(id, text) {
  const node = document.getElementById(id);
  if (node) node.textContent = text;
}

function safeHttpsUrl(raw) {
  const trimmed = String(raw || "").trim();
  return /^https:\/\//i.test(trimmed) ? trimmed : null;
}

function externalLink(label, rawUrl, className) {
  const url = safeHttpsUrl(rawUrl);
  if (!url) return null;
  const a = el("a", className || "", label);
  a.href = url;
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  return a;
}

function formatDateShort(iso) {
  if (!iso) return "-";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  return d.toISOString().replace("T", " ").slice(0, 16) + " UTC";
}

function isDryRunSkipped(sprint) {
  if (!sprint || typeof sprint.outcome_summary !== "string") return false;
  return /^Dry-run:/i.test(sprint.outcome_summary.trim());
}

const ACTION_LABELS = {
  launch_venture: "Launch new venture",
  advance_venture: "Advance venture",
  iterate_venture: "Iterate venture",
  resume_gpu_venture: "Resume GPU venture",
  run_growth_experiment: "Run CRO growth experiment",
  update_company_config: "Update company config",
  self_improve: "Self-improve codebase",
  request_deep_think: "Request deep-think analysis",
  request_human_help: "Ask owner for help",
  hold_and_monitor: "Hold and monitor",
  reinvest_treasury: "Reinvest treasury",
  kill_venture: "Retire venture",
  retire_venture: "Retire venture",
  hire_specialist: "Hire specialist",
  fire_specialist: "Fire specialist",
};

function humanizeAction(action) {
  if (!action) return "No decision";
  return ACTION_LABELS[action] || String(action).replace(/_/g, " ");
}

const SOURCE_LABELS = {
  pain_search: "Ask HN",
  pain_hn_threads: "HN threads",
  pain_github: "GitHub issues",
  pain_reddit: "Reddit",
  pain_stackexchange: "Stack Exchange",
  pain_lobsters: "Lobsters",
  pain_discourse: "Discourse forums",
  hacker_news: "HN front page",
  github_trending: "GitHub trending",
  product_hunt: "Product Hunt",
  google_trends: "Google Trends",
  second_person_search: "Second-person search",
};

function humanizeSourceName(key) {
  return SOURCE_LABELS[key] || String(key).replace(/_/g, " ");
}

function extractPeopleProgress(sprint, humanRequests) {
  if (!sprint || typeof sprint !== "object") {
    return { found: null, needed: 2, label: "Not recorded in this sprint", unavailable: false };
  }
  const events = Array.isArray(sprint.events) ? sprint.events : [];
  for (let i = events.length - 1; i >= 0; i -= 1) {
    const ev = events[i];
    if (!ev) continue;
    const text = String(ev.text || "");
    const m = text.match(/has\s+(\d+)\s+verified\s+quote/i);
    if (m) {
      const n = Number(m[1]);
      return { found: n, needed: 2, label: `${n} of 2 people found`, unavailable: false };
    }
    if (/demand research is unavailable/i.test(text)) {
      return { found: 0, needed: 2, label: "Demand research unavailable", unavailable: true };
    }
  }
  if (sprint.decision && sprint.decision.action === "launch_venture") {
    return { found: 2, needed: 2, label: "2 of 2 people found", unavailable: false };
  }
  const hasMatchReq = (Array.isArray(humanRequests) ? humanRequests : []).some(
    (r) => r && String(r.dedupe_key || "").startsWith("same_problem_match:")
  );
  if (hasMatchReq) {
    return { found: 2, needed: 2, label: "2 of 2 people found", unavailable: false };
  }
  return { found: null, needed: 2, label: "Not recorded in this sprint", unavailable: false };
}

function firstCleanSentence(text, maxLen) {
  const clean = String(text || "")
    .replace(/```[\s\S]*?```/g, " ")
    .replace(/[#*`>]/g, "")
    .replace(/\s+/g, " ")
    .trim();
  if (!clean) return "";
  return clean.length > maxLen ? `${clean.slice(0, maxLen - 1)}…` : clean;
}

let dashboardData = null;
let sprintsList = [];
let activeSprint = null;
let officeEngine = null;
let selectedCharacterProfile = null;
let activeChapters = [];
let refreshSprintTimer = null;

const SVG_NS = "http://www.w3.org/2000/svg";

function setButtonIcon(btn, iconName, labelText) {
  clear(btn);
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("class", "icon");
  svg.setAttribute("viewBox", "0 0 16 16");
  svg.setAttribute("aria-hidden", "true");
  if (iconName === "play") {
    svg.setAttribute("fill", "currentColor");
    const p = document.createElementNS(SVG_NS, "path");
    p.setAttribute("d", "M4.5 3.2l8 4.8-8 4.8V3.2z");
    svg.appendChild(p);
  } else if (iconName === "pause") {
    svg.setAttribute("fill", "currentColor");
    const r1 = document.createElementNS(SVG_NS, "rect");
    r1.setAttribute("x", "4");
    r1.setAttribute("y", "3");
    r1.setAttribute("width", "3");
    r1.setAttribute("height", "10");
    const r2 = document.createElementNS(SVG_NS, "rect");
    r2.setAttribute("x", "9");
    r2.setAttribute("y", "3");
    r2.setAttribute("width", "3");
    r2.setAttribute("height", "10");
    svg.appendChild(r1);
    svg.appendChild(r2);
  } else if (iconName === "voice-on") {
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "1.5");
    const p1 = document.createElementNS(SVG_NS, "path");
    p1.setAttribute("d", "M2.5 6.2h2.8l3.5-3v9.6l-3.5-3H2.5V6.2z");
    const p2 = document.createElementNS(SVG_NS, "path");
    p2.setAttribute("d", "M11.2 5.2a3.5 3.5 0 010 5.6M13 3.6a5.8 5.8 0 010 8.8");
    svg.appendChild(p1);
    svg.appendChild(p2);
  } else if (iconName === "voice-off") {
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "1.5");
    const p1 = document.createElementNS(SVG_NS, "path");
    p1.setAttribute("d", "M2.5 6.2h2.8l3.5-3v9.6l-3.5-3H2.5V6.2z");
    const p2 = document.createElementNS(SVG_NS, "path");
    p2.setAttribute("d", "M11.5 5.5l3 5m0-5l-3 5");
    svg.appendChild(p1);
    svg.appendChild(p2);
  }
  btn.appendChild(svg);
  btn.appendChild(el("span", "", labelText));
}

async function loadDashboard() {
  try {
    const res = await fetch("./data/dashboard.json", { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    dashboardData = data && typeof data === "object" ? data : {};
    render(dashboardData);
    initOfficeFromData(dashboardData);
    if (refreshSprintTimer) refreshSprintTimer();
  } catch (err) {
    dashboardData = {};
    render({});
    initOfficeFromData({});
    const metaEl = document.getElementById("meta-line");
    if (metaEl) {
      metaEl.textContent = "Could not load ./data/dashboard.json. Showing empty-state placeholders and sample preview.";
    }
  }
}

function ensureOfficeEngine() {
  if (officeEngine) return officeEngine;
  const canvas = document.getElementById("office-canvas");
  const labelLayer = document.getElementById("label-layer");
  const bubbleLayer = document.getElementById("bubble-layer");
  const captionEl = document.getElementById("office-caption");
  const paEl = document.getElementById("office-pa");
  if (!canvas || !window.AVCOffice) return null;

  officeEngine = window.AVCOffice.create({
    canvas,
    labelLayer,
    bubbleLayer,
    captionEl,
    paEl,
    onSprintLoaded: (events, chapters) => {
      activeChapters = chapters || [];
      renderChapterBar(activeChapters, 0);
    },
    onStepChange: (idx, ev, events, chapters) => {
      activeChapters = chapters || activeChapters;
      syncTransportUI(idx, events);
      renderChapterBar(activeChapters, idx);
      renderDialogueTab(events, idx);
      renderTraceTab(events, idx);
    },
    onPlayStateChange: (playing) => {
      const btn = document.getElementById("btn-play");
      if (btn) setButtonIcon(btn, playing ? "pause" : "play", playing ? "Pause" : "Play");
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
  const demoBtn = document.getElementById("btn-demo-sprint");

  if (sel) {
    clear(sel);
    if (recent.length === 0) {
      const opt = el("option", "", "No sprints recorded yet");
      opt.value = "";
      sel.appendChild(opt);
    } else {
      recent.forEach((sp, idx) => {
        if (!sp) return;
        const dTitle = sp.decision && (sp.decision.title || sp.decision.improve_title || humanizeAction(sp.decision.action));
        const suffix = dTitle ? ` — ${dTitle}` : (sp.status ? ` — ${sp.status}` : "");
        const opt = el("option", "", `${sp.sprint_id || "sprint"}${suffix}`);
        opt.value = String(idx);
        sel.appendChild(opt);
      });
    }
  }

  if (recent.length > 0) {
    if (demoBtn) demoBtn.classList.add("hidden");
    selectSprint(recent[0]);
  } else {
    if (demoBtn) demoBtn.classList.remove("hidden");
    if (window.AVCRoster) {
      selectSprint(window.AVCRoster.buildOfflineDemoSprint());
    } else {
      renderSprintPlainWords(null);
    }
  }
}

function selectSprint(sprint) {
  activeSprint = sprint;
  const engine = ensureOfficeEngine();
  const ventures = (dashboardData && dashboardData.ventures) || [];
  const cfg = (dashboardData && dashboardData.company_config) || {};
  const gpuQ = (dashboardData && dashboardData.gpu_queue) || [];
  const isDryRun = dashboardData && dashboardData.dry_run !== undefined ? Boolean(dashboardData.dry_run) : true;

  if (engine && sprint) {
    engine.loadSprint(sprint, ventures, cfg, gpuQ, isDryRun);
  }
  renderPlansTab(sprint, ventures);
  renderSprintPlainWords(sprint);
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

function renderChapterBar(chapters, activeIdx) {
  const bar = document.getElementById("chapter-bar");
  if (!bar) return;
  clear(bar);
  if (!chapters || chapters.length === 0) return;

  chapters.forEach((ch) => {
    const isActive = activeIdx >= ch.firstIndex && activeIdx <= ch.lastIndex;
    const btn = el("button", `chapter-btn${isActive ? " active" : ""}`, ch.label);
    btn.type = "button";
    btn.addEventListener("click", () => {
      if (officeEngine) {
        officeEngine.pause();
        officeEngine.seekTo(ch.firstIndex);
      }
    });
    bar.appendChild(btn);
  });
}

function activateInspectorTab(tabName) {
  document.querySelectorAll(".tab-btn").forEach((b) => {
    const active = b.dataset.tab === tabName;
    b.classList.toggle("active", active);
    b.setAttribute("aria-selected", active ? "true" : "false");
  });
  document.querySelectorAll(".tab-panel").forEach((p) => {
    p.classList.toggle("active", p.id === `tab-${tabName}`);
  });
}

function renderDialogueTab(events, activeIdx) {
  const panel = document.getElementById("tab-dialogue");
  if (!panel) return;
  clear(panel);
  if (!events || events.length === 0) {
    panel.appendChild(el("div", "empty-note", "No sprint events yet."));
    return;
  }

  const activeEv = events[activeIdx];
  if (activeEv) {
    const isSys = window.AVCRoster && window.AVCRoster.isSystemNoticeEvent(activeEv);
    const fullBox = el("div", "active-event-full");
    const who = isSys
      ? "AVC System Check"
      : (() => {
          const p = window.AVCRoster.resolveCharacter(activeEv.actor_role, activeEv.specialist_name, null);
          return `${p.name} (${p.title})`;
        })();
    fullBox.appendChild(el("div", "feed-head", `${who} — ${activeEv.title || activeEv.kind}`));
    fullBox.appendChild(el("div", "", activeEv.text || activeEv.detail || activeEv.title || ""));
    panel.appendChild(fullBox);
  }

  events.forEach((ev, idx) => {
    const isSys = window.AVCRoster && window.AVCRoster.isSystemNoticeEvent(ev);
    const profile = window.AVCRoster.resolveCharacter(ev.actor_role, ev.specialist_name, null);
    const card = el(
      "div",
      `feed-item${idx === activeIdx ? " active" : ""}${isSys ? " system-notice" : ""}`
    );
    if (!isSys) {
      card.style.borderLeftColor = profile.look.accent || "#355c7d";
    }

    const head = el("div", "feed-head");
    head.appendChild(el("span", "", isSys ? "AVC system check" : `${profile.name} (${profile.title})`));
    head.appendChild(el("span", "", `#${idx + 1} · ${ev.kind || "event"}`));
    card.appendChild(head);

    card.appendChild(el("div", "", firstCleanSentence(ev.text || ev.title || "", 150)));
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
  clear(panel);

  if (!sprint) {
    panel.appendChild(el("div", "empty-note", "Select a sprint to inspect its brief and decision."));
    return;
  }

  if (sprint.decision) {
    const d = sprint.decision;
    const decBox = el("div", "item");
    decBox.appendChild(el("div", "item-head", `CEO Choice — ${humanizeAction(d.action)}`));
    decBox.appendChild(el("strong", "", d.title || d.improve_title || humanizeAction(d.action)));
    if (d.thesis) decBox.appendChild(el("div", "meta", `Thesis: ${d.thesis}`));
    if (d.rationale) decBox.appendChild(el("div", "meta", `Why: ${d.rationale}`));
    panel.appendChild(decBox);
  } else {
    panel.appendChild(el("div", "empty-note", "No CEO decision was reached in this sprint."));
  }

  if (sprint.research_brief) {
    const resBox = el("div", "item");
    resBox.appendChild(el("div", "item-head", "Research Brief"));
    resBox.appendChild(el("div", "", firstCleanSentence(sprint.research_brief, 550)));
    panel.appendChild(resBox);
  }

  if (Array.isArray(sprint.market_signals) && sprint.market_signals.length > 0) {
    const sigBox = el("div", "item");
    sigBox.appendChild(el("div", "item-head", `Fetched Signals (${sprint.market_signals.length})`));
    sprint.market_signals.slice(0, 6).forEach((s) => {
      if (!s) return;
      sigBox.appendChild(el("div", "meta", `[${humanizeSourceName(s.source || "web")}] ${s.title || ""}`));
    });
    panel.appendChild(sigBox);
  }

  const vList = Array.isArray(ventures) ? ventures : [];
  if (vList.length > 0) {
    const vBox = el("div", "item");
    vBox.appendChild(el("div", "item-head", `Active Portfolio (${vList.length})`));
    vList.slice(-4).forEach((v) => {
      vBox.appendChild(el("div", "meta", `${v.title || "Venture"} — ${v.phase || "spec"} (${v.status || "active"})`));
    });
    panel.appendChild(vBox);
  }
}

function renderTraceTab(events, activeIdx) {
  const panel = document.getElementById("tab-trace");
  if (!panel) return;
  clear(panel);
  if (!events || events.length === 0) {
    panel.appendChild(el("div", "empty-note", "No timing trace recorded."));
    return;
  }

  const maxMs = Math.max(100, ...events.map((e) => Number(e.duration_ms || 0)));
  events.forEach((ev, idx) => {
    const isSys = window.AVCRoster && window.AVCRoster.isSystemNoticeEvent(ev);
    const profile = window.AVCRoster.resolveCharacter(ev.actor_role, ev.specialist_name, null);
    const card = el("div", `feed-item${idx === activeIdx ? " active" : ""}`);
    const head = el("div", "feed-head");
    head.appendChild(el("span", "", `${ev.kind || "step"} · ${isSys ? "AVC system" : profile.name}`));
    head.appendChild(el("span", "", `${ev.duration_ms || 0} ms${ev.model ? ` · ${ev.model}` : ""}`));
    card.appendChild(head);
    card.appendChild(el("div", "", ev.title || ev.kind || ""));

    const barWrap = el("div", "trace-bar-wrap");
    const bar = el("div", "trace-bar");
    const pct = ev.duration_ms > 0 ? Math.max(6, Math.round((ev.duration_ms / maxMs) * 100)) : 8;
    bar.style.width = `${pct}%`;
    bar.style.background = isSys ? "#8a5f1a" : (profile.look.accent || "#355c7d");
    barWrap.appendChild(bar);
    card.appendChild(barWrap);

    if (ev.detail && idx === activeIdx) {
      card.appendChild(el("div", "meta", firstCleanSentence(ev.detail, 280)));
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

function renderSprintPlainWords(sprint) {
  const subtitle = document.getElementById("sprint-plain-subtitle");
  const badge = document.getElementById("sprint-plain-badge");
  const peopleDots = document.getElementById("people-dots");
  const peopleLabel = document.getElementById("people-count-label");
  const resSummary = document.getElementById("plain-research-summary");
  const resDetails = document.getElementById("plain-research-details");
  const resFull = document.getElementById("plain-research-full");
  const decHead = document.getElementById("plain-decision-head");
  const decRationale = document.getElementById("plain-decision-rationale");
  const outStatus = document.getElementById("plain-outcome-status");
  const outSummary = document.getElementById("plain-outcome-summary");
  const dryRunActionsEl = document.getElementById("plain-dry-run-actions");
  const wentModels = document.getElementById("went-models");
  const wentFailures = document.getElementById("went-failures");
  const wentSources = document.getElementById("went-sources");
  const wentSkipped = document.getElementById("went-skipped");
  const debateSummary = document.getElementById("plain-debate-summary");
  const msgList = document.getElementById("boardroom-messages");

  if (!sprint) {
    if (subtitle) subtitle.textContent = "No sprint selected.";
    if (badge) {
      badge.textContent = "None";
      badge.className = "badge";
    }
    if (peopleLabel) peopleLabel.textContent = "Not recorded";
    if (resSummary) resSummary.textContent = "No research brief recorded.";
    if (resDetails) resDetails.classList.add("hidden");
    if (decHead) decHead.textContent = "No decision recorded.";
    if (decRationale) decRationale.textContent = "";
    if (outStatus) clear(outStatus);
    if (outSummary) outSummary.textContent = "No outcome recorded.";
    if (dryRunActionsEl) dryRunActionsEl.textContent = "";
    if (wentModels) wentModels.textContent = "None recorded";
    if (wentFailures) wentFailures.textContent = "None";
    if (wentSources) wentSources.textContent = "Not recorded";
    if (wentSkipped) wentSkipped.textContent = "None";
    if (debateSummary) debateSummary.textContent = "Boardroom debate turns (0)";
    if (msgList) clear(msgList);
    return;
  }

  const skippedDryRun = isDryRunSkipped(sprint);
  const statusText = skippedDryRun ? "Skipped (practice run)" : (sprint.status || "unknown");
  if (subtitle) {
    subtitle.textContent = `${sprint.sprint_id || "Sprint"} · Started ${formatDateShort(sprint.started_at)}`;
  }
  if (badge) {
    badge.textContent = statusText;
    badge.className = `badge ${
      skippedDryRun
        ? "warn"
        : sprint.status === "completed"
        ? "ok"
        : sprint.status === "local_llm_error" || sprint.status === "error"
        ? "err"
        : "warn"
    }`;
  }

  // People progress counter
  const reqs = (dashboardData && dashboardData.human_requests) || [];
  const people = extractPeopleProgress(sprint, reqs);
  if (peopleDots) {
    clear(peopleDots);
    for (let i = 0; i < 2; i += 1) {
      const filled = typeof people.found === "number" && i < people.found;
      peopleDots.appendChild(el("span", `people-dot${filled ? " filled" : ""}`));
    }
  }
  if (peopleLabel) {
    peopleLabel.textContent = people.label;
  }

  // What research found
  if (sprint.research_brief) {
    if (resSummary) resSummary.textContent = firstCleanSentence(sprint.research_brief, 280);
    if (resFull) resFull.textContent = sprint.research_brief;
    if (resDetails) resDetails.classList.remove("hidden");
  } else {
    if (resSummary) resSummary.textContent = "No research brief recorded for this sprint.";
    if (resDetails) resDetails.classList.add("hidden");
  }

  // CEO's choice and why
  if (sprint.decision && typeof sprint.decision === "object") {
    const d = sprint.decision;
    const actionName = humanizeAction(d.action);
    const titlePart = d.title || d.improve_title ? `: ${d.title || d.improve_title}` : "";
    if (decHead) decHead.textContent = `${actionName}${titlePart}`;
    if (decRationale) decRationale.textContent = d.rationale || d.thesis || "No rationale recorded.";
  } else {
    if (decHead) decHead.textContent = "No decision reached";
    if (decRationale) {
      decRationale.textContent =
        sprint.status === "local_llm_error"
          ? "The sprint stopped early because the local model returned an error."
          : "No CEO decision was recorded for this sprint.";
    }
  }

  // What happened
  if (outStatus) {
    clear(outStatus);
    if (skippedDryRun) {
      outStatus.appendChild(el("span", "badge warn", "Skipped (practice run)"));
    } else if (sprint.status === "completed") {
      outStatus.appendChild(el("span", "badge ok", "Completed"));
    } else {
      outStatus.appendChild(el("span", "badge err", sprint.status || "Stopped"));
    }
  }
  if (outSummary) {
    outSummary.textContent = sprint.outcome_summary || "No outcome summary recorded.";
  }
  const dryActions = Array.isArray(sprint.dry_run_actions) ? sprint.dry_run_actions : [];
  if (dryRunActionsEl) {
    dryRunActionsEl.textContent =
      dryActions.length > 0 ? `Practice-run note: ${dryActions.join(" · ")}` : "";
  }

  // "How this sprint went" strip
  if (wentModels) {
    const usage = sprint.model_usage && typeof sprint.model_usage === "object"
      ? Object.entries(sprint.model_usage).map(([m, c]) => `${m} (${c})`).join(", ")
      : "";
    const calls = sprint.llm_calls_used !== undefined ? `${sprint.llm_calls_used} calls` : "";
    wentModels.textContent = [calls, usage].filter(Boolean).join(" · ") || "None recorded";
  }

  if (wentFailures) {
    const fails = Array.isArray(sprint.provider_failures) ? sprint.provider_failures : [];
    if (fails.length === 0) {
      wentFailures.textContent = "None";
    } else {
      wentFailures.textContent = fails
        .map((f) => `${f.provider || "model"}:${f.model || ""} (${f.error_type || "error"})`)
        .join("; ");
    }
  }

  if (wentSources) {
    const srcObj = sprint.research_sources && typeof sprint.research_sources === "object"
      ? sprint.research_sources
      : null;
    if (!srcObj || Object.keys(srcObj).length === 0) {
      wentSources.textContent = "Not recorded";
    } else {
      const entries = Object.entries(srcObj);
      const okCount = entries.filter(([, v]) => v === "ok").length;
      const issues = entries
        .filter(([, v]) => v !== "ok")
        .map(([k, v]) => `${humanizeSourceName(k)}: ${String(v).split("\n")[0].slice(0, 48)}`);
      const summary = `${okCount}/${entries.length} sources ok`;
      wentSources.textContent = issues.length > 0 ? `${summary} (${issues.join("; ")})` : summary;
    }
  }

  if (wentSkipped) {
    if (dryActions.length > 0) {
      wentSkipped.textContent = dryActions.join("; ");
    } else if (skippedDryRun) {
      wentSkipped.textContent = sprint.outcome_summary;
    } else {
      wentSkipped.textContent = "None";
    }
  }

  // Debate turns (collapsible)
  const msgs = Array.isArray(sprint.messages) ? sprint.messages : [];
  if (debateSummary) {
    debateSummary.textContent = `Boardroom debate turns (${msgs.length})`;
  }
  if (msgList) {
    clear(msgList);
    if (msgs.length === 0) {
      msgList.appendChild(el("div", "empty-note", "No debate turns recorded in this sprint."));
    } else {
      msgs.forEach((m) => {
        if (!m) return;
        const box = el("div", "item");
        const persona = window.AVCRoster
          ? window.AVCRoster.resolveCharacter(m.role, m.specialist_name, null)
          : null;
        const who = persona
          ? `${persona.name} (${m.specialist_name || persona.title})`
          : (m.specialist_name || m.role || "Member");
        box.appendChild(el("div", "item-head", `${who} — Round ${m.round_number || 1}`));
        box.appendChild(el("div", "", m.proposal_or_critique || m.summary || ""));
        msgList.appendChild(box);
      });
    }
  }
}

function openCharacterCard(profile) {
  selectedCharacterProfile = profile;
  const card = document.getElementById("character-card");
  if (!card || !profile) return;
  document.getElementById("char-name").textContent = profile.name;
  document.getElementById("char-title").textContent = profile.title;
  document.getElementById("char-bio").textContent = profile.bio || "";

  const latestBox = document.getElementById("char-latest");
  const events = officeEngine ? officeEngine.events : [];
  const match = events.slice().reverse().find((e) => {
    if (window.AVCRoster && window.AVCRoster.isSystemNoticeEvent(e)) return false;
    if (profile.specialistKey) return e.specialist_name === profile.specialistKey;
    return e.actor_role === profile.role && !e.specialist_name;
  });
  latestBox.textContent = match
    ? `Latest in this sprint: "${firstCleanSentence(match.text || match.title, 200)}"`
    : "At workstation.";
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
        selectSprint(sprintsList[idx]);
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
    setButtonIcon(voiceBtn, next ? "voice-on" : "voice-off", next ? "Voice on" : "Voice off");
    voiceBtn.classList.toggle("active", next);
    voiceBtn.setAttribute("aria-pressed", next ? "true" : "false");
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
    ecoBtn.textContent = next ? "Resume animation" : "Pause animation";
    ecoBtn.classList.toggle("active", next);
    ecoBtn.setAttribute("aria-pressed", next ? "true" : "false");
  });

  document.getElementById("btn-demo-sprint")?.addEventListener("click", () => {
    if (window.AVCRoster) {
      selectSprint(window.AVCRoster.buildOfflineDemoSprint());
      officeEngine?.play();
    }
  });

  document.getElementById("btn-close-char")?.addEventListener("click", () => {
    document.getElementById("character-card")?.classList.add("hidden");
  });
  document.getElementById("btn-hear-voice")?.addEventListener("click", () => {
    if (selectedCharacterProfile && window.AVCOkamiVoice) {
      window.AVCOkamiVoice.previewVoice(selectedCharacterProfile.voice, `Hi, I am ${selectedCharacterProfile.name}.`);
    }
  });
}

function renderRequestCard(r) {
  const box = el("div", "item");
  const cat = String(r.category || "request").toUpperCase();
  const st = String(r.status || "open").toUpperCase();
  box.appendChild(el("div", "item-head", `${r.request_id || "request"} · ${cat} · ${st}`));
  box.appendChild(el("strong", "", r.title || "Untitled request"));
  if (r.why_needed) {
    box.appendChild(el("div", "meta", `Why: ${r.why_needed}`));
  }
  if (r.instructions) {
    box.appendChild(el("div", "meta", `Steps: ${r.instructions}`));
  }

  // a same-problem match: show each person's own words and post, so the owner can judge them here. Only the
  // demand gate creates these requests (verified sentences, fetched URLs); model-written requests never get links
  const gateMatch = String(r.dedupe_key || "").startsWith("same_problem_match:");
  const sentences = gateMatch && r.metadata && Array.isArray(r.metadata.sentences) ? r.metadata.sentences : [];
  sentences.slice(0, 5).forEach((s) => {
    const row = el("div", "quote-row", `"${String((s && s.quote) || "").slice(0, 300)}" `);
    const link = externalLink("open post", s && s.url);
    if (link) {
      row.appendChild(link);
    }
    box.appendChild(row);
  });

  if (Array.isArray(r.required_secrets) && r.required_secrets.length > 0) {
    box.appendChild(el("div", "meta", `Needed secrets: ${r.required_secrets.join(", ")}`));
  }
  if (r.status === "open" && r.request_id) {
    box.appendChild(
      el("div", "meta", `Telegram: /resolve ${r.request_id} [note]  |  /decline ${r.request_id} [reason]`)
    );
  }
  return box;
}

function render(data) {
  const company = (data && data.company) || {};
  const cfg = (data && data.company_config) || {};
  const isDryRun = data && data.dry_run !== undefined ? Boolean(data.dry_run) : true;
  const isPaused = Boolean(company.paused);

  // Header badges & Practice-run banner
  const modeBadge = document.getElementById("mode-badge");
  if (modeBadge) {
    modeBadge.textContent = isDryRun ? "Practice run" : "Live";
    modeBadge.className = `badge ${isDryRun ? "warn" : "ok"}`;
  }
  const statusBadge = document.getElementById("status-badge");
  if (statusBadge) {
    statusBadge.textContent = isPaused ? "Paused" : "Active";
    statusBadge.className = `badge ${isPaused ? "err" : "ok"}`;
  }

  const subtitle = document.getElementById("site-subtitle");
  if (subtitle) {
    subtitle.textContent = isDryRun
      ? "A five-role AI team running practice sprints on the owner's PC with Qwen4-35B-A3B and free Gemini fallback."
      : "A five-role autonomous AI venture studio running every 4 hours on GitHub Actions using free cloud models (Gemini, Groq, OpenRouter, Cloudflare) and Polar.sh fulfillment.";
  }

  const banner = document.getElementById("practice-banner");
  const bannerLabel = document.getElementById("practice-banner-label");
  const bannerText = document.getElementById("practice-banner-text");
  if (banner && bannerText) {
    if (isDryRun) {
      banner.classList.remove("is-live");
      if (bannerLabel) bannerLabel.textContent = "Practice run mode:";
      bannerText.textContent =
        "This dashboard shows practice runs. Nothing is published, sold, or spent, and Colab GPU jobs never run.";
    } else {
      banner.classList.add("is-live");
      if (bannerLabel) bannerLabel.textContent = "Live mode:";
      bannerText.textContent =
        "Autonomous live sprints are active on GitHub Actions: verified products publish to Polar.sh, Dev.to, Bluesky, and GitHub Pages.";
    }
  }

  // 1. Status Strip
  const statMode = document.getElementById("stat-mode");
  const statModeNote = document.getElementById("stat-mode-note");
  if (statMode) statMode.textContent = isDryRun ? "Practice run (dry-run)" : "Live";
  if (statModeNote) {
    statModeNote.textContent = isPaused
      ? `Paused${company.pause_reason ? `: ${company.pause_reason}` : ""}`
      : isDryRun
      ? "Nothing published, sold, or spent"
      : "Polar.sh + Dev.to + Bluesky enabled";
  }

  const statModel = document.getElementById("stat-model");
  const statGemini = document.getElementById("stat-gemini-note");
  const latest = data && data.latest_sprint;
  const usageKeys = latest && latest.model_usage ? Object.keys(latest.model_usage) : [];
  if (statModel) {
    statModel.textContent =
      usageKeys.length > 0
        ? usageKeys.join(", ")
        : isDryRun
        ? "Qwen4-35B-A3B (LM Studio)"
        : "Gemini / Groq / OpenRouter";
  }
  if (statGemini) {
    if (!isDryRun) {
      statGemini.textContent = "Cloud pool: Gemini → Groq → OpenRouter → Cloudflare";
    } else {
      statGemini.textContent = cfg.use_gemini_free
        ? "Free Gemini key: on (local takes over if it fails)"
        : "Free Gemini key: off (local model only)";
    }
  }

  const statLastStatus = document.getElementById("stat-last-status");
  const statLastSummary = document.getElementById("stat-last-summary");
  if (latest) {
    const skipped = isDryRunSkipped(latest);
    if (statLastStatus) {
      statLastStatus.textContent = skipped ? "Skipped (practice run)" : (latest.status || "Completed");
    }
    if (statLastSummary) {
      statLastSummary.textContent = firstCleanSentence(
        `${latest.sprint_id || ""} — ${latest.outcome_summary || "No summary"}`,
        110
      );
    }
  } else {
    if (statLastStatus) statLastStatus.textContent = "No sprints yet";
    if (statLastSummary) statLastSummary.textContent = "Waiting for first sprint snapshot.";
  }

  // 4. Owner Requests
  const reqList = document.getElementById("human-requests-list");
  const reqHistory = document.getElementById("human-requests-history");
  const reqDetails = document.getElementById("resolved-requests-details");
  const reqHistorySummary = document.getElementById("resolved-requests-summary");
  const reqBadge = document.getElementById("requests-badge");
  const reqs = Array.isArray(data && data.human_requests) ? data.human_requests : [];
  const openReqs = reqs.filter((r) => r && r.status === "open");
  const pastReqs = reqs.filter((r) => r && r.status !== "open");

  if (reqBadge) {
    reqBadge.textContent = `${openReqs.length} open`;
    reqBadge.className = `badge ${openReqs.length > 0 ? "warn" : "ok"}`;
  }
  if (reqList) {
    clear(reqList);
    if (openReqs.length === 0) {
      reqList.appendChild(el("div", "empty-note", "No open owner requests right now."));
    } else {
      openReqs.slice().reverse().forEach((r) => reqList.appendChild(renderRequestCard(r)));
    }
  }
  if (reqHistory && reqDetails && reqHistorySummary) {
    clear(reqHistory);
    if (pastReqs.length === 0) {
      reqDetails.classList.add("hidden");
    } else {
      reqDetails.classList.remove("hidden");
      reqHistorySummary.textContent = `Past resolved or declined requests (${pastReqs.length})`;
      pastReqs.slice().reverse().slice(0, 10).forEach((r) => reqHistory.appendChild(renderRequestCard(r)));
    }
  }

  // 5. Ventures
  const ventures = Array.isArray(data && data.ventures) ? data.ventures : [];
  const vBadge = document.getElementById("ventures-count-badge");
  const vEmpty = document.getElementById("ventures-empty");
  const vWrap = document.getElementById("ventures-table-wrap");
  const vBody = document.getElementById("ventures-body");
  if (vBadge) vBadge.textContent = `${ventures.length} ${ventures.length === 1 ? "venture" : "ventures"}`;
  if (vBody) clear(vBody);
  if (ventures.length === 0) {
    if (vEmpty) vEmpty.classList.remove("hidden");
    if (vWrap) vWrap.classList.add("hidden");
  } else {
    if (vEmpty) vEmpty.classList.add("hidden");
    if (vWrap) vWrap.classList.remove("hidden");
    ventures.slice().reverse().forEach((v) => {
      if (!v) return;
      const tr = document.createElement("tr");
      tr.appendChild(el("td", "", v.title || "Untitled"));
      tr.appendChild(el("td", "", v.venture_type || "-"));
      tr.appendChild(el("td", "", v.phase || "-"));
      tr.appendChild(el("td", "", v.status || "-"));
      tr.appendChild(el("td", "", v.qa_score !== null && v.qa_score !== undefined ? `${v.qa_score}/100` : "-"));
      tr.appendChild(el("td", "", fmtMoney(v.price_cents)));
      tr.appendChild(el("td", "", fmtMoney(v.revenue_cents)));
      const linkTd = document.createElement("td");
      const links = [
        externalLink("Demo", v.demo_url),
        externalLink(v.dry_run ? "Practice Storefront" : "Storefront", v.published_url),
        v.metadata && v.metadata.checkout_url !== v.published_url
          ? externalLink("Checkout", v.metadata.checkout_url)
          : null,
      ].filter(Boolean);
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
  }

  // 6. Playbook Lessons
  const playbook = (data && data.playbook) || {};
  const patternsEl = document.getElementById("playbook-patterns");
  const lessonsEl = document.getElementById("playbook-lessons");
  if (patternsEl) {
    clear(patternsEl);
    const sections = [
      { title: "Winning Patterns", items: Array.isArray(playbook.winning_patterns) ? playbook.winning_patterns : [] },
      { title: "Saturated Niches", items: Array.isArray(playbook.saturated_niches) ? playbook.saturated_niches : [] },
      { title: "Rejected Patterns", items: Array.isArray(playbook.rejected_patterns) ? playbook.rejected_patterns : [] },
    ];
    sections.forEach((sec) => {
      const box = el("div", "item");
      box.appendChild(el("div", "item-head", `${sec.title} (${sec.items.length})`));
      if (sec.items.length === 0) {
        box.appendChild(el("div", "meta", "None recorded yet."));
      } else {
        const ul = el("ul", "playbook-list");
        let expanded = false;
        const renderItems = () => {
          clear(ul);
          const subset = expanded ? sec.items : sec.items.slice(0, 5);
          subset.forEach((val) => {
            const text = typeof val === "string" ? val : JSON.stringify(val);
            ul.appendChild(el("li", "", firstCleanSentence(text, 220)));
          });
        };
        renderItems();
        box.appendChild(ul);
        if (sec.items.length > 5) {
          const toggleBtn = el("button", "btn btn-secondary show-more-btn", `Show all (${sec.items.length})`);
          toggleBtn.type = "button";
          toggleBtn.addEventListener("click", () => {
            expanded = !expanded;
            renderItems();
            toggleBtn.textContent = expanded ? "Show fewer" : `Show all (${sec.items.length})`;
          });
          box.appendChild(toggleBtn);
        }
      }
      patternsEl.appendChild(box);
    });
  }

  if (lessonsEl) {
    clear(lessonsEl);
    const lessons = Array.isArray(playbook.lessons) ? playbook.lessons.slice().reverse() : [];
    if (lessons.length === 0) {
      lessonsEl.appendChild(el("div", "empty-note", "No lessons learned recorded yet."));
    } else {
      let showAllLessons = false;
      const listWrap = el("div", "list");
      const renderLessons = () => {
        clear(listWrap);
        const slice = showAllLessons ? lessons : lessons.slice(0, 5);
        slice.forEach((lesson) => {
          const box = el("div", "item");
          if (typeof lesson === "string") {
            box.appendChild(el("div", "", lesson));
          } else if (lesson && typeof lesson === "object") {
            const headParts = [lesson.category || lesson.role || "Lesson", formatDateShort(lesson.created_at || lesson.sprint_id)].filter(Boolean);
            box.appendChild(el("div", "item-head", headParts.join(" · ")));
            box.appendChild(el("div", "", lesson.lesson || lesson.summary || lesson.text || JSON.stringify(lesson)));
          }
          listWrap.appendChild(box);
        });
      };
      renderLessons();
      lessonsEl.appendChild(listWrap);
      if (lessons.length > 5) {
        const moreBtn = el("button", "btn btn-secondary show-more-btn", `Show all ${lessons.length} lessons`);
        moreBtn.type = "button";
        moreBtn.addEventListener("click", () => {
          showAllLessons = !showAllLessons;
          renderLessons();
          moreBtn.textContent = showAllLessons ? "Show latest 5" : `Show all ${lessons.length} lessons`;
        });
        lessonsEl.appendChild(moreBtn);
      }
    }
  }

  // 7. Treasury, Ledger & Secondary Colab GPU Queue
  const t = (data && data.treasury) || {};
  setText("kpi-balance", fmtMoney(t.available_balance_cents));
  setText("kpi-earned", fmtMoney(t.total_revenue_cents));
  setText("kpi-spent", fmtMoney(t.total_expense_cents));
  setText("kpi-sprints", String(company.sprint_count ?? 0));

  const ledgerList = document.getElementById("ledger-list");
  if (ledgerList) {
    clear(ledgerList);
    const entries = Array.isArray(data && data.recent_ledger) ? data.recent_ledger : [];
    if (entries.length === 0) {
      ledgerList.appendChild(el("div", "empty-note", "No ledger transactions yet ($0.00 starting budget)."));
    } else {
      entries.slice().reverse().forEach((e) => {
        if (!e) return;
        const box = el("div", "item");
        const sign = e.entry_type === "revenue" ? "+" : "-";
        box.appendChild(el("div", "item-head", `${String(e.entry_type || "entry").toUpperCase()} · ${e.vendor || "-"} · ${formatDateShort(e.created_at)}`));
        box.appendChild(el("div", "", `${sign}${fmtMoney(e.amount_cents)} — ${e.description || ""}`));
        ledgerList.appendChild(box);
      });
    }
  }

  const colabLink = document.getElementById("colab-link");
  const gpuNote = document.getElementById("gpu-queue-note");
  if (colabLink) {
    const validColab = safeHttpsUrl(data && data.colab_notebook_url);
    if (!isDryRun && validColab) {
      colabLink.href = validColab;
      colabLink.classList.remove("hidden");
    } else {
      colabLink.removeAttribute("href");
      colabLink.classList.add("hidden");
    }
  }
  if (gpuNote) {
    gpuNote.textContent = isDryRun
      ? "In a practice run, no Colab or Modal worker executes live media jobs."
      : "Promo video jobs render via Modal serverless workers or Colab GPU bursts.";
  }

  const gpuList = document.getElementById("gpu-queue-list");
  if (gpuList) {
    clear(gpuList);
    const jobs = Array.isArray(data && data.gpu_queue) ? data.gpu_queue : [];
    if (jobs.length === 0) {
      gpuList.appendChild(el("div", "empty-note", "No Colab GPU jobs queued."));
    } else {
      jobs.slice().reverse().slice(0, 8).forEach((j) => {
        if (!j) return;
        const box = el("div", "item");
        const statusLabel = isDryRun ? "practice run: never runs" : String(j.status || "queued").toUpperCase();
        box.appendChild(el("div", "item-head", `${j.job_id || "job"} (${j.job_type || "task"}) — ${statusLabel}`));
        box.appendChild(el("div", "meta", `Target: ${j.venture_id || "-"} · Est. CU: ${j.estimated_cu ?? 0}`));
        gpuList.appendChild(box);
      });
    }
  }

  // 8. Team and Scorecards
  const coreGrid = document.getElementById("core-team-grid");
  if (coreGrid && window.AVCRoster) {
    clear(coreGrid);
    window.AVCRoster.getAllCoreCharacters().forEach((c) => {
      const card = el("div", "team-card");
      const head = el("div", "team-card-head");
      head.appendChild(el("strong", "", c.name));
      head.appendChild(el("span", "team-role", c.title));
      card.appendChild(head);
      card.appendChild(el("p", "team-bio", c.bio));
      coreGrid.appendChild(card);
    });
  }

  const modelTier = cfg.model_tier || "free";
  const scalingBadge = document.getElementById("scaling-tier-badge");
  if (scalingBadge) {
    scalingBadge.textContent = modelTier === "free" ? "Free tier" : modelTier;
    scalingBadge.className = `badge ${modelTier === "free" ? "" : "ok"}`;
  }
  setText("scaling-model-tier", modelTier);
  setText(
    "scaling-max-ventures",
    cfg.max_active_ventures !== undefined && cfg.max_active_ventures !== null
      ? String(cfg.max_active_ventures)
      : "3"
  );
  setText("scaling-gemini-free", cfg.use_gemini_free ? "on" : "off");
  setText("kpi-cu", `${(company.colab_cu_estimated_used || 0).toFixed(1)} / ${company.colab_cu_monthly_budget || 200}`);

  const rosterList = document.getElementById("specialist-roster-list");
  if (rosterList) {
    clear(rosterList);
    const activeSpecialists = (Array.isArray(cfg.specialists) ? cfg.specialists : []).filter((s) => s && s.active !== false);
    if (activeSpecialists.length === 0) {
      rosterList.appendChild(el("div", "empty-note", "No active specialists hired right now."));
    } else {
      activeSpecialists.forEach((s) => {
        const box = el("div", "item");
        const stage = String(s.specialty_stage || "general").replace(/_/g, " ");
        const persona = window.AVCRoster
          ? window.AVCRoster.resolveCharacter("SPECIALIST", s.name, s.specialty_stage)
          : null;
        const label = persona ? `${persona.name} — ${s.name}` : (s.name || "Specialist");
        box.appendChild(el("div", "item-head", `${label} · ${stage}`));
        box.appendChild(el("div", "", s.focus || "General specialist support."));
        box.appendChild(
          el(
            "div",
            "meta",
            `Sprints: ${s.sprints_participated || 0} · Shipped: ${s.ventures_shipped || 0} · QA rejected: ${s.ventures_qa_rejected || 0} · Revenue: ${fmtMoney(s.revenue_cents || 0)}`
          )
        );
        rosterList.appendChild(box);
      });
    }
  }

  const metaLine = document.getElementById("meta-line");
  if (metaLine) {
    metaLine.textContent = `Sprints: ${company.sprint_count ?? 0} · Last sprint: ${company.last_sprint_id || "none"} · Snapshot updated: ${formatDateShort(data && data.generated_at)}`;
  }
}

function startNextSprintTimer() {
  const headerTimerEl = document.getElementById("header-sprint-timer");
  const timerEl = document.getElementById("next-sprint-timer");
  const stateEl = document.getElementById("next-sprint-state");
  const slotNoteEl = document.getElementById("next-sprint-slot-note");
  if (!timerEl && !headerTimerEl) return;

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
        updateTimer(true);
      }
    } catch (err) {
      // Ignore transient fetch errors while polling
    }
  }

  // Sprints run every 4 hours at :01 (00:01, 04:01, ... Europe/Helsinki).
  const SLOT_HOURS = 4;
  const SLOT_MINUTE = 1;
  const SLOT_TIME_ZONE = "Europe/Helsinki";
  const pcHourFormat = new Intl.DateTimeFormat("en-GB", { timeZone: SLOT_TIME_ZONE, hour: "numeric", hourCycle: "h23" });
  const slotClockFormat = new Intl.DateTimeFormat("en-GB", {
    timeZone: SLOT_TIME_ZONE,
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  });

  function sprintSlots(now) {
    // the zone is a whole number of hours from UTC, so its minutes are UTC minutes
    const pcHour = Number(pcHourFormat.format(now));
    const intoSlotMs =
      ((pcHour % SLOT_HOURS) * 3600 + (now.getUTCMinutes() - SLOT_MINUTE) * 60 + now.getUTCSeconds()) * 1000 +
      now.getUTCMilliseconds();
    const lastSlotMs = now.getTime() - intoSlotMs;
    return { lastSlotMs, nextSlotMs: lastSlotMs + SLOT_HOURS * 3600 * 1000 };
  }

  function updateTimer(force) {
    if (document.hidden && !force) return;
    if (dashboardData && dashboardData.company && dashboardData.company.paused) {
      if (headerTimerEl) {
        headerTimerEl.textContent = "Paused";
        headerTimerEl.className = "badge warn timer-badge";
      }
      if (timerEl) timerEl.textContent = "Paused";
      if (stateEl) {
        stateEl.textContent = "Paused";
        stateEl.className = "badge warn";
      }
      if (slotNoteEl) slotNoteEl.textContent = "Sprints are paused";
      return;
    }

    const now = new Date();
    const { lastSlotMs, nextSlotMs } = sprintSlots(now);
    const nextSlotLabel = slotClockFormat.format(new Date(nextSlotMs));
    const lastSprintMs =
      dashboardData && dashboardData.company && dashboardData.company.last_sprint_at
        ? Date.parse(dashboardData.company.last_sprint_at)
        : 0;

    const isLiveMode = dashboardData && dashboardData.dry_run === false;
    const runWindowMin = isLiveMode ? 20 : 45;
    const minsSinceSlot = (now.getTime() - lastSlotMs) / 60000;
    const dueForCurrentSlot =
      minsSinceSlot >= 0 && minsSinceSlot < runWindowMin && (!lastSprintMs || lastSprintMs < lastSlotMs);

    if (dueForCurrentSlot) {
      if (headerTimerEl) {
        headerTimerEl.textContent = "Sprint running";
        headerTimerEl.className = "badge live timer-badge";
      }
      if (timerEl) timerEl.textContent = "Running";
      if (stateEl) {
        stateEl.textContent = "In progress";
        stateEl.className = "badge live";
      }
      if (slotNoteEl) {
        slotNoteEl.textContent = `Checking for sprint update · Next slot ${nextSlotLabel} Helsinki`;
      }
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
    const countdown = `${hh}:${mm}:${ss}`;

    if (headerTimerEl) {
      headerTimerEl.textContent = `Next sprint in ${countdown}`;
      headerTimerEl.className = "badge timer-badge";
    }
    if (timerEl) timerEl.textContent = countdown;
    if (stateEl) stateEl.className = "badge hidden";
    if (slotNoteEl) {
      slotNoteEl.textContent = `Next slot at ${nextSlotLabel} Helsinki (every 4 hours)`;
    }
  }

  refreshSprintTimer = () => updateTimer(true);
  updateTimer(true);
  setInterval(() => updateTimer(false), 1000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) updateTimer(true);
  });
}

setupControls();
loadDashboard();
startNextSprintTimer();
