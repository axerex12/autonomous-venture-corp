const $ = (id) => document.getElementById(id);
const PORTRAIT = 96;

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

const setText = (id, text) => { $(id).textContent = text; };
const money = (cents) => `$${((Number(cents) || 0) / 100).toFixed(2)}`;
// every time on the page is the visitor's own local time
const clock = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const when = (iso) => (Number.isNaN(Date.parse(iso)) ? "" : clock.format(new Date(iso)));

let data = { team: [], sprints: [], projects: [], diary: [], requests: [], score: {} };
let office = null;
let sprint = null;
let shown = "";
let zoom = 1;

function portrait(name, className) {
  const canvas = el("canvas", className);
  canvas.width = PORTRAIT;
  canvas.height = PORTRAIT;
  canvas.setAttribute("aria-hidden", "true");
  window.AVCOffice.paintPortrait(canvas, window.AVCRoster.person(name));
  return canvas;
}

const spoke = (name) => !!sprint && sprint.talk.some((m) => m.who === name);

// ---------------------------------------------------------------- the people

function renderTeam() {
  const row = (agent) => {
    const button = el("button", "worker");
    button.type = "button";
    button.dataset.name = agent.name;
    button.append(portrait(agent.name));
    const text = el("div", "worker-text");
    text.append(el("strong", "", agent.name), el("span", "", agent.about));
    button.append(text, el("span", spoke(agent.name) ? "pill good dot" : "pill wait dot", spoke(agent.name) ? "Spoke" : "Quiet"));
    button.addEventListener("click", () => openPerson(agent.name, true));
    return button;
  };
  $("team-list").replaceChildren(...data.team.map(row));
  setText("team-count", `${data.team.length} agents`);
  office.setTeam(data.team.map((a) => ({ profile: window.AVCRoster.person(a.name), worked: spoke(a.name) })));
}

function openPerson(name, byClick) {
  const agent = data.team.find((a) => a.name === name) || data.team[0];
  if (!agent) return;
  shown = agent.name;
  office.select(agent.name);
  renderFloor();
  document.querySelectorAll(".worker").forEach((row) => row.setAttribute("aria-pressed", String(row.dataset.name === agent.name)));
  const top = el("div", "agent-top");
  const who = el("div");
  who.append(el("div", "agent-name", agent.name), el("p", "sub", `Here since ${agent.joined}${agent.names && agent.names.length ? `, before as ${agent.names.join(", ")}` : ""}`));
  top.append(portrait(agent.name, "agent-portrait"), who);
  const about = el("div", "agent-part");
  about.append(el("div", "label", "In their own words"), el("p", "", agent.about));
  const said = data.sprints.flatMap((s) => s.talk.filter((m) => m.who === agent.name)).reverse().slice(0, 12);
  const list = el("ul", "timeline");
  said.forEach((m) => {
    const item = el("li");
    const head = el("div", "timeline-head");
    head.append(el("b", "", { talk: "Said", work: "Worked", check: "Tried it as a buyer" }[m.kind] || "Said"), el("time", "", when(m.at)));
    item.append(head, el("p", "", m.text.length > 400 ? `${m.text.slice(0, 399)}…` : m.text));
    list.append(item);
  });
  $("agent-body").replaceChildren(top, about, el("hr"), el("h3", "", "Newest first"), said.length ? list : el("p", "sub", "Nothing yet."));
  if (!byClick) return;
  window.AVCOkamiVoice.playSfx("click");
  $("agent-body").scrollTop = 0;
  if (window.matchMedia("(max-width: 960px)").matches) $("agent-card").scrollIntoView({ block: "start" });
}

function stepPerson(by) {
  const at = data.team.findIndex((a) => a.name === shown);
  openPerson(data.team[(at + by + data.team.length) % data.team.length].name, false);
}

// ---------------------------------------------------------------- the office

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
  box.style.height = zoom > 1 ? `${Math.round(box.clientWidth * (box.clientWidth < 560 ? 0.8 : 0.625))}px` : "";
  $("stage").style.width = `${zoom * 100}%`;
  box.scrollLeft = (box.scrollWidth - box.clientWidth) / 2;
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
  setText("spoken", $("bubble-layer").firstChild ? $("bubble-layer").firstChild.textContent : "");
}

function setUpOffice() {
  office = window.AVCOffice.create({
    canvas: $("office-canvas"),
    labelLayer: $("label-layer"),
    bubbleLayer: $("bubble-layer"),
    lineOf: (ev) => ev.text,
    onSelect: (profile) => openPerson(profile.name, true),
    onStep: showStep,
    onPlayState: (on) => setText("btn-play", on ? "Pause" : "Play the sprint"),
  });
  const on = (id, act) => $(id).addEventListener("click", act);
  on("btn-play", () => (office.playing ? office.pause() : office.play()));
  on("btn-prev", () => office.seekTo(office.index - 1));
  on("btn-next", () => office.seekTo(office.index + 1));
  on("floor-prev", () => { office.setFloor(office.floor - 1); renderFloor(); });
  on("floor-next", () => { office.setFloor(office.floor + 1); renderFloor(); });
  on("zoom-in", () => setZoom(zoom + 0.5));
  on("zoom-out", () => setZoom(zoom - 0.5));
  on("agent-prev", () => stepPerson(-1));
  on("agent-next", () => stepPerson(1));
  on("btn-refresh", load);
  on("btn-still", () => {
    office.still = !office.still;
    setText("btn-still", office.still ? "Start motion" : "Stop motion");
    $("btn-still").setAttribute("aria-pressed", String(office.still));
  });
  on("btn-voice", () => {
    const voice = window.AVCOkamiVoice.setEnabled(!window.AVCOkamiVoice.isEnabled());
    setText("btn-voice", voice ? "Voice on" : "Voice off");
    $("btn-voice").setAttribute("aria-pressed", String(voice));
    $("voice-volume").hidden = !voice;
  });
  $("voice-volume").addEventListener("input", (e) => window.AVCOkamiVoice.setVolume(e.target.value));
  $("step-scrubber").addEventListener("input", (e) => office.seekTo(Number(e.target.value)));
  $("speed-select").addEventListener("change", (e) => { office.speed = Number(e.target.value); });
  $("sprint-select").addEventListener("change", (e) => showSprint(e.target.value));
  setZoom($("stage-scroll").clientWidth < 560 ? 1.5 : 1);
  window.addEventListener("resize", () => setZoom(zoom));
}

// ---------------------------------------------------------------- one sprint

function showSprint(id) {
  sprint = data.sprints.find((s) => s.id === id) || data.sprints[data.sprints.length - 1] || null;
  const talk = sprint ? sprint.talk : [];
  $("talk").replaceChildren(...talk.map((m) => {
    if (m.who === "program") return el("li", "fact", m.text);
    const item = el("li");
    const words = el("div");
    words.append(el("strong", "", m.who), el("span", "sub", ` ${when(m.at)}`), el("p", "", m.text));
    if (m.looked && m.looked.length) words.append(el("p", "looked", `Looked up first: ${m.looked.join(" · ")}`));
    item.append(portrait(m.who), words);
    return item;
  }));
  setText("talk-sub", sprint ? `${when(sprint.at)}, ${talk.filter((m) => m.kind === "talk").length} messages` : "Nobody has talked yet.");
  office.loadEvents(talk.map((m) => ({ actor_role: m.who, title: "", text: m.text, kind: m.kind })));
  renderTeam();
  openPerson(shown || (data.team[0] || {}).name, false);
}

function renderRest() {
  if (data.name) setText("studio-name", `${data.name} at work`);
  setText("stat-online", data.score.working || 0);
  setText("stat-earned", money(data.score.earned_cents));
  const making = data.projects.filter((p) => p.status === "making" || p.status === "checked");
  setText("stat-making", making.length);
  setText("stat-making-note", making.map((p) => p.title).slice(0, 3).join(", "));
  const last = data.sprints[data.sprints.length - 1];
  setText("stat-last", last ? when(last.at) : "None yet");
  setText("stat-last-note", last ? `${last.talk.length} entries` : "");
  setText("updated-at", data.updated ? `Updated ${when(data.updated)}` : "No data");
  const names = { making: "Being made", checked: "Passed its check", listed: "Online", retired: "Taken offline or dropped" };
  $("products").replaceChildren(...(data.projects.length ? data.projects.slice().reverse().map((p) => {
    const card = el("article", "inset");
    const head = el("div", "card-head");
    head.append(el("h3", "", p.title), el("span", p.status === "listed" ? "pill good" : "pill", `${names[p.status]} · ${p.price}`));
    card.append(head, el("p", "", p.text));
    if (p.status === "listed") {
      const link = el("a", "", "Open it");
      link.href = p.path;
      card.append(link);
    }
    if (p.check) card.append(el("p", "sub", p.check));
    return card;
  }) : [el("p", "sub", "Nothing yet.")]));
  $("diary").replaceChildren(...(data.diary.length ? data.diary.slice().reverse().map((d) => el("p", "inset", d)) : [el("p", "sub", "Nothing yet.")]));
  $("requests").replaceChildren(...(data.requests.length ? data.requests.map((r) => {
    const card = el("article", "inset");
    card.append(el("h3", "", r.title), el("p", "", `${r.who}: ${r.text}`), el("p", "sub", { open: "No answer yet", yes: "The owner said yes", no: "The owner said no" }[r.status]));
    return card;
  }) : [el("p", "sub", "Nothing.")]));
}

async function load() {
  try {
    const answer = await fetch(`data.json?t=${Date.now()}`);
    if (!answer.ok) throw new Error(String(answer.status));
    data = await answer.json();
    $("notice").hidden = true;
  } catch (error) {
    $("notice").hidden = false;
    setText("notice", "There is nothing to show yet, or it could not be loaded. Try the refresh button at the top.");
  }
  data.team.forEach(window.AVCRoster.meet);
  $("sprint-select").replaceChildren(...data.sprints.slice().reverse().map((s) => {
    const option = el("option", "", when(s.at));
    option.value = s.id;
    return option;
  }));
  renderRest();
  showSprint(sprint && sprint.id);
}

setUpOffice();
load();
