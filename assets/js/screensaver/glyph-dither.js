/* === Screensaver Mode: Glyph Dither === */

// Samples the selected GL Dither pattern per cell (JS noise without WebGL2),
// snaps it to one of LEVELS, and draws a prebuilt tile per level: a rounded box
// filled from a gradient map with a hatch glyph knocked out of it.
(function () {
  "use strict";

  var BG = "#000000";
  var CELL = 20;
  var GAP = 1;
  var LEVELS = 7;
  var SCALE = 0.8;
  var CONTRAST = 1.1;
  var SPEED = 1.5;
  var FRAME_MS = 33;
  var FIELD = "warp";

  // Dusk gradient map, darkest first.
  var STOPS = ["#120b2e", "#2b1a6b", "#5b2bb5", "#a63fd1", "#e8569b", "#ff8a4c", "#ffd27a"];

  // Hatch glyphs on a 24-unit grid, sparse to dense.
  var GLYPHS = [
    "M4 20L20 4",
    "M2 14L14 2M10 22L22 10",
    "M4 20L20 4M4 4l16 16",
    "M2 14L14 2M10 22L22 10M2 10l12 12M10 2l12 12",
    "M2 8L8 2M2 16L16 2M8 22L22 8M16 22l6-6M2 8l14 14M2 16l6 6M8 2l14 14M16 2l6 6"
  ];

  var state = { time: 0, seed: 1, atlas: [], lastDraw: 0 };

  // ---------- noise ----------
  function hash(x, y) {
    var h = (Math.imul(x, 374761393) + Math.imul(y, 668265263) + Math.imul(state.seed, 982451653)) | 0;
    h = Math.imul(h ^ (h >>> 13), 1274126177);
    h ^= h >>> 16;
    return (h >>> 0) / 4294967296;
  }
  function valueNoise(x, y) {
    var xi = Math.floor(x);
    var yi = Math.floor(y);
    var xf = x - xi;
    var yf = y - yi;
    var u = xf * xf * (3 - 2 * xf);
    var v = yf * yf * (3 - 2 * yf);
    var top = hash(xi, yi) + (hash(xi + 1, yi) - hash(xi, yi)) * u;
    var bottom = hash(xi, yi + 1) + (hash(xi + 1, yi + 1) - hash(xi, yi + 1)) * u;
    return top + (bottom - top) * v;
  }
  function fbm(x, y) {
    var sum = 0;
    var amp = 0.5;
    var total = 0;
    for (var octave = 0; octave < 4; octave++) {
      sum += valueNoise(x, y) * amp;
      total += amp;
      x *= 2.03;
      y *= 2.03;
      amp *= 0.5;
    }
    return sum / total;
  }

  // Each field maps (x, y, time) to a raw value near 0..1.
  var fields = {
    warp: function (x, y, t) {
      var warpX = fbm(x + t * 0.03, y);
      var warpY = fbm(x + 5.2, y + 1.3 - t * 0.025);
      return fbm(x + 1.6 * warpX + t * 0.02, y + 1.6 * warpY);
    }
  };

  function sample(x, y, t) {
    var value = 0.5 + (fields[FIELD](x, y, t) - 0.5) * CONTRAST * 2.2;
    return value < 0 ? 0 : value > 1 ? 1 : value;
  }

  // ---------- GPU field (GL Dither patterns) ----------
  // Renders the selected GL Dither pattern at one pixel per cell on an
  // offscreen canvas and reads the values back; null means use the JS field.
  var gpu = { instance: null, canvas: null, programs: {}, pixels: null, failed: false, time: 0 };

  function gpuPattern() {
    var key = (window.__ss && window.__ss.ditherPattern) || "trig";
    return window.ssDitherFields.has(key) ? key : "trig";
  }

  function gpuField(cols, rows, w, h) {
    if (gpu.failed || !window.ssDitherFields || typeof HyperGL === "undefined") return null;
    var key = gpuPattern();
    if (!gpu.instance || gpu.instance.gl.isContextLost()) {
      gpu.canvas = document.createElement("canvas");
      gpu.canvas.width = cols;
      gpu.canvas.height = rows;
      gpu.instance = HyperGL.create({ target: gpu.canvas, fragment: window.ssDitherFields.buildFieldShader(key), loop: false });
      if (!gpu.instance) { gpu.failed = true; return null; }
      gpu.programs = {};
      gpu.programs[key] = "_primary";
    }
    if (!gpu.programs[key]) {
      gpu.instance.addProgram(key, window.ssDitherFields.buildFieldShader(key));
      gpu.programs[key] = key;
    }
    gpu.instance.useProgram(gpu.programs[key]);
    if (gpu.canvas.width !== cols || gpu.canvas.height !== rows) {
      gpu.canvas.width = cols;
      gpu.canvas.height = rows;
    }
    if (!gpu.pixels || gpu.pixels.length !== cols * rows * 4) gpu.pixels = new Uint8Array(cols * rows * 4);
    gpu.instance.setUniform("u_screen", [w, h]);
    gpu.instance.setUniform("u_cell", CELL);
    gpu.instance.render(gpu.time);
    var gl = gpu.instance.gl;
    gl.readPixels(0, 0, cols, rows, gl.RGBA, gl.UNSIGNED_BYTE, gpu.pixels);
    return gpu.pixels;
  }

  // ---------- tiles ----------
  function mix(hexA, hexB, amount) {
    var a = ssHexToRgb(hexA);
    var b = ssHexToRgb(hexB);
    var parts = [a.r + (b.r - a.r) * amount, a.g + (b.g - a.g) * amount, a.b + (b.b - a.b) * amount];
    return "#" + parts.map(function (part) { return ("0" + Math.round(part).toString(16)).slice(-2); }).join("");
  }
  function rampColor(position) {
    var scaled = position * (STOPS.length - 1);
    var index = Math.min(STOPS.length - 2, Math.floor(scaled));
    return mix(STOPS[index], STOPS[index + 1], scaled - index);
  }
  function roundedRect(g, x, y, size, radius) {
    g.beginPath();
    g.moveTo(x + radius, y);
    g.arcTo(x + size, y, x + size, y + size, radius);
    g.arcTo(x + size, y + size, x, y + size, radius);
    g.arcTo(x, y + size, x, y, radius);
    g.arcTo(x, y, x + size, y, radius);
    g.closePath();
  }

  // Level 0 stays empty; levels 1..LEVELS-1 spread across the ramp and glyph set.
  function buildAtlas() {
    var inner = CELL - GAP;
    var radius = Math.min(4, inner / 4);
    var box = inner * 0.86;
    var offset = (CELL - box) / 2;
    state.atlas = [null];
    for (var level = 1; level < LEVELS; level++) {
      var tile = document.createElement("canvas");
      tile.width = tile.height = CELL;
      var g = tile.getContext("2d");
      roundedRect(g, GAP / 2, GAP / 2, inner, radius);
      g.fillStyle = rampColor(level / (LEVELS - 1));
      g.fill();
      g.save();
      g.clip();
      g.translate(offset, offset);
      g.scale(box / 24, box / 24);
      g.lineWidth = 2;
      g.lineCap = "round";
      g.strokeStyle = BG;
      var glyph = Math.round(((level - 1) / Math.max(1, LEVELS - 2)) * (GLYPHS.length - 1));
      g.stroke(new Path2D(GLYPHS[glyph]));
      g.restore();
      state.atlas.push(tile);
    }
  }

  function reducedMotion() {
    return document.documentElement.classList.contains("a11y-reduce-motion") ||
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  }

  function glyphInit() {
    state.time = Math.random() * 100;
    state.seed = Math.floor(Math.random() * 100000);
    gpu.time = Math.random() * 1000;
    state.lastDraw = 0;
    buildAtlas();
  }
  function glyphResize() {}

  // Throttled to about 30fps while live; the settings preview draws every call.
  function glyphDraw() {
    var live = window.__ss && window.__ss.isActive;
    var now = performance.now();
    if (live && now - state.lastDraw < FRAME_MS) return;
    state.lastDraw = now;

    var w = ssCanvas.width;
    var h = ssCanvas.height;
    var cols = Math.ceil(w / CELL);
    var rows = Math.ceil(h / CELL);
    var worldScale = 320 * SCALE;
    var t = state.time;
    var pixels = gpuField(cols, rows, w, h);
    ssCtx.fillStyle = BG;
    ssCtx.fillRect(0, 0, w, h);
    for (var row = 0; row < rows; row++) {
      for (var col = 0; col < cols; col++) {
        // GL rows run bottom-up, so screen row 0 reads the last pixel row.
        var value = pixels ? pixels[((rows - 1 - row) * cols + col) * 4] / 255 :
          sample((col + 0.5) * CELL / worldScale, (row + 0.5) * CELL / worldScale, t);
        var level = Math.floor(value * (LEVELS - 1) + 0.5);
        var tile = state.atlas[level < 0 ? 0 : level >= LEVELS ? LEVELS - 1 : level];
        if (tile) ssCtx.drawImage(tile, col * CELL, row * CELL);
      }
    }
    var motion = (FRAME_MS / 1000) * (reducedMotion() ? 0.15 : 1);
    state.time += motion * 0.6 * SPEED;
    gpu.time += motion;
  }

  ssModes["glyph-dither"] = { init: glyphInit, draw: glyphDraw, resize: glyphResize, meta: { name: "Glyph Dither", icon: "grid-2x2", desc: "GL Dither patterns rendered as hatch-glyph tiles" } };
})();
