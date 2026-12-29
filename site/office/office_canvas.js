(function () {
  // The office is drawn here, pixel by pixel, on an isometric grid: x runs right-down, y runs left-down, z is up.
  const W = 800;
  const H = 500;
  const ORIGIN_X = 345; // the room's back corner, on the floor
  const ORIGIN_Y = 124;
  const ROOM_X = 380;
  const ROOM_Y = 270;
  const WALL = 96;
  const DESKS_PER_FLOOR = 6;
  const MIN_FRAME_MS = 1000 / 12;

  const DESKS = [
    { x: 36, y: 30 },
    { x: 140, y: 30 },
    { x: 36, y: 134 },
    { x: 244, y: 30 },
    { x: 140, y: 134 },
    { x: 244, y: 134 },
  ];

  const INK = "#1f1a33";

  function clamp(v, lo, hi) {
    return Math.max(lo, Math.min(hi, v));
  }

  function prefersReducedMotion() {
    return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  }

  function shade(hex, amount) {
    const n = parseInt(hex.slice(1), 16);
    const mix = amount < 0 ? 0 : 255;
    const t = Math.abs(amount);
    const ch = (s) => Math.round(((n >> s) & 255) * (1 - t) + mix * t);
    return `rgb(${ch(16)}, ${ch(8)}, ${ch(0)})`;
  }

  // ---------------------------------------------------------------- drawing helpers

  function iso(x, y, z) {
    return [ORIGIN_X + x - y, ORIGIN_Y + (x + y) / 2 - (z || 0)];
  }

  // canvas paths blur their edges; this fills whole pixels only
  function poly(c, pts, color) {
    c.fillStyle = color;
    const ys = pts.map((p) => p[1]);
    for (let y = Math.floor(Math.min(...ys)); y <= Math.ceil(Math.max(...ys)); y += 1) {
      const cuts = [];
      for (let i = 0; i < pts.length; i += 1) {
        const [x0, y0] = pts[i];
        const [x1, y1] = pts[(i + 1) % pts.length];
        const mid = y + 0.5;
        if ((y0 <= mid && y1 > mid) || (y1 <= mid && y0 > mid)) {
          cuts.push(x0 + ((mid - y0) / (y1 - y0)) * (x1 - x0));
        }
      }
      cuts.sort((a, b) => a - b);
      for (let i = 0; i + 1 < cuts.length; i += 2) {
        const from = Math.round(cuts[i]);
        c.fillRect(from, y, Math.max(1, Math.round(cuts[i + 1]) - from), 1);
      }
    }
  }

  function line(c, a, b, color) {
    c.fillStyle = color;
    const steps = Math.max(Math.abs(b[0] - a[0]), Math.abs(b[1] - a[1]), 1);
    for (let i = 0; i <= steps; i += 1) {
      c.fillRect(Math.round(a[0] + ((b[0] - a[0]) * i) / steps), Math.floor(a[1] + ((b[1] - a[1]) * i) / steps), 1, 1);
    }
  }

  function floorQuad(c, x, y, w, d, z, color) {
    poly(c, [iso(x, y, z), iso(x + w, y, z), iso(x + w, y + d, z), iso(x, y + d, z)], color);
  }

  // a box seen from the front corner: its top, its left face (towards +y) and its right face (towards +x)
  function box(c, x, y, z, w, d, h, top, left, right, edge) {
    poly(c, [iso(x, y + d, z), iso(x + w, y + d, z), iso(x + w, y + d, z + h), iso(x, y + d, z + h)], left);
    poly(c, [iso(x + w, y, z), iso(x + w, y + d, z), iso(x + w, y + d, z + h), iso(x + w, y, z + h)], right);
    floorQuad(c, x, y, w, d, z + h, top);
    if (!edge) return;
    const t = [iso(x, y, z + h), iso(x + w, y, z + h), iso(x + w, y + d, z + h), iso(x, y + d, z + h)];
    for (let i = 0; i < 4; i += 1) line(c, t[i], t[(i + 1) % 4], edge);
    [[x, y + d], [x + w, y + d], [x + w, y]].forEach(([px, py]) => line(c, iso(px, py, z), iso(px, py, z + h), edge));
    line(c, iso(x, y + d, z), iso(x + w, y + d, z), edge);
    line(c, iso(x + w, y, z), iso(x + w, y + d, z), edge);
  }

  function texture(w, h, paint) {
    const cv = document.createElement("canvas");
    cv.width = w;
    cv.height = h;
    paint(cv.getContext("2d"), w, h);
    return cv;
  }

  // a dark outline makes a figure stand out from what is behind it
  function outlined(w, h, paint) {
    const flat = texture(w, h, paint);
    const mask = texture(w, h, (c) => {
      c.drawImage(flat, 0, 0);
      c.globalCompositeOperation = "source-in";
      c.fillStyle = INK;
      c.fillRect(0, 0, w, h);
    });
    return texture(w, h, (c) => {
      [[1, 0], [-1, 0], [0, 1], [0, -1]].forEach(([dx, dy]) => c.drawImage(mask, dx, dy));
      c.drawImage(flat, 0, 0);
    });
  }

  // Flat picture onto a wall, one pixel column at a time. "right" = the wall that runs right-down, "left" = left-down.
  function onWall(c, tex, side, at, from, zTop) {
    for (let i = 0; i < tex.width; i += 1) {
      const p = side === "right" ? iso(from + i, at, zTop) : iso(at, from + tex.width - i, zTop);
      c.drawImage(tex, i, 0, 1, tex.height, Math.round(p[0]), Math.floor(p[1]), 1, tex.height);
    }
  }

  function seeded(seed) {
    let s = seed;
    return () => {
      s = (s * 16807) % 2147483647;
      return s / 2147483647;
    };
  }

  // ---------------------------------------------------------------- the room

  function paintSkyline(sunAt, seed) {
    return (c, w, h) => {
      const sky = ["#5a4aa0", "#7455ae", "#9660b8", "#ba6cb8", "#d97bae", "#ee8fa0", "#f8a890", "#fdc188", "#ffd58e"];
      const band = h / sky.length;
      sky.forEach((color, i) => {
        c.fillStyle = color;
        c.fillRect(0, Math.floor(i * band), w, Math.ceil(band) + 1);
        if (i === 0) return;
        for (let x = i % 2; x < w; x += 2) c.fillRect(x, Math.floor(i * band) - 1, 1, 1);
      });
      const rnd = seeded(seed);
      c.fillStyle = "#e7d5f5";
      for (let i = 0; i < w / 14; i += 1) c.fillRect(Math.floor(rnd() * w), Math.floor(rnd() * h * 0.35), 1, 1);
      if (sunAt) {
        c.fillStyle = "#ffe2a0";
        c.fillRect(sunAt - 8, h - 42, 16, 22);
        c.fillRect(sunAt - 11, h - 39, 22, 18);
        c.fillStyle = "#fff3c9";
        c.fillRect(sunAt - 6, h - 39, 12, 14);
      }
      c.fillStyle = "#f6a9b8";
      for (let i = 0; i < w / 34; i += 1) {
        const cx = Math.floor(rnd() * w);
        const cy = Math.floor(8 + rnd() * h * 0.35);
        c.fillRect(cx, cy, 14 + Math.floor(rnd() * 12), 2);
        c.fillRect(cx + 5, cy - 2, 9, 2);
      }
      [["#b06aa6", 0.55, 12, null], ["#744a93", 0.42, 14, "#e79cb8"], ["#3b2d68", 0.27, 17, "#ffcf7d"]].forEach(([color, tall, wide, lamp]) => {
        for (let x = -4; x < w; ) {
          const bw = Math.floor(wide * (0.6 + rnd() * 0.8));
          const bh = Math.floor(h * tall * (0.55 + rnd() * 0.6));
          c.fillStyle = color;
          c.fillRect(x, h - bh, bw, bh);
          if (rnd() < 0.35) c.fillRect(x + Math.floor(bw / 2), h - bh - 5, 1, 5);
          if (lamp) {
            for (let wy = h - bh + 3; wy < h - 2; wy += 4) {
              for (let wx = x + 2; wx < x + bw - 2; wx += 3) {
                if (rnd() < 0.3) {
                  c.fillStyle = rnd() < 0.8 ? lamp : "#8fe3e0";
                  c.fillRect(wx, wy, 1, 2);
                }
              }
            }
          }
          x += bw + (rnd() < 0.3 ? 2 : 0);
        }
      });
    };
  }

  function paintWindows(length, sunAt, seed) {
    return texture(length, 60, (c, w, h) => {
      paintSkyline(sunAt, seed)(c, w, h);
      c.fillStyle = "rgba(255, 255, 255, 0.13)"; // light on the glass
      for (let x = 20; x < w; x += 62) {
        for (let y = 0; y < 34; y += 1) c.fillRect(x + 16 - Math.floor(y / 2), y, 5, 1);
      }
      const panes = Math.round(w / 62);
      c.fillStyle = "#4a4178";
      c.fillRect(0, 0, w, 2);
      c.fillRect(0, h - 3, w, 3);
      for (let i = 0; i <= panes; i += 1) {
        const x = Math.min(w - 4, Math.round((i * (w - 4)) / panes));
        c.fillStyle = "#3a325f";
        c.fillRect(x, 0, 4, h);
        c.fillStyle = "#7e74ae";
        c.fillRect(x, 0, 1, h);
      }
    });
  }

  const PLANT = [
    ".......aa......",
    "..aa..acca.....",
    ".acca.acba.aa..",
    ".abcbaacba.acca",
    "..abcbabcbabcba",
    "a..abcbbcbabcba",
    "caa.abcbcbbcba.",
    "abca.abccbbca..",
    ".abcb.abcbba...",
    "..abccbbcbaaca.",
    "...aabbcbbbcba.",
    ".....abbbbaaa..",
    "....wwwwwwww...",
    "....WwwwwwvV...",
    "....WwwwwwvV...",
    ".....WwwwvV....",
    ".....WwwwvV....",
  ];

  function plant(c, x, y, cell) {
    const [px, py] = iso(x, y, 0).map(Math.round);
    c.fillStyle = "rgba(31, 26, 51, 0.3)";
    c.fillRect(px - 6 * cell, py - cell, 13 * cell, 2 * cell);
    const colors = { a: "#1d6355", b: "#2f9c78", c: "#74e0a8", w: "#d9d3ee", W: "#f1edfb", v: "#b9b0d9", V: "#938ac0" };
    const art = outlined(17 * cell, 19 * cell, (t) => paintCells(t, PLANT, colors, cell, cell, cell));
    c.drawImage(art, px - 8 * cell, py - 17 * cell);
  }

  function paintRoom(c) {
    // the floor slab, then the floor with its tiles and the evening light from the windows
    box(c, -8, -8, -14, ROOM_X + 16, ROOM_Y + 16, 14, "#a79fce", "#5b5088", "#453b70", "#2b2449");
    floorQuad(c, 0, 0, ROOM_X, ROOM_Y, 0, "#827ba8");
    for (let x = 0; x < ROOM_X; x += 38) {
      for (let y = 0; y < ROOM_Y; y += 38) {
        if ((x + y) % 76 === 0) floorQuad(c, x, y, Math.min(38, ROOM_X - x), Math.min(38, ROOM_Y - y), 0, "#8780ad");
      }
    }
    for (let x = 38; x < ROOM_X; x += 38) line(c, iso(x, 0), iso(x, ROOM_Y), "#756e9c");
    for (let y = 38; y < ROOM_Y; y += 38) line(c, iso(0, y), iso(ROOM_X, y), "#756e9c");
    for (let x = 30; x < ROOM_X - 60; x += 62) {
      poly(c, [iso(x, 4), iso(x + 46, 4), iso(x + 74, 60), iso(x + 28, 60)], "rgba(255, 196, 190, 0.13)");
    }

    // back walls: a dark face, the windows, a lit cap on top and the open ends
    poly(c, [iso(0, 0, 0), iso(ROOM_X, 0, 0), iso(ROOM_X, 0, WALL), iso(0, 0, WALL)], "#81769f");
    poly(c, [iso(0, 0, 0), iso(0, ROOM_Y, 0), iso(0, ROOM_Y, WALL), iso(0, 0, WALL)], "#6d6394");
    onWall(c, paintWindows(ROOM_X - 62, 196, 77), "right", 0, 14, WALL - 10);
    onWall(c, paintWindows(ROOM_Y - 26, 0, 4242), "left", 0, 14, WALL - 10);
    [[7, "#554b80"], [6, "#a59bc9"], [22, "#554b80"], [23, "#b3a9d6"]].forEach(([z, color]) => {
      line(c, iso(0, 0, z), iso(ROOM_X, 0, z), color);
      line(c, iso(0, 0, z), iso(0, ROOM_Y, z), color);
    });
    line(c, iso(0, 0, 0), iso(ROOM_X, 0, 0), "#4a4073");
    line(c, iso(0, 0, 0), iso(0, ROOM_Y, 0), "#4a4073");
    line(c, iso(0, 0, 0), iso(0, 0, WALL), "#4a4073");
    const cap = "#c2b9e4";
    poly(c, [iso(-8, -8, WALL), iso(ROOM_X, -8, WALL), iso(ROOM_X, 0, WALL), iso(0, 0, WALL)], cap);
    poly(c, [iso(-8, -8, WALL), iso(0, 0, WALL), iso(0, ROOM_Y, WALL), iso(-8, ROOM_Y, WALL)], cap);
    line(c, iso(-8, -8, WALL), iso(ROOM_X, -8, WALL), "#ece6ff");
    line(c, iso(-8, -8, WALL), iso(-8, ROOM_Y, WALL), "#ece6ff");
    line(c, iso(0, 0, WALL), iso(ROOM_X, 0, WALL), "#8e83bb");
    line(c, iso(0, 0, WALL), iso(0, ROOM_Y, WALL), "#8e83bb");
    poly(c, [iso(ROOM_X, -8, 0), iso(ROOM_X, 0, 0), iso(ROOM_X, 0, WALL), iso(ROOM_X, -8, WALL)], "#5b5088");
    poly(c, [iso(-8, ROOM_Y, 0), iso(0, ROOM_Y, 0), iso(0, ROOM_Y, WALL), iso(-8, ROOM_Y, WALL)], "#9b90c6");

    // a small landscape at the end of the right wall
    onWall(c, texture(30, 34, (t) => {
      t.fillStyle = INK;
      t.fillRect(0, 0, 30, 34);
      t.fillStyle = "#e8e2f7";
      t.fillRect(1, 1, 28, 32);
      t.fillStyle = "#f3a68f";
      t.fillRect(5, 5, 20, 24);
      t.fillStyle = "#ffe09a";
      t.fillRect(15, 9, 6, 6);
      t.fillStyle = "#7a5aa6";
      t.fillRect(5, 20, 20, 9);
      t.fillRect(8, 16, 8, 4);
    }), "right", 0, ROOM_X - 40, 76);

    plant(c, 20, ROOM_Y - 22, 2);
    plant(c, ROOM_X - 20, 26, 2);
  }

  // ---------------------------------------------------------------- one desk

  function paintDesk(c, desk, lit) {
    const { x, y } = desk;
    floorQuad(c, x - 2, y - 2, 98, 94, 0, "rgba(31, 26, 51, 0.16)");
    const cap = lit ? "#fff0b8" : "#d5cdf0";
    const edge = "#4a4073";
    // two low walls around the desk; the right one is drawn first, it stands further back
    box(c, x, y, 0, 94, 4, 42, cap, "#a59cd0", "#7b70a8", edge);
    box(c, x, y, 0, 4, 84, 42, cap, "#8f85bd", "#9087bd", edge);
    line(c, iso(x + 6, y + 4, 5), iso(x + 93, y + 4, 5), "#8a80b8");
    line(c, iso(x + 4, y + 6, 5), iso(x + 4, y + 83, 5), "#7b70a8");

    onWall(c, texture(24, 24, (t) => { // a poster
      t.fillStyle = "#e9e4f8";
      t.fillRect(0, 0, 24, 24);
      t.fillStyle = "#6fb7d8";
      t.fillRect(2, 2, 20, 20);
      t.fillStyle = "#ffe09a";
      t.fillRect(13, 5, 5, 5);
      t.fillStyle = "#3f8f86";
      t.fillRect(2, 14, 20, 8);
      t.fillRect(5, 11, 7, 3);
    }), "left", x + 4, y + 46, 36);
    onWall(c, texture(21, 14, (t) => { // two sticky notes
      t.fillStyle = "#ffe08a";
      t.fillRect(0, 0, 9, 9);
      t.fillStyle = "#c79a3f";
      t.fillRect(2, 3, 5, 1);
      t.fillRect(2, 5, 4, 1);
      t.fillStyle = "#86e6cd";
      t.fillRect(12, 4, 9, 9);
      t.fillStyle = "#3f9d88";
      t.fillRect(14, 7, 5, 1);
      t.fillRect(14, 9, 3, 1);
    }), "right", y + 4, x + 71, 37);

    // desk: legs and drawers first, then the top
    box(c, x + 24, y + 34, 0, 3, 3, 20, "#cfc8ea", "#a9a0cf", "#8a80b8", edge);
    box(c, x + 66, y + 8, 0, 24, 29, 20, "#cfc8ea", "#c3bbe2", "#9a90c4", edge);
    [7, 13].forEach((z) => line(c, iso(x + 67, y + 37, z), iso(x + 89, y + 37, z), "#8a80b8"));
    [10, 16].forEach((z) => line(c, iso(x + 76, y + 37, z), iso(x + 80, y + 37, z), "#5b5088"));
    box(c, x + 22, y + 5, 20, 70, 33, 3, "#efecfa", "#c3bbe2", "#a79ecf", edge);

    // monitor back and stand, keyboard, mouse, mug
    floorQuad(c, x + 44, y + 9, 16, 10, 23, "#4a4470");
    box(c, x + 30, y + 11, 26, 44, 3, 30, "#5a5385", "#262140", "#332d54", INK);
    floorQuad(c, x + 36, y + 22, 28, 10, 23, "#4a4470");
    for (let k = 0; k < 3; k += 1) line(c, iso(x + 38, y + 24 + k * 3, 23), iso(x + 61, y + 24 + k * 3, 23), "#8d86b8");
    floorQuad(c, x + 68, y + 24, 5, 6, 23, "#ffffff");
    const [mx, my] = iso(x + 82, y + 18, 23).map(Math.round);
    c.fillStyle = INK;
    c.fillRect(mx - 5, my - 9, 10, 11);
    c.fillRect(mx + 5, my - 7, 3, 6);
    c.fillStyle = "#7fd8c6";
    c.fillRect(mx - 4, my - 6, 8, 7);
    c.fillStyle = "#b6f2e6";
    c.fillRect(mx - 4, my - 6, 2, 7);
    c.fillStyle = "#6b3f2e";
    c.fillRect(mx - 4, my - 8, 8, 2);
    plant(c, x + 15, y + 80, 1);
  }

  const SCREEN_W = 40;
  const SCREEN_H = 24;

  // what a monitor shows depends on the job; a worker who had nothing to do has a dark screen
  function paintScreen(c, kind, tick, on) {
    c.fillStyle = on ? "#171a33" : "#1c1932";
    c.fillRect(0, 0, SCREEN_W, SCREEN_H);
    if (!on) {
      c.fillStyle = "#4d4677";
      c.fillRect(17, 11, 6, 2);
      return;
    }
    c.fillStyle = "#39355e";
    c.fillRect(0, 0, SCREEN_W, 3);
    ["#ff7d8a", "#ffd479", "#74e3b5"].forEach((color, i) => {
      c.fillStyle = color;
      c.fillRect(2 + i * 3, 1, 1, 1);
    });
    if (kind === "GROWTH") {
      c.fillStyle = "#59e0b8";
      let y = 17;
      const rnd = seeded(91 + Math.floor(tick / 8));
      for (let x = 2; x < SCREEN_W - 2; x += 1) {
        if (x % 4 === 0) y = clamp(y + Math.round((rnd() - 0.6) * 6), 6, 20);
        c.fillRect(x, y, 1, 2);
      }
      return;
    }
    if (kind === "QA_CRITIC") {
      for (let i = 0; i < 4; i += 1) {
        const done = i < Math.floor(tick / 10) % 5;
        c.fillStyle = done ? "#59e0b8" : "#5d578a";
        c.fillRect(3, 6 + i * 4, 3, 3);
        c.fillStyle = "#9b95cc";
        c.fillRect(9, 7 + i * 4, 12 + ((i * 7) % 14), 1);
      }
      return;
    }
    const colors = { CEO: ["#ffb3a1", "#c7bdf5"], RESEARCHER: ["#8fd0ff", "#f0ecff"], SPECIALIST: ["#ffd479", "#a6e3ff"] }[kind]
      || ["#7fe3c8", "#ff9e7d"];
    const scroll = Math.floor(tick / 5);
    for (let row = 0; row < 6; row += 1) {
      const n = row + scroll;
      c.fillStyle = colors[n % 3 === 0 ? 1 : 0];
      c.fillRect(3 + ((n * 5) % 7), 5 + row * 3, 8 + ((n * 11) % 17), 1);
    }
  }

  // ---------------------------------------------------------------- people

  const FACE = [
    "................",
    "................",
    "................",
    ".....sssssss....",
    "....sssssssss...",
    "....sssssssss...",
    "....sssssssss...",
    "....ssssessse...",
    "....dsssessse...",
    "....dsssssssss..",
    "....dsspsssss...",
    "....ddssssmms...",
    ".....ddsssss....",
    "......ddsss.....",
  ];

  const HAIR = {
    messy: [
      "....h.hh.hh.....",
      "...hhhhhhhhhh...",
      "..hhhllhhhhhhh..",
      "..hhlhhhhhhhhhh.",
      "..hhhhhhhhhhhh..",
      "..hhhhhhh.hh.h..",
      "..khhhhh........",
      "..khhhh.........",
      "..kkhh..........",
      "...khh..........",
      "...kk...........",
    ],
    fade: [
      "................",
      ".....hhhhhhh....",
      "....hhllhhhhh...",
      "...hhlhhhhhhhh..",
      "...hhhhhhhhhhh..",
      "...hhhhh........",
      "...khh..........",
      "...kh...........",
    ],
    bob: [
      ".....hhhhhh.....",
      "...hhhhhhhhhh...",
      "..hhhlllhhhhhh..",
      "..hhlhhhhhhhhh..",
      ".hhhhhhhhhhhhh..",
      ".hhhhhhhh..hhh..",
      ".hhhhhhh.....h..",
      ".khhhhh.........",
      ".khhhhh.........",
      ".khhhhh.........",
      ".kkhhh..........",
      ".kkhhhh.........",
      "..kkhh..........",
    ],
    ponytail: [
      ".....hhhhhh.....",
      "....hhhhhhhhh...",
      "...hhlllhhhhhh..",
      ".hhhhlhhhhhhhh..",
      "hhhhhhhhhhhhh...",
      "hh.hhhhhh...h...",
      "hh.hhhhh........",
      "khh.hhh.........",
      "khh.hh..........",
      ".khh............",
      "..kh............",
    ],
    updo: [
      "...hhhh.........",
      "..hhlhhhhhhh....",
      "..hhhhhllhhhhh..",
      "...hhhlhhhhhhh..",
      "...hhhhhhhhhh...",
      "...hhhhhhh..h...",
      "...khhhhh.......",
      "...kkhh.........",
      "....kk..........",
    ],
    long: [
      ".....hhhhhh.....",
      "...hhhhhhhhhh...",
      "..hhhlllhhhhhh..",
      "..hhlhhhhhhhhh..",
      ".hhhhhhhhhhhhh..",
      ".hhhhhhhh..hhh..",
      ".hhhhhhh.....h..",
      ".hhhhhh.........",
      ".khhhhh.........",
      ".khhhhh.........",
      ".khhhhh.........",
      ".khhhhhh........",
      ".kkhhhhh........",
      ".kkhhhhh........",
      "..kkhhh.........",
    ],
    curly: [
      "...hh.hhh.hh....",
      "..hhhhhhhhhhhh..",
      ".hhlhhlhhhlhhhh.",
      ".hhhhhhhhhhhhhh.",
      "hhhlhhhhhhhhhhh.",
      "hhhhhhhh.hh.hhh.",
      ".hhlhhh.......h.",
      "hhhhhh..........",
      ".hhhhh..........",
      ".khhlh..........",
      "..khh...........",
    ],
    spiky: [
      "..h..h..h..h....",
      "..hh.hh.hh.hh.h.",
      ".hhhhhhhhhhhhhh.",
      "..hhllhhhhhhhh..",
      ".hhhlhhhhhhhhhh.",
      "..hhhhhh.h.h.h..",
      "..khhhh.........",
      "..khhh..........",
      "...kh...........",
    ],
    mohawk: [
      "....hhhhhhhh....",
      "...hhhllhhhh....",
      "...hhhlhhhhh....",
      "...hhh..........",
      "...hh...........",
      "...hh...........",
      "...kh...........",
      "...k............",
    ],
    bald: [],
  };
  const wears = (look, thing) => (look.accessory || "").split(" ").includes(thing);
  const accent = (look) => look.accent || "#9ff0d0";

  function paintCells(c, rows, colors, x, y, cell) {
    rows.forEach((row, r) => {
      for (let i = 0; i < row.length; i += 1) {
        const color = colors[row[i]];
        if (!color) continue;
        c.fillStyle = color;
        c.fillRect(x + i * cell, y + r * cell, cell, cell);
      }
    });
  }

  function paintHead(c, look, x, y, cell, blink) {
    const colors = {
      s: look.skin,
      d: shade(look.skin, -0.2),
      p: shade(look.skin, -0.08),
      e: blink ? shade(look.skin, -0.35) : look.eyes || "#1d1830",
      m: shade(look.skin, -0.45),
      h: look.hair,
      l: shade(look.hair, 0.28),
      k: shade(look.hair, -0.35),
    };
    paintCells(c, FACE, colors, x, y, cell);
    paintCells(c, HAIR[look.hairStyle] || HAIR.messy, colors, x, y, cell);
    const at = (cx, cy, w, h, color) => {
      c.fillStyle = color;
      c.fillRect(x + cx * cell, y + cy * cell, w * cell, h * cell);
    };
    if (wears(look, "beard")) {
      at(6, 9.5, 1.5, 3, look.hair);
      at(7, 11.2, 5, 1.6, look.hair);
      at(9, 9.2, 4, 0.7, look.hair);
    }
    if (wears(look, "glasses")) {
      [[7, 6.5], [11, 6.5]].forEach(([gx, gy]) => {
        at(gx, gy, 3, 0.5, "#2a2347");
        at(gx, gy + 2.5, 3, 0.5, "#2a2347");
        at(gx, gy, 0.5, 3, "#2a2347");
        at(gx + 2.5, gy, 0.5, 3, "#2a2347");
      });
      at(10, 7, 1, 0.5, "#2a2347");
      at(4.5, 7, 2.5, 0.5, "#2a2347");
    }
    if (wears(look, "sunglasses")) {
      at(7, 6.8, 3, 2.4, "#1d1830");
      at(11, 6.8, 3, 2.4, "#1d1830");
      at(4.5, 6.8, 9, 0.6, "#1d1830");
      at(7.5, 7.4, 1, 0.5, "#6f66a0");
      at(11.5, 7.4, 1, 0.5, "#6f66a0");
    }
    if (wears(look, "earring")) at(5, 9, 1, 1.3, "#f2c53d");
    if (wears(look, "cap")) {
      at(4, 0, 8, 1.5, accent(look));
      at(3, 1, 10, 2.6, accent(look));
      at(10, 3.2, 6, 1, shade(accent(look), -0.25));
    }
    if (wears(look, "beanie")) {
      at(4, -0.5, 9, 1.5, accent(look));
      at(3, 0.5, 11, 3, accent(look));
      at(3, 3, 11, 1.3, shade(accent(look), 0.3));
    }
    if (wears(look, "crown")) {
      at(4, 1.5, 9, 1.8, "#f2c53d");
      [4, 7.7, 11.4].forEach((cx) => at(cx, -0.3, 1.6, 2, "#f2c53d"));
      at(8, 2, 1, 0.9, "#d8343f");
    }
    if (wears(look, "flower")) {
      at(4, 3, 3, 1, accent(look));
      at(5, 2, 1, 3, accent(look));
      at(5, 3, 1, 1, "#ffe08a");
    }
    if (wears(look, "headphones")) {
      at(3.5, 3, 1, 4, "#8ff0dc");
      at(4.5, 1, 1, 2, "#8ff0dc");
      at(5.5, 0, 4, 1, "#8ff0dc");
      at(4, 6, 3, 4, "#2a2347");
      at(4.5, 6.5, 2, 3, "#8ff0dc");
    }
  }

  // the body, the chair and the arms; two frames for typing hands
  function paintPerson(c, look, handUp, headDown, blink) {
    const cell = 2;
    const put = (x, y, w, h, color) => {
      c.fillStyle = color;
      c.fillRect(x * cell, y * cell, w * cell, h * cell);
    };
    const out = look.outfit;
    const outDark = shade(out, -0.28);
    const outLight = shade(out, 0.22);
    // chair: foot, post, seat, back
    put(6, 34, 13, 1, "#2f2950");
    put(9, 32, 7, 2, "#3b3463");
    put(5, 35, 2, 2, INK);
    put(12, 35, 2, 2, INK);
    put(18, 35, 2, 2, INK);
    put(11.5, 28, 2, 5, "#4b4378");
    put(5, 26, 14, 2.5, "#4b4378");
    put(5, 26, 14, 0.5, "#746ba6");
    // legs
    put(10, 23.5, 10, 3.5, "#2d2850");
    put(10, 23.5, 10, 0.5, "#453e72");
    put(17, 26, 3, 6, "#2d2850");
    put(17, 31.5, 5, 2, "#ece8fa");
    put(17, 33, 5, 0.5, "#a59dcb");
    // torso
    put(8, 14.5, 7, 10, out);
    put(7, 15.5, 1, 9, outDark);
    put(8, 14.5, 2, 10, outDark);
    put(13, 15, 1.5, 8, outLight);
    put(10, 13.5, 4, 1.5, shade(look.skin, -0.2));
    if (wears(look, "stripes")) [16.5, 18.5, 20.5, 22.5].forEach((y) => put(8, y, 6.5, 0.8, accent(look)));
    if (wears(look, "tie")) put(12.5, 15, 1.2, 6, accent(look));
    if (wears(look, "pin")) put(13, 17, 1, 1, "#ffe08a");
    if (wears(look, "collar")) put(9.5, 14.5, 5, 1, "#f5f1ff");
    if (wears(look, "badge")) put(12, 18, 2, 2.5, "#f5f1ff");
    // chair back, in front of the back
    put(3, 15, 4.5, 11, "#3b3463");
    put(3, 15, 1, 11, "#5f568f");
    put(4.5, 18, 2, 0.5, "#746ba6");
    put(4.5, 20, 2, 0.5, "#746ba6");
    // arm to the keyboard
    const hy = handUp ? -0.5 : 0;
    put(10, 16, 3, 5, outDark);
    put(11, 19.5, 5, 2.5, out);
    put(15, 18.5 + hy, 4, 2.5, out);
    put(15, 18.5 + hy, 4, 0.5, outLight);
    put(19, 18 + hy, 3, 2, look.skin);
    put(21, 19.5 + hy, 1.5, 1, shade(look.skin, -0.2));
    paintHead(c, look, 2 * cell, headDown ? 1 : 0, cell, blink);
    if (wears(look, "scarf")) {
      put(8.5, 13.2, 6.5, 2, accent(look));
      put(9, 15, 2, 4, shade(accent(look), -0.2));
    }
  }

  const PERSON_W = 50;
  const PERSON_H = 78;

  function personSprite(look, handUp, headDown, blink) {
    return outlined(PERSON_W, PERSON_H, (c) => {
      c.translate(2, 2);
      paintPerson(c, look, handUp, headDown, blink);
    });
  }

  function paintPortrait(canvas, profile) {
    const c = canvas.getContext("2d");
    const cell = canvas.width / 16;
    const look = profile.look;
    c.fillStyle = "#4a3f7d";
    c.fillRect(0, 0, canvas.width, canvas.height);
    c.fillStyle = "#5c4f97";
    c.fillRect(0, 0, canvas.width, cell * 7);
    c.fillStyle = "#8a5fa8";
    c.fillRect(0, cell * 9, canvas.width, cell * 2);
    c.fillStyle = shade(look.skin, -0.2);
    c.fillRect(cell * 6, cell * 13, cell * 4, cell * 2);
    c.fillStyle = look.outfit;
    c.fillRect(cell * 3, cell * 14, cell * 10, cell * 2);
    c.fillStyle = shade(look.outfit, -0.28);
    c.fillRect(cell * 2, cell * 15, cell * 2, cell);
    const put = (x, y, w, h, color) => {
      c.fillStyle = color;
      c.fillRect(x * cell, y * cell, w * cell, h * cell);
    };
    if (wears(look, "stripes")) put(3, 14.9, 10, 0.5, accent(look));
    if (wears(look, "tie")) put(8, 14, 1, 2, accent(look));
    if (wears(look, "pin")) put(11, 14.6, 0.8, 0.8, "#ffe08a");
    if (wears(look, "badge")) put(9.8, 14.5, 1.6, 1.2, "#f5f1ff");
    paintHead(c, look, 0, cell * 0.5, cell, false);
    if (wears(look, "collar")) put(5, 13.8, 6, 0.8, "#f5f1ff");
    if (wears(look, "scarf")) {
      put(4.5, 13, 7, 1.7, accent(look));
      put(5, 14.7, 2, 1.3, shade(accent(look), -0.2));
    }
  }

  // the whole person at a desk, for the mirror the agents look into (src/avc/avatar.py)
  function paintFigure(canvas, profile) {
    canvas.width = PERSON_W;
    canvas.height = PERSON_H;
    canvas.getContext("2d").drawImage(personSprite(profile.look, false, false, false), 0, 0);
  }

  // ---------------------------------------------------------------- the office with its people, and the replay

  function firstSentence(text) {
    const sentence = text.match(/^(.{18,200}?[.!?])(\s|$)/);
    const first = sentence ? sentence[1] : text;
    return first.length > 200 ? `${first.slice(0, 199)}…` : first;
  }

  class Office {
    constructor(options) {
      this.canvas = options.canvas;
      this.canvas.width = W * 2; // twice the art's size, so its pixels stay sharp when the page scales it
      this.canvas.height = H * 2;
      this.ctx = this.canvas.getContext("2d");
      this.ctx.imageSmoothingEnabled = false;
      this.ctx.scale(2, 2);
      this.labelLayer = options.labelLayer;
      this.bubbleLayer = options.bubbleLayer;
      this.lineOf = options.lineOf; // what an event says, in words a visitor understands
      this.onSelect = options.onSelect;
      this.onStep = options.onStep;
      this.onPlayState = options.onPlayState;

      this.team = []; // { profile, worked }
      this.floor = 0;
      this.selectedId = null;
      this.speakerId = null;
      this.events = [];
      this.index = -1;
      this.playing = false;
      this.speed = 1;
      this.still = false;
      this.bubble = null;
      this.nextStepAt = 0;
      this.tick = 0;
      this.lastFrame = 0;
      this.sprites = new Map();

      this.room = texture(W, H, paintRoom);
      this.screen = texture(SCREEN_W, SCREEN_H, () => {});
      this.deskArt = [false, true].map((lit) => texture(200, 152, (c) => { // all desks look the same: draw one once
        c.translate(95 - ORIGIN_X, 48 - ORIGIN_Y);
        paintDesk(c, { x: 0, y: 0 }, lit);
      }));

      this.canvas.addEventListener("click", (e) => {
        const i = this.deskAt(e);
        if (i >= 0) this.onSelect(this.seated()[i].profile);
      });
      this.canvas.addEventListener("mousemove", (e) => {
        this.canvas.style.cursor = this.deskAt(e) >= 0 ? "pointer" : "default";
      });
      const loop = (now) => {
        // a still office draws only when something changed
        if (now - this.lastFrame >= MIN_FRAME_MS) {
          this.lastFrame = now;
          this.advance(now);
          if (!this.isStill() || this.dirty) this.draw();
        }
        requestAnimationFrame(loop);
      };
      requestAnimationFrame(loop);
    }

    isStill() {
      return this.still || prefersReducedMotion();
    }

    // --- people

    floors() {
      return Math.max(1, Math.ceil(this.team.length / DESKS_PER_FLOOR));
    }

    seated() {
      return this.team.slice(this.floor * DESKS_PER_FLOOR, (this.floor + 1) * DESKS_PER_FLOOR);
    }

    setTeam(team) {
      this.team = team;
      this.floor = Math.min(this.floor, this.floors() - 1);
      this.renderLabels();
    }

    setFloor(floor) {
      this.floor = clamp(floor, 0, this.floors() - 1);
      this.renderLabels();
      this.placeBubble();
    }

    select(id) {
      this.selectedId = id;
      const seat = this.team.findIndex((m) => m.profile.id === id);
      if (seat >= 0) this.floor = Math.floor(seat / DESKS_PER_FLOOR);
      this.renderLabels();
      this.placeBubble();
    }

    renderLabels() {
      this.dirty = true;
      const people = this.seated();
      const shown = JSON.stringify(people.map((m) => [m.profile.id, m.profile.name, m.worked]));
      if (shown !== this.labelsShown) this.buildLabels(people); // the same people keep their buttons, and so the keyboard focus
      this.labelsShown = shown;
      people.forEach((m, i) => this.labelLayer.children[i].classList.toggle("selected", m.profile.id === this.selectedId));
    }

    buildLabels(people) {
      this.labelLayer.replaceChildren();
      people.forEach(({ profile, worked }, i) => {
        const tag = document.createElement("button");
        tag.type = "button";
        tag.className = `name-tag${worked ? "" : " resting"}`;
        const [x, y] = this.seatPoint(i);
        tag.style.left = `${(x / W) * 100}%`;
        tag.style.top = `${((y + 3) / H) * 100}%`;
        tag.textContent = profile.name.split(" ")[0];
        tag.setAttribute("aria-label", `${profile.name}: see what they said`);
        tag.addEventListener("click", () => this.onSelect(profile));
        this.labelLayer.appendChild(tag);
      });
    }

    // where the chair stands on the floor
    seatPoint(i) {
      return iso(DESKS[i].x + 44, DESKS[i].y + 64, 0).map(Math.round);
    }

    deskAt(e) {
      const rect = this.canvas.getBoundingClientRect();
      const px = ((e.clientX - rect.left) / rect.width) * W;
      const py = ((e.clientY - rect.top) / rect.height) * H;
      for (let i = this.seated().length - 1; i >= 0; i -= 1) {
        const [x, y] = this.seatPoint(i);
        if (px >= x - 42 && px <= x + 70 && py >= y - 76 && py <= y + 8) return i;
      }
      return -1;
    }

    // --- drawing

    sprite(profile, handUp, headDown, blink) {
      const key = `${JSON.stringify(profile.look)}|${handUp}|${headDown}|${blink}`;
      if (!this.sprites.has(key)) this.sprites.set(key, personSprite(profile.look, handUp, headDown, blink));
      return this.sprites.get(key);
    }

    draw() {
      this.dirty = false;
      const c = this.ctx;
      const people = this.seated();
      const moving = !this.isStill();
      c.clearRect(0, 0, W, H);
      c.drawImage(this.room, 0, 0);
      DESKS.forEach((desk, i) => {
        const member = people[i];
        const talks = member && member.profile.id === this.speakerId;
        const [dx, dy] = iso(desk.x, desk.y);
        c.drawImage(this.deskArt[Number(Boolean(member && (talks || member.profile.id === this.selectedId)))], dx - 95, dy - 48);
        const on = Boolean(member && (member.worked || talks));
        paintScreen(this.screen.getContext("2d"), member && member.profile.role, moving ? this.tick + i * 13 : i * 13, on);
        onWall(c, this.screen, "right", desk.y + 14, desk.x + 32, 53);
        if (!member) return;
        const t = this.tick + i * 7;
        const typing = moving && on && t % 46 < 34;
        const [x, y] = this.seatPoint(i);
        c.fillStyle = "rgba(31, 26, 51, 0.28)";
        c.fillRect(x - 20, y - 2, 40, 5);
        c.drawImage(
          this.sprite(member.profile, typing && t % 4 < 2, moving && t % 40 < 20, moving && t % 60 < 2),
          x - 28,
          y - PERSON_H + 3
        );
      });
    }

    // --- replay

    loadEvents(events) {
      this.events = events;
      this.index = -1;
      this.setPlaying(false);
      this.hush();
      this.onStep(-1);
    }

    hush() {
      this.speakerId = null;
      this.bubble = null;
      this.bubbleLayer.replaceChildren();
      this.dirty = true;
    }

    setPlaying(on) {
      this.playing = on;
      this.onPlayState(on);
    }

    play() {
      if (this.events.length === 0) return;
      this.setPlaying(true);
      this.show(this.index >= this.events.length - 1 ? 0 : this.index + 1, true);
    }

    pause() {
      this.setPlaying(false);
    }

    seekTo(i) {
      this.pause();
      if (this.events.length > 0) this.show(clamp(i, 0, this.events.length - 1), false);
    }

    show(i, typed) {
      this.hush();
      this.index = i;
      const ev = this.events[i];
      const full = firstSentence(this.lineOf(ev));
      this.nextStepAt = performance.now() + clamp(2200 + full.length * 55, 2600, 9000) / this.speed;
      const isNote = window.AVCRoster.isSystemNoticeEvent(ev);
      const profile = window.AVCRoster.resolveCharacter(ev.actor_role, ev.specialist_name);
      const seat = this.team.findIndex((m) => m.profile.id === profile.id);
      if (!isNote && seat >= 0) {
        this.speakerId = profile.id;
        this.floor = Math.floor(seat / DESKS_PER_FLOOR);
        this.renderLabels();
      }
      const box = document.createElement("div");
      box.className = "speech";
      const who = document.createElement("strong");
      who.textContent = isNote ? "The program" : profile.name;
      const body = document.createElement("span");
      const rest = document.createElement("span"); // the words still to come hold the bubble's size
      rest.style.visibility = "hidden";
      const instant = !typed || prefersReducedMotion();
      body.textContent = instant ? full : "";
      rest.textContent = instant ? "" : full;
      box.append(who, body, rest);
      this.bubbleLayer.appendChild(box);
      this.bubble = { box, body, rest, full, shown: instant ? full.length : 0, voice: isNote ? null : profile.voice, seat: isNote ? -1 : seat };
      this.placeBubble();
      this.onStep(i);
    }

    // someone without a desk (they left) and AVC's own notes speak from the top of the room
    placeBubble() {
      if (!this.bubble) return;
      const { box, seat } = this.bubble;
      const here = seat >= 0 && Math.floor(seat / DESKS_PER_FLOOR) === this.floor;
      box.classList.toggle("notice", !here);
      if (!here) return;
      const [x, y] = this.seatPoint(seat % DESKS_PER_FLOOR);
      const stage = this.bubbleLayer.parentElement; // the whole bubble stays inside the room picture
      const half = (box.offsetWidth / 2 + 4) / stage.clientWidth;
      box.style.left = `${clamp(x / W, half, 1 - half) * 100}%`;
      box.style.top = `${Math.max((y - PERSON_H - 2) / H, (box.offsetHeight + 4) / stage.clientHeight) * 100}%`;
    }

    advance(now) {
      this.tick += 1;
      const b = this.bubble;
      if (b && b.shown < b.full.length) {
        b.shown = Math.min(b.full.length, b.shown + Math.ceil(3 * this.speed));
        b.body.textContent = b.full.slice(0, b.shown);
        b.rest.textContent = b.full.slice(b.shown);
        if (b.voice && this.tick % 2 === 0) window.AVCOkamiVoice.speakSyllable(b.voice, b.full[b.shown - 1], b.shown);
      }
      if (this.playing && now >= this.nextStepAt) {
        if (this.index < this.events.length - 1) this.show(this.index + 1, true);
        else this.setPlaying(false);
      }
    }
  }

  window.AVCOffice = {
    create: (options) => new Office(options),
    paintPortrait,
    paintFigure,
  };
})();
