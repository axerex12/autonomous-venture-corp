(function () {
  const WIDTH = 480;
  const HEIGHT = 270;
  const MIN_FRAME_MS = 1000 / 24; // 24 FPS cap for low CPU/GPU overhead

  const ROOM_SEATS = {
    research_desk: [{ x: 76, y: 88 }],
    whiteboard: [
      { x: 224, y: 56 },
      { x: 254, y: 56 },
    ],
    boardroom: [
      { x: 240, y: 92 },  // CEO head of table
      { x: 176, y: 112 }, // Researcher left
      { x: 176, y: 140 }, // Builder left-bottom
      { x: 304, y: 112 }, // Growth right
      { x: 304, y: 140 }, // QA right-bottom
      { x: 215, y: 158 }, // Specialist 1
      { x: 265, y: 158 }, // Specialist 2
      { x: 240, y: 158 }, // Specialist 3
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

  function clamp(v, lo, hi) {
    return Math.max(lo, Math.min(hi, v));
  }

  class PixelOfficeEngine {
    constructor(options) {
      this.canvas = options.canvas;
      this.ctx = this.canvas.getContext("2d");
      this.ctx.imageSmoothingEnabled = false;
      this.labelLayer = options.labelLayer || null;
      this.bubbleLayer = options.bubbleLayer;
      this.captionEl = options.captionEl;

      this.onStepChange = options.onStepChange || function () {};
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
      this.currentIndex = -1;
      this.playing = false;
      this.speed = 1;
      this.ecoPaused = false;

      this.particles = [];
      this.activeBubble = null;
      this.actorLabelEls = new Map();
      this.wbProjectEl = null;
      this.stepAdvanceAt = 0;
      this.idleTimer = 0;
      this.gpuQueuedCount = 0;
      this.whiteboardLabel = "READY";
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
      this.labelLayer.innerHTML = "";
      this.actorLabelEls.clear();

      const wb = document.createElement("div");
      wb.className = "wb-overlay";
      const wbHead = document.createElement("div");
      wbHead.className = "wb-heading";
      wbHead.textContent = "STRATEGY BOARD";
      const wbProj = document.createElement("div");
      wbProj.className = "wb-project";
      wbProj.textContent = this.whiteboardLabel || "READY";
      wb.appendChild(wbHead);
      wb.appendChild(wbProj);
      this.labelLayer.appendChild(wb);
      this.wbProjectEl = wbProj;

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
        const el = document.createElement("div");
        el.className = "zone-label";
        el.textContent = z.text;
        el.style.left = `${z.x}%`;
        el.style.top = `${z.y}%`;
        this.labelLayer.appendChild(el);
      });
    }

    syncActorLabels() {
      if (!this.labelLayer) return;
      for (const [id, tag] of this.actorLabelEls.entries()) {
        if (!this.actors.has(id)) {
          tag.remove();
          this.actorLabelEls.delete(id);
        }
      }
      for (const actor of this.actors.values()) {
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
        tag.style.color = actor.profile.look.accent || "#f8fafc";
        tag.style.left = `${(actor.x / WIDTH) * 100}%`;
        tag.style.top = `${((actor.y + 5) / HEIGHT) * 100}%`;
      }
    }

    showVetoStamp(x, y) {
      if (!this.labelLayer) return;
      const stamp = document.createElement("div");
      stamp.className = "veto-stamp";
      stamp.textContent = "VETO!";
      stamp.style.left = `${clamp((x / WIDTH) * 100, 12, 88)}%`;
      stamp.style.top = `${clamp(((y - 24) / HEIGHT) * 100, 12, 85)}%`;
      this.labelLayer.appendChild(stamp);
      setTimeout(() => stamp.remove(), 1700);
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

        // Check actors (reverse order so front-most wins)
        const list = Array.from(this.actors.values()).sort((a, b) => b.y - a.y);
        for (const actor of list) {
          if (Math.abs(px - actor.x) <= 12 && py >= actor.y - 26 && py <= actor.y + 6) {
            if (window.AVCOkamiVoice) {
              window.AVCOkamiVoice.playSfx("click");
            }
            this.onSelectCharacter(actor.profile, actor);
            return;
          }
        }

        // Check Whiteboard
        if (px >= 182 && px <= 298 && py >= 6 && py <= 44) {
          this.onSelectWhiteboard();
          return;
        }

        // Check GPU Server Rack
        if (px >= 412 && px <= 468 && py >= 10 && py <= 64) {
          this.onSelectGpuRack();
        }
      });
    }

    bakeBackground() {
      const c = this.bgCanvas.getContext("2d");
      c.imageSmoothingEnabled = false;

      // Wall
      c.fillStyle = "#162033";
      c.fillRect(0, 0, WIDTH, 44);
      c.fillStyle = "#22304a";
      c.fillRect(0, 40, WIDTH, 4);

      // Office windows (left)
      c.fillStyle = "#0b1324";
      c.fillRect(24, 8, 96, 26);
      c.strokeStyle = "#334155";
      c.lineWidth = 2;
      c.strokeRect(24, 8, 96, 26);
      c.fillStyle = "#1e293b";
      c.fillRect(71, 8, 2, 26);
      // City skyline stars in window
      c.fillStyle = "#38bdf8";
      c.fillRect(34, 14, 2, 2);
      c.fillRect(55, 18, 1, 1);
      c.fillRect(92, 13, 2, 2);
      c.fillStyle = "#fbbf24";
      c.fillRect(42, 24, 3, 6);
      c.fillRect(82, 22, 4, 8);

      // Strategy Whiteboard (center wall)
      c.fillStyle = "#cbd5e1";
      c.fillRect(184, 7, 112, 30);
      c.fillStyle = "#f8fafc";
      c.fillRect(187, 10, 106, 24);
      c.fillStyle = "#64748b";
      c.fillRect(190, 37, 100, 2);

      // Potted plants
      const drawPlant = (x, y) => {
        c.fillStyle = "#92400e";
        c.fillRect(x - 5, y - 6, 10, 7);
        c.fillStyle = "#15803d";
        c.fillRect(x - 7, y - 14, 14, 8);
        c.fillStyle = "#22c55e";
        c.fillRect(x - 4, y - 18, 8, 6);
      };

      // Wood plank floor
      for (let y = 44; y < HEIGHT; y += 12) {
        c.fillStyle = (y / 12) % 2 === 0 ? "#1e1b24" : "#231f2a";
        c.fillRect(0, y, WIDTH, 12);
        c.fillStyle = "#17141d";
        c.fillRect(0, y + 11, WIDTH, 1);
      }

      // Cozy boardroom rug
      c.fillStyle = "#172554";
      c.fillRect(148, 78, 184, 92);
      c.fillStyle = "#1e3a8a";
      c.fillRect(152, 82, 176, 84);

      // Boardroom conference table
      c.fillStyle = "#451a03";
      c.fillRect(192, 106, 96, 36);
      c.fillStyle = "#78350f";
      c.fillRect(194, 108, 92, 30);
      // Coffee mugs & laptop on table
      c.fillStyle = "#e2e8f0";
      c.fillRect(212, 116, 4, 4);
      c.fillRect(262, 124, 4, 4);
      c.fillStyle = "#38bdf8";
      c.fillRect(234, 114, 12, 8);

      // Research Desk (top-left)
      c.fillStyle = "#334155";
      c.fillRect(38, 66, 76, 22);
      c.fillStyle = "#0f172a";
      c.fillRect(46, 62, 18, 12);
      c.fillRect(68, 62, 18, 12);
      c.fillStyle = "#5eead4";
      c.fillRect(48, 64, 14, 8);
      c.fillRect(70, 64, 14, 8);

      // Builder Desk (bottom-left)
      c.fillStyle = "#334155";
      c.fillRect(42, 190, 96, 24);
      c.fillStyle = "#0f172a";
      c.fillRect(52, 184, 22, 14);
      c.fillRect(78, 184, 22, 14);
      c.fillStyle = "#38bdf8";
      c.fillRect(54, 186, 18, 10);
      c.fillStyle = "#a855f7";
      c.fillRect(80, 186, 18, 10);

      // Growth Desk (bottom-center)
      c.fillStyle = "#334155";
      c.fillRect(200, 194, 84, 22);
      c.fillStyle = "#0f172a";
      c.fillRect(224, 188, 22, 14);
      c.fillStyle = "#fbbf24";
      c.fillRect(226, 190, 18, 10);

      // QA Lab Bench (bottom-right)
      c.fillStyle = "#3f2e3e";
      c.fillRect(348, 184, 82, 22);
      c.fillStyle = "#0f172a";
      c.fillRect(362, 178, 20, 14);
      c.fillStyle = "#fda4af";
      c.fillRect(364, 180, 16, 10);
      // Red stamp pad
      c.fillStyle = "#ef4444";
      c.fillRect(396, 190, 10, 6);

      // GPU Server Rack (top-right)
      c.fillStyle = "#0f172a";
      c.fillRect(416, 12, 46, 48);
      c.strokeStyle = "#475569";
      c.lineWidth = 1;
      c.strokeRect(416, 12, 46, 48);
      for (let sy = 16; sy < 56; sy += 8) {
        c.fillStyle = "#1e293b";
        c.fillRect(420, sy, 38, 6);
      }

      // Coffee Nook (middle-right)
      c.fillStyle = "#475569";
      c.fillRect(414, 104, 52, 22);
      c.fillStyle = "#0f172a";
      c.fillRect(424, 96, 16, 14);
      c.fillStyle = "#f59e0b";
      c.fillRect(428, 100, 8, 4);
      c.fillStyle = "#e2e8f0";
      c.fillRect(446, 108, 6, 6);

      // Entrance Mat (bottom-right corner)
      c.fillStyle = "#064e3b";
      c.fillRect(436, 248, 36, 16);
      c.fillStyle = "#10b981";
      c.fillRect(438, 250, 32, 2);

      // Plants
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
            facing: "down",
            mood: "neutral",
            frameOffset: idx * 7,
            isSpecialist: false,
            carryingBox: false,
            leaving: false,
          });
        } else {
          this.actors.get(profile.id).profile = profile;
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
            facing: "down",
            mood: "neutral",
            frameOffset: (idx + 5) * 7,
            isSpecialist: true,
            carryingBox: false,
            leaving: false,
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
          facing: "left",
          mood: "excited",
          frameOffset: 3,
          isSpecialist: isSpec,
          carryingBox: false,
          leaving: false,
        });
      }
      return this.actors.get(profile.id);
    }

    loadSprint(sprint, ventures, companyConfig, gpuQueue) {
      this.syncBaseCast(companyConfig && companyConfig.specialists ? companyConfig.specialists : []);
      this.gpuQueuedCount = (gpuQueue || []).filter((j) => j.status === "queued" || j.status === "running").length;
      this.events = window.AVCRoster.synthesizeSprintEvents(sprint, ventures);
      this.currentIndex = -1;
      this.activeBubble = null;
      this.clearBubbleDOM();
      this.particles = [];
      this.whiteboardLabel = (sprint && sprint.decision && sprint.decision.title)
        ? sprint.decision.title.slice(0, 18)
        : "SPRINT";
      if (this.wbProjectEl) {
        this.wbProjectEl.textContent = this.whiteboardLabel;
      }
      this.syncActorLabels();
      this.setPlaying(false);
      if (this.events.length > 0) {
        this.applyEvent(0, true);
      }
    }

    setPlaying(next) {
      this.playing = Boolean(next);
      if (this.playing) {
        this.stepAdvanceAt = performance.now() + this.computeStepDuration(this.events[this.currentIndex]);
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

    computeStepDuration(ev) {
      const baseMs = ev && ev.bubble_type === "speech"
        ? Math.max(3000, Math.min(6200, 1650 + (ev.text || "").length * 23))
        : 2300;
      return baseMs / this.speed;
    }

    applyEvent(idx, silent) {
      if (idx < 0 || idx >= this.events.length) return;
      this.currentIndex = idx;
      const ev = this.events[idx];
      const actor = this.ensureActorForEvent(ev);

      // Position actors logically for the scene
      const roleSlotMap = { CEO: 0, RESEARCHER: 1, BUILDER: 2, GROWTH: 3, QA_CRITIC: 4 };
      const slot = roleSlotMap[ev.actor_role] !== undefined ? roleSlotMap[ev.actor_role] : 5;
      const targetSeat = this.seatFor(ev.room || actor.profile.homeRoom, slot);
      actor.targetX = targetSeat.x;
      actor.targetY = targetSeat.y;
      actor.mood = ev.mood || "neutral";

      if (ev.room === "boardroom" && (ev.kind === "debate_turn" || ev.kind === "decision")) {
        // Gather core team around the boardroom table
        ["CEO", "RESEARCHER", "BUILDER", "GROWTH", "QA_CRITIC"].forEach((role, i) => {
          const member = this.actors.get(role);
          if (member && member.id !== actor.id) {
            const s = this.seatFor("boardroom", i);
            member.targetX = s.x;
            member.targetY = s.y;
            member.mood = "neutral";
          }
        });
      }

      if (ev.kind === "roster_hire") {
        actor.carryingBox = false;
        actor.leaving = false;
        const desk = this.seatFor("builder_desk", 1);
        actor.targetX = desk.x;
        actor.targetY = desk.y;
        if (!silent && window.AVCOkamiVoice) window.AVCOkamiVoice.playSfx("hire");
      } else if (ev.kind === "roster_fire" || ev.kind === "roster_retire") {
        actor.carryingBox = true;
        actor.leaving = true;
        const door = ROOM_SEATS.entrance[0];
        actor.targetX = door.x;
        actor.targetY = door.y;
        if (!silent && window.AVCOkamiVoice) window.AVCOkamiVoice.playSfx(ev.kind === "roster_fire" ? "fire" : "retire");
      } else if (ev.kind === "qa_veto") {
        this.showVetoStamp(actor.x, actor.y);
        if (!silent && window.AVCOkamiVoice) window.AVCOkamiVoice.playSfx("qa_veto");
      } else if (ev.kind === "qa_pass" || ev.kind === "publish") {
        this.spawnConfetti(actor.x, actor.y - 16, ev.kind === "publish" ? 28 : 16);
        if (!silent && window.AVCOkamiVoice) window.AVCOkamiVoice.playSfx(ev.kind);
      } else if (ev.kind === "decision" && !silent && window.AVCOkamiVoice) {
        window.AVCOkamiVoice.playSfx("decision");
      }

      if (ev.kind === "decision" && ev.metadata && ev.metadata.title) {
        this.whiteboardLabel = String(ev.metadata.title).slice(0, 18);
        if (this.wbProjectEl) {
          this.wbProjectEl.textContent = this.whiteboardLabel;
        }
      }

      this.showBubbleForEvent(actor, ev, silent);
      if (this.captionEl) {
        this.captionEl.textContent = `[${ev.seq || idx + 1}/${this.events.length}] ${actor.profile.name} (${actor.profile.title}): ${ev.title}`;
      }
      this.stepAdvanceAt = performance.now() + this.computeStepDuration(ev);
      this.onStepChange(idx, ev, this.events);
    }

    spawnConfetti(cx, cy, count) {
      const colors = ["#38bdf8", "#fbbf24", "#10b981", "#f472b6", "#a855f7"];
      for (let i = 0; i < count; i += 1) {
        this.particles.push({
          x: cx,
          y: cy,
          vx: (Math.random() - 0.5) * 2.8,
          vy: -Math.random() * 2.6 - 0.6,
          color: colors[i % colors.length],
          life: 40 + Math.floor(Math.random() * 25),
        });
      }
    }

    clearBubbleDOM() {
      if (this.bubbleLayer) {
        this.bubbleLayer.innerHTML = "";
      }
    }

    showBubbleForEvent(actor, ev, silent) {
      this.clearBubbleDOM();
      if (!this.bubbleLayer || ev.bubble_type === "none") {
        this.activeBubble = null;
        return;
      }

      const fullText = (ev.text || ev.title || "").trim();
      const displayMax = 165;
      const clipped = fullText.length > displayMax ? `${fullText.slice(0, displayMax - 1)}…` : fullText;

      const wrap = document.createElement("div");
      const kindClass = ev.bubble_type === "thought" ? "thought-bubble" : ev.bubble_type === "action" ? "action-bubble" : "okami-bubble";
      let reactClass = "";
      if (ev.kind === "qa_veto" || ev.mood === "veto" || ev.mood === "alert") {
        reactClass = " react-shake";
      } else if (ev.mood === "celebrating" || ev.mood === "excited") {
        reactClass = " react-bounce";
      }
      wrap.className = `office-bubble ${kindClass}${ev.mood === "veto" ? " veto" : ""}${reactClass}`;

      const header = document.createElement("div");
      header.className = "bubble-speaker";
      header.style.color = actor.profile.look.accent || "#38bdf8";
      header.textContent = `${actor.profile.name} · ${actor.profile.title}`;
      wrap.appendChild(header);

      const body = document.createElement("div");
      body.className = "bubble-text";
      body.textContent = silent ? clipped : "";
      wrap.appendChild(body);

      this.bubbleLayer.appendChild(wrap);
      this.activeBubble = {
        actorId: actor.id,
        el: wrap,
        bodyEl: body,
        fullText: clipped,
        charIdx: silent ? clipped.length : 0,
        nextCharAt: performance.now() + 50,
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

      // Move actors smoothly toward target seats
      for (const actor of this.actors.values()) {
        const dx = actor.targetX - actor.x;
        const dy = actor.targetY - actor.y;
        const dist = Math.hypot(dx, dy);
        if (dist > 1.2) {
          const stepSize = 1.45 * Math.min(2, this.speed);
          actor.x += (dx / dist) * Math.min(stepSize, dist);
          actor.y += (dy / dist) * Math.min(stepSize, dist);
          actor.moving = true;
          actor.facing = Math.abs(dx) > Math.abs(dy) ? (dx > 0 ? "right" : "left") : (dy > 0 ? "down" : "up");
        } else {
          actor.x = actor.targetX;
          actor.y = actor.targetY;
          actor.moving = false;
        }
      }

      // Typewriter reveal with natural spoken rhythm + Okami syllable sound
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
            pauseMs = 135 / this.speed;
          } else if (".!?".includes(ch)) {
            pauseMs = 245 / this.speed;
          }
          const jitter = 0.88 + Math.random() * 0.24; // +-12% human rhythm jitter
          this.activeBubble.nextCharAt = now + baseRate * stepChars * jitter + pauseMs;

          if (!this.activeBubble.silent && actor && this.activeBubble.el.classList.contains("okami-bubble")) {
            const shouldSpeak =
              !isSpace && (this.activeBubble.nonSpaceCount % 2 === 1 || ch === "!" || ch === "?");
            if (shouldSpeak && window.AVCOkamiVoice) {
              window.AVCOkamiVoice.speakSyllable(actor.profile.voice, ch, nextIdx);
            }
            if (ch === "!") {
              this.activeBubble.el.classList.remove("react-bounce");
              void this.activeBubble.el.offsetWidth;
              this.activeBubble.el.classList.add("react-bounce");
            }
          }
        }
      }
      this.positionBubble();

      // Auto-advance replay when playing
      if (this.playing && now >= this.stepAdvanceAt) {
        if (this.currentIndex < this.events.length - 1) {
          this.applyEvent(this.currentIndex + 1, false);
        } else {
          this.setPlaying(false);
        }
      }

      // Ambient idle wandering when paused
      if (!this.playing && now - this.idleTimer > 4800) {
        this.idleTimer = now;
        const all = Array.from(this.actors.values()).filter((a) => !a.leaving);
        if (all.length > 0) {
          const pick = all[Math.floor(Math.random() * all.length)];
          const goCoffee = Math.random() < 0.35;
          const dest = goCoffee ? this.seatFor("coffee_nook", 0) : this.seatFor(pick.profile.homeRoom, 0);
          pick.targetX = dest.x;
          pick.targetY = dest.y;
        }
      }

      // Update confetti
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
      ctx.drawImage(this.bgCanvas, 0, 0);

      // Animated server rack LEDs
      for (let i = 0; i < 5; i += 1) {
        const sy = 18 + i * 8;
        const on = ((this.tick + i * 5) % 20) < 12;
        ctx.fillStyle = this.gpuQueuedCount > 0 ? (on ? "#f59e0b" : "#78350f") : (on ? "#10b981" : "#064e3b");
        ctx.fillRect(422, sy, 3, 2);
        ctx.fillStyle = ((this.tick + i * 3) % 14) < 7 ? "#38bdf8" : "#1e293b";
        ctx.fillRect(428, sy, 3, 2);
      }

      // Coffee steam pixels
      const steamOffset = Math.floor(this.tick / 6) % 4;
      ctx.fillStyle = "rgba(248, 250, 252, 0.55)";
      ctx.fillRect(448, 104 - steamOffset, 1, 2);
      ctx.fillRect(450, 102 - ((steamOffset + 2) % 4), 1, 2);

      // Draw characters sorted by Y for proper depth
      const sorted = Array.from(this.actors.values()).sort((a, b) => a.y - b.y);
      for (const actor of sorted) {
        this.drawCharacter(ctx, actor);
      }
      this.syncActorLabels();

      // Confetti
      for (const p of this.particles) {
        ctx.fillStyle = p.color;
        ctx.fillRect(Math.round(p.x), Math.round(p.y), 2, 2);
      }
    }

    drawCharacter(ctx, actor) {
      const look = actor.profile.look;
      const x = Math.round(actor.x);
      const bob = actor.moving ? (Math.floor(this.tick / 4) % 2 === 0 ? -1 : 0) : (actor.mood === "celebrating" && Math.floor(this.tick / 5) % 2 === 0 ? -2 : 0);
      const y = Math.round(actor.y) + bob;

      // Shadow
      ctx.fillStyle = "rgba(0,0,0,0.35)";
      ctx.fillRect(x - 5, Math.round(actor.y) + 1, 10, 3);

      // Legs
      const stride = actor.moving ? (Math.floor(this.tick / 4) % 2 === 0 ? 1 : -1) : 0;
      ctx.fillStyle = "#0f172a";
      ctx.fillRect(x - 3, y - 5 + (stride > 0 ? -1 : 0), 2, 5);
      ctx.fillRect(x + 1, y - 5 + (stride < 0 ? -1 : 0), 2, 5);

      // Torso / Outfit
      ctx.fillStyle = look.outfit;
      ctx.fillRect(x - 4, y - 12, 8, 7);
      ctx.fillStyle = look.accent;
      ctx.fillRect(x - 1, y - 11, 2, 4);

      // Arms
      ctx.fillStyle = look.skin;
      ctx.fillRect(x - 5, y - 11, 1, 5);
      ctx.fillRect(x + 4, y - 11, 1, 5);

      // Cardboard box if fired/leaving
      if (actor.carryingBox) {
        ctx.fillStyle = "#b45309";
        ctx.fillRect(x - 5, y - 11, 10, 6);
        ctx.fillStyle = "#f59e0b";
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

      // Eyes (blink periodically)
      const blinking = (this.tick + actor.frameOffset) % 72 < 3;
      ctx.fillStyle = "#0f172a";
      if (!blinking) {
        ctx.fillRect(x - 2, y - 17, 1, 2);
        ctx.fillRect(x + 1, y - 17, 1, 2);
      } else {
        ctx.fillRect(x - 2, y - 16, 1, 1);
        ctx.fillRect(x + 1, y - 16, 1, 1);
      }

      // Accessories
      if (look.accessory === "glasses") {
        ctx.fillStyle = "#38bdf8";
        ctx.fillRect(x - 3, y - 17, 2, 1);
        ctx.fillRect(x + 1, y - 17, 2, 1);
      } else if (look.accessory === "headphones") {
        ctx.fillStyle = "#38bdf8";
        ctx.fillRect(x - 5, y - 19, 1, 4);
        ctx.fillRect(x + 4, y - 19, 1, 4);
      } else if (look.accessory === "clipboard") {
        ctx.fillStyle = "#ef4444";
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
