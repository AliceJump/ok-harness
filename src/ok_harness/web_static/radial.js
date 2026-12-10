/* ok-ap-lite inspired UI physics: SpringPill magnetic tabs, Reveal lighting, HoverTip, and 6-sector Astral Radial Star-Wheel */
(() => {
  class SpringPillController {
    constructor(containerEl, itemSelector, activeClass = "active") {
      this.container = containerEl;
      this.itemSelector = itemSelector;
      this.activeClass = activeClass;
      this.pill = document.createElement("span");
      this.pill.className = "spring-pill-indicator";
      this.pill.setAttribute("aria-hidden", "true");
      this.container.style.position = "relative";
      this.container.prepend(this.pill);

      this.x = 0;
      this.w = 0;
      this.vx = 0;
      this.vw = 0;
      this.tx = 0;
      this.tw = 0;
      this.ready = false;
      this.raf = 0;
      this.lastTs = 0;

      this._bind();
    }

    _bind() {
      this.container.addEventListener("mouseover", (ev) => {
        const item = ev.target.closest(this.itemSelector);
        if (item && this.container.contains(item)) {
          this.moveToElement(item, true);
        }
      });
      this.container.addEventListener("mouseleave", () => {
        this.syncToActive();
      });
      window.addEventListener("resize", () => this.syncToActive(true));
    }

    syncToActive(immediate = false) {
      const active = this.container.querySelector(`${this.itemSelector}.${this.activeClass}`);
      if (active) {
        this.moveToElement(active, false, immediate);
      }
    }

    moveToElement(el, isHover = false, immediate = false) {
      if (!el) return;
      const cRect = this.container.getBoundingClientRect();
      const eRect = el.getBoundingClientRect();
      if (eRect.width <= 0) return;

      this.tx = eRect.left - cRect.left + this.container.scrollLeft;
      this.tw = eRect.width;
      this.pill.classList.toggle("is-hovering", isHover);

      if (!this.ready || immediate) {
        this.x = this.tx;
        this.w = this.tw;
        this.vx = 0;
        this.vw = 0;
        this.ready = true;
        this._applyTransform();
        return;
      }
      if (!this.raf) {
        this.lastTs = performance.now();
        this.raf = requestAnimationFrame((ts) => this._tick(ts));
      }
    }

    _tick(ts) {
      const dt = Math.min(0.032, Math.max(0.001, (ts - this.lastTs) / 1000));
      this.lastTs = ts;

      // Two-stage critically damped spring inspired by ok-ap-lite SpringPill
      const stiffness = 360;
      const damping = 30;

      const ax = (this.tx - this.x) * stiffness - this.vx * damping;
      const aw = (this.tw - this.w) * stiffness - this.vw * damping;
      this.vx += ax * dt;
      this.vw += aw * dt;
      this.x += this.vx * dt;
      this.w += this.vw * dt;

      this._applyTransform();

      if (
        Math.abs(this.tx - this.x) < 0.35 &&
        Math.abs(this.tw - this.w) < 0.35 &&
        Math.abs(this.vx) < 2 &&
        Math.abs(this.vw) < 2
      ) {
        this.x = this.tx;
        this.w = this.tw;
        this.vx = 0;
        this.vw = 0;
        this._applyTransform();
        this.raf = 0;
        return;
      }
      this.raf = requestAnimationFrame((nextTs) => this._tick(nextTs));
    }

    _applyTransform() {
      this.pill.style.opacity = this.ready ? "1" : "0";
      this.pill.style.width = `${Math.max(12, this.w).toFixed(1)}px`;
      this.pill.style.transform = `translate3d(${this.x.toFixed(1)}px, 0, 0)`;
    }
  }

  class HoverTipManager {
    constructor() {
      this.el = document.createElement("div");
      this.el.className = "ok-hover-tip";
      this.el.hidden = true;
      document.body.appendChild(this.el);
      this.activeTarget = null;
      this._bind();
    }

    _bind() {
      document.addEventListener("mouseover", (ev) => {
        const t = ev.target.closest("[data-tip]");
        if (t && t.getAttribute("data-tip")) {
          this.show(t, ev.clientX, ev.clientY, t.getAttribute("data-tip"), t.hasAttribute("data-tip-html"));
          return;
        }
        // Smart truncation auto-tip (like ok-ap-lite menu_tip.cpp)
        const trunc = ev.target.closest(".auto-tip, .tpl-name, .session-item-title, .task-row-title");
        if (trunc && trunc.scrollWidth > trunc.clientWidth + 2) {
          this.show(trunc, ev.clientX, ev.clientY, trunc.textContent.trim(), false);
        }
      });

      document.addEventListener("mousemove", (ev) => {
        if (!this.el.hidden && this.activeTarget) {
          if (!this.activeTarget.isConnected) {
            this.hide();
            return;
          }
          this._place(ev.clientX, ev.clientY);
        }
      });

      document.addEventListener("mouseout", (ev) => {
        if (this.activeTarget && !this.activeTarget.contains(ev.relatedTarget)) {
          this.hide();
        }
      });

      window.addEventListener("scroll", () => this.hide(), true);
      window.addEventListener("mousedown", () => this.hide(), true);
    }

    show(target, cx, cy, content, isHtml = false) {
      if (!content) return;
      this.activeTarget = target;
      if (isHtml) {
        this.el.innerHTML = content;
      } else {
        this.el.textContent = content;
      }
      this.el.hidden = false;
      this._place(cx, cy);
    }

    _place(cx, cy) {
      const pad = 12;
      const dx = 14;
      const dy = 18;
      const rect = this.el.getBoundingClientRect();
      const vw = window.innerWidth;
      const vh = window.innerHeight;
      let x = cx + dx;
      let y = cy + dy;
      if (x + rect.width > vw - pad) x = cx - rect.width - 10;
      if (y + rect.height > vh - pad) y = cy - rect.height - 10;
      x = Math.max(pad, Math.min(x, vw - rect.width - pad));
      y = Math.max(pad, Math.min(y, vh - rect.height - pad));
      this.el.style.transform = `translate3d(${Math.round(x)}px, ${Math.round(y)}px, 0)`;
    }

    hide() {
      this.el.hidden = true;
      this.activeTarget = null;
    }
  }

  /* 6-Sector Astral Radial Star-Wheel ported from ok-ap-lite/src/radial_wheel.h */
  class AstralRadialWheel {
    constructor(getSectorsFn, onSelectFn) {
      this.getSectors = getSectorsFn;
      this.onSelect = onSelectFn;
      this.overlay = document.createElement("div");
      this.overlay.className = "radial-wheel-overlay";
      this.overlay.hidden = true;
      this.canvas = document.createElement("canvas");
      this.canvas.width = 320;
      this.canvas.height = 320;
      this.canvas.className = "radial-wheel-canvas";
      this.overlay.appendChild(this.canvas);
      document.body.appendChild(this.overlay);

      this.isOpen = false;
      this.closing = false;
      this.openAt = 0;
      this.closeAt = 0;
      this.lastTick = 0;
      this.centerX = 0;
      this.centerY = 0;
      this.cursorX = 0;
      this.cursorY = 0;
      this.hotIdx = -1;
      this.confirmedIdx = -1;
      this.sectorExpand = [0, 0, 0, 0, 0, 0];
      this.sectors = [];
      this.raf = 0;

      this._bind();
    }

    _bind() {
      window.addEventListener("mousemove", (ev) => {
        this.cursorX = ev.clientX;
        this.cursorY = ev.clientY;
        if (this.isOpen && !this.closing) {
          this._updateHotSector();
        }
      });

      this.overlay.addEventListener("mousedown", (ev) => {
        if (!this.isOpen || this.closing) return;
        ev.preventDefault();
        this.cursorX = ev.clientX;
        this.cursorY = ev.clientY;
        this._updateHotSector();
        this.confirmAndClose();
      });

      window.addEventListener("keydown", (ev) => {
        if (ev.key === "Escape" && this.isOpen) {
          this.closeImmediate();
        }
      });
    }

    open(anchorX, anchorY) {
      const half = 152;
      const vw = window.innerWidth;
      const vh = window.innerHeight;
      this.centerX = Math.max(half + 12, Math.min(anchorX || vw / 2, vw - half - 12));
      this.centerY = Math.max(half + 12, Math.min(anchorY || vh / 2, vh - half - 12));
      this.cursorX = anchorX || this.centerX;
      this.cursorY = anchorY || this.centerY;

      const dpr = window.devicePixelRatio || 1;
      const logical = 304;
      this.canvas.width = Math.round(logical * dpr);
      this.canvas.height = Math.round(logical * dpr);
      this.canvas.style.width = `${logical}px`;
      this.canvas.style.height = `${logical}px`;
      this.canvas.style.left = `${Math.round(this.centerX - logical / 2)}px`;
      this.canvas.style.top = `${Math.round(this.centerY - logical / 2)}px`;

      this.sectors = this.getSectors().slice(0, 6);
      this.sectorExpand = [0, 0, 0, 0, 0, 0];
      this.hotIdx = -1;
      this.confirmedIdx = -1;
      this.closing = false;
      this.isOpen = true;
      this.openAt = performance.now();
      this.lastTick = this.openAt;
      this.overlay.hidden = false;
      this._updateHotSector();
      if (!this.raf) {
        this.raf = requestAnimationFrame((ts) => this._frame(ts));
      }
    }

    _updateHotSector() {
      const dx = this.cursorX - this.centerX;
      const dy = this.cursorY - this.centerY;
      const dist = Math.hypot(dx, dy);
      if (dist >= 32) {
        const twoPi = Math.PI * 2;
        let ang = Math.atan2(dy, dx) + Math.PI / 2 + twoPi / 12;
        while (ang < 0) ang += twoPi;
        this.hotIdx = Math.floor((ang % twoPi) / (twoPi / 6)) % 6;
      } else {
        this.hotIdx = -1;
      }
    }

    confirmAndClose() {
      if (!this.isOpen || this.closing) return;
      const chosen = this.hotIdx;
      this.confirmedIdx = chosen;
      if (chosen < 0 || !this.sectors[chosen] || this.sectors[chosen].disabled) {
        this.closeImmediate();
        return;
      }
      this.closing = true;
      this.closeAt = performance.now();
      const action = this.sectors[chosen];
      setTimeout(() => {
        if (this.onSelect) this.onSelect(action);
      }, 45);
    }

    closeImmediate() {
      this.isOpen = false;
      this.closing = false;
      this.overlay.hidden = true;
      if (this.raf) {
        cancelAnimationFrame(this.raf);
        this.raf = 0;
      }
    }

    static easeOutBack(t) {
      const u = Math.max(0, Math.min(1, t)) - 1;
      return 1 + 2.1 * u * u * u + 1.1 * u * u;
    }

    static easeOutCubic(t) {
      const u = 1 - Math.max(0, Math.min(1, t));
      return 1 - u * u * u;
    }

    _frame(now) {
      if (!this.isOpen) {
        this.raf = 0;
        return;
      }
      const dt = Math.min(0.033, Math.max(0.001, (now - this.lastTick) / 1000));
      this.lastTick = now;

      if (this.closing && now - this.closeAt >= 200) {
        this.closeImmediate();
        return;
      }

      for (let i = 0; i < 6; i++) {
        const target = this.hotIdx === i ? 1 : 0;
        this.sectorExpand[i] += (target - this.sectorExpand[i]) * Math.min(1, dt * 18);
      }

      const dpr = window.devicePixelRatio || 1;
      const ctx = this.canvas.getContext("2d");
      const size = 304;
      ctx.save();
      ctx.scale(dpr, dpr);
      ctx.clearRect(0, 0, size, size);

      const bloom = AstralRadialWheel.easeOutBack((now - this.openAt) / 155);
      const closeFade = this.closing ? 1 - AstralRadialWheel.easeOutCubic((now - this.closeAt) / 200) : 1;

      const styles = getComputedStyle(document.documentElement);
      const accent = styles.getPropertyValue("--ambient-head").trim() || styles.getPropertyValue("--accent").trim() || "#4ae0ba";
      const cx = size * 0.5;
      const cy = size * 0.5;
      const rIn = 38 * bloom;
      const rOutBase = 116 * bloom;
      const twoPi = Math.PI * 2;
      const slice = twoPi / 6;
      const gap = 0.046;

      ctx.globalAlpha = Math.max(0, closeFade);

      for (let i = 0; i < 6; i++) {
        const sec = this.sectors[i] || { label: "", status: "idle" };
        const isHot = this.hotIdx === i && !sec.disabled;
        const rOut = rOutBase + this.sectorExpand[i] * 9;
        const a0 = -Math.PI / 2 - slice / 2 + i * slice + gap;
        const a1 = -Math.PI / 2 + slice / 2 + i * slice - gap;

        ctx.beginPath();
        ctx.arc(cx, cy, rOut, a0, a1, false);
        ctx.arc(cx, cy, rIn, a1, a0, true);
        ctx.closePath();

        ctx.fillStyle = isHot ? "rgba(22, 36, 52, 0.94)" : "rgba(12, 17, 27, 0.88)";
        ctx.fill();

        if (isHot) {
          ctx.save();
          ctx.fillStyle = accent;
          ctx.globalAlpha = 0.24 * closeFade;
          ctx.fill();
          ctx.restore();
        }

        ctx.lineWidth = isHot ? 1.8 : 1.1;
        ctx.strokeStyle = isHot ? accent : "rgba(196, 214, 236, 0.22)";
        ctx.stroke();

        // Sector status dot & short label
        const midA = -Math.PI / 2 + i * slice;
        const labelR = (rIn + rOut) * 0.52;
        const lx = cx + Math.cos(midA) * labelR;
        const ly = cy + Math.sin(midA) * labelR;

        let dotCol = "#6e7e94";
        if (sec.status === "ok") dotCol = "#4ae0ba";
        else if (sec.status === "warn") dotCol = "#f2b45a";
        else if (sec.status === "accent") dotCol = accent;

        ctx.beginPath();
        ctx.arc(lx, ly - 12, 3.2, 0, twoPi);
        ctx.fillStyle = dotCol;
        ctx.fill();

        ctx.font = `${isHot ? "600" : "500"} 12px "Segoe UI", "Microsoft YaHei UI", sans-serif`;
        ctx.fillStyle = sec.disabled ? "#768396" : isHot ? "#ffffff" : "#e5eef9";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(sec.label, lx, ly + 4);

        if (sec.hint) {
          ctx.font = `500 9.5px "Cascadia Code", Consolas, monospace`;
          ctx.fillStyle = isHot ? accent : "rgba(155, 173, 196, 0.72)";
          ctx.fillText(sec.hint, lx, ly + 18);
        }
      }

      // Directional needle toward hovered sector
      if (this.hotIdx >= 0 && !this.closing) {
        const dx = this.cursorX - this.centerX;
        const dy = this.cursorY - this.centerY;
        const ang = Math.atan2(dy, dx);
        ctx.beginPath();
        ctx.moveTo(cx + Math.cos(ang) * 10, cy + Math.sin(ang) * 10);
        ctx.lineTo(cx + Math.cos(ang) * Math.max(12, rIn - 4), cy + Math.sin(ang) * Math.max(12, rIn - 4));
        ctx.lineWidth = 2.1;
        ctx.strokeStyle = "#ebfbff";
        ctx.stroke();
      }

      // Center hub
      const hubR = Math.max(8, rIn - 6);
      ctx.beginPath();
      ctx.arc(cx, cy, hubR, 0, twoPi);
      ctx.fillStyle = "rgba(11, 16, 25, 0.95)";
      ctx.fill();
      ctx.lineWidth = 1.4;
      ctx.strokeStyle = this.hotIdx >= 0 ? accent : "rgba(154, 172, 196, 0.35)";
      ctx.stroke();

      ctx.font = `600 11px "Segoe UI", "Microsoft YaHei UI", sans-serif`;
      ctx.fillStyle = this.hotIdx >= 0 ? accent : "#b8c7dc";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(this.hotIdx >= 0 ? "执行" : "星盘", cx, cy);

      // Confirmation burst ring while closing
      if (this.closing && this.confirmedIdx >= 0) {
        const cp = Math.max(0, Math.min(1, (now - this.closeAt) / 200));
        const midA = -Math.PI / 2 + this.confirmedIdx * slice;
        const bx = cx + Math.cos(midA) * 76;
        const by = cy + Math.sin(midA) * 76;
        const br = 10 + AstralRadialWheel.easeOutCubic(cp) * 32;
        ctx.beginPath();
        ctx.arc(bx, by, br, 0, twoPi);
        ctx.lineWidth = Math.max(1, 2.2 * (1 - cp));
        ctx.strokeStyle = accent;
        ctx.globalAlpha = (1 - cp) * 0.92;
        ctx.stroke();
      }

      ctx.restore();
      this.raf = requestAnimationFrame((nextTs) => this._frame(nextTs));
    }
  }

  function bindFluentRevealLighting() {
    document.addEventListener("mousemove", (ev) => {
      const cards = document.querySelectorAll(".reveal-card");
      for (const card of cards) {
        const r = card.getBoundingClientRect();
        if (
          ev.clientX >= r.left - 80 &&
          ev.clientX <= r.right + 80 &&
          ev.clientY >= r.top - 80 &&
          ev.clientY <= r.bottom + 80
        ) {
          card.style.setProperty("--rx", `${Math.round(ev.clientX - r.left)}px`);
          card.style.setProperty("--ry", `${Math.round(ev.clientY - r.top)}px`);
        }
      }
    });
  }

  window.OkMotion = {
    SpringPillController,
    HoverTipManager,
    AstralRadialWheel,
    bindFluentRevealLighting,
  };
})();
