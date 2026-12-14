(function () {
  const WIDTH = 480;
  const HEIGHT = 270;
  const MIN_FRAME_MS = 1000 / 24;

  const ROOM_SEATS = {
    research_desk: [{ x: 76, y: 90 }],
    whiteboard: [
      { x: 224, y: 58 },
      { x: 254, y: 58 },
    ],
    boardroom: [
      { x: 240, y: 94 },
      { x: 176, y: 114 },
      { x: 176, y: 142 },
      { x: 304, y: 114 },
      { x: 304, y: 142 },
      { x: 215, y: 160 },
      { x: 265, y: 160 },
      { x: 240, y: 160 },
    ],
    builder_desk: [
      { x: 78, y: 212 },
      { x: 122, y: 212 },
    ],
    growth_desk: [
      { x: 234, y: 216 },
      { x: 274, y: 216 },
    ],
    qa_lab: [
      { x: 382, y: 204 },
      { x: 416, y: 204 },
    ],
    gpu_rack: [{ x: 400, y: 74 }],
    coffee_nook: [
      { x: 422, y: 136 },
      { x: 446, y: 142 },
    ],
    entrance: [{ x: 452, y: 246 }],
  };

  const DESK_ROOMS = new Set(["research_desk", "builder_desk", "growth_desk", "qa_lab"]);

  const ACTION_DISPLAY = {
    launch_venture: "Launch Venture",
    advance_venture: "Advance Venture",
    self_improve: "Self-Improve",
    request_deep_think: "Deep-Think Request",
    request_human_help: "Ask Owner",
    hold_and_monitor: "Hold & Monitor",
    reinvest_treasury: "Reinvest",
    retire_venture: "Retire Venture",
    hire_specialist: "Hire Specialist",
    fire_specialist: "Fire Specialist",
  };

  function clamp(v, lo, hi) {
    return Math.max(lo, Math.min(hi, v));
  }

  function prefersReducedMotion() {
    return typeof window !== "undefined"
      && typeof window.matchMedia === "function"
      && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  }

  function stripMarkdown(raw) {
    return String(raw || "")
      .replace(/```[\s\S]*?```/g, " ")
      .replace(/[#*`>]/g, "")
      .replace(/\s+/g, " ")
      .trim();
  }

  function extractShortBubbleLine(ev) {
    if (!ev) return "";
    if (ev.metadata && typeof ev.metadata.summary === "string" && ev.metadata.summary.trim()) {
      const s = stripMarkdown(ev.metadata.summary);
      return s.length > 115 ? `${s.slice(0, 114)}…` : s;
    }
    const clean = stripMarkdown(ev.text || ev.title || "");
    if (!clean) return stripMarkdown(ev.title || "");
    const sentenceMatch = clean.match(/^(.{18,120}?[.!?])(\s|$)/);
    const first = sentenceMatch ? sentenceMatch[1] : clean;
    return first.length > 115 ? `${first.slice(0, 114)}…` : first;
  }

  function formatActionStamp(ev, isDryRun, outcomeSummary) {
    const text = String(ev.text || "");
    const isDryRunAction = isDryRun && (
      /^Dry-run:/i.test(text)
      || ev.kind === "gpu_queue"
      || ev.kind === "self_improve"
      || ev.kind === "publish"
      || (ev.kind === "sprint_end" && /^Dry-run:/i.test(String(outcomeSummary || "")))
    );
    if (ev.kind === "qa_veto") return "QA veto";
    if (ev.kind === "qa_pass") return "QA passed";
    if (ev.kind === "roster_hire") return "Hired";
    if (ev.kind === "roster_fire" || ev.kind === "roster_retire") return "Departed";
    if (ev.kind === "gpu_queue") return isDryRun ? "Practice run: queued only" : "GPU job queued";
    if (isDryRunAction) return "Skipped: practice run";
    if (ev.kind === "sprint_start") return "Sprint started";
    if (ev.kind === "build_step" || ev.kind === "plan_spec") return "Built";
    if (ev.kind === "repair_pass") return "Repair pass";
    if (ev.kind === "publish") return "Published";
    return stripMarkdown(ev.title || ev.kind || "Action").slice(0, 32);
  }

  function classifyChapter(ev) {
    if (!ev) return "research";
    const kind = String(ev.kind || "");
    const title = String(ev.title || "").toLowerCase();
    if (kind === "research_signals" && title.includes("second person")) return "second_person";
    if (kind === "sprint_start" || kind === "research_signals" || kind === "specialist_work" || kind === "research_brief") {
      return "research";
    }
    if (kind === "debate_turn") return "debate";
    if (["decision", "roster_hire", "roster_fire", "roster_retire", "human_request", "gpu_queue", "self_improve"].includes(kind)) {
      return "decision";
    }
    if (["plan_spec", "build_step", "repair_pass"].includes(kind)) return "build";
    if (["qa_check", "qa_pass", "qa_veto", "publish"].includes(kind)) return "qa";
    if (kind === "sprint_end") return "end";
    return "research";
  }

  const CHAPTER_LABELS = {
    research: "Research",
    second_person: "2nd Person",
    debate: "Debate",
    decision: "Decision",
    build: "Build",
    qa: "QA",
    end: "End",
  };

  class PixelOfficeEngine {
    constructor(options) {
      this.canvas = options.canvas;
      this.ctx = this.canvas.getContext("2d");
      this.ctx.imageSmoothingEnabled = false;
      this.labelLayer = options.labelLayer || null;
      this.bubbleLayer = options.bubbleLayer || null;
      this.captionEl = options.captionEl || null;
      this.paEl = options.paEl || null;

      this.onStepChange = options.onStepChange || function () {};
      this.onSprintLoaded = options.onSprintLoaded || function () {};
      this.onSelectCharacter = options.onSelectCharacter || function () {};
      this.onSelectWhiteboard = options.onSelectWhiteboard || function () {};
      this.onSelectGpuRack = options.onSelectGpuRack || function () {};
      this.onPlayStateChange = options.onPlayStateChange || function () {};

      this.bgCanvas = document.createElement("canvas");
      this.bgCanvas.width = WIDTH;
      this.bgCanvas.height = HEIGHT;
      this.bakeBackground();

      this.actors = new Map();
      this.events = [];
      this.stepDurations = [];
      this.chapters = [];
      this.currentIndex = -1;
      this.playing = false;
      this.speed = 1;
      this.ecoPaused = false;
      this.isDryRun = true;
      this.sprintOutcomeSummary = "";

      this.particles = [];
      this.activeBubble = null;
      this.pendingSpeech = null;
      this.actorLabelEls = new Map();
      this.wbProjectEl = null;
      this.peopleMeterEl = null;
      this.stepAdvanceAt = 0;
      this.idleTimer = 0;
      this.gpuQueuedCount = 0;
      this.whiteboardLabel = "READY";
      this.peopleFound = null;
      this.tick = 0;
      this.lastFrameTime = 0;
      this.rafId = null;

      this.initLabels();
      this.syncBaseCast([]);
      this.bindEvents();
      this.startLoop();
    }

    initLabels() {
      if (!this.labelLayer) return;
      this.labelLayer.replaceChildren();
      this.actorLabelEls.clear();

      const wb = document.createElement("div");
      wb.className = "wb-overlay";
      const wbHead = document.createElement("div");
      wbHead.className = "wb-heading";
      wbHead.textContent = "STRATEGY BOARD";
      const wbProj = document.createElement("div");
      wbProj.className = "wb-project";
      wbProj.textContent = this.whiteboardLabel || "READY";
      const meter = document.createElement("div");
      meter.className = "wb-people-meter";
      wb.appendChild(wbHead);
      wb.appendChild(wbProj);
      wb.appendChild(meter);
      this.labelLayer.appendChild(wb);
      this.wbProjectEl = wbProj;
      this.peopleMeterEl = meter;
      this.updatePeopleMeter(null);

      const zones = [
        { text: "RESEARCH", x: 15.8, y: 19.5 },
        { text: "GPU RACK", x: 91.5, y: 24.5 },
        { text: "COFFEE", x: 91.5, y: 33.5 },
        { text: "BOARDROOM", x: 50.0, y: 64.5 },
        { text: "BUILD LAB", x: 18.5, y: 85.5 },
        { text: "GROWTH", x: 50.5, y: 86.0 },
        { text: "QA LAB", x: 81.0, y: 83.0 },
        { text: "DOOR", x: 94.5, y: 88.0 },
      ];
      zones.forEach((z) => {
        const tag = document.createElement("div");
        tag.className = "zone-label";
        tag.textContent = z.text;
        tag.style.left = `${z.x}%`;
        tag.style.top = `${z.y}%`;
        this.labelLayer.appendChild(tag);
      });
    }

    updatePeopleMeter(count) {
      if (!this.peopleMeterEl) return;
      this.peopleMeterEl.replaceChildren();
      const label = document.createElement("span");
      label.className = "wb-meter-text";
      if (count === null || count === undefined) {
        label.textContent = "Need 2 people";
      } else {
        label.textContent = `${count}/2 people`;
      }
      this.peopleMeterEl.appendChild(label);
      for (let i = 0; i < 2; i += 1) {
        const dot = document.createElement("span");
        const filled = typeof count === "number" && i < count;
        dot.className = `wb-meter-dot${filled ? " filled" : ""}`;
        this.peopleMeterEl.appendChild(dot);
      }
    }

    syncActorLabels() {
      if (!this.labelLayer) return;
      for (const [id, tag] of this.actorLabelEls.entries()) {
        const actor = this.actors.get(id);
        if (!actor || actor.exited) {
          tag.remove();
          this.actorLabelEls.delete(id);
        }
      }
      for (const actor of this.actors.values()) {
        if (actor.exited) continue;
        let tag = this.actorLabelEls.get(actor.id);
        const firstName = actor.profile.name.split(" ")[0];
        if (!tag) {
          tag = document.createElement("div");
          tag.className = "actor-tag";
          this.labelLayer.appendChild(tag);
          this.actorLabelEls.set(actor.id, tag);
        }
        if (tag.textContent !== firstName) {
          tag.textContent = firstName;
        }
        tag.style.borderColor = actor.profile.look.accent || "#355c7d";
        tag.style.left = `${(actor.x / WIDTH) * 100}%`;
        tag.style.top = `${((actor.y + 5) / HEIGHT) * 100}%`;
      }
    }

    showVetoStamp(x, y) {
      if (!this.labelLayer) return;
      const stamp = document.createElement("div");
      stamp.className = "veto-stamp";
      stamp.textContent = "QA VETO";
      stamp.style.left = `${clamp((x / WIDTH) * 100, 14, 86)}%`;
      stamp.style.top = `${clamp(((y - 24) / HEIGHT) * 100, 14, 84)}%`;
      this.labelLayer.appendChild(stamp);
      setTimeout(() => stamp.remove(), 1800);
    }

    bindEvents() {
      document.addEventListener("visibilitychange", () => {
        if (document.hidden) {
          this.lastFrameTime = 0;
        } else if (!this.rafId) {
          this.startLoop();
        }
      });

      this.canvas.addEventListener("click", (e) => {
        const rect = this.canvas.getBoundingClientRect();
        const px = ((e.clientX - rect.left) / rect.width) * WIDTH;
        const py = ((e.clientY - rect.top) / rect.height) * HEIGHT;

        const list = Array.from(this.actors.values())
          .filter((a) => !a.exited)
          .sort((a, b) => b.y - a.y);
        for (const actor of list) {
          if (Math.abs(px - actor.x) <= 12 && py >= actor.y - 26 && py <= actor.y + 6) {
            if (window.AVCOkamiVoice) {
              window.AVCOkamiVoice.playSfx("click");
            }
            this.onSelectCharacter(actor.profile, actor);
            return;
          }
        }

        if (px >= 182 && px <= 298 && py >= 6 && py <= 44) {
          this.onSelectWhiteboard();
          return;
        }

        if (px >= 412 && px <= 468 && py >= 10 && py <= 64) {
          this.onSelectGpuRack();
        }
      });
    }

    bakeBackground() {
      const c = this.bgCanvas.getContext("2d");
      c.imageSmoothingEnabled = false;

      // Warm daylight plaster wall
      c.fillStyle = "#e8e1d3";
      c.fillRect(0, 0, WIDTH, 44);
      c.fillStyle = "#cfc4b0";
      c.fillRect(0, 40, WIDTH, 4);

      // Sunlit office window (left)
      c.fillStyle = "#cbe0eb";
      c.fillRect(24, 8, 96, 26);
      c.fillStyle = "#e5f0f5";
      c.fillRect(26, 10, 42, 10);
      c.fillStyle = "#a3bfae";
      c.fillRect(26, 26, 92, 6);
      c.fillStyle = "#8ca999";
      c.fillRect(42, 22, 14, 4);
      c.fillRect(86, 21, 18, 5);
      c.strokeStyle = "#8c7b65";
      c.lineWidth = 2;
      c.strokeRect(24, 8, 96, 26);
      c.fillStyle = "#8c7b65";
      c.fillRect(71, 8, 2, 26);

      // Strategy Whiteboard (center wall)
      c.fillStyle = "#948977";
      c.fillRect(184, 7, 112, 30);
      c.fillStyle = "#fcfaf5";
      c.fillRect(187, 10, 106, 24);
      c.fillStyle = "#b8ab96";
      c.fillRect(190, 37, 100, 2);

      // Potted plants
      const drawPlant = (x, y) => {
        c.fillStyle = "#b4532a";
        c.fillRect(x - 5, y - 6, 10, 7);
        c.fillStyle = "#2f6b55";
        c.fillRect(x - 7, y - 14, 14, 8);
        c.fillStyle = "#4d8b70";
        c.fillRect(x - 4, y - 18, 8, 6);
      };

      // Warm oak plank floor
      for (let y = 44; y < HEIGHT; y += 12) {
        c.fillStyle = (y / 12) % 2 === 0 ? "#dac7ab" : "#d3bf9f";
        c.fillRect(0, y, WIDTH, 12);
        c.fillStyle = "#c4af8f";
        c.fillRect(0, y + 11, WIDTH, 1);
      }

      // Soft sunlight patches from the left window
      c.fillStyle = "rgba(255, 249, 232, 0.25)";
      c.fillRect(26, 48, 86, 44);

      // Sage boardroom rug
      c.fillStyle = "#9eb4a6";
      c.fillRect(148, 78, 184, 92);
      c.fillStyle = "#b7c7bd";
      c.fillRect(152, 82, 176, 84);

      // Oak conference table
      c.fillStyle = "#6e472b";
      c.fillRect(192, 106, 96, 36);
      c.fillStyle = "#8c5f3c";
      c.fillRect(194, 108, 92, 30);
      c.fillStyle = "#fcfaf5";
      c.fillRect(212, 116, 4, 4);
      c.fillRect(262, 124, 4, 4);
      c.fillStyle = "#355c7d";
      c.fillRect(234, 114, 12, 8);

      // Research Desk (top-left)
      c.fillStyle = "#9c7a56";
      c.fillRect(38, 66, 76, 22);
      c.fillStyle = "#3b4248";
      c.fillRect(46, 62, 18, 12);
      c.fillRect(68, 62, 18, 12);
      c.fillStyle = "#d9ece4";
      c.fillRect(48, 64, 14, 8);
      c.fillRect(70, 64, 14, 8);

      // Builder Desk (bottom-left)
      c.fillStyle = "#9c7a56";
      c.fillRect(42, 190, 96, 24);
      c.fillStyle = "#3b4248";
      c.fillRect(52, 184, 22, 14);
      c.fillRect(78, 184, 22, 14);
      c.fillStyle = "#d5e4ee";
      c.fillRect(54, 186, 18, 10);
      c.fillStyle = "#e6dfd2";
      c.fillRect(80, 186, 18, 10);

      // Growth Desk (bottom-center)
      c.fillStyle = "#9c7a56";
      c.fillRect(200, 194, 84, 22);
      c.fillStyle = "#3b4248";
      c.fillRect(224, 188, 22, 14);
      c.fillStyle = "#f2e2c4";
      c.fillRect(226, 190, 18, 10);

      // QA Lab Bench (bottom-right)
      c.fillStyle = "#94746a";
      c.fillRect(348, 184, 82, 22);
      c.fillStyle = "#3b4248";
      c.fillRect(362, 178, 20, 14);
      c.fillStyle = "#f3d8d8";
      c.fillRect(364, 180, 16, 10);
      c.fillStyle = "#9f2f2f";
      c.fillRect(396, 190, 10, 6);

      // GPU Server Rack (top-right)
      c.fillStyle = "#48515a";
      c.fillRect(416, 12, 46, 48);
      c.strokeStyle = "#343b42";
      c.lineWidth = 1;
      c.strokeRect(416, 12, 46, 48);
      for (let sy = 16; sy < 56; sy += 8) {
        c.fillStyle = "#2d3339";
        c.fillRect(420, sy, 38, 6);
      }

      // Coffee Nook (middle-right)
      c.fillStyle = "#9c7a56";
      c.fillRect(414, 104, 52, 22);
      c.fillStyle = "#3b4248";
      c.fillRect(424, 96, 16, 14);
      c.fillStyle = "#b4532a";
      c.fillRect(428, 100, 8, 4);
      c.fillStyle = "#fcfaf5";
      c.fillRect(446, 108, 6, 6);

      // Entrance Mat (bottom-right corner)
      c.fillStyle = "#8a765c";
      c.fillRect(436, 248, 36, 16);
      c.fillStyle = "#2f6b55";
      c.fillRect(438, 250, 32, 3);

      drawPlant(18, 68);
      drawPlant(140, 60);
      drawPlant(344, 60);
      drawPlant(18, 248);
    }

    syncBaseCast(specialists) {
      const activeIds = new Set();
      const coreRoles = ["CEO", "RESEARCHER", "BUILDER", "GROWTH", "QA_CRITIC"];
      coreRoles.forEach((role, idx) => {
        const profile = window.AVCRoster.getCoreCharacter(role);
        activeIds.add(profile.id);
        const seat = this.seatFor(profile.homeRoom, 0);
        if (!this.actors.has(profile.id)) {
          this.actors.set(profile.id, {
            id: profile.id,
            profile,
            x: seat.x,
            y: seat.y,
            targetX: seat.x,
            targetY: seat.y,
            room: profile.homeRoom,
            facing: "down",
            mood: "neutral",
            frameOffset: idx * 7,
            isSpecialist: false,
            carryingBox: false,
            leaving: false,
            exited: false,
          });
        } else {
          const existing = this.actors.get(profile.id);
          existing.profile = profile;
          existing.exited = false;
        }
      });

      (specialists || []).forEach((spec, idx) => {
        if (!spec || spec.active === false) return;
        const profile = window.AVCRoster.resolveCharacter(
          "SPECIALIST",
          spec.name,
          spec.specialty_stage
        );
        activeIds.add(profile.id);
        if (!this.actors.has(profile.id)) {
          const seat = this.seatFor(profile.homeRoom, idx + 1);
          this.actors.set(profile.id, {
            id: profile.id,
            profile,
            x: seat.x,
            y: seat.y,
            targetX: seat.x,
            targetY: seat.y,
            room: profile.homeRoom,
            facing: "down",
            mood: "neutral",
            frameOffset: (idx + 5) * 7,
            isSpecialist: true,
            carryingBox: false,
            leaving: false,
            exited: false,
          });
        }
      });

      for (const [id, actor] of this.actors.entries()) {
        if (actor.isSpecialist && !activeIds.has(id) && !actor.leaving) {
          this.actors.delete(id);
        }
      }
    }

    seatFor(room, slotIndex) {
      const list = ROOM_SEATS[room] || ROOM_SEATS.boardroom;
      return list[slotIndex % list.length];
    }

    ensureActorForEvent(ev) {
      const isSpec = Boolean(ev.specialist_name);
      const profile = window.AVCRoster.resolveCharacter(
        ev.actor_role,
        ev.specialist_name,
        null
      );
      if (!this.actors.has(profile.id)) {
        const door = ROOM_SEATS.entrance[0];
        this.actors.set(profile.id, {
          id: profile.id,
          profile,
          x: door.x,
          y: door.y,
          targetX: door.x,
          targetY: door.y,
          room: "entrance",
          facing: "left",
          mood: "excited",
          frameOffset: 3,
          isSpecialist: isSpec,
          carryingBox: false,
          leaving: false,
          exited: false,
        });
      }
      const actor = this.actors.get(profile.id);
      actor.exited = false;
      return actor;
    }

    computeTimeline(events) {
      if (!events || events.length === 0) {
        this.stepDurations = [];
        this.chapters = [];
        return;
      }

      const raw = events.map((ev) => {
        const ms = Number(ev.duration_ms || 0);
        const textLen = String(ev.text || ev.title || "").length;
        const textWeight = clamp(2400 + textLen * 14, 2400, 5200);
        const durWeight = ms > 0 ? Math.sqrt(ms) * 16 : 0;
        return Math.max(textWeight, durWeight);
      });

      const rawSum = raw.reduce((a, b) => a + b, 0) || 1;
      let scaled = raw;
      if (events.length >= 8) {
        const targetTotal = clamp(rawSum, 70000, 165000);
        const factor = targetTotal / rawSum;
        scaled = raw.map((d) => clamp(Math.round(d * factor), 2200, 14000));
      } else {
        scaled = raw.map((d) => clamp(Math.round(d), 2600, 6000));
      }
      this.stepDurations = scaled;

      const chapters = [];
      const seen = new Map();
      events.forEach((ev, idx) => {
        const chId = classifyChapter(ev);
        if (!seen.has(chId)) {
          const entry = {
            id: chId,
            label: CHAPTER_LABELS[chId] || chId,
            firstIndex: idx,
            lastIndex: idx,
            count: 1,
          };
          seen.set(chId, entry);
          chapters.push(entry);
        } else {
          const entry = seen.get(chId);
          entry.lastIndex = idx;
          entry.count += 1;
        }
      });
      this.chapters = chapters;
    }

    getChapters() {
      return this.chapters;
    }

    loadSprint(sprint, ventures, companyConfig, gpuQueue, isDryRun) {
      this.isDryRun = isDryRun !== undefined ? Boolean(isDryRun) : true;
      this.sprintOutcomeSummary = sprint && sprint.outcome_summary ? String(sprint.outcome_summary) : "";
      this.syncBaseCast(companyConfig && companyConfig.specialists ? companyConfig.specialists : []);
      this.gpuQueuedCount = (gpuQueue || []).filter((j) => j && (j.status === "queued" || j.status === "running")).length;
      this.events = window.AVCRoster.synthesizeSprintEvents(sprint, ventures);
      this.computeTimeline(this.events);
      this.currentIndex = -1;
      this.activeBubble = null;
      this.pendingSpeech = null;
      this.clearBubbleDOM();
      this.hidePA();
      this.particles = [];
      this.peopleFound = null;
      this.updatePeopleMeter(null);

      this.whiteboardLabel = (sprint && sprint.decision && (sprint.decision.title || sprint.decision.improve_title || ACTION_DISPLAY[sprint.decision.action] || sprint.decision.action))
        ? String(sprint.decision.title || sprint.decision.improve_title || ACTION_DISPLAY[sprint.decision.action] || sprint.decision.action).slice(0, 20)
        : "SPRINT";
      if (this.wbProjectEl) {
        this.wbProjectEl.textContent = this.whiteboardLabel;
      }

      this.syncActorLabels();
      this.setPlaying(false);
      this.onSprintLoaded(this.events, this.chapters);
      if (this.events.length > 0) {
        this.applyEvent(0, true);
      }
    }

    setPlaying(next) {
      this.playing = Boolean(next);
      if (this.playing) {
        this.stepAdvanceAt = performance.now() + this.computeStepDuration(this.currentIndex);
      }
      this.onPlayStateChange(this.playing);
    }

    setSpeed(mult) {
      this.speed = Math.max(0.5, Math.min(4, Number(mult) || 1));
    }

    setEcoPaused(paused) {
      this.ecoPaused = Boolean(paused);
    }

    play() {
      if (this.events.length === 0) return;
      if (this.currentIndex >= this.events.length - 1) {
        this.seekTo(0);
      }
      this.setPlaying(true);
    }

    pause() {
      this.setPlaying(false);
    }

    stepNext() {
      if (this.currentIndex < this.events.length - 1) {
        this.applyEvent(this.currentIndex + 1, false);
      } else {
        this.setPlaying(false);
      }
    }

    stepPrev() {
      if (this.currentIndex > 0) {
        this.applyEvent(this.currentIndex - 1, true);
      }
    }

    seekTo(idx) {
      if (this.events.length === 0) return;
      const clamped = clamp(idx, 0, this.events.length - 1);
      this.applyEvent(clamped, true);
    }

    computeStepDuration(idx) {
      const baseMs = (this.stepDurations && this.stepDurations[idx]) ? this.stepDurations[idx] : 3200;
      return baseMs / this.speed;
    }

    hidePA() {
      if (!this.paEl) return;
      this.paEl.classList.add("hidden");
      this.paEl.textContent = "";
    }

    showPA(ev) {
      if (!this.paEl) return;
      const msg = extractShortBubbleLine(ev);
      this.paEl.textContent = `Office PA — ${msg}`;
      this.paEl.classList.remove("hidden");
    }

    updatePeopleProgressUpTo(idx) {
      let found = null;
      for (let i = 0; i <= idx; i += 1) {
        const e = this.events[i];
        if (!e) continue;
        const text = String(e.text || "");
        const m = text.match(/has\s+(\d+)\s+verified\s+quote/i);
        if (m) {
          found = Number(m[1]);
        } else if (e.kind === "decision" && e.metadata && e.metadata.action === "launch_venture") {
          found = 2;
        }
      }
      this.peopleFound = found;
      this.updatePeopleMeter(found);
    }

    applyEvent(idx, silent) {
      if (idx < 0 || idx >= this.events.length) return;
      this.currentIndex = idx;
      const ev = this.events[idx];
      const reduced = prefersReducedMotion();
      const isSystem = window.AVCRoster && window.AVCRoster.isSystemNoticeEvent(ev);

      this.updatePeopleProgressUpTo(idx);

      if (isSystem) {
        this.pendingSpeech = null;
        this.clearBubbleDOM();
        this.activeBubble = null;
        this.showPA(ev);
        if (this.captionEl) {
          this.captionEl.textContent = `[${idx + 1}/${this.events.length}] Office PA: ${ev.title || "AVC check"}`;
        }
        this.stepAdvanceAt = performance.now() + this.computeStepDuration(idx);
        this.onStepChange(idx, ev, this.events, this.chapters);
        return;
      }

      this.hidePA();
      const actor = this.ensureActorForEvent(ev);

      const roleSlotMap = { CEO: 0, RESEARCHER: 1, BUILDER: 2, GROWTH: 3, QA_CRITIC: 4 };
      const slot = roleSlotMap[ev.actor_role] !== undefined ? roleSlotMap[ev.actor_role] : 5;
      let targetRoom = ev.room || actor.profile.homeRoom;
      if (ev.kind === "decision" && ev.actor_role === "CEO") {
        targetRoom = "whiteboard";
      }
      const targetSeat = this.seatFor(targetRoom, slot);
      actor.targetX = targetSeat.x;
      actor.targetY = targetSeat.y;
      actor.room = targetRoom;
      actor.mood = ev.mood || "neutral";

      if (reduced || silent) {
        actor.x = targetSeat.x;
        actor.y = targetSeat.y;
        actor.moving = false;
      }

      if (ev.room === "boardroom" && (ev.kind === "debate_turn" || ev.kind === "decision")) {
        ["CEO", "RESEARCHER", "BUILDER", "GROWTH", "QA_CRITIC"].forEach((role, i) => {
          const member = this.actors.get(role);
          if (member && member.id !== actor.id) {
            const s = this.seatFor("boardroom", i);
            member.targetX = s.x;
            member.targetY = s.y;
            member.room = "boardroom";
            member.mood = "neutral";
            if (reduced || silent) {
              member.x = s.x;
              member.y = s.y;
              member.moving = false;
            }
          }
        });
      }

      if (ev.kind === "roster_hire") {
        const door = ROOM_SEATS.entrance[0];
        if (!silent && !reduced) {
          actor.x = door.x;
          actor.y = door.y;
        }
        actor.carryingBox = false;
        actor.leaving = false;
        actor.exited = false;
        const desk = this.seatFor(actor.profile.homeRoom || "builder_desk", 1);
        actor.targetX = desk.x;
        actor.targetY = desk.y;
        actor.room = actor.profile.homeRoom || "builder_desk";
        if (!silent && window.AVCOkamiVoice) window.AVCOkamiVoice.playSfx("hire");
      } else if (ev.kind === "roster_fire" || ev.kind === "roster_retire") {
        actor.carryingBox = true;
        actor.leaving = true;
        const door = ROOM_SEATS.entrance[0];
        actor.targetX = door.x;
        actor.targetY = door.y;
        actor.room = "entrance";
        if (!silent && window.AVCOkamiVoice) window.AVCOkamiVoice.playSfx(ev.kind === "roster_fire" ? "fire" : "retire");
      } else if (ev.kind === "qa_veto") {
        this.showVetoStamp(actor.targetX, actor.targetY);
        if (!silent && window.AVCOkamiVoice) window.AVCOkamiVoice.playSfx("qa_veto");
      } else if (ev.kind === "qa_pass" || ev.kind === "publish") {
        if (!reduced) {
          this.spawnConfetti(actor.targetX, actor.targetY - 16, ev.kind === "publish" ? 24 : 14);
        }
        if (!silent && window.AVCOkamiVoice) window.AVCOkamiVoice.playSfx(ev.kind);
      } else if (ev.kind === "decision" && !silent && window.AVCOkamiVoice) {
        window.AVCOkamiVoice.playSfx("decision");
      }

      if (ev.kind === "decision" && ev.metadata) {
        const act = ACTION_DISPLAY[ev.metadata.action] || ev.metadata.action || "";
        const ttl = ev.metadata.title || act;
        if (ttl) {
          this.whiteboardLabel = String(ttl).slice(0, 20);
          if (this.wbProjectEl) {
            this.wbProjectEl.textContent = this.whiteboardLabel;
          }
        }
      }

      const distToSeat = Math.hypot(actor.targetX - actor.x, actor.targetY - actor.y);
      if (!silent && !reduced && distToSeat > 6 && ev.kind !== "roster_fire" && ev.kind !== "roster_retire") {
        this.clearBubbleDOM();
        this.activeBubble = null;
        this.pendingSpeech = {
          actorId: actor.id,
          ev,
          silent: Boolean(silent),
          deadlineAt: performance.now() + (1400 / this.speed),
        };
      } else {
        this.pendingSpeech = null;
        this.showBubbleForEvent(actor, ev, silent || reduced);
      }

      if (this.captionEl) {
        this.captionEl.textContent = `[${idx + 1}/${this.events.length}] ${actor.profile.name} (${actor.profile.title}): ${ev.title || ev.kind}`;
      }
      this.stepAdvanceAt = performance.now() + this.computeStepDuration(idx);
      this.onStepChange(idx, ev, this.events, this.chapters);
    }

    spawnConfetti(cx, cy, count) {
      const colors = ["#2f6b55", "#b4532a", "#355c7d", "#9c6f26", "#6b8e7b"];
      for (let i = 0; i < count; i += 1) {
        this.particles.push({
          x: cx,
          y: cy,
          vx: (Math.random() - 0.5) * 2.4,
          vy: -Math.random() * 2.2 - 0.5,
          color: colors[i % colors.length],
          life: 36 + Math.floor(Math.random() * 20),
        });
      }
    }

    clearBubbleDOM() {
      if (this.bubbleLayer) {
        this.bubbleLayer.replaceChildren();
      }
    }

    showBubbleForEvent(actor, ev, silent) {
      this.clearBubbleDOM();
      if (!this.bubbleLayer || ev.bubble_type === "none") {
        this.activeBubble = null;
        return;
      }

      if (ev.bubble_type === "action") {
        const stampText = formatActionStamp(ev, this.isDryRun, this.sprintOutcomeSummary);
        const wrap = document.createElement("div");
        wrap.className = "office-bubble action-bubble";
        const speaker = document.createElement("div");
        speaker.className = "bubble-speaker";
        speaker.style.color = actor.profile.look.accent || "#355c7d";
        speaker.textContent = actor.profile.name.split(" ")[0];
        const chip = document.createElement("div");
        chip.className = "action-stamp-chip";
        chip.textContent = stampText;
        wrap.appendChild(speaker);
        wrap.appendChild(chip);
        this.bubbleLayer.appendChild(wrap);
        this.activeBubble = {
          actorId: actor.id,
          el: wrap,
          bodyEl: chip,
          fullText: stampText,
          charIdx: stampText.length,
          nextCharAt: performance.now(),
          nonSpaceCount: 0,
          silent: true,
        };
        this.positionBubble();
        return;
      }

      const shortLine = extractShortBubbleLine(ev);
      const wrap = document.createElement("div");
      const kindClass = ev.bubble_type === "thought" ? "thought-bubble" : "okami-bubble";
      let reactClass = "";
      if (!prefersReducedMotion()) {
        if (ev.kind === "qa_veto" || ev.mood === "veto" || ev.mood === "alert") {
          reactClass = " react-shake";
        } else if (ev.mood === "celebrating" || ev.mood === "excited") {
          reactClass = " react-bounce";
        }
      }
      wrap.className = `office-bubble ${kindClass}${ev.mood === "veto" ? " veto" : ""}${reactClass}`;

      const header = document.createElement("div");
      header.className = "bubble-speaker";
      header.style.color = actor.profile.look.accent || "#355c7d";
      header.textContent = `${actor.profile.name} · ${actor.profile.title}`;
      wrap.appendChild(header);

      const body = document.createElement("div");
      body.className = "bubble-text";
      body.textContent = silent ? shortLine : "";
      wrap.appendChild(body);

      this.bubbleLayer.appendChild(wrap);
      this.activeBubble = {
        actorId: actor.id,
        el: wrap,
        bodyEl: body,
        fullText: shortLine,
        charIdx: silent ? shortLine.length : 0,
        nextCharAt: performance.now() + 45,
        nonSpaceCount: 0,
        silent: Boolean(silent),
      };
      this.positionBubble();
    }

    positionBubble() {
      if (!this.activeBubble) return;
      const actor = this.actors.get(this.activeBubble.actorId);
      if (!actor) return;
      const pctX = clamp((actor.x / WIDTH) * 100, 24, 76);
      const flipBelow = actor.y < 125;
      this.activeBubble.el.classList.toggle("below", flipBelow);
      const pctY = flipBelow
        ? clamp(((actor.y + 18) / HEIGHT) * 100, 18, 86)
        : clamp(((actor.y - 26) / HEIGHT) * 100, 16, 84);
      this.activeBubble.el.style.left = `${pctX}%`;
      this.activeBubble.el.style.top = `${pctY}%`;
    }

    startLoop() {
      const step = (now) => {
        if (document.hidden) {
          this.rafId = null;
          return;
        }
        if (!this.ecoPaused && now - this.lastFrameTime >= MIN_FRAME_MS) {
          this.lastFrameTime = now;
          this.update(now);
          this.render();
        }
        this.rafId = requestAnimationFrame(step);
      };
      this.rafId = requestAnimationFrame(step);
    }

    update(now) {
      this.tick += 1;
      const reduced = prefersReducedMotion();

      for (const actor of this.actors.values()) {
        if (actor.exited) continue;
        const dx = actor.targetX - actor.x;
        const dy = actor.targetY - actor.y;
        const dist = Math.hypot(dx, dy);
        if (dist > 1.2) {
          if (reduced) {
            actor.x = actor.targetX;
            actor.y = actor.targetY;
            actor.moving = false;
          } else {
            const stepSize = 1.65 * Math.min(2.2, this.speed);
            actor.x += (dx / dist) * Math.min(stepSize, dist);
            actor.y += (dy / dist) * Math.min(stepSize, dist);
            actor.moving = true;
            actor.facing = Math.abs(dx) > Math.abs(dy) ? (dx > 0 ? "right" : "left") : (dy > 0 ? "down" : "up");
          }
        } else {
          actor.x = actor.targetX;
          actor.y = actor.targetY;
          actor.moving = false;
          if (actor.leaving) {
            actor.exited = true;
          }
        }
      }

      if (this.pendingSpeech) {
        const actor = this.actors.get(this.pendingSpeech.actorId);
        const arrived = !actor || !actor.moving || now >= this.pendingSpeech.deadlineAt;
        if (arrived) {
          const ps = this.pendingSpeech;
          this.pendingSpeech = null;
          if (actor) {
            this.showBubbleForEvent(actor, ps.ev, ps.silent);
          }
        }
      }

      if (this.activeBubble && this.activeBubble.charIdx < this.activeBubble.fullText.length) {
        const actor = this.actors.get(this.activeBubble.actorId);
        const baseRate = ((actor && actor.profile.voice.rateMs) || 44) / Math.min(2.5, this.speed);
        if (now >= this.activeBubble.nextCharAt) {
          const stepChars = this.speed >= 2 ? 2 : 1;
          const prevIdx = this.activeBubble.charIdx;
          const nextIdx = Math.min(this.activeBubble.fullText.length, prevIdx + stepChars);
          const ch = this.activeBubble.fullText[prevIdx];
          this.activeBubble.charIdx = nextIdx;
          this.activeBubble.bodyEl.textContent = this.activeBubble.fullText.slice(0, nextIdx);

          const isSpace = /\s/.test(ch);
          if (!isSpace) {
            this.activeBubble.nonSpaceCount = (this.activeBubble.nonSpaceCount || 0) + 1;
          }

          let pauseMs = 0;
          if (",;:".includes(ch)) {
            pauseMs = 120 / this.speed;
          } else if (".!?".includes(ch)) {
            pauseMs = 220 / this.speed;
          }
          const jitter = 0.88 + Math.random() * 0.24;
          this.activeBubble.nextCharAt = now + baseRate * stepChars * jitter + pauseMs;

          if (!this.activeBubble.silent && actor && this.activeBubble.el.classList.contains("okami-bubble")) {
            const shouldSpeak =
              !isSpace && (this.activeBubble.nonSpaceCount % 2 === 1 || ch === "!" || ch === "?");
            if (shouldSpeak && window.AVCOkamiVoice) {
              window.AVCOkamiVoice.speakSyllable(actor.profile.voice, ch, nextIdx);
            }
          }
        }
      }
      this.positionBubble();

      if (this.playing && now >= this.stepAdvanceAt) {
        if (this.currentIndex < this.events.length - 1) {
          this.applyEvent(this.currentIndex + 1, false);
        } else {
          this.setPlaying(false);
        }
      }

      if (!this.playing && !reduced && now - this.idleTimer > 5200) {
        this.idleTimer = now;
        const all = Array.from(this.actors.values()).filter((a) => !a.leaving && !a.exited);
        if (all.length > 0) {
          const pick = all[Math.floor(Math.random() * all.length)];
          const goCoffee = Math.random() < 0.3;
          const destRoom = goCoffee ? "coffee_nook" : pick.profile.homeRoom;
          const dest = this.seatFor(destRoom, 0);
          pick.targetX = dest.x;
          pick.targetY = dest.y;
          pick.room = destRoom;
        }
      }

      this.particles = this.particles.filter((p) => {
        p.x += p.vx;
        p.y += p.vy;
        p.vy += 0.08;
        p.life -= 1;
        return p.life > 0;
      });
    }

    render() {
      const ctx = this.ctx;
      const reduced = prefersReducedMotion();
      ctx.drawImage(this.bgCanvas, 0, 0);

      // Server rack LEDs: dim/quiet in practice run, active when live & queued
      for (let i = 0; i < 5; i += 1) {
        const sy = 18 + i * 8;
        if (this.isDryRun) {
          ctx.fillStyle = "#5c646c";
          ctx.fillRect(422, sy, 3, 2);
          ctx.fillStyle = "#3f464d";
          ctx.fillRect(428, sy, 3, 2);
        } else {
          const on = reduced ? true : ((this.tick + i * 5) % 20) < 12;
          ctx.fillStyle = this.gpuQueuedCount > 0 ? (on ? "#b4532a" : "#6b3e26") : (on ? "#2f6b55" : "#224a3b");
          ctx.fillRect(422, sy, 3, 2);
          ctx.fillStyle = ((this.tick + i * 3) % 14) < 7 ? "#355c7d" : "#2d3339";
          ctx.fillRect(428, sy, 3, 2);
        }
      }

      // Coffee steam pixels
      if (!reduced) {
        const steamOffset = Math.floor(this.tick / 6) % 4;
        ctx.fillStyle = "rgba(255, 255, 255, 0.7)";
        ctx.fillRect(448, 104 - steamOffset, 1, 2);
        ctx.fillRect(450, 102 - ((steamOffset + 2) % 4), 1, 2);
      }

      const sorted = Array.from(this.actors.values())
        .filter((a) => !a.exited)
        .sort((a, b) => a.y - b.y);
      for (const actor of sorted) {
        this.drawCharacter(ctx, actor, reduced);
      }
      this.syncActorLabels();

      for (const p of this.particles) {
        ctx.fillStyle = p.color;
        ctx.fillRect(Math.round(p.x), Math.round(p.y), 2, 2);
      }
    }

    drawCharacter(ctx, actor, reduced) {
      const look = actor.profile.look;
      const x = Math.round(actor.x);
      const bob = reduced
        ? 0
        : actor.moving
        ? (Math.floor(this.tick / 4) % 2 === 0 ? -1 : 0)
        : (actor.mood === "celebrating" && Math.floor(this.tick / 5) % 2 === 0 ? -2 : 0);
      const y = Math.round(actor.y) + bob;

      // Grounded warm shadow
      ctx.fillStyle = "rgba(45, 38, 28, 0.25)";
      ctx.fillRect(x - 5, Math.round(actor.y) + 1, 10, 3);

      // Legs
      const stride = !reduced && actor.moving ? (Math.floor(this.tick / 4) % 2 === 0 ? 1 : -1) : 0;
      ctx.fillStyle = "#2b3036";
      ctx.fillRect(x - 3, y - 5 + (stride > 0 ? -1 : 0), 2, 5);
      ctx.fillRect(x + 1, y - 5 + (stride < 0 ? -1 : 0), 2, 5);

      // Torso / Outfit
      ctx.fillStyle = look.outfit;
      ctx.fillRect(x - 4, y - 12, 8, 7);
      ctx.fillStyle = look.accent;
      ctx.fillRect(x - 1, y - 11, 2, 4);

      // Arms (typing micro-motion when seated at a desk)
      const isTyping = !reduced && !actor.moving && !actor.leaving && DESK_ROOMS.has(actor.room);
      const leftArmDy = isTyping && ((Math.floor((this.tick + actor.frameOffset) / 5)) % 2 === 0) ? -1 : 0;
      const rightArmDy = isTyping && ((Math.floor((this.tick + actor.frameOffset) / 5)) % 2 === 1) ? -1 : 0;
      ctx.fillStyle = look.skin;
      ctx.fillRect(x - 5, y - 11 + leftArmDy, 1, 5);
      ctx.fillRect(x + 4, y - 11 + rightArmDy, 1, 5);

      // Cardboard box if fired/retiring
      if (actor.carryingBox) {
        ctx.fillStyle = "#9c6f26";
        ctx.fillRect(x - 5, y - 11, 10, 6);
        ctx.fillStyle = "#c99b4c";
        ctx.fillRect(x - 5, y - 11, 10, 1);
      }

      // Head
      ctx.fillStyle = look.skin;
      ctx.fillRect(x - 4, y - 20, 8, 8);

      // Hair
      ctx.fillStyle = look.hair;
      ctx.fillRect(x - 4, y - 21, 8, 3);
      if (look.hairStyle === "bob" || look.hairStyle === "ponytail") {
        ctx.fillRect(x - 5, y - 19, 1, 5);
        ctx.fillRect(x + 4, y - 19, 1, 5);
      } else if (look.hairStyle === "updo") {
        ctx.fillRect(x - 2, y - 23, 4, 2);
      }

      // Eyes
      const blinking = !reduced && ((this.tick + actor.frameOffset) % 72 < 3);
      ctx.fillStyle = "#1e2420";
      if (!blinking) {
        ctx.fillRect(x - 2, y - 17, 1, 2);
        ctx.fillRect(x + 1, y - 17, 1, 2);
      } else {
        ctx.fillRect(x - 2, y - 16, 1, 1);
        ctx.fillRect(x + 1, y - 16, 1, 1);
      }

      // Accessories
      if (look.accessory === "glasses") {
        ctx.fillStyle = "#355c7d";
        ctx.fillRect(x - 3, y - 17, 2, 1);
        ctx.fillRect(x + 1, y - 17, 2, 1);
      } else if (look.accessory === "headphones") {
        ctx.fillStyle = "#355c7d";
        ctx.fillRect(x - 5, y - 19, 1, 4);
        ctx.fillRect(x + 4, y - 19, 1, 4);
      } else if (look.accessory === "clipboard") {
        ctx.fillStyle = "#9f2f2f";
        ctx.fillRect(x + 4, y - 10, 3, 4);
      }
    }
  }

  window.AVCOffice = {
    create(options) {
      return new PixelOfficeEngine(options);
    },
  };
})();
