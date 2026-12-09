function fmtMoney(cents) {
  return `$${((cents || 0) / 100).toFixed(2)}`;
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

async function loadDashboard() {
  try {
    const res = await fetch("./data/dashboard.json", { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    render(data);
  } catch (err) {
    document.getElementById("meta-line").textContent =
      "No dashboard.json snapshot found yet. Run `avc sprint --dry-run --mock-llm` to generate one.";
  }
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
      box.appendChild(el("div", "item-head", `${s.name || "Specialist"} [${stage}]`));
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
      box.appendChild(
        el(
          "div",
          "item-head",
          `${m.specialist_name ? `${m.specialist_name} (${m.role})` : m.role} — Round ${m.round_number}`
        )
      );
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

loadDashboard();
