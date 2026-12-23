const $ = (id) => document.getElementById(id);

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function setText(id, text) {
  $(id).textContent = text;
}

function money(cents) {
  return `$${((Number(cents) || 0) / 100).toFixed(2)}`;
}

function count(n, one, many) {
  return `${n} ${n === 1 ? one : many || `${one}s`}`;
}

function safeHttpsUrl(raw) {
  const trimmed = String(raw || "").trim();
  return /^https:\/\//i.test(trimmed) ? trimmed : null;
}

function externalLink(label, rawUrl) {
  const url = safeHttpsUrl(rawUrl);
  if (!url) return null;
  const a = el("a", "", label);
  a.href = url;
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  return a;
}

// every time on the page is the visitor's own local time
const clock = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit" });
const dayClock = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const dayOnly = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short" });

function when(iso, format) {
  const d = new Date(iso);
  return iso && !Number.isNaN(d.getTime()) ? (format || dayClock).format(d) : "unknown time";
}

const PHASES = [
  ["spec", "Plan"],
  ["build_core", "Core"],
  ["build_polish", "Polish"],
  ["launch_page", "Launch page"],
  ["post_launch", "After launch"],
];

const VENTURE_STATUS = {
  proposed: "Planned",
  building: "Being built",
  awaiting_gpu: "Waiting for its video",
  awaiting_human: "Waiting for the owner",
  qa_review: "In the quality check",
  qa_rejected: "Did not pass the quality check",
  published: "Online",
  killed: "Stopped",
};

const STARTED_FROM = {
  free_choice: "The team's own pick, so nobody was asked first.",
  one_person: "Started from one person's problem, as a free tool.",
  two_people: "Started from at least two people with the same problem.",
};

const ACTIONS = {
  launch_venture: "Pick a product idea",
  advance_venture: "Take a product one step further",
  iterate_venture: "Improve a product",
  resume_gpu_venture: "Continue a product with video work",
  run_growth_experiment: "Run a sales experiment",
  update_company_config: "Change the team or its settings",
  self_improve: "Improve AVC's own code",
  request_deep_think: "Ask for a deeper analysis",
  request_human_help: "Ask the owner for help",
  hold_and_monitor: "Wait and keep looking",
  reinvest_treasury: "Reinvest the money",
  retire_venture: "Stop a product",
};

const WORK = {
  research_signals: ["Research", "research step"],
  research_brief: ["Wrote the research brief", "research brief"],
  debate_turn: ["Debate", "debate turn"],
  decision: ["Decision", "decision"],
  sprint_end: ["Closed the sprint", "closed sprint"],
  human_request: ["Asked the owner", "question for the owner", "questions for the owner"],
  plan_spec: ["Planned the product", "plan"],
  build_step: ["Built", "build step"],
  repair_pass: ["Repaired the build", "repair"],
  qa_check: ["Quality check", "quality check"],
  qa_pass: ["Passed the quality check", "passed check"],
  qa_veto: ["Stopped the build", "veto", "vetoes"],
  publish: ["Pages", "page step"],
  specialist_work: ["Specialist work", "specialist task"],
  self_improve: ["Worked on AVC's own code", "code improvement"],
  roster_hire: ["Joined the team", "hire"],
  roster_fire: ["Left the team", "departure"],
  roster_retire: ["Left the team", "departure"],
  gpu_queue: ["Queued a video job", "video job"],
};

const SOURCES = {
  pain_search: "Ask HN",
  pain_hn_pileon: "Hacker News replies",
  pain_github: "GitHub issues",
  pain_reddit: "Reddit",
  pain_stackexchange: "Stack Exchange",
  pain_lobsters: "Lobsters",
  pain_discourse: "Forums",
  pain_reviews: "Reviews",
  pain_buyer: "Buyer communities",
  hacker_news: "Hacker News front page",
  github_trending: "GitHub trending",
  product_hunt: "Product Hunt",
  google_trends: "Google Trends",
  second_person_search: "Search for a second person",
};

const MODEL_HOSTS = {
  self_hosted: "the owner's own PC",
  cloudflare: "Cloudflare",
  groq: "Groq",
  nvidia: "NVIDIA",
  openrouter: "OpenRouter",
  gemini: "Google Gemini",
};

let data = {};
let sprint = null;
let office = null;
let shownWorker = null;
let showAllSteps = false;
let zoom = 1;
let fetchedAt = 0; // when the newest data was last read, changed or not

// The records are written for AVC's own code: drop ids and code words a visitor cannot read.
function plain(raw) {
  let text = String(raw || "")
    .replace(/```[\s\S]*?```/g, " ")
    .replace(/^\s*\|.*$/gm, " ") // table rows
    .replace(/\bsrc-[0-9a-f]{6,}(#?s\d+)?/g, "one post")
    .replace(/\bopp_[0-9a-f]{6,}/g, "one idea")
    .replace(/\(((one post|one idea)(, |; | and )?)+\)/g, "")
    .replace(/[#*`>]/g, "")
    .replace(/\s+/g, " ")
    .replace(/ +([.,;:])/g, "$1")
    .replace(/Static validation failed for (.+?): /, "$1 did not pass the quality check. ")
    .replace(/Acceptance failed \[(.+?)\]: expected text not observed in output: \[.*?\]/g, 'The test could not confirm "$1"')
    .replace(/Created spec for (.+?); advancing to/, "Made the plan for $1. Next:")
    .replace(/Designed spec & acceptance criteria for (.+?)\.$/, "Wrote the plan for $1 and what it must be able to do.");
  Object.entries(ACTIONS).forEach(([key, label]) => {
    text = text.replaceAll(key, label.toLowerCase());
  });
  PHASES.slice(1).forEach(([key, label]) => {
    text = text.replaceAll(key, `the ${label.toLowerCase()} step`);
  });
  return text.trim();
}

function clip(text, max) {
  return text.length > max ? `${text.slice(0, max - 1).trimEnd()}…` : text;
}

// the outcome line is several technical notes joined by " | "; the first one says what happened
function outcome(sp) {
  return plain(String((sp && sp.outcome_summary) || "").split(" | ")[0]) || "No result recorded.";
}

// ------------------------------------------------------------------ workers

function didWork(sp, key) {
  return ((sp && sp.events) || []).some(
    (ev) =>
      !["sprint_start", "sprint_end"].includes(ev.kind) &&
      !window.AVCRoster.isSystemNoticeEvent(ev) &&
      (ev.specialist_name || ev.actor_role) === key
  );
}

function workerLog(key) {
  const log = data.worker_log && data.worker_log[key];
  if (log) return log;
  // data from before the worker log existed: the recent sprints still hold a few steps
  const entries = [];
  const counts = {};
  (data.recent_sprints || []).forEach((sp) =>
    (sp.events || []).forEach((ev) => {
      if ((ev.specialist_name || ev.actor_role) !== key || ev.kind === "sprint_start") return;
      if (window.AVCRoster.isSystemNoticeEvent(ev)) return;
      counts[ev.kind] = (counts[ev.kind] || 0) + 1;
      entries.unshift({ at: ev.timestamp, kind: ev.kind, title: ev.title, text: (ev.metadata && ev.metadata.summary) || ev.text });
    })
  );
  return { since: entries.length ? entries[entries.length - 1].at : null, counts, entries };
}

let team = []; // who has a desk
let former = []; // who had one

function buildTeam() {
  const hired = ((data.company_config && data.company_config.specialists) || []).filter((s) => s && s.active !== false);
  const worker = (key, profile, extra) => ({ key, profile, log: workerLog(key), worked: didWork(data.latest_sprint, key), ...extra });
  // the longest known specialist picks a face first, so a new hire never changes someone else's
  Object.entries(data.worker_log || {})
    .filter(([key]) => !window.AVCRoster.getAllCoreCharacters().some((p) => p.role === key))
    .sort((a, b) => Date.parse(a[1].since) - Date.parse(b[1].since))
    .forEach(([key]) => window.AVCRoster.resolveCharacter("SPECIALIST", key));
  team = window.AVCRoster.getAllCoreCharacters().map((p) => worker(p.role, p, { job: p.bio }));
  hired.forEach((s) => {
    const profile = window.AVCRoster.resolveCharacter("SPECIALIST", s.name);
    const focus = String(s.focus || "general help").replace(/_/g, " ");
    const place = { build: "building", growth: "growth", qa: "the quality check", research: "research", self_improve: "AVC's own code" }[s.specialty_stage];
    team.push(worker(s.name, profile, { job: `Hired on ${when(s.hired_at, dayOnly)} for "${focus}"${place ? `, to help with ${place}` : ""}. Known in the records as ${s.name}.` }));
  });
  const known = new Set(team.map((w) => w.key));
  former = Object.keys(data.worker_log || {})
    .filter((key) => !known.has(key))
    .map((key) => worker(key, window.AVCRoster.resolveCharacter("SPECIALIST", key), { left: true, job: `Was hired as a specialist and has left the team. Known in the records as ${key}.` }));
}

function workerStatus(w) {
  if (w.left) return ["Left the team", "pill"];
  return w.worked ? ["Worked last sprint", "pill good dot"] : ["No task last sprint", "pill wait dot"];
}

function portrait(profile, size, className) {
  const canvas = el("canvas", className);
  canvas.width = size;
  canvas.height = size;
  canvas.setAttribute("aria-hidden", "true");
  window.AVCOffice.paintPortrait(canvas, profile);
  return canvas;
}

function workLabel(entry) {
  if (entry.kind === "debate_turn" && /^Free choice/.test(entry.title)) return "Pitched a product";
  if (entry.kind === "research_signals" && !/^Scanned/.test(entry.title)) return entry.title;
  if (entry.kind === "decision") {
    const action = ACTIONS[String(entry.title).split(": ")[1]];
    if (action) return `Decided: ${action.toLowerCase()}`;
  }
  return (WORK[entry.kind] || [entry.title])[0];
}

function workText(entry) {
  const text = entry.kind === "sprint_end" ? String(entry.text).split(" | ")[0] : entry.text;
  const said = plain(text).replace(/^probe (waitlist )?page (published )?(for )?/, "Trial page: ").replace(/ -> https:\S+/, " went online");
  return clip(said || entry.title, 300);
}

// what someone says in the replay: the same words as in their list
function lineOf(ev) {
  return workText({ kind: ev.kind, title: ev.title, text: (ev.metadata && ev.metadata.summary) || ev.text });
}

function workerRow(w) {
  const row = el("button", "worker");
  row.type = "button";
  row.dataset.key = w.key;
  row.appendChild(portrait(w.profile, 48));
  const text = el("div", "worker-text");
  text.appendChild(el("strong", "", w.profile.name));
  const latest = w.log.entries[0];
  text.appendChild(el("span", "", `${w.profile.title}${latest ? ` · ${workLabel(latest)}: ${workText(latest)}` : ""}`));
  row.appendChild(text);
  const [label, look] = workerStatus(w);
  row.appendChild(el("span", look, label));
  row.addEventListener("click", () => openWorker(w.key, true));
  return row;
}

function renderTeam() {
  $("team-list").replaceChildren(...team.map(workerRow));
  $("former-list").replaceChildren(...former.map(workerRow));
  $("former-details").hidden = former.length === 0;
  setText("former-summary", `Workers who left (${former.length})`);
  setText("team-count", `${count(team.length, "worker")}, ${team.filter((w) => w.worked).length} worked in the last sprint`);
}

function openWorker(key, byClick) {
  const everyone = [...team, ...former];
  const w = everyone.find((x) => x.key === key) || team[0];
  if (shownWorker !== w.key) showAllSteps = false;
  shownWorker = w.key;
  office.select(w.profile.id);
  renderFloor();
  document.querySelectorAll(".worker").forEach((row) => row.setAttribute("aria-pressed", String(row.dataset.key === w.key)));
  renderWorker(w);
  if (!byClick) return;
  window.AVCOkamiVoice.playSfx("click");
  $("agent-body").scrollTop = 0;
  // on a narrow screen the details are below the office: bring them into view
  if (window.matchMedia("(max-width: 960px)").matches) {
    const calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    $("agent-card").scrollIntoView({ block: "start", behavior: calm ? "auto" : "smooth" });
    $("agent-card").focus({ preventScroll: true });
  }
}

function renderWorker(w) {
  const body = $("agent-body");
  const top = el("div", "agent-top");
  top.appendChild(portrait(w.profile, 128, "agent-portrait"));
  const who = el("div");
  who.appendChild(el("div", "agent-name", w.profile.name));
  const meta = el("div", "agent-meta");
  const [label, look] = workerStatus(w);
  meta.appendChild(el("span", look, label));
  meta.appendChild(el("span", "sub", w.left ? w.profile.title : `${w.profile.title} · Desk ${team.indexOf(w) + 1}`));
  who.appendChild(meta);
  top.appendChild(who);

  const job = el("div", "agent-part");
  job.appendChild(el("div", "label", "Assignment"));
  job.appendChild(el("p", "", w.job));

  const totals = Object.entries(w.log.counts || {}).filter(([kind]) => WORK[kind] && !kind.startsWith("roster_")).sort((a, b) => b[1] - a[1]);
  const parts = [top, job];
  if (totals.length > 0) {
    const sums = el("div", "agent-part");
    sums.appendChild(el("div", "label", `Done since ${when(w.log.since, dayOnly)}`));
    const row = el("div", "agent-counts");
    totals.forEach(([kind, n]) => row.appendChild(el("span", "pill", count(n, WORK[kind][1], WORK[kind][2]))));
    sums.appendChild(row);
    parts.push(sums);
  }
  parts.push(el("hr"));
  parts.push(el("h3", "", "What they did, newest first"));

  const steps = w.log.entries;
  if (steps.length === 0) {
    parts.push(el("p", "sub", "Nothing recorded yet."));
  } else {
    const list = el("ul", "timeline");
    steps.slice(0, showAllSteps ? steps.length : 6).forEach((entry) => {
      const item = el("li");
      const head = el("div", "timeline-head");
      head.appendChild(el("b", "", workLabel(entry)));
      const time = el("time", "", when(entry.at));
      time.dateTime = entry.at;
      head.appendChild(time);
      item.appendChild(head);
      item.appendChild(el("p", "", workText(entry)));
      list.appendChild(item);
    });
    parts.push(list);
    if (steps.length > 6 && !showAllSteps) {
      const more = el("button", "btn quiet", `Show ${steps.length - 6} more`);
      more.type = "button";
      more.addEventListener("click", () => {
        showAllSteps = true;
        renderWorker(w);
        const next = document.querySelectorAll(".timeline li")[6];
        next.tabIndex = -1;
        next.focus({ preventScroll: true });
      });
      parts.push(more);
    }
  }
  body.replaceChildren(...parts);
}

function stepWorker(by) {
  const everyone = [...team, ...former];
  const at = everyone.findIndex((w) => w.key === shownWorker);
  openWorker(everyone[(at + by + everyone.length) % everyone.length].key, false);
}

// ------------------------------------------------------------------ office and replay

function renderFloor() {
  const floors = office.floors();
  $("floor-pager").hidden = floors < 2;
  setText("floor-label", `Floor ${office.floor + 1} / ${floors}`);
  $("floor-prev").disabled = office.floor === 0;
  $("floor-next").disabled = office.floor === floors - 1;
}

function setZoom(next) {
  zoom = Math.min(2.5, Math.max(1, next));
  const box = $("stage-scroll");
  const narrow = box.clientWidth < 560;
  const midX = (box.scrollLeft + box.clientWidth / 2) / box.scrollWidth;
  const midY = (box.scrollTop + box.clientHeight / 2) / box.scrollHeight;
  // zoomed in, the frame keeps its size and you scroll inside it
  box.style.height = zoom > 1 ? `${Math.round(box.clientWidth * (narrow ? 0.8 : 0.625))}px` : "";
  $("stage").style.width = `${zoom * 100}%`;
  box.scrollLeft = midX * box.scrollWidth - box.clientWidth / 2;
  box.scrollTop = midY * box.scrollHeight - box.clientHeight / 2;
  setText("zoom-label", `${Math.round(zoom * 100)}%`);
  $("zoom-out").disabled = zoom <= 1;
  $("zoom-in").disabled = zoom >= 2.5;
}

function showStep(i) {
  const total = office ? office.events.length : 0;
  $("step-scrubber").max = String(Math.max(0, total - 1));
  $("step-scrubber").value = String(Math.max(0, i));
  setText("step-counter", `${Math.max(0, i + 1)} / ${total}`);
  if (!office) return;
  renderFloor();
  const speech = $("bubble-layer").firstChild;
  setText("spoken", speech ? speech.textContent : "");
  if (!speech) return;
  // zoomed in, the bubble may sit outside the frame: scroll the frame, never the page
  const box = $("stage-scroll");
  const frame = box.getBoundingClientRect();
  const at = speech.getBoundingClientRect();
  box.scrollTop -= Math.max(0, frame.top + 6 - at.top);
  box.scrollLeft += Math.max(0, at.right + 6 - frame.right) - Math.max(0, frame.left + 6 - at.left);
}

function setUpOffice() {
  office = window.AVCOffice.create({
    canvas: $("office-canvas"),
    labelLayer: $("label-layer"),
    bubbleLayer: $("bubble-layer"),
    lineOf,
    onSelect: (profile) => openWorker(profile.specialistKey || profile.role, true),
    onStep: showStep,
    onPlayState: (on) => setText("btn-play", on ? "Pause" : "Play the sprint"),
  });
  $("btn-play").addEventListener("click", () => (office.playing ? office.pause() : office.play()));
  $("btn-prev").addEventListener("click", () => office.seekTo(office.index - 1));
  $("btn-next").addEventListener("click", () => office.seekTo(office.index + 1));
  $("step-scrubber").addEventListener("input", (e) => office.seekTo(Number(e.target.value)));
  $("speed-select").addEventListener("change", (e) => {
    office.speed = Number(e.target.value);
  });
  $("sprint-select").addEventListener("change", (e) => showSprint((data.recent_sprints || []).find((s) => s.sprint_id === e.target.value)));
  $("floor-prev").addEventListener("click", () => {
    office.setFloor(office.floor - 1);
    renderFloor();
  });
  $("floor-next").addEventListener("click", () => {
    office.setFloor(office.floor + 1);
    renderFloor();
  });
  $("zoom-in").addEventListener("click", () => setZoom(zoom + 0.5));
  $("zoom-out").addEventListener("click", () => setZoom(zoom - 0.5));
  $("agent-prev").addEventListener("click", () => stepWorker(-1));
  $("agent-next").addEventListener("click", () => stepWorker(1));
  $("btn-refresh").addEventListener("click", load);
  $("btn-still").addEventListener("click", () => {
    office.still = !office.still;
    setText("btn-still", office.still ? "Start motion" : "Stop motion");
    $("btn-still").setAttribute("aria-pressed", String(office.still));
  });
  $("btn-voice").addEventListener("click", () => {
    const on = window.AVCOkamiVoice.setEnabled(!window.AVCOkamiVoice.isEnabled());
    setText("btn-voice", on ? "Voice on" : "Voice off");
    $("btn-voice").setAttribute("aria-pressed", String(on));
    $("voice-volume").hidden = !on;
  });
  $("voice-volume").addEventListener("input", (e) => window.AVCOkamiVoice.setVolume(e.target.value));
  // on a phone the whole room is too small to read: start closer, with all desks in view
  setZoom($("stage-scroll").clientWidth < 560 ? 1.5 : 1);
  window.addEventListener("resize", () => setZoom(zoom));
}

// ------------------------------------------------------------------ one sprint

function ventureOf(decision) {
  return (data.ventures || []).find((v) => v.venture_id === decision.target_venture_id || (decision.title && v.title === decision.title));
}

function modelShares(sprints) {
  const calls = {};
  sprints.forEach((sp) =>
    Object.entries(sp.model_usage || {}).forEach(([model, n]) => {
      const key = Object.keys(MODEL_HOSTS).find((k) => model.startsWith(k));
      const host = MODEL_HOSTS[key] || model;
      calls[host] = (calls[host] || 0) + n;
    })
  );
  const total = Object.values(calls).reduce((a, b) => a + b, 0);
  return Object.entries(calls)
    .sort((a, b) => b[1] - a[1])
    .map(([host, n]) => `${host} ${Math.round((n / total) * 100)}%`);
}

function fact(term, value) {
  return [el("dt", "", term), el("dd", "", value)];
}

function showSprint(next) {
  sprint = next;
  office.loadEvents((sprint && sprint.events) || []);
  if (!sprint) {
    setText("sprint-sub", "No sprint has been recorded yet.");
    return;
  }
  $("sprint-select").value = sprint.sprint_id;
  const newest = data.latest_sprint && sprint.sprint_id === data.latest_sprint.sprint_id;
  setText("sprint-sub", `${newest ? "The last sprint" : "An earlier sprint"}, started ${when(sprint.started_at)}`);
  const badge = $("sprint-badge");
  badge.textContent = sprint.status === "completed" ? "Finished" : `Stopped: ${String(sprint.status || "unknown").replace(/_/g, " ")}`;
  badge.className = `pill ${sprint.status === "completed" ? "good" : "bad"}`;

  const brief = String(sprint.research_brief || "").trim();
  const said = plain(brief);
  setText("sprint-research", !brief ? "No research in this sprint." : said.length > 60 ? clip(said, 300) : "The brief is mostly a table: read it below.");
  $("sprint-research-more").hidden = !brief;
  setText("sprint-research-full", brief);

  const d = sprint.decision;
  setText("sprint-decision", d ? `${ACTIONS[d.action] || d.action}${d.title ? `: ${d.title}` : ""}` : sprint.status === "completed" ? "No new decision: the team went on with earlier work." : "No decision was reached.");
  setText("sprint-reason", d ? plain(d.rationale || d.thesis) : "");
  const venture = d && d.action === "launch_venture" ? ventureOf(d) : null;
  setText("sprint-people", (venture && venture.metadata && STARTED_FROM[venture.metadata.started_from]) || "");
  setText("sprint-result", outcome(sprint));

  const sources = Object.entries(sprint.research_sources || {}).filter(([key]) => SOURCES[key]);
  const down = sources.filter(([, state]) => /^unavailable/.test(state)).map(([key]) => SOURCES[key]);
  const failures = (sprint.provider_failures || []).map((f) => `${f.provider || "model"} (${f.error_type || "error"})`);
  const skipped = sprint.dry_run_actions || [];
  $("sprint-facts").replaceChildren(
    ...fact("AI answers", `${sprint.llm_calls_used || 0}: ${modelShares([sprint]).join(", ") || "none recorded"}`),
    ...fact("AI errors", failures.length ? failures.join(", ") : "None"),
    ...fact("Sources read", sources.length ? `${sources.length - down.length} of ${sources.length}${down.length ? `, not reached: ${down.join(", ")}` : ""}` : "None in this sprint"),
    ...(skipped.length ? fact("Practice only", skipped.join("; ")) : [])
  );
}

// ------------------------------------------------------------------ products, owner, money, lessons

function productCard(v) {
  const box = el("div", "inset");
  const head = el("div", "row");
  head.appendChild(el("strong", "", v.title || "Untitled"));
  const online = v.status === "published";
  head.appendChild(el("span", `pill ${online ? "good" : v.status === "killed" ? "" : v.status === "qa_rejected" ? "bad" : "wait"}`, VENTURE_STATUS[v.status] || String(v.status).replace(/_/g, " ")));
  box.appendChild(head);
  if (v.thesis) box.appendChild(el("p", "", plain(v.thesis)));
  const at = PHASES.findIndex(([key]) => key === v.phase);
  const steps = el("ol", "steps");
  PHASES.forEach(([, label], i) => steps.appendChild(el("li", i < at ? "done" : i === at ? "now" : "", `${i + 1}. ${label}${i < at ? " (done)" : i === at ? " (now)" : ""}`)));
  box.appendChild(steps);
  const facts = [
    v.price_cents ? `Price ${money(v.price_cents)}` : "Free",
    v.qa_score === null || v.qa_score === undefined ? "Quality check not done yet" : `Quality check ${v.qa_score}/100`,
    `Earned ${money(v.revenue_cents)}`,
  ];
  box.appendChild(el("p", "sub", facts.join(" · ")));
  const from = v.metadata && STARTED_FROM[v.metadata.started_from];
  if (from) box.appendChild(el("p", "sub", from));
  const links = [
    externalLink("Try it", v.demo_url),
    externalLink("Open the product page", v.published_url),
    v.metadata && v.metadata.checkout_url !== v.published_url ? externalLink("Buy it", v.metadata.checkout_url) : null,
  ].filter(Boolean);
  if (links.length === 0) box.appendChild(el("p", "sub", "Not online yet."));
  links.forEach((a) => {
    const p = el("p");
    p.appendChild(a);
    box.appendChild(p);
  });
  return box;
}

function renderProducts() {
  const ventures = (data.ventures || []).slice().reverse();
  $("products").replaceChildren(...(ventures.length ? ventures.map(productCard) : [el("p", "sub", "No product yet.")]));

  // trial pages that are still open: a waiting list for an idea that is not built
  const trials = (data.probe_summaries || []).filter((p) => p.opportunity_status === "probing" && p.deployed_file && p.page_url);
  $("trials").replaceChildren();
  if (trials.length === 0) return;
  const box = el("div", "agent-part");
  box.appendChild(el("h3", "", `Trial pages online (${trials.length})`));
  box.appendChild(el("p", "sub", "Waiting lists for ideas that are not built. They test whether people want them."));
  trials.forEach((p) => {
    const row = el("p");
    row.appendChild(externalLink(p.title, p.page_url) || el("span", "", p.title));
    box.appendChild(row);
  });
  $("trials").appendChild(box);
}

function requestCard(r) {
  const box = el("div", "inset");
  const head = el("div", "row");
  head.appendChild(el("strong", "", r.title || "Untitled question"));
  const [label, look] = { open: ["Waiting for an answer", "wait"], resolved: ["Answered", "good"], declined: ["Owner said no", ""] }[r.status] || [r.status, ""];
  head.appendChild(el("span", `pill ${look}`, label));
  box.appendChild(head);
  if (r.why_needed) box.appendChild(el("p", "sub", plain(r.why_needed)));
  if (r.status === "open" && r.instructions) box.appendChild(el("p", "sub", plain(r.instructions)));

  // A same-problem match shows each person's own words. Only the demand gate creates these (verified sentences,
  // fetched URLs); model-written requests never get links.
  const gateMatch = String(r.dedupe_key || "").startsWith("same_problem_match:");
  const sentences = gateMatch && r.metadata && Array.isArray(r.metadata.sentences) ? r.metadata.sentences : [];
  sentences.slice(0, 5).forEach((s) => {
    const row = el("p", "", `"${String((s && s.quote) || "").slice(0, 300)}" `);
    const a = externalLink("open the post", s && s.url);
    if (a) row.appendChild(a);
    box.appendChild(row);
  });
  if (r.status === "open" && r.request_id) {
    box.appendChild(el("p", "sub", `The owner answers in Telegram: /resolve ${r.request_id} or /decline ${r.request_id}`));
  }
  return box;
}

function renderRequests() {
  const all = (data.human_requests || []).slice().reverse();
  const open = all.filter((r) => r.status === "open");
  const past = all.filter((r) => r.status !== "open");
  setText("requests-badge", `${open.length} open`);
  $("requests-badge").className = `pill ${open.length ? "wait" : "good"}`;
  $("requests-open").replaceChildren(...(open.length ? open.map(requestCard) : [el("p", "sub", "No open questions right now.")]));
  $("requests-past-details").hidden = past.length === 0;
  setText("requests-past-summary", `Answered questions (${past.length})`);
  $("requests-past").replaceChildren(...past.map(requestCard));
}

function renderMoney() {
  const t = data.treasury || {};
  setText("money-balance", money(t.available_balance_cents));
  setText("money-earned", money(t.total_revenue_cents));
  setText("money-spent", money(t.total_expense_cents));
  const entries = (data.recent_ledger || []).slice().reverse();
  $("ledger").replaceChildren(
    ...(entries.length
      ? entries.map((e) => el("p", "inset", `${when(e.created_at)} · ${e.entry_type === "revenue" ? "+" : "-"}${money(e.amount_cents)} · ${e.vendor || "unknown"} · ${e.description || ""}`))
      : [el("p", "sub", "The team started with $0. No money has come in or gone out yet.")])
  );
}

function renderLessons() {
  const book = data.playbook || {};
  const cards = (book.lessons || []).slice().reverse().map((l) => {
    const box = el("div", "inset");
    const head = el("div", "row");
    head.appendChild(el("strong", "", plain(l.title || l.category)));
    head.appendChild(el("span", "sub", when(l.created_at, dayOnly)));
    box.appendChild(head);
    box.appendChild(el("p", "sub", plain(l.lesson)));
    return box;
  });
  const listed = [
    ["What the team thinks works", book.winning_patterns],
    ["Markets that are too full", book.saturated_niches],
    ["What did not work", book.rejected_patterns],
  ].filter(([, items]) => items && items.length);
  listed.forEach(([title, items]) => {
    const box = el("div", "inset");
    box.appendChild(el("strong", "", title));
    items.forEach((text) => box.appendChild(el("p", "sub", plain(text))));
    cards.push(box);
  });
  const first = cards.slice(0, 3);
  const rest = cards.slice(3);
  $("lessons").replaceChildren(...(first.length ? first : [el("p", "sub", "No notes yet.")]));
  if (rest.length === 0) return;
  const more = el("details");
  more.appendChild(el("summary", "", `Show ${rest.length} more`));
  const stack = el("div", "stack");
  stack.append(...rest);
  more.appendChild(stack);
  $("lessons").appendChild(more);
}

function renderStats() {
  const last = data.latest_sprint;
  setText("stat-last", last ? when(last.started_at) : "None yet");
  setText("stat-last-note", last ? clip(outcome(last), 110) : "Waiting for the first sprint.");

  const building = (data.ventures || []).filter((v) => ["building", "qa_review", "qa_rejected", "awaiting_human"].includes(v.status));
  setText("stat-building", building.length ? building.map((v) => v.title).join(", ") : "Nothing");
  setText(
    "stat-building-note",
    building.length === 1
      ? building[0].status === "qa_rejected" ? "It did not pass the quality check." : `Step ${PHASES.findIndex(([key]) => key === building[0].phase) + 1} of 5: ${(PHASES.find(([key]) => key === building[0].phase) || ["", "?"])[1].toLowerCase()}`
      : building.length ? `${building.length} products` : "The team is looking for an idea."
  );

  const online = (data.ventures || []).filter((v) => v.status === "published").length;
  setText("stat-earned", money((data.treasury || {}).total_revenue_cents));
  setText("stat-earned-note", online ? `${count(online, "product")} online` : "No product is online yet.");
}

function render() {
  const company = data.company || {};
  const practice = data.dry_run !== false;
  const notice = $("notice");
  notice.hidden = !(practice || company.paused);
  notice.textContent = company.paused
    ? `Sprints are paused${company.pause_reason ? `: ${company.pause_reason}` : "."}`
    : "Practice mode: nothing on this page was published, sold or spent.";

  setText("updated-at", data.generated_at ? `Updated ${when(data.generated_at)}` : "No data");
  setText("footer-line", `${count(company.sprint_count || 0, "sprint")} so far. Every worker is an AI program; names and faces are made up.`);
  const shares = modelShares(data.recent_sprints || []);
  setText("models-line", shares.length ? `Who does the thinking (last ${count(data.recent_sprints.length, "sprint")}): ${shares.join(", ")}. All of it is free to use.` : "");

  buildTeam();
  office.setTeam(team);
  renderTeam();
  openWorker(shownWorker || team[0].key, false);

  const recent = (data.recent_sprints || []).slice().reverse();
  $("sprint-select").replaceChildren(
    ...recent.map((sp) => {
      const d = sp.decision;
      const opt = el("option", "", `${when(sp.started_at)} · ${d ? d.title || ACTIONS[d.action] || d.action : sp.status === "completed" ? "went on with earlier work" : "no decision"}`);
      opt.value = sp.sprint_id;
      return opt;
    })
  );
  showSprint(recent[0] || null);
  renderStats();
  renderProducts();
  renderRequests();
  renderMoney();
  renderLessons();
  updateTimer();
}

async function load() {
  try {
    const res = await fetch("./data/dashboard.json", { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    data = await res.json();
    fetchedAt = Date.now();
    render();
  } catch (err) {
    console.error(err);
    $("notice").hidden = false;
    setText("notice", "Could not load the newest data. Try the refresh button at the top.");
    setText("updated-at", "No new data");
  }
}

// ------------------------------------------------------------------ when the next sprint starts

// An outside timer starts a sprint every 4 hours at :01, counted from midnight in Helsinki.
const SLOT_HOURS = 4;
const SLOT_MINUTE = 1;
const RUN_MINUTES = 30; // the longest a sprint may take (timeout-minutes in sprint.yml)
const slotHour = new Intl.DateTimeFormat("en-GB", { timeZone: "Europe/Helsinki", hour: "numeric", hourCycle: "h23" });
let lastPoll = 0;

function lastSlot(now) {
  // the zone is a whole number of hours from UTC, so its minutes are UTC minutes
  const hours = (Number(slotHour.format(now)) % SLOT_HOURS) * 60 + now.getUTCMinutes() - SLOT_MINUTE;
  const into = (hours * 60 + now.getUTCSeconds()) * 1000 + now.getUTCMilliseconds();
  const length = SLOT_HOURS * 3600 * 1000;
  return now.getTime() - (into < 0 ? into + length : into);
}

async function poll() {
  lastPoll = Date.now();
  try {
    const res = await fetch("./data/dashboard.json", { cache: "no-store" });
    const fresh = res.ok ? await res.json() : null;
    if (fresh) fetchedAt = Date.now();
    if (fresh && fresh.generated_at !== data.generated_at) {
      data = fresh;
      render();
    }
  } catch (err) {
    // offline for a moment: the next poll tries again
  }
}

function updateTimer() {
  if (!data.generated_at) return; // nothing loaded yet: claim nothing
  if (data.company && data.company.paused) {
    setText("sprint-timer", "Paused");
    setText("stat-next", "Paused");
    setText("stat-next-note", "The owner paused the sprints.");
    return;
  }
  const now = new Date();
  const slot = lastSlot(now);
  const next = slot + SLOT_HOURS * 3600 * 1000;
  const reported = Date.parse((data.company && data.company.last_sprint_at) || 0) >= slot;
  const minutes = (now.getTime() - slot) / 60000;
  // a late result still shows up: keep looking, but less often once the sprint's time is over
  if (!reported && !document.hidden && Date.now() - lastPoll > (minutes < RUN_MINUTES ? 30000 : 300000)) poll();
  if (!reported && minutes < RUN_MINUTES) {
    // the page cannot see a running sprint, only its result
    setText("sprint-timer", "Sprint due now");
    setText("stat-next", "Due now");
    setText("stat-next-note", `Planned for ${clock.format(slot)}. The result shows up here by itself.`);
    return;
  }
  const left = Math.max(0, Math.floor((next - now.getTime()) / 1000));
  const two = (n) => String(n).padStart(2, "0");
  const text = `${Math.floor(left / 3600)}:${two(Math.floor((left % 3600) / 60))}:${two(left % 60)}`;
  setText("sprint-timer", `Next sprint in ${text}`);
  setText("stat-next", text);
  const missed = !reported && fetchedAt > slot + RUN_MINUTES * 60000; // looked after its time was over
  setText("stat-next-note", `At ${clock.format(next)}.${missed ? ` No result came from the ${clock.format(slot)} sprint.` : ""}`);
}

setUpOffice();
load();
setInterval(updateTimer, 1000);
