(() => {
  const THEME_PACKS = {
    astral: { label: "星轨深空", metaColor: "#0a0e16", defaultHead: "#4ae0ba", defaultTail: "#3fa9f5" },
    sakura: { label: "樱落暮色", metaColor: "#110e15", defaultHead: "#f49ac1", defaultTail: "#b993f8" },
    neon: { label: "极夜霓虹", metaColor: "#08090c", defaultHead: "#00f0ff", defaultTail: "#ffe600" },
    pearl: { label: "珍珠柔光", metaColor: "#f3f6fb", defaultHead: "#0d9488", defaultTail: "#2563eb" },
  };
  const PACK_ORDER = ["astral", "sakura", "neon", "pearl"];

  const state = {
    workspaces: [],
    sessions: [],
    activeSession: null,
    providers: [],
    providerOnline: false,
    providerError: "",
    plugins: [],
    uiSlots: [],
    overview: null,
    doctorSummary: null,
    fleetDoctorMap: {},
    okMcpRecords: [],
    sse: null,
    streamingAssistantEl: null,
    streamingText: "",
    streamingTraces: [],
    busyJobCount: 0,

    // UI Preferences
    themePack: "astral",
    ambientAdaptive: true,
    sampledAmbient: { head: "#4ae0ba", tail: "#3fa9f5", hue: 168 },

    // Center Stage state
    centerView: "view-chat",
    cockpitExpanded: true,
    taskFilter: "all",
    codeSubmode: "source",
    currentCodeFile: "",
    fleetFilter: "all",

    // Right Dock & Vision state
    assetSubtab: "tpl",
    screenshots: [],
    visionImageRel: "",
    visionCtrl: null,
    lastSampledCursor: null,
    activeTemplateForZncc: null,
    carouselTimer: null,
    carouselIndex: 0,

    // Pointer & Command Palette
    lastMouse: { x: window.innerWidth / 2, y: window.innerHeight / 2 },
    altQHeld: false,
    cmdItems: [],
    cmdIndex: 0,
  };

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  let centerSpring = null;
  let dockSpring = null;
  let radialWheel = null;

  async function api(url, opts = {}) {
    const res = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
      ...opts,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok && !data.error) data.error = `HTTP ${res.status}`;
    return data;
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function toast(msg) {
    const stack = $("#toast-stack");
    const el = document.createElement("div");
    el.className = "ok-toast";
    el.textContent = msg;
    stack.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transition = "opacity 0.22s ease";
      setTimeout(() => el.remove(), 240);
    }, 2200);
  }

  function renderMarkdownLite(md) {
    const escaped = escapeHtml(md);
    const withBlocks = escaped.replace(/```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g, (_, lang, code) => {
      return `<pre><code data-lang="${lang}">${code}</code></pre>`;
    });
    return withBlocks
      .replace(/`([^`\n]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/\n/g, "<br/>");
  }

  function currentWorkspacePath() {
    return state.activeSession?.workspace_dir || $("#workspace-select").value || "";
  }

  function currentWorkspaceObj() {
    const p = currentWorkspacePath();
    return state.workspaces.find((w) => w.path === p) || null;
  }

  function pushBusy(delta) {
    state.busyJobCount = Math.max(0, state.busyJobCount + delta);
    refreshCrownAndTelemetry();
  }

  /* Theme Packs & ok-ap-lite Chameleon Ambient Palette */
  function applyThemeAndAmbient(persist = false) {
    const packKey = THEME_PACKS[state.themePack] ? state.themePack : "astral";
    const pack = THEME_PACKS[packKey];
    document.documentElement.setAttribute("data-pack", packKey);
    const meta = $("#meta-theme-color");
    if (meta) meta.setAttribute("content", pack.metaColor);

    let head = pack.defaultHead;
    let tail = pack.defaultTail;
    if (state.ambientAdaptive && state.sampledAmbient && packKey !== "pearl") {
      head = state.sampledAmbient.head;
      tail = state.sampledAmbient.tail;
    }
    document.documentElement.style.setProperty("--ambient-head", head);
    document.documentElement.style.setProperty("--ambient-tail", tail);

    $("#sb-pack").textContent = `主题: ${pack.label}`;
    $("#sb-ambient-text").textContent = state.ambientAdaptive ? `变色龙 ${head.toUpperCase()}` : `固定色 ${head.toUpperCase()}`;
    $("#chk-ambient-adaptive").checked = state.ambientAdaptive;
    $$("#theme-pack-grid .seg-pill").forEach((b) => {
      b.classList.toggle("active", b.getAttribute("data-set-pack") === packKey);
    });

    if (state.visionCtrl) state.visionCtrl.render();
    if (persist) {
      api("/api/settings/ui", {
        method: "POST",
        body: JSON.stringify({ theme_pack: packKey, ambient_adaptive: state.ambientAdaptive }),
      }).catch(() => {});
    }
  }

  function cycleThemePack() {
    const idx = PACK_ORDER.indexOf(state.themePack);
    state.themePack = PACK_ORDER[(idx + 1) % PACK_ORDER.length];
    applyThemeAndAmbient(true);
    toast(`已切换至「${THEME_PACKS[state.themePack].label}」主题包`);
  }

  /* Breathing Crown Lamp & Adaptive Single-Line Diagnostic Ribbon */
  function refreshCrownAndTelemetry() {
    const w = currentWorkspaceObj();
    const lamp = $("#crown-lamp");
    const hasDocErr = state.doctorSummary && state.doctorSummary.errors > 0;
    const mcpOnline = state.okMcpRecords.length > 0;

    let lampMode = "paused";
    if (state.busyJobCount > 0 || state.activeSession?.running) lampMode = "job";
    else if (hasDocErr) lampMode = "error";
    else if (state.providerOnline || mcpOnline) lampMode = "active";
    else lampMode = "paused";

    lamp.setAttribute("data-lamp", lampMode);
    const git = state.overview?.git;
    const gitStr = git ? `${git.branch} · ${git.clean ? "clean ✓" : `${git.dirty_count} 项改动`}` : "git —";
    const mcpStr = mcpOnline ? `已连接 (${state.okMcpRecords[0].url})` : "待机";
    const provStr = state.providerOnline ? "在线就绪" : `未在线 (${state.providerError || "离线"})`;

    lamp.setAttribute(
      "data-tip",
      `系统状态: ${lampMode.toUpperCase()}\n当前工作区: ${w ? w.name : "-"}\nGit 工作树: ${gitStr}\n模型网关: ${provStr}\nok mcp 运行时: ${mcpStr}`
    );

    $("#sb-repo").textContent = w ? `${w.name}${w.ok_script_version ? ` (${w.ok_script_version})` : ""}` : "未选仓库";
    $("#sb-git").innerHTML = `<svg class="ico-xs"><use href="#i-git"/></svg><span>${escapeHtml(gitStr)}</span>`;
    $("#sb-mcp").textContent = mcpOnline ? `ok mcp: :${state.okMcpRecords[0].port || "live"}` : "ok mcp: 待机";

    const dirtyBadge = $("#dirty-badge");
    if (git && git.dirty_count > 0) {
      dirtyBadge.hidden = false;
      dirtyBadge.textContent = String(git.dirty_count);
    } else {
      dirtyBadge.hidden = true;
    }

    // Adaptive single-line diagnostic ribbon
    const ribbon = $("#diagnostic-ribbon");
    const rText = $("#diag-ribbon-text");
    const rActs = $("#diag-ribbon-actions");
    rActs.innerHTML = "";

    if (hasDocErr) {
      ribbon.hidden = false;
      ribbon.classList.add("is-error");
      rText.textContent = `Doctor 在 ${w?.name || "当前仓"} 检出 ${state.doctorSummary.errors} 项阻断隐患与 ${state.doctorSummary.warnings} 项警告`;
      const btnView = document.createElement("button");
      btnView.className = "micro-btn accent";
      btnView.textContent = "查看质量门";
      btnView.onclick = () => switchDockTab("tab-gate");
      rActs.appendChild(btnView);
    } else if (!state.providerOnline) {
      ribbon.hidden = false;
      ribbon.classList.remove("is-error");
      const pid = $("#provider-select").value || "codex-muti";
      rText.textContent = `离线视觉台 / ZNCC 对拍 / Doctor / Smoke 已就绪 · 当前模型入口 ${pid} 未在线`;
      const btnCfg = document.createElement("button");
      btnCfg.className = "micro-btn accent";
      btnCfg.textContent = "配置密钥";
      btnCfg.onclick = () => openSettingsModal();
      const btnRetry = document.createElement("button");
      btnRetry.className = "micro-btn";
      btnRetry.textContent = "重探";
      btnRetry.onclick = () => probeActiveProvider();
      rActs.append(btnCfg, btnRetry);
    } else {
      ribbon.hidden = true;
    }
  }

  /* Bootstrap */
  async function bootstrap() {
    centerSpring = new window.OkMotion.SpringPillController($("#center-view-tabs"), ".spring-tab");
    dockSpring = new window.OkMotion.SpringPillController($("#dock-tabs"), ".spring-tab");
    new window.OkMotion.HoverTipManager();
    window.OkMotion.bindFluentRevealLighting();

    initVisionController();
    initRadialWheel();

    const data = await api("/api/bootstrap");
    state.workspaces = data.workspaces || [];
    state.sessions = data.sessions || [];
    state.providers = data.providers || [];
    state.plugins = data.plugins || [];
    state.uiSlots = data.ui_slots || [];
    if (data.ui_prefs) {
      state.themePack = data.ui_prefs.theme_pack || "astral";
      state.ambientAdaptive = data.ui_prefs.ambient_adaptive !== false;
    }
    if (data.active_session) {
      state.activeSession = data.active_session;
    }

    applyThemeAndAmbient(false);
    renderWorkspaces();
    renderProvidersBar();
    renderSessionsList();
    renderPluginsPane();
    renderFleetTable();

    requestAnimationFrame(() => {
      centerSpring.syncToActive(true);
      dockSpring.syncToActive(true);
    });

    if (data.active_session) {
      await activateSession(data.active_session.id, data.active_session);
    }
  }

  /* Workspaces & Left Vital Card */
  function renderWorkspaces() {
    $("#ws-count-label").textContent = `目标工作区 (${state.workspaces.length} 仓)`;
    const sel = $("#workspace-select");
    sel.innerHTML = "";
    for (const w of state.workspaces) {
      const opt = document.createElement("option");
      opt.value = w.path;
      const ver = w.ok_script_version ? `ok ${w.ok_script_version}` : w.generation;
      opt.textContent = `${w.name} · ${ver}`;
      sel.appendChild(opt);
    }
    if (state.activeSession) {
      sel.value = state.activeSession.workspace_dir;
    }
    updateWorkspaceVitalCard();
  }

  function updateWorkspaceVitalCard() {
    const w = currentWorkspaceObj();
    const box = $("#workspace-meta");
    if (!w) {
      box.innerHTML = `<span class="muted-xs">未选择 ok-script 工作区</span>`;
      return;
    }
    const cs = w.config_summary || {};
    const nOne = cs.onetime_tasks?.length || 0;
    const nTrig = cs.trigger_tasks?.length || 0;
    const nTab = cs.custom_tabs?.length || 0;
    const genCls = w.generation === "3.x-kit" ? "ok" : w.generation.startsWith("2.x") ? "warn" : "";
    box.innerHTML = `
      <div class="vital-top">
        <strong class="auto-tip">${escapeHtml(w.name)}</strong>
        <span class="pill-tag ${genCls}">${escapeHtml(w.generation)}</span>
      </div>
      <div class="muted-xs auto-tip">${escapeHtml(w.ui_stack)}${w.is_worktree ? " · Worktree" : ""}</div>
      <div class="vital-grid">
        <div class="vital-cell"><small>一次性</small><b>${nOne}</b></div>
        <div class="vital-cell"><small>触发器</small><b>${nTrig}</b></div>
        <div class="vital-cell"><small>自定义页</small><b>${nTab}</b></div>
      </div>
    `;
  }

  /* Providers & Sessions */
  function renderProvidersBar() {
    const sel = $("#provider-select");
    sel.innerHTML = "";
    for (const p of state.providers) {
      const opt = document.createElement("option");
      opt.value = p.id;
      opt.textContent = p.name;
      sel.appendChild(opt);
    }
    if (state.activeSession) {
      sel.value = state.activeSession.provider_id;
      $("#model-input").value = state.activeSession.model || "";
      $("#effort-select").value = state.activeSession.effort || "medium";
    }
    probeActiveProvider();
  }

  async function probeActiveProvider() {
    const pid = $("#provider-select").value || "codex-muti";
    const dot = $("#provider-dot");
    const info = await api(`/api/providers/models?provider_id=${encodeURIComponent(pid)}`);
    state.providerOnline = !!(info.reachable && !info.http_status);
    state.providerError = info.error || "";
    dot.className = `dot-ind ${state.providerOnline ? "online" : "offline"}`;

    const dl = $("#model-datalist");
    dl.innerHTML = "";
    for (const m of info.models || []) {
      const o = document.createElement("option");
      o.value = m;
      dl.appendChild(o);
    }
    refreshCrownAndTelemetry();
  }

  function renderSessionsList() {
    const list = $("#session-list");
    list.innerHTML = "";
    for (const s of state.sessions) {
      const div = document.createElement("div");
      const isAct = state.activeSession?.id === s.id;
      div.className = `session-item ${isAct ? "active" : ""}`;
      const wsName = s.workspace_dir.split(/[\\/]/).pop();
      const modelLabel = isAct ? $("#model-input").value || s.model : s.model;
      div.innerHTML = `
        <div style="min-width:0;flex:1">
          <div class="session-item-title">${escapeHtml(s.title)}</div>
          <div class="session-item-sub">${escapeHtml(wsName)} · ${escapeHtml(modelLabel)}${s.creator_mode ? " · Creator" : ""}</div>
        </div>
        <button class="session-del" data-tip="删除会话" aria-label="删除会话">
          <svg class="ico-xs"><use href="#i-close"/></svg>
        </button>
      `;
      div.addEventListener("click", (ev) => {
        if (ev.target.closest(".session-del")) return;
        activateSession(s.id);
      });
      div.querySelector(".session-del").addEventListener("click", async (ev) => {
        ev.stopPropagation();
        await api(`/api/sessions/${s.id}/delete`, { method: "POST", body: "{}" });
        state.sessions = await api("/api/sessions");
        if (state.sessions.length) {
          await activateSession(state.sessions[0].id);
        } else {
          const created = await api("/api/sessions/create", {
            method: "POST",
            body: JSON.stringify({
              workspace_dir: currentWorkspacePath(),
              provider_id: $("#provider-select").value || "codex-muti",
              model: $("#model-input").value || "gpt-5.2-codex",
            }),
          });
          state.sessions = [created];
          await activateSession(created.id, created);
        }
        renderSessionsList();
      });
      list.appendChild(div);
    }
  }

  async function activateSession(sessionId, preloaded = null) {
    const sess = preloaded || (await api(`/api/sessions/${sessionId}`));
    state.activeSession = sess;
    $("#workspace-select").value = sess.workspace_dir;
    $("#provider-select").value = sess.provider_id;
    $("#model-input").value = sess.model;
    $("#effort-select").value = sess.effort || "medium";
    $("#chk-creator-mode").checked = !!sess.creator_mode;

    const msgs = sess.messages || [];
    state.cockpitExpanded = msgs.length === 0;
    state.doctorSummary = null;

    updateWorkspaceVitalCard();
    renderSessionsList();
    renderChatMessages(msgs);
    setRunningUi(!!sess.running);
    connectSse(sessionId);

    await Promise.all([
      loadWorkspaceOverview(),
      probeActiveProvider(),
      refreshScreenshotsList(),
      refreshAssetsGallery(),
      refreshOkMcpStatus(),
    ]);
    renderFleetTable();
  }

  /* Workspace Overview Cockpit & AST Task Matrix */
  async function loadWorkspaceOverview() {
    const proj = currentWorkspacePath();
    if (!proj) return;
    const ov = await api(`/api/workspace/overview?project=${encodeURIComponent(proj)}`);
    state.overview = ov;
    renderCockpit();
    populateCodeFileSelect();
    refreshCrownAndTelemetry();
  }

  function syncCockpitVisibility() {
    const hasMsgs = (state.activeSession?.messages || []).length > 0 || $("#chat-stream").children.length > 0;
    const strip = $("#cockpit-toggle-strip");
    const shell = $("#workspace-cockpit");
    strip.hidden = !hasMsgs;
    if (!hasMsgs) {
      shell.hidden = false;
    } else {
      shell.hidden = !state.cockpitExpanded;
      $("#lbl-toggle-cockpit").textContent = state.cockpitExpanded ? "收起仓库工程总览" : "展开仓库工程总览";
      const ov = state.overview;
      const tCount = ov?.tasks?.length || 0;
      $("#cockpit-mini-summary").textContent = ov?.profile
        ? `${ov.profile.name} · ${tCount} 个注册项 · ${ov.git?.branch || "git"}`
        : "";
    }
  }

  function renderCockpit() {
    syncCockpitVisibility();
    const ov = state.overview;
    const hero = $("#cockpit-hero");
    if (!ov || !ov.ok) {
      hero.innerHTML = `<div class="muted-xs">${escapeHtml(ov?.error || "正在解析工作区 AST 架构…")}</div>`;
      $("#cockpit-task-list").innerHTML = "";
      $("#cockpit-conventions").innerHTML = "";
      return;
    }

    const p = ov.profile;
    const git = ov.git || {};
    const cs = p.config_summary || {};
    const exeStr = (cs.exe_targets || []).join(", ") || "未指定客户端";
    hero.innerHTML = `
      <div class="hero-main">
        <div class="hero-title-row">
          <h2>${escapeHtml(p.name)}</h2>
          <span class="pill-tag ${p.generation === "3.x-kit" ? "ok" : "warn"}">${escapeHtml(p.ok_script_version ? `ok-script ${p.ok_script_version}` : p.generation)}</span>
          <span class="pill-tag">${escapeHtml(p.ui_stack)}</span>
          ${p.ocr_stack ? `<span class="pill-tag">${escapeHtml(p.ocr_stack)}</span>` : ""}
        </div>
        <div class="hero-meta-row">
          <span>客户端: <code>${escapeHtml(exeStr)}</code></span>
          <span>分支: <code>${escapeHtml(git.branch || "-")}</code> (${git.clean ? "工作树干净 ✓" : `${git.dirty_count} 个未提交文件`})</span>
          <span>本地技能: <b>${(p.local_skills || []).length}</b> 个</span>
        </div>
      </div>
      <div class="inline-controls">
        <button class="ghost-pill" id="btn-hero-open-cfg">
          <svg class="ico-xs"><use href="#i-code"/></svg><span>查看 config.py</span>
        </button>
      </div>
    `;
    const cfgBtn = $("#btn-hero-open-cfg");
    if (cfgBtn) {
      cfgBtn.onclick = () => {
        const target = (ov.quick_files || [])[0] || "src/config.py";
        openFileInCodeView(target, 1);
      };
    }

    renderCockpitTasks();

    const convBox = $("#cockpit-conventions");
    convBox.innerHTML = (ov.conventions || [])
      .map((row) => {
        const hasWarn = String(row.value).includes("scalar ⚠");
        return `<div class="conv-row">
          <span class="conv-k">${escapeHtml(row.label)}</span>
          <span class="conv-v auto-tip" style="${hasWarn ? "color:var(--warn);font-weight:600" : ""}">${escapeHtml(row.value)}</span>
          <span class="conv-src">${escapeHtml(row.source)}</span>
        </div>`;
      })
      .join("");
  }

  function renderCockpitTasks() {
    const ov = state.overview;
    const listEl = $("#cockpit-task-list");
    if (!ov || !ov.tasks) {
      listEl.innerHTML = "";
      return;
    }
    const all = ov.tasks;
    const counts = {
      all: all.length,
      onetime: all.filter((t) => t.kind === "onetime").length,
      trigger: all.filter((t) => t.kind === "trigger").length,
      tab: all.filter((t) => t.kind === "tab").length,
    };
    $$("#task-filter-pills .seg-pill").forEach((btn) => {
      const k = btn.getAttribute("data-kind");
      const base = k === "all" ? "全部" : k === "onetime" ? "一次性" : k === "trigger" ? "触发" : "Tab";
      btn.textContent = `${base} ${counts[k] ?? 0}`;
      btn.classList.toggle("active", state.taskFilter === k);
    });

    const filtered = state.taskFilter === "all" ? all : all.filter((t) => t.kind === state.taskFilter);
    if (!filtered.length) {
      listEl.innerHTML = `<div class="empty-state compact">该分类下暂无注册项（原生 C++/IDE 仓库可直接切至「源码 & Diff」检视）。</div>`;
      return;
    }

    listEl.innerHTML = "";
    for (const t of filtered) {
      const cfgKeys = Object.entries(t.default_config || {});
      const migKeys = Object.keys(t.migrations || {});
      const tplCount = (t.templates_used || []).length;
      const langCount = (t.lang_keys_used || []).length;

      const tipLines = [
        `${t.class_name} (${t.rel_path}:${t.line})`,
        t.description_label || t.doc ? `说明: ${t.description_label || t.doc}` : "",
        cfgKeys.length
          ? `default_config (${cfgKeys.length}):\n` +
            cfgKeys
              .slice(0, 8)
              .map(([k, v]) => `  • ${k} = ${JSON.stringify(v)}`)
              .join("\n")
          : "default_config: (无自定义参数)",
        migKeys.length ? `迁移守卫键: ${migKeys.join(", ")}` : "",
        tplCount ? `引用模板: ${t.templates_used.slice(0, 6).join(", ")}` : "",
      ]
        .filter(Boolean)
        .join("\n");

      const row = document.createElement("div");
      row.className = "cockpit-task-row";
      row.setAttribute("data-tip", tipLines);
      const subtitle = t.name_label && t.name_label !== t.class_name ? t.name_label : t.doc || t.rel_path;
      row.innerHTML = `
        <div class="task-row-left">
          <span class="kind-dot ${escapeHtml(t.kind)}"></span>
          <span class="task-row-title">${escapeHtml(t.class_name)}</span>
          <span class="task-row-label">${escapeHtml(subtitle)}</span>
        </div>
        <div class="task-row-badges">
          ${cfgKeys.length ? `<span class="pill-tag">${cfgKeys.length} 参数</span>` : ""}
          ${tplCount ? `<span class="pill-tag">fL×${tplCount}</span>` : ""}
          ${langCount ? `<span class="pill-tag">lang×${langCount}</span>` : ""}
        </div>
      `;
      row.addEventListener("click", () => openFileInCodeView(t.rel_path, t.line));
      listEl.appendChild(row);
    }
  }

  /* View 2: Source Code Viewer with Ghost Inlay Hints & Git Diff */
  function populateCodeFileSelect() {
    const sel = $("#code-file-select");
    const ov = state.overview;
    const files = new Set(ov?.quick_files || []);
    for (const d of ov?.git?.dirty_files || []) {
      if (d.path) files.add(d.path);
    }
    const arr = Array.from(files);
    sel.innerHTML = arr.length
      ? arr.map((f) => `<option value="${escapeHtml(f)}">${escapeHtml(f)}</option>`).join("")
      : `<option value="">(无可预览文本文件)</option>`;
    if (arr.length) {
      state.currentCodeFile = arr.includes(state.currentCodeFile) ? state.currentCodeFile : arr[0];
      sel.value = state.currentCodeFile;
    }
  }

  async function openFileInCodeView(relPath, highlightLine = 1) {
    switchCenterView("view-code");
    state.codeSubmode = "source";
    $$("#code-submode-pills .seg-pill").forEach((b) =>
      b.classList.toggle("active", b.getAttribute("data-submode") === "source")
    );
    const sel = $("#code-file-select");
    if (!Array.from(sel.options).some((o) => o.value === relPath)) {
      const opt = document.createElement("option");
      opt.value = relPath;
      opt.textContent = relPath;
      sel.prepend(opt);
    }
    sel.value = relPath;
    state.currentCodeFile = relPath;
    await renderCodeOrDiffView(highlightLine);
  }

  async function renderCodeOrDiffView(highlightLine = 0) {
    const proj = currentWorkspacePath();
    const body = $("#code-body");
    const strip = $("#code-meta-strip");
    if (!proj) return;

    if (state.codeSubmode === "diff") {
      strip.innerHTML = `<span>正在读取 Git 工作树变更…</span>`;
      const df = await api(`/api/workspace/git-diff?project=${encodeURIComponent(proj)}`);
      strip.innerHTML = `
        <span>分支 <code>${escapeHtml(df.branch)}</code> · ${df.clean ? "工作树完全干净 (0 污染)" : `${df.dirty_count} 个变更文件`}</span>
        <span>${df.dirty_files.map((f) => `${f.status}:${f.path}`).slice(0, 4).join("  ")}</span>
      `;
      if (!df.diff) {
        body.innerHTML = `<div class="empty-state">当前仓库没有未暂存的 Git 修改（<code>git diff</code> 为空）。</div>`;
        return;
      }
      const rows = df.diff
        .split("\n")
        .map((line, idx) => {
          let cls = "";
          if (line.startsWith("+") && !line.startsWith("+++")) cls = "diff-line-add";
          else if (line.startsWith("-") && !line.startsWith("---")) cls = "diff-line-del";
          else if (line.startsWith("@@")) cls = "diff-line-hunk";
          return `<tr class="code-line ${cls}"><td class="ln-col">${idx + 1}</td><td class="src-col">${escapeHtml(line)}</td></tr>`;
        })
        .join("");
      body.innerHTML = `<table class="code-table"><tbody>${rows}</tbody></table>`;
      return;
    }

    const rel = $("#code-file-select").value;
    if (!rel) {
      body.innerHTML = `<div class="empty-state">请选择要检视的源码或配置文件。</div>`;
      return;
    }
    state.currentCodeFile = rel;
    const res = await api(`/api/workspace/source?project=${encodeURIComponent(proj)}&path=${encodeURIComponent(rel)}`);
    if (!res.ok) {
      body.innerHTML = `<div class="empty-state">${escapeHtml(res.error || "无法读取文件")}</div>`;
      return;
    }

    const hintCount = Object.values(res.inlay_hints || {}).reduce((acc, arr) => acc + arr.length, 0);
    strip.innerHTML = `
      <span><code>${escapeHtml(res.rel_path)}</code> · 共 ${res.total_lines} 行${res.truncated ? " (已截断展示前 650 行)" : ""}</span>
      <span>幽灵注释命中: <b>${hintCount}</b> 处 (<code>self.lang</code> 六语悬停 / <code>fL.</code> 单击联动对拍)</span>
    `;

    const trs = (res.lines || [])
      .map((line, i) => {
        const ln = i + 1;
        const hints = (res.inlay_hints || {})[String(ln)] || [];
        const hintHtml = hints
          .map((h) => {
            if (h.kind === "lang") {
              const tip = Object.entries(h.locales || {})
                .map(([loc, val]) => `${loc}: ${val}`)
                .join("\n");
              return `<span class="ghost-inlay" data-tip="${escapeHtml(tip)}" data-copy="${escapeHtml(h.expr)}">${escapeHtml(h.badge)}</span>`;
            }
            if (h.kind === "tpl") {
              return `<span class="ghost-inlay tpl" data-tpl-name="${escapeHtml(h.name)}" data-tip="单击在右侧视觉台对此模板 (${escapeHtml(h.expr)}) 执行实机 ZNCC 对拍">${escapeHtml(h.badge)}</span>`;
            }
            return `<span class="ghost-inlay warn">${escapeHtml(h.badge)}</span>`;
          })
          .join("");
        const hl = ln === highlightLine ? "highlight-line" : "";
        return `<tr id="src-ln-${ln}" class="code-line ${hl}"><td class="ln-col">${ln}</td><td class="src-col">${escapeHtml(line)}${hintHtml}</td></tr>`;
      })
      .join("");

    body.innerHTML = `<table class="code-table"><tbody>${trs}</tbody></table>`;

    body.querySelectorAll("[data-copy]").forEach((el) => {
      el.addEventListener("click", () => {
        const expr = el.getAttribute("data-copy");
        navigator.clipboard?.writeText(expr);
        toast(`已复制 ${expr}`);
      });
    });

    body.querySelectorAll("[data-tpl-name]").forEach((el) => {
      el.addEventListener("click", () => {
        const tname = el.getAttribute("data-tpl-name");
        switchDockTab("tab-vision");
        runZnccMatchTest(tname);
      });
    });

    if (highlightLine > 1) {
      const targetRow = document.getElementById(`src-ln-${highlightLine}`);
      if (targetRow) targetRow.scrollIntoView({ block: "center", behavior: "smooth" });
    }
  }

  /* View 3: 16-Repo Panorama Matrix */
  function renderFleetTable() {
    const tbody = $("#fleet-tbody");
    const curPath = currentWorkspacePath();
    const filtered = state.workspaces.filter((w) => {
      if (state.fleetFilter === "all") return true;
      if (state.fleetFilter === "3.x-kit") return w.generation === "3.x-kit";
      if (state.fleetFilter === "2.x") return w.generation.startsWith("2.x");
      return !w.generation.startsWith("2.x") && w.generation !== "3.x-kit";
    });

    tbody.innerHTML = filtered
      .map((w) => {
        const cs = w.config_summary || {};
        const isCur = w.path === curPath;
        const doc = state.fleetDoctorMap[w.path];
        const docBadge = doc
          ? `<span class="pill-tag ${doc.status === "healthy" ? "ok" : doc.status === "warn" ? "warn" : "err"}">${doc.status.toUpperCase()} (${doc.summary.errors}E/${doc.summary.warnings}W)</span>`
          : "";
        const flags = [
          w.has_uv_lock ? "uv.lock" : "",
          w.has_pyappify_yml ? "pyappify" : "",
          w.has_toolkit_json ? "toolkit.json" : "",
          w.has_agents_md ? "AGENTS.md" : "",
        ]
          .filter(Boolean)
          .map((f) => `<span class="pill-tag">${f}</span>`)
          .join(" ");

        return `<tr class="${isCur ? "is-current" : ""}">
          <td>
            <strong>${escapeHtml(w.name)}</strong>
            ${w.is_worktree ? `<span class="pill-tag">worktree</span>` : ""}
            ${docBadge}
          </td>
          <td><span class="pill-tag ${w.generation === "3.x-kit" ? "ok" : ""}">${escapeHtml(w.ok_script_version || w.generation)}</span></td>
          <td class="muted-xs">${escapeHtml(w.ui_stack)}</td>
          <td><code>${cs.onetime_tasks?.length || 0}</code> 单次 / <code>${cs.trigger_tasks?.length || 0}</code> 触发 / <code>${cs.custom_tabs?.length || 0}</code> Tab</td>
          <td>${flags || `<span class="muted-xs">—</span>`}</td>
          <td>
            <div class="inline-controls">
              <button class="micro-btn ${isCur ? "accent" : ""} btn-fleet-bind" data-path="${escapeHtml(w.path)}">${isCur ? "当前绑定" : "切换工作区"}</button>
              <button class="micro-btn btn-fleet-doc" data-path="${escapeHtml(w.path)}">体检</button>
            </div>
          </td>
        </tr>`;
      })
      .join("");

    tbody.querySelectorAll(".btn-fleet-bind").forEach((b) => {
      b.addEventListener("click", async () => {
        await switchWorkspaceTo(b.getAttribute("data-path"));
        switchCenterView("view-chat");
      });
    });

    tbody.querySelectorAll(".btn-fleet-doc").forEach((b) => {
      b.addEventListener("click", async () => {
        const p = b.getAttribute("data-path");
        b.textContent = "扫描中…";
        const rep = await api("/api/gate/doctor", { method: "POST", body: JSON.stringify({ project: p, against_ref: "HEAD" }) });
        state.fleetDoctorMap[p] = rep;
        renderFleetTable();
      });
    });
  }

  async function runBatchFleetDoctor() {
    pushBusy(1);
    toast(`正在并发扫描 ${state.workspaces.length} 个仓库静态契约…`);
    try {
      await Promise.all(
        state.workspaces.map(async (w) => {
          const rep = await api("/api/gate/doctor", { method: "POST", body: JSON.stringify({ project: w.path, against_ref: "HEAD" }) });
          state.fleetDoctorMap[w.path] = rep;
        })
      );
      renderFleetTable();
      toast("16 仓批量静态体检已完成");
    } finally {
      pushBusy(-1);
    }
  }

  /* Agent Chat & Streaming SSE */
  function setRunningUi(running) {
    if (state.activeSession) state.activeSession.running = running;
    $("#run-indicator").hidden = !running;
    $("#btn-stop").hidden = !running;
    $("#btn-send").disabled = running;
    refreshCrownAndTelemetry();
  }

  function buildTraceHtml(traces) {
    if (!traces || !traces.length) return "";
    return `<div class="trace-list">${traces
      .map((t) => {
        const tagCls = t.is_error ? "err" : "ok";
        const dur = t.duration_ms != null ? `${t.duration_ms}ms` : "执行中…";
        return `<details class="trace-item">
          <summary>
            <span>${escapeHtml(t.name)}</span>
            <span class="pill-tag ${tagCls}">${t.is_error ? "ERR" : "OK"} · ${dur}</span>
          </summary>
          <pre>Args: ${escapeHtml(JSON.stringify(t.arguments || {}, null, 2))}\n\nOutput: ${escapeHtml(t.output_preview || "")}</pre>
        </details>`;
      })
      .join("")}</div>`;
  }

  function renderChatMessages(messages) {
    const stream = $("#chat-stream");
    stream.innerHTML = "";
    state.streamingAssistantEl = null;
    for (const m of messages) {
      appendMessageCard(m);
    }
    syncCockpitVisibility();
    $("#chat-scroll").scrollTop = $("#chat-scroll").scrollHeight;
  }

  function appendMessageCard(m) {
    const stream = $("#chat-stream");
    const card = document.createElement("div");
    const roleCls = m.role === "user" ? "msg-user" : m.role === "system" ? "msg-system" : "msg-assistant";
    card.className = `msg-card ${roleCls}`;
    const meta = m.meta || {};
    let html = "";
    if (meta.reasoning) {
      html += `<details class="trace-item" style="margin-bottom:7px"><summary><span>推理摘要</span><span class="pill-tag">Reasoning</span></summary><pre>${escapeHtml(meta.reasoning)}</pre></details>`;
    }
    if (meta.traces && meta.traces.length) {
      html += buildTraceHtml(meta.traces);
    }
    html += `<div class="msg-body">${renderMarkdownLite(m.content)}</div>`;
    card.innerHTML = html;
    stream.appendChild(card);
    syncCockpitVisibility();
    $("#chat-scroll").scrollTop = $("#chat-scroll").scrollHeight;
    return card;
  }

  function ensureStreamingCard() {
    if (state.streamingAssistantEl) return state.streamingAssistantEl;
    const card = document.createElement("div");
    card.className = "msg-card msg-assistant";
    card.innerHTML = `<div class="live-traces"></div><div class="msg-body"></div>`;
    $("#chat-stream").appendChild(card);
    state.streamingAssistantEl = card;
    state.streamingText = "";
    state.streamingTraces = [];
    syncCockpitVisibility();
    return card;
  }

  function connectSse(sessionId) {
    if (state.sse) {
      state.sse.close();
      state.sse = null;
    }
    const es = new EventSource(`/api/sessions/${sessionId}/stream`);
    state.sse = es;
    es.onmessage = async (ev) => {
      const data = JSON.parse(ev.data);
      if (data.type === "turn_started") {
        setRunningUi(true);
        ensureStreamingCard();
      } else if (data.type === "text_delta") {
        const card = ensureStreamingCard();
        state.streamingText += data.delta;
        card.querySelector(".msg-body").innerHTML = renderMarkdownLite(state.streamingText);
        $("#chat-scroll").scrollTop = $("#chat-scroll").scrollHeight;
      } else if (data.type === "tool_call_started") {
        const card = ensureStreamingCard();
        state.streamingTraces.push({
          call_id: data.call_id,
          name: data.name,
          arguments: data.arguments,
          output_preview: "执行中…",
        });
        card.querySelector(".live-traces").innerHTML = buildTraceHtml(state.streamingTraces);
      } else if (data.type === "tool_call_finished") {
        const card = ensureStreamingCard();
        const idx = state.streamingTraces.findIndex((t) => t.call_id === data.call_id);
        if (idx >= 0) state.streamingTraces[idx] = data;
        else state.streamingTraces.push(data);
        card.querySelector(".live-traces").innerHTML = buildTraceHtml(state.streamingTraces);
        if (data.name.startsWith("plugin_")) {
          const pData = await api("/api/plugins");
          state.plugins = pData.plugins || [];
          state.uiSlots = pData.ui_slots || [];
          renderPluginsPane();
        }
        if (data.name === "ok_export_split_template" || data.name === "ok_sync_feature_enum") {
          refreshAssetsGallery();
        }
        if (data.name.startsWith("fs_")) {
          loadWorkspaceOverview();
        }
      } else if (data.type === "assistant_message") {
        if (state.streamingAssistantEl) {
          state.streamingAssistantEl.remove();
          state.streamingAssistantEl = null;
        }
        appendMessageCard(data.message);
        state.sessions = await api("/api/sessions");
        renderSessionsList();
      } else if (data.type === "turn_error") {
        if (state.streamingAssistantEl) {
          state.streamingAssistantEl.remove();
          state.streamingAssistantEl = null;
        }
        if (data.message) appendMessageCard(data.message);
      } else if (data.type === "turn_finished") {
        setRunningUi(false);
      }
    };
  }

  async function sendChatMessage(rawText) {
    const text = (rawText ?? $("#chat-input").value).trim();
    if (!text || !state.activeSession) return;
    $("#chat-input").value = "";

    if (text === "/doctor") {
      switchDockTab("tab-gate");
      return runGateDoctor();
    }
    if (text === "/smoke") {
      switchDockTab("tab-gate");
      return runGateSmoke();
    }
    if (text === "/zncc") {
      switchDockTab("tab-vision");
      return runZnccMatchTest(null);
    }
    if (text === "/diff") {
      switchCenterView("view-code");
      state.codeSubmode = "diff";
      $$("#code-submode-pills .seg-pill").forEach((b) =>
        b.classList.toggle("active", b.getAttribute("data-submode") === "diff")
      );
      return renderCodeOrDiffView();
    }
    if (text === "/reload") {
      switchDockTab("tab-reload");
      return triggerHotReload();
    }

    switchCenterView("view-chat");
    state.cockpitExpanded = false;
    appendMessageCard({ role: "user", content: text });
    const res = await api(`/api/sessions/${state.activeSession.id}/message`, {
      method: "POST",
      body: JSON.stringify({ text }),
    });
    if (res.error) {
      appendMessageCard({ role: "system", content: res.error });
    }
  }

  /* Precision Vision Lab Integration */
  function initVisionController() {
    state.visionCtrl = new window.OkVision.VisionWorkbenchCanvas({
      wrap: $("#vision-canvas-wrap"),
      canvas: $("#vision-canvas"),
      loupeCanvas: $("#loupe-canvas"),
      onBoxChange: (normBox, pxBox, copyOnEnd) => {
        state.activeTemplateForZncc = null;
        updateCoordReadout(normBox, pxBox);
        if (copyOnEnd) {
          navigator.clipboard?.writeText($("#norm-coords-text").textContent).catch(() => {});
          toast(`已自动复制归一化坐标: ${$("#norm-coords-text").textContent}`);
        }
      },
      onCursorSample: (sample) => {
        state.lastSampledCursor = sample;
        $("#loupe-zoom-tag").textContent = `${sample.zoom.toFixed(1)}×`;
        $("#cursor-xy-text").textContent = `(${sample.px}, ${sample.py})`;
        $("#color-swatch").style.background = sample.hex;
        $("#cursor-color-text").textContent = `${sample.hex} · HSV(${sample.hsv[0]}°,${sample.hsv[1]}%,${sample.hsv[2]}%)`;
      },
      onSelectCocoBox: (cb) => {
        $("#split-feature-name").value = cb.name;
        state.activeTemplateForZncc = cb.name;
        toast(`已选中已登记标注: ${cb.expr} [${cb.bbox.join(", ")}]`);
      },
      onAmbientSample: (ambient) => {
        state.sampledAmbient = ambient;
        applyThemeAndAmbient(false);
      },
    });
  }

  function updateCoordReadout(normBox, pxBox) {
    const b = normBox || state.visionCtrl.box;
    const [px, py, pw, ph] = pxBox || state.visionCtrl.getPixelBbox();
    const normStr = `${b.x.toFixed(4)}, ${b.y.toFixed(4)}, ${b.toX.toFixed(4)}, ${b.toY.toFixed(4)}`;
    const cx = ((b.x + b.toX) / 2).toFixed(4);
    const cy = ((b.y + b.toY) / 2).toFixed(4);
    $("#norm-coords-text").textContent = normStr;
    $("#pixel-coords-text").textContent = `c=(${cx}, ${cy}) · [${px}, ${py}, ${pw}, ${ph}]`;
  }

  async function refreshScreenshotsList(selectRel = null) {
    const proj = currentWorkspacePath();
    if (!proj) return;
    stopCarousel();
    const shots = await api(`/api/assets/screenshots?project=${encodeURIComponent(proj)}`);
    state.screenshots = Array.isArray(shots) ? shots : [];
    const sel = $("#shot-select");
    const strip = $("#shot-filmstrip");
    sel.innerHTML = "";
    strip.innerHTML = "";

    if (!state.screenshots.length) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = "暂无截图 · 点「抓帧」或按 Ctrl+V 粘贴";
      sel.appendChild(opt);
      $("#vision-empty").hidden = false;
      state.visionImageRel = "";
      state.visionCtrl.setImage(null);
      return;
    }

    for (const s of state.screenshots) {
      const opt = document.createElement("option");
      opt.value = s.rel_path;
      const dim = s.width && s.height ? `${s.width}×${s.height}` : "";
      opt.textContent = `${s.name} (${dim})`;
      sel.appendChild(opt);
    }

    // 10-slot quick filmstrip (like ok-script-toolkit temp shots)
    for (const s of state.screenshots.slice(0, 10)) {
      const btn = document.createElement("button");
      btn.className = "film-thumb";
      btn.setAttribute("data-rel", s.rel_path);
      btn.setAttribute("data-tip", `${s.rel_path} (${s.width || "?"}×${s.height || "?"})`);
      const src = `/api/workspace/file?project=${encodeURIComponent(proj)}&path=${encodeURIComponent(s.rel_path)}`;
      btn.innerHTML = `<img src="${src}" alt="${escapeHtml(s.name)}" loading="lazy" />`;
      btn.addEventListener("click", () => {
        sel.value = s.rel_path;
        loadVisionImage(s.rel_path, true);
      });
      strip.appendChild(btn);
    }

    const chosen = selectRel || state.screenshots[0].rel_path;
    sel.value = chosen;
    loadVisionImage(chosen, false);
  }

  async function loadVisionImage(relPath, preserveView = false) {
    const proj = currentWorkspacePath();
    if (!proj || !relPath) return;
    state.visionImageRel = relPath;
    $$(".film-thumb").forEach((b) => b.classList.toggle("active", b.getAttribute("data-rel") === relPath));

    const img = new Image();
    img.onload = async () => {
      $("#vision-empty").hidden = true;
      state.visionCtrl.setImage(img, preserveView);
      updateCoordReadout();
      const coco = await api(
        `/api/vision/coco-boxes?project=${encodeURIComponent(proj)}&image_rel=${encodeURIComponent(relPath)}`
      );
      state.visionCtrl.setCocoBoxes(coco.boxes || []);
    };
    img.src = `/api/workspace/file?project=${encodeURIComponent(proj)}&path=${encodeURIComponent(relPath)}&t=${Date.now()}`;
  }

  function toggleCarousel() {
    if (state.carouselTimer) {
      stopCarousel();
      return;
    }
    const pool = state.screenshots.slice(0, 10);
    if (pool.length < 2) {
      toast("至少需要 2 张截图才能开启 0.1s 帧间轮播比对");
      return;
    }
    $("#btn-carousel-toggle").classList.add("is-running");
    state.carouselIndex = 0;
    state.carouselTimer = setInterval(() => {
      state.carouselIndex = (state.carouselIndex + 1) % pool.length;
      const nextRel = pool[state.carouselIndex].rel_path;
      $("#shot-select").value = nextRel;
      loadVisionImage(nextRel, true);
    }, 110);
  }

  function stopCarousel() {
    if (state.carouselTimer) {
      clearInterval(state.carouselTimer);
      state.carouselTimer = null;
      $("#btn-carousel-toggle").classList.remove("is-running");
    }
  }

  async function runZnccMatchTest(explicitTemplateName = null) {
    const proj = currentWorkspacePath();
    if (!proj || !state.visionImageRel) {
      toast("请先载入一张目标截图");
      return;
    }
    const boxEl = $("#zncc-results");
    const threshold = parseFloat($("#zncc-threshold").value) || 0.8;
    const replay = $("#chk-zncc-replay").checked;
    const tplName = explicitTemplateName || state.activeTemplateForZncc || null;

    pushBusy(1);
    boxEl.innerHTML = `<div class="muted-xs">正在执行零均值归一化互相关 (ZNCC) 峰值搜索…</div>`;
    try {
      const payload = {
        project: proj,
        target_image_rel: state.visionImageRel,
        threshold,
        replay_recent: replay,
      };
      if (tplName) {
        payload.template_name = tplName;
      } else {
        payload.crop_source_rel = state.visionImageRel;
        payload.crop_bbox = state.visionCtrl.getPixelBbox();
      }
      const res = await api("/api/vision/match-test", { method: "POST", body: JSON.stringify(payload) });
      if (!res.ok) {
        boxEl.innerHTML = `<div class="muted-xs" style="color:var(--err)">${escapeHtml(res.error || "对拍失败")}</div>`;
        return;
      }

      state.visionCtrl.showMatchResults(res.candidates || []);

      const uniqBadge =
        res.uniqueness === "unique_lock"
          ? `<span class="pill-tag ok">唯一锁定 · Δ2nd +${res.margin.toFixed(3)}</span>`
          : res.uniqueness === "ambiguous_false_positive_risk"
          ? `<span class="pill-tag warn">⚠ 次优峰接近 (Δ +${res.margin.toFixed(3)})</span>`
          : `<span class="pill-tag err">未达阈值 (${res.best_score.toFixed(3)} &lt; ${threshold})</span>`;

      let html = `<div class="card-head-row">
        <span class="muted-mono">${escapeHtml(res.label)} · ${res.duration_ms}ms</span>
        ${uniqBadge}
      </div>`;

      for (const c of (res.candidates || []).slice(0, 4)) {
        html += `<div class="zncc-cand-row" data-bbox="${escapeHtml(JSON.stringify(c.bbox))}">
          <span>#${c.rank} score=<b>${c.score.toFixed(4)}</b></span>
          <span>[${c.bbox.join(", ")}] ${c.hit ? "✓" : "×"}</span>
        </div>`;
      }

      if (res.replay && res.replay.length) {
        const hitN = res.replay.filter((r) => r.hit).length;
        html += `<div class="muted-xs" style="margin-top:3px">跨图批量回放: <b>${hitN}/${res.replay.length}</b> 张命中 (≥ ${threshold})</div>`;
      }

      boxEl.innerHTML = html;
      boxEl.querySelectorAll(".zncc-cand-row").forEach((row) => {
        row.addEventListener("click", () => {
          const [bx, by, bw, bh] = JSON.parse(row.getAttribute("data-bbox"));
          state.visionCtrl.setBoxFromPixels(bx, by, bw, bh);
        });
      });
    } finally {
      pushBusy(-1);
    }
  }

  /* ok mcp Hot-Reload Loop */
  async function refreshOkMcpStatus() {
    const proj = currentWorkspacePath();
    if (!proj) return;
    const list = await api(`/api/ok-mcp/status?project=${encodeURIComponent(proj)}`);
    state.okMcpRecords = Array.isArray(list) ? list : [];
    const badge = $("#ok-mcp-badge");
    const urlEl = $("#ok-mcp-url");
    if (state.okMcpRecords.length) {
      badge.className = "pill-tag ok";
      badge.textContent = `已连接 PID ${state.okMcpRecords[0].pid}`;
      urlEl.textContent = state.okMcpRecords[0].url;
      loadMcpRegisteredTasks();
    } else {
      badge.className = "pill-tag warn";
      badge.textContent = "未启动 MCP";
      urlEl.textContent = "点击下方拉起无界面 ok mcp";
      $("#mcp-tasks-list").innerHTML = `<div class="muted-xs">连接运行时后自动列出已注册任务，支持局部或全量热重载。</div>`;
    }
    refreshCrownAndTelemetry();
  }

  async function loadMcpRegisteredTasks() {
    const proj = currentWorkspacePath();
    const res = await api("/api/ok-mcp/call", {
      method: "POST",
      body: JSON.stringify({ project: proj, tool_name: "list_tasks", arguments: {} }),
    });
    const box = $("#mcp-tasks-list");
    let tasks = [];
    const sc = res.result?.structuredContent;
    if (Array.isArray(sc)) tasks = sc;
    else if (Array.isArray(sc?.result)) tasks = sc.result;
    else {
      for (const c of res.result?.content || []) {
        try {
          const parsed = JSON.parse(c.text);
          if (Array.isArray(parsed)) tasks = parsed;
        } catch {}
      }
    }
    if (!tasks.length) {
      box.innerHTML = `<div class="muted-xs">${escapeHtml(res.error || "暂无返回任务")}</div>`;
      return;
    }
    box.innerHTML = tasks
      .map(
        (t) => `<label class="inline-switch" style="padding:4px 6px;background:var(--bg-elev);border-radius:5px">
        <input type="checkbox" class="chk-mcp-task sr-only" value="${escapeHtml(t.task_id || t.id)}" />
        <span class="ok-switch-ui mini"><span class="ok-switch-knob"></span></span>
        <span class="muted-mono auto-tip">${escapeHtml(t.task_id || t.name)}</span>
      </label>`
      )
      .join("");
  }

  async function triggerHotReload() {
    const proj = currentWorkspacePath();
    const selected = $$(".chk-mcp-task:checked").map((el) => el.value);
    $("#probe-output").textContent = "正在执行 reload_tasks 热重载…";
    pushBusy(1);
    try {
      const res = await api("/api/ok-mcp/call", {
        method: "POST",
        body: JSON.stringify({
          project: proj,
          tool_name: "reload_tasks",
          arguments: selected.length ? { task_ids: selected } : {},
        }),
      });
      $("#probe-output").textContent = JSON.stringify(res, null, 2);
      toast("已发送 reload_tasks 热重载指令");
    } finally {
      pushBusy(-1);
    }
  }

  /* Template Gallery & 6-Locale self.lang Dictionary */
  async function refreshAssetsGallery() {
    const proj = currentWorkspacePath();
    if (!proj) return;
    const q = $("#asset-search-input").value.trim();
    if (state.assetSubtab === "tpl") {
      $("#tpl-gallery").hidden = false;
      $("#lang-gallery").hidden = true;
      const data = await api(`/api/assets/templates?project=${encodeURIComponent(proj)}&q=${encodeURIComponent(q)}`);
      const items = data.items || [];
      $("#asset-count-bar").textContent = `匹配 ${items.length} 个模板 · 单击复制 fL.<名称>，点「对拍」在画布实测 ZNCC`;
      renderTemplateThumbnails(proj, items);
    } else {
      $("#tpl-gallery").hidden = true;
      $("#lang-gallery").hidden = false;
      const data = await api(`/api/assets/lang?project=${encodeURIComponent(proj)}&q=${encodeURIComponent(q)}`);
      const items = data.items || [];
      $("#asset-count-bar").textContent = `匹配 ${items.length} 条多语言 / OCR 词条 · 单击复制并插入输入栏`;
      renderLangList(items);
    }
  }

  function renderTemplateThumbnails(proj, items) {
    const grid = $("#tpl-gallery");
    grid.innerHTML = "";
    const imgCache = new Map();

    const loadImg = (rel) => {
      if (!imgCache.has(rel)) {
        const p = new Promise((resolve) => {
          const im = new Image();
          im.onload = () => resolve(im);
          im.onerror = () => resolve(null);
          im.src = `/api/workspace/file?project=${encodeURIComponent(proj)}&path=${encodeURIComponent(rel)}`;
        });
        imgCache.set(rel, p);
      }
      return imgCache.get(rel);
    };

    for (const item of items.slice(0, 120)) {
      const card = document.createElement("div");
      card.className = "tpl-card reveal-card";
      const [bx, by, bw, bh] = item.bbox;
      card.setAttribute(
        "data-tip",
        `${item.expr}\n尺寸: ${bw}×${bh} · 格式: ${item.format}\n源分辨率: ${item.source_resolution || "-"}\n来源: ${item.image_rel}`
      );
      card.innerHTML = `
        <div class="tpl-thumb-box"><canvas width="120" height="58"></canvas></div>
        <div class="tpl-name">${escapeHtml(item.expr)}</div>
        <div class="tpl-foot">
          <span>${bw}×${bh}</span>
          <button class="micro-btn accent btn-tpl-zncc">对拍</button>
        </div>
      `;
      card.addEventListener("click", (ev) => {
        if (ev.target.closest(".btn-tpl-zncc")) return;
        navigator.clipboard?.writeText(item.expr);
        toast(`已复制 ${item.expr}`);
      });
      card.querySelector(".btn-tpl-zncc").addEventListener("click", (ev) => {
        ev.stopPropagation();
        state.activeTemplateForZncc = item.name;
        switchDockTab("tab-vision");
        runZnccMatchTest(item.name);
      });
      grid.appendChild(card);

      loadImg(item.image_rel).then((im) => {
        if (!im) return;
        const cv = card.querySelector("canvas");
        const c2d = cv.getContext("2d");
        const sw = bw > 0 ? bw : im.naturalWidth;
        const sh = bh > 0 ? bh : im.naturalHeight;
        const scale = Math.min(120 / sw, 58 / sh, 2);
        cv.width = Math.max(16, Math.round(sw * scale));
        cv.height = Math.max(16, Math.round(sh * scale));
        c2d.imageSmoothingEnabled = scale <= 1.2;
        c2d.drawImage(im, bx, by, sw, sh, 0, 0, cv.width, cv.height);
      });
    }
  }

  function renderLangList(items) {
    const box = $("#lang-gallery");
    box.innerHTML = items
      .slice(0, 150)
      .map((it) => {
        const vals = Object.entries(it.values || {})
          .map(([loc, val]) => `<b>${escapeHtml(loc)}</b>: ${escapeHtml(val)}`)
          .join(" · ");
        return `<div class="studio-card reveal-card lang-item" data-expr="${escapeHtml(it.expr)}" style="cursor:pointer">
          <div class="card-head-row">
            <code style="color:var(--ambient-head);font-size:11px">${escapeHtml(it.expr)}</code>
            <span class="pill-tag">${escapeHtml(it.kind)}</span>
          </div>
          <div class="muted-xs">${vals}</div>
        </div>`;
      })
      .join("");
    box.querySelectorAll(".lang-item").forEach((el) => {
      el.addEventListener("click", () => {
        const expr = el.getAttribute("data-expr");
        navigator.clipboard?.writeText(expr);
        const inp = $("#chat-input");
        inp.value += (inp.value ? " " : "") + expr;
        toast(`已复制并插入 ${expr}`);
      });
    });
  }

  /* Quality Gate: Doctor, Migration Guard, Offscreen Smoke, Unit Tests */
  async function runGateDoctor() {
    const proj = currentWorkspacePath();
    const box = $("#gate-results");
    pushBusy(1);
    box.innerHTML = `<div class="empty-state compact">正在扫描静态契约、Qt/OpenCV 冲突、模板几何命名与 Git 配置删键…</div>`;
    try {
      const rep = await api("/api/gate/doctor", { method: "POST", body: JSON.stringify({ project: proj, against_ref: "HEAD" }) });
      state.doctorSummary = rep.summary || { errors: 0, warnings: 0, infos: 0 };
      state.fleetDoctorMap[proj] = rep;
      refreshCrownAndTelemetry();

      const badgeCls = rep.status === "healthy" ? "ok" : rep.status === "warn" ? "warn" : "err";
      let html = `<div class="studio-card reveal-card">
        <div class="card-head-row">
          <strong>${escapeHtml(rep.project)}</strong>
          <span class="pill-tag ${badgeCls}">${escapeHtml((rep.status || "").toUpperCase())} · ${rep.summary?.errors || 0}E / ${rep.summary?.warnings || 0}W</span>
        </div>
        <div class="muted-xs">ok-script=${escapeHtml(rep.ok_script_version || "-")} · UI=${escapeHtml(rep.ui_stack || "-")}</div>
      </div>`;

      for (const f of rep.findings || []) {
        const fCls = f.severity === "ERROR" ? "err" : f.severity === "WARN" ? "warn" : "";
        html += `<div class="studio-card reveal-card">
          <div class="card-head-row">
            <strong>${escapeHtml(f.rule_id)}</strong>
            <span class="pill-tag ${fCls}">${escapeHtml(f.severity)}</span>
          </div>
          <div style="font-size:11.5px">${escapeHtml(f.message)}</div>
          ${f.remediation ? `<div class="muted-xs">修复建议: ${escapeHtml(f.remediation)}</div>` : ""}
          <div class="inline-controls" style="margin-top:4px">
            <button class="micro-btn accent btn-ask-fix" data-msg="请修复当前仓库 Doctor 检出的 [${escapeHtml(f.rule_id)}] 问题：${escapeHtml(f.message)}（位置：${escapeHtml(f.location || "")}），修完重新运行 ok_project_doctor 验证。">交由 Agent 修复</button>
          </div>
        </div>`;
      }
      if (!(rep.findings || []).length) {
        html += `<div class="studio-card reveal-card"><span style="color:var(--ok)">✓ 全部静态契约、依赖空间隔离、Split 几何命名、PO/OCR 等长替换及配置迁移检查均通过。</span></div>`;
      }
      box.innerHTML = html;
      box.querySelectorAll(".btn-ask-fix").forEach((b) => {
        b.addEventListener("click", () => sendChatMessage(b.getAttribute("data-msg")));
      });
    } finally {
      pushBusy(-1);
    }
  }

  async function runGateSmoke() {
    const proj = currentWorkspacePath();
    const box = $("#gate-results");
    pushBusy(1);
    box.innerHTML = `<div class="empty-state compact">正在隔离临时目录运行 QT_QPA_PLATFORM=offscreen 沙箱冒烟（零污染保护 configs/）…</div>`;
    try {
      const res = await api("/api/gate/smoke", { method: "POST", body: JSON.stringify({ project: proj, qpa: "offscreen" }) });
      const dur = res.duration_ms || Math.round((res.duration_sec || 0) * 1000);
      box.innerHTML = `<div class="studio-card reveal-card">
        <div class="card-head-row">
          <strong>离屏 Qt 沙箱 Smoke</strong>
          <span class="pill-tag ${res.ok ? "ok" : "err"}">${res.ok ? "PASSED" : "FAILED"} · ${dur}ms</span>
        </div>
        <div class="muted-xs">仓库零污染核验 (<code>git status</code> 前后一致): <b>${res.repo_clean_preserved ? "✓ 通过" : "⚠ 异常"}</b></div>
        <pre class="console-pre">${escapeHtml(JSON.stringify(res.details || res, null, 2))}</pre>
      </div>`;
    } finally {
      pushBusy(-1);
    }
  }

  /* Reversible Plugin Host & Creator Workshop */
  function renderPluginsPane() {
    const slotsBox = $("#custom-ui-slots");
    slotsBox.innerHTML = (state.uiSlots || [])
      .map((s) => {
        const btns = (s.actions || [])
          .map(
            (a) =>
              `<button class="ghost-pill accent btn-slot-act" data-tool="${escapeHtml(a.tool)}" data-args="${escapeHtml(JSON.stringify(a.args || {}))}">${escapeHtml(a.label)}</button>`
          )
          .join("");
        return `<div class="studio-card reveal-card" style="border-color:color-mix(in srgb,var(--creator) 45%,var(--line))">
          <div class="card-head-row">
            <strong style="color:var(--creator)">${escapeHtml(s.title)}</strong>
            <span class="pill-tag">${escapeHtml(s.badge)}</span>
          </div>
          <div class="muted-xs">${escapeHtml(s.description)}</div>
          <div class="pane-bar">${btns}</div>
          <pre class="console-pre slot-out" hidden></pre>
        </div>`;
      })
      .join("");

    slotsBox.querySelectorAll(".btn-slot-act").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const tool = btn.getAttribute("data-tool");
        const args = JSON.parse(btn.getAttribute("data-args") || "{}");
        const pre = btn.closest(".studio-card").querySelector(".slot-out");
        pre.hidden = false;
        pre.textContent = `正在调用 ${tool}…`;
        const res = await api("/api/plugins/invoke-tool", {
          method: "POST",
          body: JSON.stringify({ tool, args, project: currentWorkspacePath() }),
        });
        pre.textContent = JSON.stringify(res.result ?? res, null, 2);
      });
    });

    const listBox = $("#plugins-list");
    listBox.innerHTML = (state.plugins || [])
      .map(
        (p) => `<div class="studio-card reveal-card">
        <div class="card-head-row">
          <div class="inline-controls">
            <strong>${escapeHtml(p.name)}</strong>
            <span class="pill-tag">${p.builtin ? "内置" : "Creator"}</span>
          </div>
          <div class="inline-controls">
            <button class="micro-btn btn-plg-reload" data-id="${escapeHtml(p.id)}" data-tip="热重载该插件">重载</button>
            <label class="inline-switch" data-tip="停用时自动无痕卸载其注册的全部工具、提示词与 UI 槽位">
              <input type="checkbox" class="chk-plg-toggle sr-only" data-id="${escapeHtml(p.id)}" ${p.enabled ? "checked" : ""} />
              <span class="ok-switch-ui mini"><span class="ok-switch-knob"></span></span>
            </label>
          </div>
        </div>
        <div class="muted-xs">${escapeHtml(p.description)}</div>
        ${p.error ? `<div style="color:var(--err);font-size:11px">加载错误: ${escapeHtml(p.error)}</div>` : ""}
        <div class="muted-mono" style="font-size:10px;color:var(--ink-dim)">Tools (${p.tools?.length || 0}): ${escapeHtml((p.tools || []).join(", ") || "已回滚卸载")}</div>
      </div>`
      )
      .join("");

    listBox.querySelectorAll(".chk-plg-toggle").forEach((chk) => {
      chk.addEventListener("change", async () => {
        const data = await api("/api/plugins/toggle", {
          method: "POST",
          body: JSON.stringify({ plugin_id: chk.getAttribute("data-id"), enabled: chk.checked }),
        });
        state.plugins = data.plugins || [];
        state.uiSlots = data.ui_slots || [];
        renderPluginsPane();
        toast(chk.checked ? "插件已热挂载" : "插件已无痕卸载回滚");
      });
    });

    listBox.querySelectorAll(".btn-plg-reload").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const data = await api("/api/plugins/reload", {
          method: "POST",
          body: JSON.stringify({ plugin_id: btn.getAttribute("data-id") }),
        });
        state.plugins = data.plugins || [];
        state.uiSlots = data.ui_slots || [];
        renderPluginsPane();
        toast("插件热重载完成");
      });
    });
  }

  /* Navigation Helpers */
  function switchCenterView(viewId) {
    state.centerView = viewId;
    $$("#center-view-tabs .spring-tab").forEach((b) => b.classList.toggle("active", b.getAttribute("data-view") === viewId));
    $$(".stage-view").forEach((v) => v.classList.toggle("active", v.id === viewId));
    if (centerSpring) centerSpring.syncToActive();
    if (viewId === "view-code") renderCodeOrDiffView();
    if (viewId === "view-fleet") renderFleetTable();
  }

  function switchDockTab(tabId) {
    $$("#dock-tabs .spring-tab").forEach((b) => b.classList.toggle("active", b.getAttribute("data-tab") === tabId));
    $$(".dock-pane").forEach((p) => p.classList.toggle("active", p.id === tabId));
    if (dockSpring) dockSpring.syncToActive();
    if (tabId === "tab-vision" && state.visionCtrl) {
      requestAnimationFrame(() => state.visionCtrl.render());
    }
  }

  async function switchWorkspaceTo(wsPath) {
    if (!wsPath) return;
    $("#workspace-select").value = wsPath;
    if (state.activeSession) {
      state.activeSession = await api(`/api/sessions/${state.activeSession.id}/update`, {
        method: "POST",
        body: JSON.stringify({ workspace_dir: wsPath }),
      });
      state.sessions = await api("/api/sessions");
    }
    state.doctorSummary = null;
    updateWorkspaceVitalCard();
    renderSessionsList();
    await Promise.all([
      loadWorkspaceOverview(),
      refreshScreenshotsList(),
      refreshAssetsGallery(),
      refreshOkMcpStatus(),
    ]);
    renderFleetTable();
  }

  /* 6-Sector Astral Radial Star-Wheel & Ctrl+K Command Palette */
  function initRadialWheel() {
    radialWheel = new window.OkMotion.AstralRadialWheel(
      () => [
        { id: "shot", label: "实机抓帧", hint: "MCP Shot", status: state.okMcpRecords.length ? "ok" : "warn" },
        { id: "zncc", label: "ZNCC 对拍", hint: "Score", status: "accent" },
        { id: "doctor", label: "Doctor 体检", hint: "/doctor", status: "ok" },
        { id: "smoke", label: "离屏 Smoke", hint: "/smoke", status: "ok" },
        { id: "reload", label: "热重载", hint: "Reload", status: state.okMcpRecords.length ? "ok" : "idle" },
        { id: "code", label: "源码幽灵", hint: "Inlay", status: "accent" },
      ],
      (action) => {
        if (action.id === "shot") $("#btn-mcp-shot").click();
        else if (action.id === "zncc") {
          switchDockTab("tab-vision");
          runZnccMatchTest(null);
        } else if (action.id === "doctor") {
          switchDockTab("tab-gate");
          runGateDoctor();
        } else if (action.id === "smoke") {
          switchDockTab("tab-gate");
          runGateSmoke();
        } else if (action.id === "reload") {
          switchDockTab("tab-reload");
          triggerHotReload();
        } else if (action.id === "code") {
          switchCenterView("view-code");
        }
      }
    );
  }

  function openCommandPalette() {
    const items = [];
    items.push(
      { title: "执行静态 Doctor 体检与配置迁移守卫", sub: "/doctor · 离线工序", run: () => { switchDockTab("tab-gate"); runGateDoctor(); } },
      { title: "运行零污染离屏 Qt 沙箱 Smoke", sub: "/smoke · 离线工序", run: () => { switchDockTab("tab-gate"); runGateSmoke(); } },
      { title: "对当前视觉台选区执行 ZNCC 模板对拍", sub: "/zncc · 像素实验室", run: () => { switchDockTab("tab-vision"); runZnccMatchTest(null); } },
      { title: "查看当前工作区 Git Unified Diff", sub: "/diff · 源码检视", run: () => sendChatMessage("/diff") },
      { title: "打开 16 仓全景对比矩阵", sub: "多仓总览", run: () => switchCenterView("view-fleet") }
    );
    for (const pk of PACK_ORDER) {
      items.push({
        title: `切换主题包：${THEME_PACKS[pk].label}`,
        sub: `Theme Pack · ${pk}`,
        run: () => {
          state.themePack = pk;
          applyThemeAndAmbient(true);
        },
      });
    }
    for (const t of state.overview?.tasks || []) {
      items.push({
        title: `任务源码: ${t.class_name} (${t.name_label || t.kind})`,
        sub: `${t.rel_path}:${t.line}`,
        run: () => openFileInCodeView(t.rel_path, t.line),
      });
    }
    for (const w of state.workspaces) {
      items.push({
        title: `切换工作区: ${w.name}`,
        sub: `${w.generation} · ${w.ui_stack}`,
        run: () => switchWorkspaceTo(w.path),
      });
    }

    state.cmdItems = items;
    state.cmdIndex = 0;
    $("#cmd-modal").hidden = false;
    const inp = $("#cmd-search-input");
    inp.value = "";
    renderCmdList("");
    inp.focus();
  }

  function renderCmdList(query) {
    const q = query.trim().toLowerCase();
    const filtered = state.cmdItems.filter((it) => !q || `${it.title} ${it.sub}`.toLowerCase().includes(q)).slice(0, 30);
    state.cmdFiltered = filtered;
    state.cmdIndex = Math.min(state.cmdIndex, Math.max(0, filtered.length - 1));
    const list = $("#cmd-list");
    list.innerHTML = filtered
      .map(
        (it, idx) => `<button type="button" class="cmd-item ${idx === state.cmdIndex ? "selected" : ""}" data-idx="${idx}">
        <span>${escapeHtml(it.title)}</span>
        <small>${escapeHtml(it.sub)}</small>
      </button>`
      )
      .join("");
    list.querySelectorAll(".cmd-item").forEach((btn) => {
      btn.addEventListener("click", () => {
        const chosen = filtered[Number(btn.getAttribute("data-idx"))];
        $("#cmd-modal").hidden = true;
        if (chosen) chosen.run();
      });
    });
  }

  function openSettingsModal() {
    const sel = $("#cfg-provider-id");
    sel.innerHTML = "";
    for (const p of state.providers) {
      const o = document.createElement("option");
      o.value = p.id;
      o.textContent = `${p.name} (${p.id})`;
      sel.appendChild(o);
    }
    const addOpt = document.createElement("option");
    addOpt.value = "__new__";
    addOpt.textContent = "+ 新增自定义 Provider…";
    sel.appendChild(addOpt);

    sel.value = $("#provider-select").value || state.providers[0]?.id;
    fillModalForProvider(sel.value);
    $("#cfg-status-msg").textContent = "";
    $("#settings-modal").hidden = false;
  }

  function fillModalForProvider(pid) {
    const p = state.providers.find((x) => x.id === pid) || {
      id: "custom-" + Math.random().toString(36).slice(2, 6),
      name: "新建自定义服务",
      protocol: "chat_completions",
      base_url: "",
      default_model: "",
      has_key: false,
    };
    $("#cfg-provider-name").value = p.name;
    $("#cfg-provider-protocol").value = p.protocol;
    $("#cfg-provider-url").value = p.base_url;
    $("#cfg-provider-model").value = p.default_model;
    $("#cfg-provider-key").value = "";
    $("#cfg-key-status").textContent = p.has_key ? "✓ 已加密存储" : "未设密钥";
    $("#cfg-key-status").className = `pill-tag ${p.has_key ? "ok" : "warn"}`;
  }

  /* Event Bindings */
  function bindEvents() {
    window.addEventListener("mousemove", (ev) => {
      state.lastMouse = { x: ev.clientX, y: ev.clientY };
    });

    // Global Hotkeys: Ctrl+K Command Palette, Ctrl+N New Session, Hold Alt+Q Astral Radial Wheel
    window.addEventListener("keydown", (ev) => {
      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "k") {
        ev.preventDefault();
        if ($("#cmd-modal").hidden) openCommandPalette();
        else $("#cmd-modal").hidden = true;
        return;
      }
      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "n") {
        ev.preventDefault();
        $("#btn-new-session").click();
        return;
      }
      if (ev.altKey && ev.code === "KeyQ" && !state.altQHeld) {
        ev.preventDefault();
        state.altQHeld = true;
        radialWheel.open(state.lastMouse.x, state.lastMouse.y);
        return;
      }
      if (ev.key === "Escape") {
        $("#cmd-modal").hidden = true;
        $("#settings-modal").hidden = true;
      }
    });

    window.addEventListener("keyup", (ev) => {
      if (state.altQHeld && (ev.code === "KeyQ" || ev.key === "Alt")) {
        state.altQHeld = false;
        radialWheel.confirmAndClose();
      }
    });

    $("#btn-open-radial").addEventListener("click", (ev) => {
      const r = ev.currentTarget.getBoundingClientRect();
      radialWheel.open(r.left - 80, r.bottom + 140);
    });

    $("#vision-canvas").addEventListener("mousedown", (ev) => {
      if (ev.button === 1) {
        ev.preventDefault();
        radialWheel.open(ev.clientX, ev.clientY);
      }
    });

    $("#btn-cmd-palette").addEventListener("click", openCommandPalette);
    $("#cmd-modal").addEventListener("click", (ev) => {
      if (ev.target === $("#cmd-modal")) $("#cmd-modal").hidden = true;
    });
    $("#cmd-search-input").addEventListener("input", (ev) => renderCmdList(ev.target.value));
    $("#cmd-search-input").addEventListener("keydown", (ev) => {
      const arr = state.cmdFiltered || [];
      if (ev.key === "ArrowDown") {
        ev.preventDefault();
        state.cmdIndex = Math.min(arr.length - 1, state.cmdIndex + 1);
        renderCmdList(ev.target.value);
      } else if (ev.key === "ArrowUp") {
        ev.preventDefault();
        state.cmdIndex = Math.max(0, state.cmdIndex - 1);
        renderCmdList(ev.target.value);
      } else if (ev.key === "Enter" && arr[state.cmdIndex]) {
        ev.preventDefault();
        $("#cmd-modal").hidden = true;
        arr[state.cmdIndex].run();
      }
    });

    $("#btn-theme-pack").addEventListener("click", cycleThemePack);
    $("#sb-pack").addEventListener("click", cycleThemePack);
    $$("#theme-pack-grid .seg-pill").forEach((b) => {
      b.addEventListener("click", () => {
        state.themePack = b.getAttribute("data-set-pack");
        applyThemeAndAmbient(true);
      });
    });
    $("#chk-ambient-adaptive").addEventListener("change", (ev) => {
      state.ambientAdaptive = ev.target.checked;
      applyThemeAndAmbient(true);
    });

    $("#workspace-select").addEventListener("change", () => switchWorkspaceTo($("#workspace-select").value));
    $("#btn-refresh-ws").addEventListener("click", async () => {
      state.workspaces = await api("/api/workspaces/discover");
      renderWorkspaces();
      renderFleetTable();
      toast(`已刷新 ${state.workspaces.length} 个工作区`);
    });

    $("#btn-new-session").addEventListener("click", async () => {
      const created = await api("/api/sessions/create", {
        method: "POST",
        body: JSON.stringify({
          workspace_dir: currentWorkspacePath(),
          provider_id: $("#provider-select").value,
          model: $("#model-input").value,
          effort: $("#effort-select").value,
          creator_mode: $("#chk-creator-mode").checked,
        }),
      });
      state.sessions = await api("/api/sessions");
      await activateSession(created.id, created);
    });

    $("#chk-creator-mode").addEventListener("change", async () => {
      if (!state.activeSession) return;
      state.activeSession = await api(`/api/sessions/${state.activeSession.id}/update`, {
        method: "POST",
        body: JSON.stringify({ creator_mode: $("#chk-creator-mode").checked }),
      });
      state.sessions = await api("/api/sessions");
      renderSessionsList();
    });

    const syncModelPrefs = async () => {
      renderSessionsList();
      if (!state.activeSession) return;
      state.activeSession = await api(`/api/sessions/${state.activeSession.id}/update`, {
        method: "POST",
        body: JSON.stringify({
          provider_id: $("#provider-select").value,
          model: $("#model-input").value,
          effort: $("#effort-select").value,
        }),
      });
      state.sessions = await api("/api/sessions");
      renderSessionsList();
    };

    $("#provider-select").addEventListener("change", async () => {
      const p = state.providers.find((x) => x.id === $("#provider-select").value);
      if (p && p.default_model) $("#model-input").value = p.default_model;
      await syncModelPrefs();
      probeActiveProvider();
    });
    $("#model-input").addEventListener("change", syncModelPrefs);
    $("#effort-select").addEventListener("change", syncModelPrefs);

    // Center view coaxial tabs & cockpit controls
    $$("#center-view-tabs .spring-tab").forEach((b) => {
      b.addEventListener("click", () => switchCenterView(b.getAttribute("data-view")));
    });

    $("#btn-toggle-cockpit").addEventListener("click", () => {
      state.cockpitExpanded = !state.cockpitExpanded;
      syncCockpitVisibility();
    });

    $$("#task-filter-pills .seg-pill").forEach((b) => {
      b.addEventListener("click", () => {
        state.taskFilter = b.getAttribute("data-kind");
        renderCockpitTasks();
      });
    });

    $("#act-bento-doctor").addEventListener("click", () => {
      switchDockTab("tab-gate");
      runGateDoctor();
    });
    $("#act-bento-smoke").addEventListener("click", () => {
      switchDockTab("tab-gate");
      runGateSmoke();
    });
    $("#act-bento-zncc").addEventListener("click", () => {
      switchDockTab("tab-vision");
      runZnccMatchTest(null);
    });
    $("#act-bento-code").addEventListener("click", () => switchCenterView("view-code"));

    // Code & Diff View controls
    $$("#code-submode-pills .seg-pill").forEach((b) => {
      b.addEventListener("click", () => {
        state.codeSubmode = b.getAttribute("data-submode");
        $$("#code-submode-pills .seg-pill").forEach((x) => x.classList.toggle("active", x === b));
        renderCodeOrDiffView();
      });
    });
    $("#code-file-select").addEventListener("change", () => renderCodeOrDiffView());
    $("#btn-refresh-code").addEventListener("click", () => renderCodeOrDiffView());
    $("#btn-ask-agent-file").addEventListener("click", () => {
      const f = $("#code-file-select").value;
      if (!f) return;
      switchCenterView("view-chat");
      const inp = $("#chat-input");
      inp.value = `请阅读并审查 \`${f}\` 的任务实现、模板/语言键引用与 ok-script 3.x 兼容性，指出潜在问题。`;
      inp.focus();
    });

    // Fleet matrix controls
    $$("#fleet-filter-pills .seg-pill").forEach((b) => {
      b.addEventListener("click", () => {
        state.fleetFilter = b.getAttribute("data-fkind");
        $$("#fleet-filter-pills .seg-pill").forEach((x) => x.classList.toggle("active", x === b));
        renderFleetTable();
      });
    });
    $("#btn-batch-doctor").addEventListener("click", runBatchFleetDoctor);

    // Composer & Slash chips
    $$(".slash-chip").forEach((b) => {
      b.addEventListener("click", () => {
        if (b.hasAttribute("data-cmd")) sendChatMessage(b.getAttribute("data-cmd"));
        else if (b.hasAttribute("data-prompt")) sendChatMessage(b.getAttribute("data-prompt"));
      });
    });

    $("#btn-send").addEventListener("click", () => sendChatMessage());
    $("#btn-stop").addEventListener("click", async () => {
      if (state.activeSession) {
        await api(`/api/sessions/${state.activeSession.id}/stop`, { method: "POST", body: "{}" });
      }
    });
    $("#chat-input").addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" && !ev.shiftKey) {
        ev.preventDefault();
        sendChatMessage();
      }
    });

    // Clipboard & file screenshot paste/upload
    window.addEventListener("paste", async (ev) => {
      const items = ev.clipboardData?.items || [];
      for (const item of items) {
        if (item.type.startsWith("image/")) {
          const blob = item.getAsFile();
          const reader = new FileReader();
          reader.onload = async () => {
            const uploaded = await api("/api/workspace/upload-shot", {
              method: "POST",
              body: JSON.stringify({ project: currentWorkspacePath(), data_url: reader.result }),
            });
            if (uploaded.ok) {
              switchDockTab("tab-vision");
              await refreshScreenshotsList(uploaded.rel_path);
              toast(`已载入粘贴截图 (${uploaded.width}×${uploaded.height})`);
            }
          };
          reader.readAsDataURL(blob);
          break;
        }
      }
    });

    $("#file-shot-input").addEventListener("change", (ev) => {
      const file = ev.target.files?.[0];
      if (!file) return;
      const reader = new FileReader();
      reader.onload = async () => {
        const uploaded = await api("/api/workspace/upload-shot", {
          method: "POST",
          body: JSON.stringify({ project: currentWorkspacePath(), data_url: reader.result }),
        });
        if (uploaded.ok) {
          await refreshScreenshotsList(uploaded.rel_path);
          toast(`已导入截图 ${uploaded.rel_path}`);
        }
      };
      reader.readAsDataURL(file);
    });

    // Right Dock Tabs
    $$("#dock-tabs .spring-tab").forEach((btn) => {
      btn.addEventListener("click", () => switchDockTab(btn.getAttribute("data-tab")));
    });

    // Vision Lab controls
    $("#shot-select").addEventListener("change", () => loadVisionImage($("#shot-select").value, false));
    $("#chk-show-coco").addEventListener("change", (ev) => {
      state.visionCtrl.showCoco = ev.target.checked;
      state.visionCtrl.render();
    });
    $("#btn-zoom-reset").addEventListener("click", () => state.visionCtrl.resetView());
    $("#btn-carousel-toggle").addEventListener("click", toggleCarousel);
    $("#btn-uid-mask").addEventListener("click", async () => {
      if (!state.visionImageRel) return;
      const res = await api("/api/vision/privacy-mask", {
        method: "POST",
        body: JSON.stringify({ project: currentWorkspacePath(), image_rel: state.visionImageRel }),
      });
      if (res.ok) {
        await refreshScreenshotsList(res.rel_path);
        toast(`已生成 UID 脱敏截图: ${res.rel_path}`);
      } else {
        toast(res.error || "脱敏失败");
      }
    });
    $("#btn-mcp-shot").addEventListener("click", async () => {
      const res = await api("/api/ok-mcp/call", {
        method: "POST",
        body: JSON.stringify({ project: currentWorkspacePath(), tool_name: "screenshot", arguments: {} }),
      });
      toast(res.ok ? "已从 ok mcp 捕获最新帧" : res.error || "MCP 未连接，请先在『热重载』启动运行时");
      if (res.ok) await refreshScreenshotsList();
    });

    $("#btn-copy-norm").addEventListener("click", () => {
      navigator.clipboard?.writeText($("#norm-coords-text").textContent);
      toast("已复制归一化坐标");
    });
    $("#btn-copy-click").addEventListener("click", () => {
      const b = state.visionCtrl.box;
      const cx = ((b.x + b.toX) / 2).toFixed(4);
      const cy = ((b.y + b.toY) / 2).toFixed(4);
      const code = `self.click_relative(${cx}, ${cy})`;
      navigator.clipboard?.writeText(code);
      toast(`已复制 ${code}`);
    });
    $("#btn-copy-box").addEventListener("click", () => {
      const b = state.visionCtrl.box;
      const code = `self.box_of_screen(${b.x.toFixed(4)}, ${b.y.toFixed(4)}, to_x=${b.toX.toFixed(4)}, to_y=${b.toY.toFixed(4)})`;
      navigator.clipboard?.writeText(code);
      toast("已复制 box_of_screen 表达式");
    });
    $("#btn-copy-hsv").addEventListener("click", () => {
      const s = state.lastSampledCursor;
      if (!s) return;
      const txt = `RGB(${s.rgb.join(", ")}) / HSV(${s.hsv[0]}, ${s.hsv[1]}, ${s.hsv[2]}) / ${s.hex}`;
      navigator.clipboard?.writeText(txt);
      toast(`已复制准星色值 ${s.hex}`);
    });
    $("#btn-send-box-agent").addEventListener("click", () => {
      const b = state.visionCtrl.box;
      const [px, py, pw, ph] = state.visionCtrl.getPixelBbox();
      switchCenterView("view-chat");
      const inp = $("#chat-input");
      inp.value +=
        (inp.value ? "\n" : "") +
        `截图 \`${state.visionImageRel}\` 选区：归一化 (${b.x.toFixed(4)}, ${b.y.toFixed(4)}, ${b.toX.toFixed(4)}, ${b.toY.toFixed(4)})，像素 bbox=[${px}, ${py}, ${pw}, ${ph}]。请基于此锚点编写识别或点击逻辑。`;
      inp.focus();
    });

    $("#btn-run-zncc").addEventListener("click", () => runZnccMatchTest(null));

    $("#btn-export-split").addEventListener("click", async () => {
      const name = $("#split-feature-name").value.trim();
      if (!name || !state.visionImageRel) {
        $("#split-export-status").textContent = "请先选择截图并填写合法 Python 特征标识符";
        return;
      }
      const res = await api("/api/vision/export-split", {
        method: "POST",
        body: JSON.stringify({
          project: currentWorkspacePath(),
          image_rel: state.visionImageRel,
          feature_name: name,
          bbox: state.visionCtrl.getPixelBbox(),
          target_rel_folder: $("#split-target-dir").value,
          sync_enum: $("#chk-sync-enum").checked,
        }),
      });
      if (res.ok) {
        const enumNote = res.enum_sync?.ok ? ` · 已同步 ${res.enum_sync.enum_rel}` : "";
        $("#split-export-status").textContent = `✓ 已发布 ${res.output_rel} (${res.expr})${enumNote}`;
        toast(`已导出 Split 模板 ${res.expr}`);
        loadVisionImage(state.visionImageRel, true);
        refreshAssetsGallery();
      } else {
        $("#split-export-status").textContent = res.error || "导出失败";
      }
    });

    // Hot-Reload tab controls
    $("#btn-mcp-start").addEventListener("click", async () => {
      $("#probe-output").textContent = "正在拉起无界面 python -m ok mcp…";
      pushBusy(1);
      try {
        const res = await api("/api/ok-mcp/start", {
          method: "POST",
          body: JSON.stringify({ project: currentWorkspacePath() }),
        });
        $("#probe-output").textContent = JSON.stringify(res, null, 2);
        await refreshOkMcpStatus();
      } finally {
        pushBusy(-1);
      }
    });
    $("#btn-mcp-stop").addEventListener("click", async () => {
      const res = await api("/api/ok-mcp/stop", {
        method: "POST",
        body: JSON.stringify({ project: currentWorkspacePath() }),
      });
      $("#probe-output").textContent = JSON.stringify(res, null, 2);
      setTimeout(refreshOkMcpStatus, 450);
    });
    $("#btn-mcp-list-tasks").addEventListener("click", loadMcpRegisteredTasks);
    $("#btn-reload-tasks").addEventListener("click", triggerHotReload);
    $("#btn-run-probe").addEventListener("click", async () => {
      pushBusy(1);
      try {
        const res = await api("/api/ok-mcp/call", {
          method: "POST",
          body: JSON.stringify({
            project: currentWorkspacePath(),
            tool_name: "run_code",
            arguments: { source: $("#probe-code-input").value },
          }),
        });
        $("#probe-output").textContent = JSON.stringify(res, null, 2);
      } finally {
        pushBusy(-1);
      }
    });
    $("#btn-send-error-to-agent").addEventListener("click", () => {
      const out = $("#probe-output").textContent;
      sendChatMessage(`实机 ok mcp 探测返回如下回执，请结合最新错误截图与任务源码定位根因并原地修复后热重载验证：\n\`\`\`json\n${out.slice(0, 2000)}\n\`\`\``);
    });

    // Assets subtabs
    $("#btn-subtab-tpl").addEventListener("click", () => {
      state.assetSubtab = "tpl";
      $("#btn-subtab-tpl").classList.add("active");
      $("#btn-subtab-lang").classList.remove("active");
      refreshAssetsGallery();
    });
    $("#btn-subtab-lang").addEventListener("click", () => {
      state.assetSubtab = "lang";
      $("#btn-subtab-lang").classList.add("active");
      $("#btn-subtab-tpl").classList.remove("active");
      refreshAssetsGallery();
    });
    $("#asset-search-input").addEventListener("input", () => refreshAssetsGallery());

    // Quality Gate buttons
    $("#btn-run-doctor").addEventListener("click", runGateDoctor);
    $("#btn-run-migration").addEventListener("click", async () => {
      pushBusy(1);
      try {
        const res = await api("/api/gate/migration", {
          method: "POST",
          body: JSON.stringify({ project: currentWorkspacePath(), git_ref: "HEAD" }),
        });
        $("#gate-results").innerHTML = `<div class="studio-card reveal-card">
          <div class="card-head-row">
            <strong>持久化配置键删改守卫 (vs HEAD)</strong>
            <span class="pill-tag ${res.ok ? "ok" : "err"}">${res.ok ? "CLEAN" : "MISSING MIGRATION"}</span>
          </div>
          <pre class="console-pre">${escapeHtml(JSON.stringify(res, null, 2))}</pre>
        </div>`;
      } finally {
        pushBusy(-1);
      }
    });
    $("#btn-run-smoke").addEventListener("click", runGateSmoke);
    $("#btn-run-tests").addEventListener("click", async () => {
      const box = $("#gate-results");
      pushBusy(1);
      box.innerHTML = `<div class="empty-state compact">正在运行仓库 unittest…</div>`;
      try {
        const res = await api("/api/gate/test", { method: "POST", body: JSON.stringify({ project: currentWorkspacePath() }) });
        box.innerHTML = `<div class="studio-card reveal-card">
          <div class="card-head-row">
            <strong>单元测试执行回执</strong>
            <span class="pill-tag ${res.ok ? "ok" : "err"}">${res.ok ? "PASSED" : "FAILED"} · ${res.duration_sec}s</span>
          </div>
          <pre class="console-pre">${escapeHtml(res.output_tail || JSON.stringify(res, null, 2))}</pre>
        </div>`;
      } finally {
        pushBusy(-1);
      }
    });

    // Plugin Workshop
    $("#btn-toggle-plugin-editor").addEventListener("click", () => {
      $("#plugin-editor-drawer").hidden = !$("#plugin-editor-drawer").hidden;
    });
    $("#btn-cancel-plugin").addEventListener("click", () => {
      $("#plugin-editor-drawer").hidden = true;
    });
    $("#btn-save-plugin").addEventListener("click", async () => {
      const slug = $("#new-plugin-slug").value.trim() || "custom_task_counter";
      const name = $("#new-plugin-name").value.trim() || "任务文件统计器";
      const code = $("#new-plugin-code").value;
      const res = await api("/api/plugins/create", {
        method: "POST",
        body: JSON.stringify({ slug, name, description: "Creator Mode 热挂载自定义插件", code }),
      });
      if (res.ok) {
        state.plugins = res.plugins || [];
        state.uiSlots = res.ui_slots || [];
        $("#plugin-editor-drawer").hidden = true;
        renderPluginsPane();
        toast(`已热挂载插件 ${name}`);
      } else {
        toast(res.error || "插件编译挂载失败");
      }
    });

    // Settings Modal
    $("#btn-settings").addEventListener("click", openSettingsModal);
    $("#settings-modal").addEventListener("click", (ev) => {
      if (ev.target === $("#settings-modal")) $("#settings-modal").hidden = true;
    });
    $("#cfg-provider-id").addEventListener("change", () => {
      const v = $("#cfg-provider-id").value;
      fillModalForProvider(v === "__new__" ? "" : v);
    });
    $("#btn-close-settings").addEventListener("click", () => {
      $("#settings-modal").hidden = true;
    });
    $("#btn-save-provider").addEventListener("click", async () => {
      const rawId = $("#cfg-provider-id").value;
      const res = await api("/api/providers/save", {
        method: "POST",
        body: JSON.stringify({
          id: rawId === "__new__" ? "" : rawId,
          name: $("#cfg-provider-name").value,
          protocol: $("#cfg-provider-protocol").value,
          base_url: $("#cfg-provider-url").value,
          default_model: $("#cfg-provider-model").value,
          api_key: $("#cfg-provider-key").value,
        }),
      });
      if (res.ok) {
        state.providers = res.providers;
        renderProvidersBar();
        $("#cfg-status-msg").textContent = `✓ 已通过 Windows DPAPI 加密保存 ${res.provider.name}`;
      } else {
        $("#cfg-status-msg").textContent = res.error || "保存失败";
      }
    });
    $("#btn-test-provider").addEventListener("click", async () => {
      const pid = $("#cfg-provider-id").value;
      if (pid === "__new__") {
        $("#cfg-status-msg").textContent = "请先保存后再探测连接";
        return;
      }
      $("#cfg-status-msg").textContent = "正在探测 /models…";
      const info = await api(`/api/providers/models?provider_id=${encodeURIComponent(pid)}`);
      $("#cfg-status-msg").textContent =
        info.reachable && !info.http_status
          ? `✓ 在线可用 (${(info.models || []).length} 个模型): ${(info.models || []).slice(0, 5).join(", ")}`
          : `未在线或密钥无效: ${info.error || "离线"}`;
    });
  }

  bindEvents();
  bootstrap();
})();
