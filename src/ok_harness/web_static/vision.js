/* Precision Vision Lab: Chameleon ambient color sampler (ambient_colors.h), 1x..24x Wheel Zoom/Pan, 15x15 Pixel Loupe, Astral Corner Brackets, and Star-Link AR Reticle Bursts */
(() => {
  function hsvToHex(hDeg, s, v) {
    let h = hDeg % 360;
    if (h < 0) h += 360;
    const c = v * s;
    const x = c * (1 - Math.abs(((h / 60) % 2) - 1));
    const m = v - c;
    let r = 0, g = 0, b = 0;
    if (h < 60) { r = c; g = x; }
    else if (h < 120) { r = x; g = c; }
    else if (h < 180) { g = c; b = x; }
    else if (h < 240) { g = x; b = c; }
    else if (h < 300) { r = x; b = c; }
    else { r = c; b = x; }
    const toHex = (f) => Math.max(0, Math.min(255, Math.round((f + m) * 255))).toString(16).padStart(2, "0");
    return `#${toHex(r)}${toHex(g)}${toHex(b)}`;
  }

  function rgbToHsv(r, g, b) {
    const rf = r / 255, gf = g / 255, bf = b / 255;
    const mx = Math.max(rf, gf, bf);
    const mn = Math.min(rf, gf, bf);
    const d = mx - mn;
    let h = 0;
    if (d > 1e-5) {
      if (mx === rf) h = 60 * (((gf - bf) / d) % 6);
      else if (mx === gf) h = 60 * ((bf - rf) / d + 2);
      else h = 60 * ((rf - gf) / d + 4);
      if (h < 0) h += 360;
    }
    const s = mx === 0 ? 0 : d / mx;
    return [Math.round(h), Math.round(s * 100), Math.round(mx * 100)];
  }

  /* Faithful port of ok-ap-lite/src/ambient_colors.h with [346°, 18°] error-red guard */
  function sampleAmbientColors(img) {
    const off = document.createElement("canvas");
    off.width = 64;
    off.height = 36;
    const c = off.getContext("2d", { willReadFrequently: true });
    c.drawImage(img, 0, 0, 64, 36);
    const data = c.getImageData(0, 0, 64, 36).data;

    const cols = 8, rows = 4;
    let sumR = 0, sumG = 0, sumB = 0, sumW = 0;
    for (let gy = 0; gy < rows; gy++) {
      const y = Math.floor(((gy * 2 + 1) * 36) / (rows * 2));
      for (let gx = 0; gx < cols; gx++) {
        const x = Math.floor(((gx * 2 + 1) * 64) / (cols * 2));
        const idx = (y * 64 + x) * 4;
        const r = data[idx], g = data[idx + 1], b = data[idx + 2];
        const mx = Math.max(r, g, b);
        const mn = Math.min(r, g, b);
        if (mx < 18 || mn > 246) continue;
        const w = (mx - mn) + 24;
        sumR += r * w;
        sumG += g * w;
        sumB += b * w;
        sumW += w;
      }
    }
    if (sumW <= 1) {
      return { head: "#4ae0ba", tail: "#3fa9f5", hue: 168 };
    }
    const rf = sumR / sumW / 255;
    const gf = sumG / sumW / 255;
    const bf = sumB / sumW / 255;
    const mx = Math.max(rf, gf, bf);
    const mn = Math.min(rf, gf, bf);
    const delta = mx - mn;

    let hue = 195;
    if (delta > 0.03) {
      if (mx === rf) hue = 60 * (((gf - bf) / delta) % 6);
      else if (mx === gf) hue = 60 * ((bf - rf) / delta + 2);
      else hue = 60 * ((rf - gf) / delta + 4);
      if (hue < 0) hue += 360;
    }
    // Strictly preserve [346°, 18°] crimson error zone
    if (hue < 18) hue = 24;
    else if (hue > 346) hue = 338;

    const sat = Math.max(0.58, Math.min(0.88, mx > 0.01 ? (delta / mx) * 1.15 + 0.32 : 0.62));
    const val = Math.max(0.84, Math.min(0.98, mx * 0.4 + 0.68));
    const head = hsvToHex(hue, sat, val);

    let tailHue = (hue + 38) % 360;
    if (tailHue < 18) tailHue = 26;
    else if (tailHue > 346) tailHue = 338;
    const tail = hsvToHex(tailHue, Math.max(0.52, Math.min(0.85, sat * 0.92)), Math.max(0.8, Math.min(0.96, val * 0.96)));
    return { head, tail, hue: Math.round(hue) };
  }

  function drawCornerBrackets(ctx, x, y, w, h, leg, weight, color, alpha = 1) {
    const lx = Math.min(leg, Math.max(3, w * 0.42));
    const ly = Math.min(leg, Math.max(3, h * 0.42));
    const r = x + w;
    const b = y + h;
    ctx.save();
    ctx.globalAlpha = alpha;
    ctx.strokeStyle = color;
    ctx.lineWidth = weight;
    ctx.lineCap = "square";
    ctx.beginPath();
    // Top-left
    ctx.moveTo(x, y + ly); ctx.lineTo(x, y); ctx.lineTo(x + lx, y);
    // Top-right
    ctx.moveTo(r - lx, y); ctx.lineTo(r, y); ctx.lineTo(r, y + ly);
    // Bottom-right
    ctx.moveTo(r, b - ly); ctx.lineTo(r, b); ctx.lineTo(r - lx, b);
    // Bottom-left
    ctx.moveTo(x + lx, b); ctx.lineTo(x, b); ctx.lineTo(x, b - ly);
    ctx.stroke();
    ctx.restore();
  }

  function drawRotatedBrackets(ctx, cx, cy, radius, angleRad, leg, weight, color, alpha = 1) {
    ctx.save();
    ctx.globalAlpha = alpha;
    ctx.strokeStyle = color;
    ctx.lineWidth = weight;
    for (let corner = 0; corner < 4; corner++) {
      const a = angleRad + corner * (Math.PI / 2);
      const cs = Math.cos(a), sn = Math.sin(a);
      const rot = (px, py) => [cx + px * cs - py * sn, cy + px * sn + py * cs];
      const [x0, y0] = rot(radius - leg, -radius);
      const [x1, y1] = rot(radius, -radius);
      const [x2, y2] = rot(radius, -radius + leg);
      ctx.beginPath();
      ctx.moveTo(x0, y0);
      ctx.lineTo(x1, y1);
      ctx.lineTo(x2, y2);
      ctx.stroke();
    }
    ctx.restore();
  }

  class VisionWorkbenchCanvas {
    constructor(opts) {
      this.wrap = opts.wrap;
      this.canvas = opts.canvas;
      this.loupeCanvas = opts.loupeCanvas;
      this.onBoxChange = opts.onBoxChange;
      this.onCursorSample = opts.onCursorSample;
      this.onSelectCocoBox = opts.onSelectCocoBox;
      this.onAmbientSample = opts.onAmbientSample;

      this.img = null;
      this.pixelReader = document.createElement("canvas");
      this.pixelCtx = this.pixelReader.getContext("2d", { willReadFrequently: true });

      this.zoom = 1;
      this.panX = 0;
      this.panY = 0;
      this.box = { x: 0.25, y: 0.25, toX: 0.75, toY: 0.75 };
      this.showCoco = true;
      this.cocoBoxes = [];
      this.matchCandidates = [];
      this.reticles = [];
      this.skips = [];
      this.cursorPixel = null;

      this.dragMode = null;
      this.dragStartClient = null;
      this.dragStartNorm = null;
      this.origBox = null;
      this.origPan = null;
      this.animRaf = 0;

      this._bind();
    }

    setImage(img, preserveView = false) {
      this.img = img;
      if (!img) {
        this.render();
        return;
      }
      this.pixelReader.width = img.naturalWidth;
      this.pixelReader.height = img.naturalHeight;
      this.pixelCtx.drawImage(img, 0, 0);

      if (!preserveView) {
        this.zoom = 1;
        this.panX = 0;
        this.panY = 0;
        this.matchCandidates = [];
      }
      const ambient = sampleAmbientColors(img);
      if (this.onAmbientSample) this.onAmbientSample(ambient);

      this.cursorPixel = {
        x: Math.round(((this.box.x + this.box.toX) * 0.5) * (img.naturalWidth - 1)),
        y: Math.round(((this.box.y + this.box.toY) * 0.5) * (img.naturalHeight - 1)),
      };
      this._sampleLoupeAt(this.cursorPixel.x, this.cursorPixel.y);
      this.render();
    }

    setCocoBoxes(boxes) {
      this.cocoBoxes = Array.isArray(boxes) ? boxes : [];
      this.render();
    }

    setBoxFromPixels(bx, by, bw, bh) {
      if (!this.img) return;
      const iw = this.img.naturalWidth;
      const ih = this.img.naturalHeight;
      this.box = {
        x: Math.max(0, Math.min(1, bx / iw)),
        y: Math.max(0, Math.min(1, by / ih)),
        toX: Math.max(0, Math.min(1, (bx + bw) / iw)),
        toY: Math.max(0, Math.min(1, (by + bh) / ih)),
      };
      if (this.onBoxChange) this.onBoxChange(this.box, this.getPixelBbox());
      this.render();
    }

    showMatchResults(candidates) {
      this.matchCandidates = Array.isArray(candidates) ? candidates : [];
      const now = performance.now();
      this.reticles = [];
      this.skips = [];
      for (const c of this.matchCandidates) {
        const [bx, by, bw, bh] = c.bbox;
        const pt = { x: bx + bw * 0.5, y: by + bh * 0.5 };
        if (c.hit) {
          const vx = [], vy = [];
          for (let i = 0; i < 6; i++) {
            const a = (i / 6) * Math.PI * 2 + 0.35;
            const sp = 24 + (i % 3) * 8;
            vx.push(Math.cos(a) * sp);
            vy.push(Math.sin(a) * sp);
          }
          this.reticles.push({ pt, start: now, vx, vy });
        } else {
          this.skips.push({ pt, start: now });
        }
      }
      this._startAnimLoop();
    }

    _startAnimLoop() {
      if (this.animRaf) cancelAnimationFrame(this.animRaf);
      const step = () => {
        const now = performance.now();
        this.reticles = this.reticles.filter((r) => now - r.start < 420);
        this.skips = this.skips.filter((s) => now - s.start < 560);
        this.render(now);
        if (this.reticles.length || this.skips.length) {
          this.animRaf = requestAnimationFrame(step);
        } else {
          this.animRaf = 0;
        }
      };
      this.animRaf = requestAnimationFrame(step);
    }

    resetView() {
      this.zoom = 1;
      this.panX = 0;
      this.panY = 0;
      this.render();
    }

    setZoom(nextZoom, pivotClientX = null, pivotClientY = null) {
      if (!this.img) return;
      const rect = this.canvas.getBoundingClientRect();
      const px = pivotClientX != null ? pivotClientX - rect.left : rect.width * 0.5;
      const py = pivotClientY != null ? pivotClientY - rect.top : rect.height * 0.5;
      const oldT = this._transform(rect.width, rect.height);
      const imgX = (px - oldT.x) / oldT.scale;
      const imgY = (py - oldT.y) / oldT.scale;

      this.zoom = Math.max(1, Math.min(24, nextZoom));
      if (this.zoom <= 1.001) {
        this.zoom = 1;
        this.panX = 0;
        this.panY = 0;
      } else {
        const nowT = this._transform(rect.width, rect.height);
        this.panX += px - nowT.x - imgX * nowT.scale;
        this.panY += py - nowT.y - imgY * nowT.scale;
      }
      this.render();
    }

    getPixelBbox() {
      if (!this.img) return [0, 0, 0, 0];
      const iw = this.img.naturalWidth;
      const ih = this.img.naturalHeight;
      const x = Math.round(this.box.x * iw);
      const y = Math.round(this.box.y * ih);
      const w = Math.max(2, Math.round((this.box.toX - this.box.x) * iw));
      const h = Math.max(2, Math.round((this.box.toY - this.box.y) * ih));
      return [x, y, w, h];
    }

    _transform(cw, ch) {
      if (!this.img || !cw || !ch) return { x: 0, y: 0, scale: 1, fit: 1 };
      const fit = Math.min(cw / this.img.naturalWidth, ch / this.img.naturalHeight);
      const scale = Math.max(0.001, fit * this.zoom);
      return {
        x: (cw - this.img.naturalWidth * scale) * 0.5 + this.panX,
        y: (ch - this.img.naturalHeight * scale) * 0.5 + this.panY,
        scale,
        fit,
      };
    }

    _clientToNormAndPixel(clientX, clientY) {
      const rect = this.canvas.getBoundingClientRect();
      const cx = clientX - rect.left;
      const cy = clientY - rect.top;
      const t = this._transform(rect.width, rect.height);
      const rawPx = (cx - t.x) / t.scale;
      const rawPy = (cy - t.y) / t.scale;
      const iw = this.img.naturalWidth;
      const ih = this.img.naturalHeight;
      const px = Math.max(0, Math.min(iw - 1, Math.floor(rawPx)));
      const py = Math.max(0, Math.min(ih - 1, Math.floor(rawPy)));
      const nx = Math.max(0, Math.min(1, rawPx / iw));
      const ny = Math.max(0, Math.min(1, rawPy / ih));
      return { nx, ny, px, py, inside: rawPx >= 0 && rawPy >= 0 && rawPx <= iw && rawPy <= ih };
    }

    _bind() {
      const ro = new ResizeObserver(() => this.render());
      ro.observe(this.wrap);

      this.canvas.addEventListener("contextmenu", (ev) => ev.preventDefault());

      this.canvas.addEventListener("dblclick", () => this.resetView());

      this.canvas.addEventListener(
        "wheel",
        (ev) => {
          if (!this.img) return;
          ev.preventDefault();
          const factor = ev.deltaY < 0 ? 1.25 : 1 / 1.25;
          this.setZoom(this.zoom * factor, ev.clientX, ev.clientY);
        },
        { passive: false }
      );

      this.canvas.addEventListener("mousedown", (ev) => {
        if (!this.img) return;
        if (ev.button === 2 || (ev.button === 0 && ev.altKey)) {
          this.dragMode = "pan";
          this.dragStartClient = { x: ev.clientX, y: ev.clientY };
          this.origPan = { x: this.panX, y: this.panY };
          return;
        }
        if (ev.button !== 0) return;

        const pt = this._clientToNormAndPixel(ev.clientX, ev.clientY);
        const rect = this.canvas.getBoundingClientRect();
        const t = this._transform(rect.width, rect.height);
        const tolX = 8 / (this.img.naturalWidth * t.scale);
        const tolY = 8 / (this.img.naturalHeight * t.scale);
        const b = this.box;

        const nearL = Math.abs(pt.nx - b.x) < tolX;
        const nearR = Math.abs(pt.nx - b.toX) < tolX;
        const nearT = Math.abs(pt.ny - b.y) < tolY;
        const nearB = Math.abs(pt.ny - b.toY) < tolY;

        if (nearR && nearB) this.dragMode = "se";
        else if (nearL && nearT) this.dragMode = "nw";
        else if (nearR && nearT) this.dragMode = "ne";
        else if (nearL && nearB) this.dragMode = "sw";
        else if (pt.nx > b.x && pt.nx < b.toX && pt.ny > b.y && pt.ny < b.toY) this.dragMode = "move";
        else this.dragMode = "new";

        this.dragStartClient = { x: ev.clientX, y: ev.clientY };
        this.dragStartNorm = { nx: pt.nx, ny: pt.ny, px: pt.px, py: pt.py };
        this.origBox = { ...b };
      });

      window.addEventListener("mousemove", (ev) => {
        if (!this.img) return;
        const rect = this.canvas.getBoundingClientRect();
        const overCanvas =
          ev.clientX >= rect.left && ev.clientX <= rect.right && ev.clientY >= rect.top && ev.clientY <= rect.bottom;

        if (overCanvas || this.dragMode) {
          const pt = this._clientToNormAndPixel(ev.clientX, ev.clientY);
          if (pt.inside || this.dragMode) {
            this.cursorPixel = { x: pt.px, y: pt.py };
            this._sampleLoupeAt(pt.px, pt.py);
          }
        }

        if (!this.dragMode) return;
        if (this.dragMode === "pan") {
          this.panX = this.origPan.x + (ev.clientX - this.dragStartClient.x);
          this.panY = this.origPan.y + (ev.clientY - this.dragStartClient.y);
          this.render();
          return;
        }

        const pt = this._clientToNormAndPixel(ev.clientX, ev.clientY);
        const s = this.dragStartNorm;
        const o = this.origBox;
        const minStepX = 2 / this.img.naturalWidth;
        const minStepY = 2 / this.img.naturalHeight;

        if (this.dragMode === "new") {
          this.box = {
            x: Math.min(s.nx, pt.nx),
            y: Math.min(s.ny, pt.ny),
            toX: Math.max(Math.min(s.nx, pt.nx) + minStepX, Math.max(s.nx, pt.nx)),
            toY: Math.max(Math.min(s.ny, pt.ny) + minStepY, Math.max(s.ny, pt.ny)),
          };
        } else if (this.dragMode === "move") {
          const bw = o.toX - o.x;
          const bh = o.toY - o.y;
          const x0 = Math.max(0, Math.min(1 - bw, o.x + (pt.nx - s.nx)));
          const y0 = Math.max(0, Math.min(1 - bh, o.y + (pt.ny - s.ny)));
          this.box = { x: x0, y: y0, toX: x0 + bw, toY: y0 + bh };
        } else if (this.dragMode === "se") {
          this.box = { x: o.x, y: o.y, toX: Math.max(o.x + minStepX, pt.nx), toY: Math.max(o.y + minStepY, pt.ny) };
        } else if (this.dragMode === "nw") {
          this.box = { x: Math.min(o.toX - minStepX, pt.nx), y: Math.min(o.toY - minStepY, pt.ny), toX: o.toX, toY: o.toY };
        } else if (this.dragMode === "ne") {
          this.box = { x: o.x, y: Math.min(o.toY - minStepY, pt.ny), toX: Math.max(o.x + minStepX, pt.nx), toY: o.toY };
        } else if (this.dragMode === "sw") {
          this.box = { x: Math.min(o.toX - minStepX, pt.nx), y: o.y, toX: o.toX, toY: Math.max(o.y + minStepY, pt.ny) };
        }

        if (this.onBoxChange) this.onBoxChange(this.box, this.getPixelBbox(), false);
        this.render();
      });

      window.addEventListener("mouseup", (ev) => {
        if (!this.dragMode) return;
        const mode = this.dragMode;
        this.dragMode = null;

        // Click without drag inside an existing COCO box selects it (like ok-ap-lite canvas.cpp)
        if (
          mode === "new" &&
          this.dragStartClient &&
          Math.hypot(ev.clientX - this.dragStartClient.x, ev.clientY - this.dragStartClient.y) < 4
        ) {
          this.box = this.origBox;
          if (this.showCoco && this.cocoBoxes.length && this.dragStartNorm) {
            const { px, py } = this.dragStartNorm;
            for (let i = this.cocoBoxes.length - 1; i >= 0; i--) {
              const cb = this.cocoBoxes[i];
              const [bx, by, bw, bh] = cb.bbox;
              if (px >= bx && py >= by && px <= bx + bw && py <= by + bh) {
                this.setBoxFromPixels(bx, by, bw, bh);
                if (this.onSelectCocoBox) this.onSelectCocoBox(cb);
                return;
              }
            }
          }
          this.render();
          return;
        }

        if (mode !== "pan" && this.onBoxChange) {
          this.onBoxChange(this.box, this.getPixelBbox(), true);
        }
      });
    }

    _sampleLoupeAt(px, py) {
      if (!this.img || !this.loupeCanvas) return;
      const iw = this.img.naturalWidth;
      const ih = this.img.naturalHeight;
      const cx = Math.max(0, Math.min(iw - 1, px));
      const cy = Math.max(0, Math.min(ih - 1, py));

      const p = this.pixelCtx.getImageData(cx, cy, 1, 1).data;
      const hex = `#${p[0].toString(16).padStart(2, "0")}${p[1].toString(16).padStart(2, "0")}${p[2].toString(16).padStart(2, "0")}`.toUpperCase();
      const hsv = rgbToHsv(p[0], p[1], p[2]);

      const lc = this.loupeCanvas;
      const lctx = lc.getContext("2d");
      const cells = 13;
      const half = Math.floor(cells / 2);
      const cellPx = lc.width / cells;

      lctx.fillStyle = "#080b10";
      lctx.fillRect(0, 0, lc.width, lc.height);
      lctx.imageSmoothingEnabled = false;

      const sx0 = cx - half;
      const sy0 = cy - half;
      for (let gy = 0; gy < cells; gy++) {
        const sy = sy0 + gy;
        if (sy < 0 || sy >= ih) continue;
        for (let gx = 0; gx < cells; gx++) {
          const sx = sx0 + gx;
          if (sx < 0 || sx >= iw) continue;
          lctx.drawImage(this.pixelReader, sx, sy, 1, 1, gx * cellPx, gy * cellPx, cellPx, cellPx);
        }
      }

      // Subtle sub-pixel grid
      lctx.strokeStyle = "rgba(255,255,255,0.09)";
      lctx.lineWidth = 0.75;
      for (let i = 1; i < cells; i++) {
        const pos = Math.round(i * cellPx) + 0.5;
        lctx.beginPath();
        lctx.moveTo(pos, 0); lctx.lineTo(pos, lc.height);
        lctx.moveTo(0, pos); lctx.lineTo(lc.width, pos);
        lctx.stroke();
      }

      // Center target pixel reticle
      lctx.strokeStyle = "#4ae0ba";
      lctx.lineWidth = 1.6;
      lctx.strokeRect(half * cellPx + 0.5, half * cellPx + 0.5, cellPx - 1, cellPx - 1);

      if (this.onCursorSample) {
        this.onCursorSample({
          px: cx,
          py: cy,
          nx: (cx / iw).toFixed(4),
          ny: (cy / ih).toFixed(4),
          hex,
          rgb: [p[0], p[1], p[2]],
          hsv,
          zoom: this.zoom,
        });
      }
    }

    render(now = performance.now()) {
      const dpr = window.devicePixelRatio || 1;
      const cw = Math.max(240, this.wrap.clientWidth);
      const ch = Math.max(205, this.wrap.clientHeight);
      if (this.canvas.width !== Math.round(cw * dpr) || this.canvas.height !== Math.round(ch * dpr)) {
        this.canvas.width = Math.round(cw * dpr);
        this.canvas.height = Math.round(ch * dpr);
        this.canvas.style.width = `${cw}px`;
        this.canvas.style.height = `${ch}px`;
      }

      const ctx = this.canvas.getContext("2d");
      ctx.save();
      ctx.scale(dpr, dpr);
      ctx.clearRect(0, 0, cw, ch);

      if (!this.img) {
        ctx.restore();
        return;
      }

      const t = this._transform(cw, ch);
      ctx.imageSmoothingEnabled = t.scale < 2.2;
      ctx.drawImage(this.img, t.x, t.y, this.img.naturalWidth * t.scale, this.img.naturalHeight * t.scale);

      const styles = getComputedStyle(document.documentElement);
      const accent = styles.getPropertyValue("--ambient-head").trim() || styles.getPropertyValue("--accent").trim() || "#4ae0ba";

      // 1. Existing sibling COCO boxes (warm amber corner ticks, unobtrusive)
      if (this.showCoco && this.cocoBoxes.length) {
        for (const cb of this.cocoBoxes) {
          const [bx, by, bw, bh] = cb.bbox;
          const sx = t.x + bx * t.scale;
          const sy = t.y + by * t.scale;
          const sw = bw * t.scale;
          const sh = bh * t.scale;
          drawCornerBrackets(ctx, sx, sy, sw, sh, 7, 1.35, "#ffcf37", 0.72);
        }
      }

      // 2. ZNCC Match Candidates (Emerald hits vs Amber filtered)
      for (const c of this.matchCandidates) {
        const [bx, by, bw, bh] = c.bbox;
        const sx = t.x + bx * t.scale;
        const sy = t.y + by * t.scale;
        const sw = bw * t.scale;
        const sh = bh * t.scale;
        const col = c.hit ? "#21e8a3" : "#f2b45a";
        drawCornerBrackets(ctx, sx, sy, sw, sh, 9, c.hit ? 2.1 : 1.4, col, c.hit ? 0.96 : 0.78);

        // Score pill tag above candidate
        const tag = `#${c.rank} ${c.score.toFixed(3)}`;
        ctx.font = `600 10px "Cascadia Code", Consolas, monospace`;
        const tw = ctx.measureText(tag).width + 8;
        const ty = Math.max(14, sy - 4);
        ctx.fillStyle = c.hit ? "rgba(11, 34, 28, 0.9)" : "rgba(42, 30, 14, 0.88)";
        ctx.fillRect(sx, ty - 13, tw, 14);
        ctx.strokeStyle = col;
        ctx.lineWidth = 1;
        ctx.strokeRect(sx, ty - 13, tw, 14);
        ctx.fillStyle = col;
        ctx.fillText(tag, sx + 4, ty - 3);
      }

      // 3. Transient Star-Link AR Reticle Bursts (45° -> 0° converging brackets + stardust from debug_boxes.cpp)
      for (const rt of this.reticles) {
        const e = now - rt.start;
        const lockT = 1 - Math.pow(1 - Math.min(1, e / 140), 3);
        const fadeT = e < 170 ? 1 : 1 - Math.min(1, (e - 170) / 250);
        const cx = t.x + rt.pt.x * t.scale;
        const cy = t.y + rt.pt.y * t.scale;
        const radius = 28 - 15 * lockT;
        const angle = (Math.PI / 4) * (1 - lockT);

        if (e >= 95 && e < 360) {
          const ep = (e - 95) / 265;
          const ringR = 11 + (1 - Math.pow(1 - ep, 3)) * 22;
          ctx.save();
          ctx.globalAlpha = (1 - ep) * 0.72;
          ctx.strokeStyle = "#21e8a3";
          ctx.lineWidth = 1.25;
          ctx.beginPath();
          ctx.arc(cx, cy, ringR, 0, Math.PI * 2);
          ctx.stroke();
          ctx.restore();
        }
        if (fadeT > 0.02) {
          drawRotatedBrackets(ctx, cx, cy, radius, angle, 6.5, 1.8, "#8fffe0", fadeT);
        }
      }

      // 4. Filtered skip micro-marks (×)
      for (const sk of this.skips) {
        const p = Math.min(1, (now - sk.start) / 560);
        const a = p < 0.2 ? p / 0.2 : 1 - (p - 0.2) / 0.8;
        const cx = t.x + sk.pt.x * t.scale;
        const cy = t.y + sk.pt.y * t.scale - (1 - Math.pow(1 - p, 3)) * 11;
        ctx.save();
        ctx.globalAlpha = Math.max(0, a * 0.9);
        ctx.strokeStyle = "#f2b45a";
        ctx.lineWidth = 1.7;
        ctx.beginPath();
        ctx.moveTo(cx - 4.5, cy - 4.5); ctx.lineTo(cx + 4.5, cy + 4.5);
        ctx.moveTo(cx + 4.5, cy - 4.5); ctx.lineTo(cx - 4.5, cy + 4.5);
        ctx.stroke();
        ctx.restore();
      }

      // 5. Active Selection: 1px crisp hairline + glowing Astral Corner Brackets (zero pixel-edge occlusion!)
      const rx = t.x + this.box.x * this.img.naturalWidth * t.scale;
      const ry = t.y + this.box.y * this.img.naturalHeight * t.scale;
      const rw = (this.box.toX - this.box.x) * this.img.naturalWidth * t.scale;
      const rh = (this.box.toY - this.box.y) * this.img.naturalHeight * t.scale;

      ctx.save();
      ctx.fillStyle = accent;
      ctx.globalAlpha = 0.09;
      ctx.fillRect(rx, ry, rw, rh);
      ctx.globalAlpha = 0.65;
      ctx.strokeStyle = accent;
      ctx.lineWidth = 1;
      ctx.setLineDash([4, 3]);
      ctx.strokeRect(rx + 0.5, ry + 0.5, Math.max(1, rw - 1), Math.max(1, rh - 1));
      ctx.restore();

      // Outer glow + sharp white-blended corner brackets
      drawCornerBrackets(ctx, rx, ry, rw, rh, 10, 3.2, accent, 0.28);
      drawCornerBrackets(ctx, rx, ry, rw, rh, 10, 1.8, "#eafff9", 0.95);

      // Center subtle crosshair tick
      const mcx = rx + rw * 0.5;
      const mcy = ry + rh * 0.5;
      if (rw > 18 && rh > 18) {
        ctx.save();
        ctx.strokeStyle = accent;
        ctx.globalAlpha = 0.7;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(mcx - 4, mcy); ctx.lineTo(mcx + 4, mcy);
        ctx.moveTo(mcx, mcy - 4); ctx.lineTo(mcx, mcy + 4);
        ctx.stroke();
        ctx.restore();
      }

      // Top-left zoom HUD pill when zoomed in
      if (this.zoom > 1.01) {
        const ztxt = `${this.zoom.toFixed(1)}× · 右键平移 / 双击复位`;
        ctx.font = `500 10.5px "Segoe UI", "Microsoft YaHei UI", sans-serif`;
        const zw = ctx.measureText(ztxt).width + 14;
        ctx.fillStyle = "rgba(10, 14, 22, 0.84)";
        ctx.fillRect(8, 8, zw, 20);
        ctx.strokeStyle = "rgba(180, 204, 232, 0.25)";
        ctx.strokeRect(8, 8, zw, 20);
        ctx.fillStyle = "#dce8f8";
        ctx.fillText(ztxt, 15, 21.5);
      }

      ctx.restore();
    }
  }

  window.OkVision = {
    VisionWorkbenchCanvas,
    sampleAmbientColors,
  };
})();
