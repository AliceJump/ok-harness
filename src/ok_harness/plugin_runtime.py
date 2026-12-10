"""Cordis-inspired reversible plugin runtime ('Everything is a Plugin') + Creator Mode hot-loader."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from ok_harness.discovery import discover_workspace
from ok_harness.doctor import check_config_migrations_against_git, run_doctor
from ok_harness.dpapi_store import default_data_dir
from ok_harness.inspector import inspect_workspace_overview
from ok_harness.mcp_bridge import discover_live_mcp_records, proxy_call_live_mcp
from ok_harness.sandbox import list_all_skills, run_safe_tests, run_sandbox_smoke
from ok_harness.vision_lab import match_template_zncc, sync_feature_list_enum
from ok_harness.workspace_assets import (
    export_split_template,
    index_lang_and_ocr,
    index_templates,
    list_project_screenshots,
    safe_resolve_in_repo,
    start_project_mcp_runtime,
    stop_project_mcp_runtime,
)

ToolHandler = Callable[[dict[str, Any], str], Any]


@dataclass
class RegisteredTool:
    name: str
    description: str
    parameters: dict[str, Any]
    plugin_id: str
    handler: ToolHandler


@dataclass
class RegisteredUiSlot:
    slot_id: str
    plugin_id: str
    title: str
    description: str
    badge: str = "Plugin"
    actions: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class PluginRecord:
    plugin_id: str
    name: str
    description: str
    builtin: bool
    enabled: bool = True
    source_path: str | None = None
    error: str | None = None
    apply_fn: Callable[[PluginContext], None] | None = None
    disposers: list[Callable[[], None]] = field(default_factory=list)


class PluginContext:
    """Context passed to `apply(ctx)` with reversible effect tracking (unwinds cleanly on unload)."""

    def __init__(self, host: PluginHost, record: PluginRecord) -> None:
        self._host = host
        self._record = record

    @property
    def plugin_id(self) -> str:
        return self._record.plugin_id

    def effect(self, setup_fn: Callable[[], Callable[[], None] | None]) -> None:
        teardown = setup_fn()
        if callable(teardown):
            self._record.disposers.append(teardown)

    def register_tool(
        self,
        name: str,
        description: str,
        parameters: dict[str, Any],
        handler: ToolHandler,
    ) -> None:
        def _mount() -> Callable[[], None]:
            self._host._tools[name] = RegisteredTool(
                name=name,
                description=description,
                parameters=parameters,
                plugin_id=self.plugin_id,
                handler=handler,
            )
            return lambda: self._host._tools.pop(name, None)

        self.effect(_mount)

    def register_prompt(self, section_id: str, content: str) -> None:
        key = f"{self.plugin_id}:{section_id}"

        def _mount() -> Callable[[], None]:
            self._host._prompts[key] = content
            return lambda: self._host._prompts.pop(key, None)

        self.effect(_mount)

    def register_ui_slot(
        self,
        slot_id: str,
        title: str,
        description: str,
        *,
        badge: str = "Plugin",
        actions: list[dict[str, Any]] | None = None,
    ) -> None:
        key = f"{self.plugin_id}:{slot_id}"

        def _mount() -> Callable[[], None]:
            self._host._ui_slots[key] = RegisteredUiSlot(
                slot_id=key,
                plugin_id=self.plugin_id,
                title=title,
                description=description,
                badge=badge,
                actions=actions or [],
            )
            return lambda: self._host._ui_slots.pop(key, None)

        self.effect(_mount)


class PluginHost:
    """Manages built-in and Creator-Mode plugins with reversible spatial/temporal composability."""

    def __init__(self, data_dir: Path | None = None, default_workspace: str | None = None) -> None:
        self.data_dir = data_dir or default_data_dir()
        self.user_plugins_dir = self.data_dir / "plugins"
        self.user_plugins_dir.mkdir(parents=True, exist_ok=True)
        self.state_file = self.data_dir / "plugins_state.json"
        self.default_workspace = default_workspace or str(Path.cwd())
        self._lock = threading.RLock()
        self._records: dict[str, PluginRecord] = {}
        self._tools: dict[str, RegisteredTool] = {}
        self._prompts: dict[str, str] = {}
        self._ui_slots: dict[str, RegisteredUiSlot] = {}
        self._disabled_ids: set[str] = self._load_disabled_ids()
        self._register_builtins()
        self.discover_user_plugins()

    def _load_disabled_ids(self) -> set[str]:
        if not self.state_file.is_file():
            return set()
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
            return set(data.get("disabled", []))
        except Exception:
            return set()

    def _save_disabled_ids(self) -> None:
        self.state_file.write_text(
            json.dumps({"disabled": sorted(self._disabled_ids)}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def mount_plugin(self, record: PluginRecord) -> None:
        with self._lock:
            if record.plugin_id in self._records:
                self._unmount_locked(record.plugin_id)
            record.enabled = record.plugin_id not in self._disabled_ids
            self._records[record.plugin_id] = record
            if record.enabled and record.apply_fn is not None:
                self._activate_locked(record)

    def _activate_locked(self, record: PluginRecord) -> None:
        record.error = None
        ctx = PluginContext(self, record)
        try:
            assert record.apply_fn is not None
            record.apply_fn(ctx)
        except Exception as exc:
            record.error = f"{type(exc).__name__}: {exc}"
            self._unwind_locked(record)

    def _unwind_locked(self, record: PluginRecord) -> None:
        while record.disposers:
            dispose = record.disposers.pop()
            try:
                dispose()
            except Exception:
                pass

    def _unmount_locked(self, plugin_id: str) -> None:
        rec = self._records.get(plugin_id)
        if rec:
            self._unwind_locked(rec)

    def set_plugin_enabled(self, plugin_id: str, enabled: bool) -> dict[str, Any]:
        with self._lock:
            rec = self._records.get(plugin_id)
            if not rec:
                raise KeyError(f"未知插件: {plugin_id}")
            if enabled:
                self._disabled_ids.discard(plugin_id)
                if not rec.enabled:
                    rec.enabled = True
                    if rec.apply_fn:
                        self._activate_locked(rec)
            else:
                self._disabled_ids.add(plugin_id)
                if rec.enabled:
                    rec.enabled = False
                    self._unwind_locked(rec)
            self._save_disabled_ids()
            return self.describe_plugin(plugin_id)

    def reload_plugin(self, plugin_id: str) -> dict[str, Any]:
        with self._lock:
            rec = self._records.get(plugin_id)
            if not rec:
                raise KeyError(f"未知插件: {plugin_id}")
            self._unwind_locked(rec)
            if not rec.builtin and rec.source_path:
                self._load_user_plugin_file(Path(rec.source_path).parent)
            elif rec.enabled and rec.apply_fn:
                self._activate_locked(rec)
            return self.describe_plugin(plugin_id)

    def discover_user_plugins(self) -> None:
        with self._lock:
            for sub in sorted(self.user_plugins_dir.iterdir()):
                if sub.is_dir() and (sub / "plugin.py").is_file():
                    self._load_user_plugin_file(sub)

    def _load_user_plugin_file(self, plugin_folder: Path) -> PluginRecord:
        manifest_path = plugin_folder / "manifest.json"
        py_path = plugin_folder / "plugin.py"
        meta: dict[str, Any] = {}
        if manifest_path.is_file():
            try:
                meta = json.loads(manifest_path.read_text(encoding="utf-8"))
            except Exception:
                meta = {}
        pid = f"user.{plugin_folder.name}"
        name = str(meta.get("name") or plugin_folder.name)
        desc = str(meta.get("description") or "Creator Mode 自定义插件")

        rec = PluginRecord(
            plugin_id=pid,
            name=name,
            description=desc,
            builtin=False,
            source_path=str(py_path),
        )
        try:
            spec = importlib.util.spec_from_file_location(f"ok_harness_user_plugin_{plugin_folder.name}_{int(time.time()*1000)}", py_path)
            if spec is None or spec.loader is None:
                raise RuntimeError("无法为 plugin.py 创建模块加载器")
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            apply_fn = getattr(mod, "apply", None)
            if not callable(apply_fn):
                raise RuntimeError("`plugin.py` 必须定义 `def apply(ctx): ...` 入口函数")
            rec.name = str(getattr(mod, "PLUGIN_NAME", name))
            rec.description = str(getattr(mod, "PLUGIN_DESCRIPTION", desc))
            rec.apply_fn = apply_fn
        except Exception as exc:
            rec.error = f"{type(exc).__name__}: {exc}"

        self.mount_plugin(rec)
        return rec

    def create_or_update_user_plugin(
        self,
        *,
        slug: str,
        name: str,
        description: str,
        code: str,
    ) -> dict[str, Any]:
        import re

        clean_slug = re.sub(r"[^a-zA-Z0-9_-]", "_", slug.strip()).strip("_").lower()
        if not clean_slug:
            raise ValueError("插件标识 slug 不能为空")
        compile(code, f"<plugin:{clean_slug}>", "exec")
        folder = self.user_plugins_dir / clean_slug
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "manifest.json").write_text(
            json.dumps({"slug": clean_slug, "name": name, "description": description}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        (folder / "plugin.py").write_text(code, encoding="utf-8")
        with self._lock:
            pid = f"user.{clean_slug}"
            self._disabled_ids.discard(pid)
            self._save_disabled_ids()
            self._load_user_plugin_file(folder)
            return self.describe_plugin(pid)

    def describe_plugin(self, plugin_id: str) -> dict[str, Any]:
        with self._lock:
            rec = self._records[plugin_id]
            tools = sorted(t.name for t in self._tools.values() if t.plugin_id == plugin_id)
            slots = [asdict(s) for s in self._ui_slots.values() if s.plugin_id == plugin_id]
            return {
                "id": rec.plugin_id,
                "name": rec.name,
                "description": rec.description,
                "builtin": rec.builtin,
                "enabled": rec.enabled,
                "source_path": rec.source_path,
                "error": rec.error,
                "tools": tools,
                "ui_slots": slots,
            }

    def list_plugins(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self.describe_plugin(pid) for pid in self._records]

    def list_ui_slots(self) -> list[dict[str, Any]]:
        with self._lock:
            return [asdict(s) for s in self._ui_slots.values()]

    def get_tools_schema(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.parameters,
                }
                for t in self._tools.values()
            ]

    def get_prompt_sections(self) -> list[str]:
        with self._lock:
            return list(self._prompts.values())

    def call_tool(self, name: str, arguments: dict[str, Any], workspace_dir: str) -> Any:
        with self._lock:
            tool = self._tools.get(name)
        if tool is None:
            raise KeyError(f"工具未注册或所属插件已停用: {name}")
        return tool.handler(arguments or {}, workspace_dir)

    def _register_builtins(self) -> None:
        self.mount_plugin(
            PluginRecord(
                plugin_id="core.workspace_fs",
                name="工作区文件与 AST 注册表引擎",
                description="受限于当前选定 ok-script 仓库的安全文件读写、原子精确替换补丁、任务 AST 结构树与 Git 状态核验。",
                builtin=True,
                apply_fn=self._apply_fs_plugin,
            )
        )
        self.mount_plugin(
            PluginRecord(
                plugin_id="ok.doctor_smoke",
                name="多仓体检 · 迁移守卫 · 离屏沙箱",
                description="提供 16 仓画像、3.x 升级静态体检、持久化配置键迁移守卫、零污染离屏 Qt Smoke 与安全单测执行。",
                builtin=True,
                apply_fn=self._apply_doctor_plugin,
            )
        )
        self.mount_plugin(
            PluginRecord(
                plugin_id="ok.hot_reload_loop",
                name="实机 MCP 热重载与试跑闭环",
                description="自动启动或连接目标项目的 ok-script LocalMcpServer，支持改码后一键 reload_tasks、run_code 探测及错误截图采集。",
                builtin=True,
                apply_fn=self._apply_hot_reload_plugin,
            )
        )
        self.mount_plugin(
            PluginRecord(
                plugin_id="ok.vision_ruler",
                name="像素级视觉实验室与 ZNCC 对拍引擎",
                description="列出或截取游戏画面、执行 ZNCC 模板匹配置信度对拍回放、登记 COCO 导出 Split 模板并原子同步 FeatureList.py。",
                builtin=True,
                apply_fn=self._apply_vision_plugin,
            )
        )
        self.mount_plugin(
            PluginRecord(
                plugin_id="ok.lang_templates",
                name="self.lang 多语言与模板速查索引",
                description="检索项目 assets/lang/*.json 六语键值、ocr.po 正则与 COCO/Split 模板名称及坐标锚点，杜绝编造 API 与资源名。",
                builtin=True,
                apply_fn=self._apply_lang_tpl_plugin,
            )
        )
        self.mount_plugin(
            PluginRecord(
                plugin_id="dsh.creator_mode",
                name="Creator Mode 动态插件工坊",
                description="仿 DeepSeek Harness Creator Mode：在对话中编写新的 Python 插件，热挂载新工具、系统提示词与右侧交互卡片，卸载即无痕回滚。",
                builtin=True,
                apply_fn=self._apply_creator_plugin,
            )
        )

    def _apply_fs_plugin(self, ctx: PluginContext) -> None:
        ctx.register_prompt(
            "fs_rules",
            "修改代码前先用 `ok_inspect_task_registry`、`fs_read_file` 或 `fs_search_text` 阅读上下文；局部修改优先使用 `fs_patch_file`（精确唯一匹配替换，原子写盘）。禁止改动或污染用户运行配置目录 `configs/*.json`。",
        )

        def _list_dir(args: dict[str, Any], ws: str) -> Any:
            target = safe_resolve_in_repo(Path(ws), str(args.get("rel_path") or "."))
            entries = [
                {"name": p.name, "type": "dir" if p.is_dir() else "file", "size": p.stat().st_size if p.is_file() else 0}
                for p in sorted(target.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
                if p.name not in ("__pycache__", ".ruff_cache", "node_modules")
            ]
            return {"dir": str(target), "entries": entries[:200]}

        def _read_file(args: dict[str, Any], ws: str) -> Any:
            target = safe_resolve_in_repo(Path(ws), str(args["rel_path"]))
            lines = target.read_text(encoding="utf-8-sig", errors="replace").splitlines()
            start = max(1, int(args.get("start_line") or 1))
            end = min(len(lines), int(args.get("end_line") or min(len(lines), start + 249)))
            numbered = "\n".join(f"{i}: {lines[i - 1]}" for i in range(start, end + 1))
            return {"rel_path": args["rel_path"], "total_lines": len(lines), "range": [start, end], "content": numbered}

        def _write_file(args: dict[str, Any], ws: str) -> Any:
            rel = str(args["rel_path"]).replace("\\", "/")
            if rel.startswith("configs/"):
                raise PermissionError("安全红线：禁止直接覆写业务仓库的 `configs/` 用户运行数据目录。")
            target = safe_resolve_in_repo(Path(ws), rel)
            target.parent.mkdir(parents=True, exist_ok=True)
            content = str(args["content"])
            tmp = target.with_suffix(target.suffix + ".tmp")
            tmp.write_text(content, encoding="utf-8")
            tmp.replace(target)
            return {"ok": True, "rel_path": rel, "bytes": len(content.encode("utf-8"))}

        def _patch_file(args: dict[str, Any], ws: str) -> Any:
            rel = str(args["rel_path"]).replace("\\", "/")
            if rel.startswith("configs/"):
                raise PermissionError("安全红线：禁止直接修改 `configs/` 用户运行数据。")
            target = safe_resolve_in_repo(Path(ws), rel)
            raw = target.read_text(encoding="utf-8")
            old_str = str(args["old_text"])
            new_str = str(args["new_text"])
            expected_count = int(args.get("count") or 1)
            found = raw.count(old_str)
            if found != expected_count:
                raise ValueError(f"`old_text` 在 `{rel}` 中出现 {found} 次（期望恰好 {expected_count} 次），已拒绝写入以防误改。")
            updated = raw.replace(old_str, new_str, expected_count)
            tmp = target.with_suffix(target.suffix + ".tmp")
            tmp.write_text(updated, encoding="utf-8")
            tmp.replace(target)
            return {"ok": True, "rel_path": rel, "replacements": expected_count}

        def _search_text(args: dict[str, Any], ws: str) -> Any:
            repo = Path(ws).resolve()
            needle = str(args["query"])
            sub_rel = str(args.get("rel_dir") or "src")
            root = safe_resolve_in_repo(repo, sub_rel) if (repo / sub_rel).exists() else repo
            hits: list[dict[str, Any]] = []
            for p in root.rglob("*.py"):
                if ".venv" in p.parts or "__pycache__" in p.parts:
                    continue
                try:
                    for idx, line in enumerate(p.read_text(encoding="utf-8-sig", errors="replace").splitlines(), 1):
                        if needle.lower() in line.lower():
                            hits.append({"file": str(p.relative_to(repo)).replace("\\", "/"), "line": idx, "text": line.strip()[:200]})
                            if len(hits) >= 80:
                                return {"query": needle, "hits": hits, "truncated": True}
                except OSError:
                    continue
            return {"query": needle, "hits": hits, "truncated": False}

        def _git_status(args: dict[str, Any], ws: str) -> Any:
            repo = Path(ws).resolve()
            st = subprocess.run(["git", "-C", str(repo), "status", "--short", "--branch"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10, check=False)
            df = subprocess.run(["git", "-C", str(repo), "diff", "--stat"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10, check=False)
            return {"status": st.stdout.strip(), "diff_stat": df.stdout.strip()}

        ctx.register_tool(
            "ok_inspect_task_registry",
            "通过 AST 深度解析当前项目的全部已注册任务（源码路径、default_config、迁移表、引用模板与语言键）及项目约定取值链。",
            {"type": "object", "properties": {}},
            lambda args, ws: inspect_workspace_overview(ws),
        )
        ctx.register_tool(
            "fs_list_dir",
            "列出当前选定 ok-script 工作区目录下的文件与子目录。",
            {"type": "object", "properties": {"rel_path": {"type": "string", "default": "."}}},
            _list_dir,
        )
        ctx.register_tool(
            "fs_read_file",
            "按行号范围读取当前工作区内的源码或配置文件（默认最多 250 行）。",
            {
                "type": "object",
                "properties": {
                    "rel_path": {"type": "string"},
                    "start_line": {"type": "integer", "default": 1},
                    "end_line": {"type": "integer"},
                },
                "required": ["rel_path"],
            },
            _read_file,
        )
        ctx.register_tool(
            "fs_write_file",
            "在当前工作区内创建或完整覆写文件（禁止写入 configs/）。",
            {"type": "object", "properties": {"rel_path": {"type": "string"}, "content": {"type": "string"}}, "required": ["rel_path", "content"]},
            _write_file,
        )
        ctx.register_tool(
            "fs_patch_file",
            "对当前工作区文件做精确唯一文本替换（原子写盘；匹配次数不符立即拒绝）。",
            {
                "type": "object",
                "properties": {
                    "rel_path": {"type": "string"},
                    "old_text": {"type": "string"},
                    "new_text": {"type": "string"},
                    "count": {"type": "integer", "default": 1},
                },
                "required": ["rel_path", "old_text", "new_text"],
            },
            _patch_file,
        )
        ctx.register_tool(
            "fs_search_text",
            "在当前工作区 Python 源码中搜索关键字或方法调用。",
            {"type": "object", "properties": {"query": {"type": "string"}, "rel_dir": {"type": "string", "default": "src"}}, "required": ["query"]},
            _search_text,
        )
        ctx.register_tool("git_status_and_diff", "查看当前工作区 Git 分支状态与修改统计。", {"type": "object", "properties": {}}, _git_status)

    def _apply_doctor_plugin(self, ctx: PluginContext) -> None:
        ctx.register_prompt(
            "doctor_rules",
            "完成代码或依赖修改后，优先调用 `ok_project_doctor`（校验 Qt/OpenCV 包冲突、3.x 列表配置陷阱、Split 模板命名、PO/OCR 纠错长度与配置键迁移表）及 `ok_sandbox_smoke`（零污染离屏验证全部任务与 CustomTab 导入）。",
        )
        ctx.register_tool(
            "ok_discover_projects",
            "扫描总工作区下的全部 ok-script 项目、Git Worktree、IDE 插件与衍生仓。",
            {"type": "object", "properties": {"workspace_root": {"type": "string"}}},
            lambda args, ws: [p.to_dict() for p in discover_workspace(args.get("workspace_root") or self.default_workspace)],
        )
        ctx.register_tool(
            "ok_project_doctor",
            "对当前或指定 ok-script 仓库执行静态契约、依赖冲突、模板几何、i18n 与可选 Git 配置键迁移体检。",
            {"type": "object", "properties": {"against_ref": {"type": "string", "description": "例如 HEAD 或 master"}}},
            lambda args, ws: run_doctor(ws, against_ref=args.get("against_ref")),
        )
        ctx.register_tool(
            "ok_check_config_migrations",
            "对比 Git 基线检查任务 default_config 是否有遗漏 config_key_migrations 的删改键。",
            {"type": "object", "properties": {"git_ref": {"type": "string", "default": "HEAD"}}},
            lambda args, ws: {"findings": [f.to_dict() for f in check_config_migrations_against_git(Path(ws), args.get("git_ref") or "HEAD")]},
        )
        ctx.register_tool(
            "ok_sandbox_smoke",
            "在隔离临时目录运行离屏 Qt 与全任务导入冒烟测试（绝不触碰项目 configs/）。",
            {"type": "object", "properties": {"qpa": {"type": "string", "default": "offscreen"}}},
            lambda args, ws: run_sandbox_smoke(ws, qpa=str(args.get("qpa") or "offscreen")),
        )
        ctx.register_tool(
            "ok_run_unit_tests",
            "使用项目本地 .venv 安全运行 unittest（自动使用完整 --top-level-directory 规避 -t 参数冲突）。",
            {"type": "object", "properties": {"target": {"type": "string"}, "pattern": {"type": "string", "default": "Test*.py"}}},
            lambda args, ws: run_safe_tests(ws, target=args.get("target"), pattern=str(args.get("pattern") or "Test*.py")),
        )
        ctx.register_tool(
            "ok_list_skills",
            "列出项目本地 .agents/skills 与 .venv 内 ok-script 自带的消费端技能列表。",
            {"type": "object", "properties": {}},
            lambda args, ws: list_all_skills(ws),
        )

    def _apply_hot_reload_plugin(self, ctx: PluginContext) -> None:
        ctx.register_prompt(
            "hot_reload_rules",
            "在实机联调已有注册任务时：先确保 `ok_mcp_start_or_connect` 已连接，原地编辑任务源码后调用 `ok_hot_reload_and_verify` 执行 `reload_tasks` 热重载并轮询至终态，不要盲目新建重复脚本。",
        )

        def _hot_reload_and_verify(args: dict[str, Any], ws: str) -> Any:
            live = discover_live_mcp_records(ws, include_secret=True)
            if not live:
                started = start_project_mcp_runtime(ws)
                if not started.get("ok"):
                    return started
            task_ids = args.get("task_ids")
            reload_res = proxy_call_live_mcp(ws, "reload_tasks", {"task_ids": task_ids} if task_ids else {})
            run_obj = (reload_res.get("result") or {}).get("structuredContent") or reload_res.get("result") or {}
            run_id = run_obj.get("run_id") if isinstance(run_obj, dict) else None
            if not run_id and isinstance(run_obj, dict):
                for c in run_obj.get("content") or []:
                    if isinstance(c, dict) and c.get("text"):
                        try:
                            run_id = json.loads(c["text"]).get("run_id")
                        except Exception:
                            pass
            reload_status = None
            if run_id:
                for _ in range(30):
                    st = proxy_call_live_mcp(ws, "get_run_status", {"run_id": run_id})
                    reload_status = st.get("result")
                    txt = json.dumps(reload_status, ensure_ascii=False)
                    if any(term in txt for term in ('"succeeded"', '"failed"', '"cancelled"')):
                        break
                    time.sleep(0.35)

            probe_status = None
            probe_code = args.get("probe_code")
            if probe_code:
                pr = proxy_call_live_mcp(ws, "run_code", {"source": str(probe_code)})
                probe_status = pr.get("result")

            return {
                "ok": True,
                "reload_initiated": reload_res,
                "reload_terminal_status": reload_status,
                "probe_result": probe_status,
                "recent_error_screenshots": [s for s in list_project_screenshots(ws) if s["kind"] == "error_screenshot"][:5],
            }

        ctx.register_tool(
            "ok_mcp_start_or_connect",
            "启动或复用当前项目的无界面 `python -m ok mcp` 服务，返回动态端口连接状态。",
            {"type": "object", "properties": {"port": {"type": "integer", "default": 8765}}},
            lambda args, ws: start_project_mcp_runtime(ws, port=int(args.get("port") or 8765)),
        )
        ctx.register_tool(
            "ok_mcp_stop",
            "优雅退出当前项目由 MCP 托管的 ok-script 运行时。",
            {"type": "object", "properties": {"reason": {"type": "string", "default": "Requested by agent"}}},
            lambda args, ws: stop_project_mcp_runtime(ws, reason=str(args.get("reason") or "Requested by agent")),
        )
        ctx.register_tool(
            "ok_mcp_call",
            "直接代理调用目标项目运行中 ok-script MCP 的原生工具（list_tasks, screenshot, reload_tasks, run_task, run_code, get_run_status, stop_task, list_skills, get_skill）。",
            {
                "type": "object",
                "properties": {
                    "tool_name": {"type": "string"},
                    "arguments": {"type": "object"},
                },
                "required": ["tool_name"],
            },
            lambda args, ws: proxy_call_live_mcp(ws, str(args["tool_name"]), args.get("arguments") or {}),
        )
        ctx.register_tool(
            "ok_hot_reload_and_verify",
            "一键完成『reload_tasks 热重载已注册任务 → 轮询等待重载终态 → 可选执行 run_code 探测 → 收集最新错误截图』闭环。",
            {
                "type": "object",
                "properties": {
                    "task_ids": {"type": "array", "items": {"type": "string"}},
                    "probe_code": {"type": "string", "description": "可选探测代码片段，self 绑定到 BaseTask"},
                },
            },
            _hot_reload_and_verify,
        )

    def _apply_vision_plugin(self, ctx: PluginContext) -> None:
        ctx.register_tool(
            "ok_list_screenshots",
            "列出当前工作区内最新的 MCP 观察截图、错误截图与 ok_templates 源图及分辨率。",
            {"type": "object", "properties": {}},
            lambda args, ws: list_project_screenshots(ws),
        )
        ctx.register_tool(
            "ok_export_split_template",
            "将源截图中的像素框 [x, y, w, h] 登记进 ok_templates/coco_annotations.json 并导出为标准 Split 模板 `<name>_<W>x<H>_<x>_<y>.png`。",
            {
                "type": "object",
                "properties": {
                    "image_rel": {"type": "string"},
                    "feature_name": {"type": "string"},
                    "bbox": {"type": "array", "items": {"type": "integer"}, "minItems": 4, "maxItems": 4},
                    "target_rel_folder": {"type": "string", "default": "assets/templates"},
                    "sync_enum": {"type": "boolean", "default": False},
                },
                "required": ["image_rel", "feature_name", "bbox"],
            },
            lambda args, ws: {
                **export_split_template(
                    ws,
                    image_rel=str(args["image_rel"]),
                    feature_name=str(args["feature_name"]),
                    bbox=[int(v) for v in args["bbox"]],
                    target_rel_folder=str(args.get("target_rel_folder") or "assets/templates"),
                ),
                **({"enum_sync": sync_feature_list_enum(ws)} if args.get("sync_enum") else {}),
            },
        )
        ctx.register_tool(
            "ok_test_template_match",
            "在指定截图（或批量最近截图）上运行真实 ZNCC 模板匹配对拍，返回 Top-5 峰值置信度、坐标与误检区分裕度。",
            {
                "type": "object",
                "properties": {
                    "target_image_rel": {"type": "string"},
                    "template_name": {"type": "string"},
                    "crop_bbox": {"type": "array", "items": {"type": "integer"}, "minItems": 4, "maxItems": 4},
                    "threshold": {"type": "number", "default": 0.8},
                    "replay_recent": {"type": "boolean", "default": False},
                },
                "required": ["target_image_rel"],
            },
            lambda args, ws: match_template_zncc(
                ws,
                target_image_rel=str(args["target_image_rel"]),
                template_name=args.get("template_name"),
                crop_bbox=args.get("crop_bbox"),
                threshold=float(args.get("threshold") or 0.8),
                replay_recent=bool(args.get("replay_recent", False)),
            ),
        )
        ctx.register_tool(
            "ok_sync_feature_enum",
            "原子同步生成或更新仓库的 FeatureList.py / labelEnum.path 模板枚举文件。",
            {"type": "object", "properties": {}},
            lambda args, ws: sync_feature_list_enum(ws),
        )

    def _apply_lang_tpl_plugin(self, ctx: PluginContext) -> None:
        ctx.register_prompt(
            "lang_tpl_rules",
            "编写任务识别逻辑前，先用 `ok_search_templates` 与 `ok_search_lang_and_ocr` 核实项目真实存在的模板名（`fL.<name>`）与多语言 OCR 键（`self.lang.<mod>.<key>`），严禁凭空臆造模板或语言键。",
        )
        ctx.register_tool(
            "ok_search_lang_and_ocr",
            "按关键字搜索当前项目的 `self.lang` (assets/lang/*.json 六语节点) 与 `ocr.po` 词条。",
            {"type": "object", "properties": {"query": {"type": "string", "default": ""}}},
            lambda args, ws: index_lang_and_ocr(ws, query=str(args.get("query") or "")),
        )
        ctx.register_tool(
            "ok_search_templates",
            "按名称搜索当前项目的 Split 模板与 COCO 模板（返回 fL.<name> 表达式、源分辨率与锚点坐标）。",
            {"type": "object", "properties": {"query": {"type": "string", "default": ""}}},
            lambda args, ws: index_templates(ws, query=str(args.get("query") or "")),
        )

    def _apply_creator_plugin(self, ctx: PluginContext) -> None:
        ctx.register_prompt(
            "creator_sdk",
            "当用户要求『写一个新插件 / 扩展工作台能力 / Creator Mode』时，调用 `plugin_create_or_update` 编写包含 `def apply(ctx):` 的 Python 模块。"
            "在 `apply(ctx)` 中可调用：\n"
            "- `ctx.register_tool(name, description, parameters_json_schema, lambda args, workspace_dir: ...)` 注册新工具；\n"
            "- `ctx.register_prompt(section_id, text)` 注入领域提示词；\n"
            "- `ctx.register_ui_slot(slot_id, title, description, badge='Custom', actions=[{'label': '按钮名', 'tool': '工具名', 'args': {}}])` 在工作台右侧插件面板动态挂载可一键触发的交互卡片。\n"
            "创建后立即调用新注册的工具验证其真实生效。",
        )
        ctx.register_tool(
            "plugin_list",
            "列出当前 ok-harness 宿主已挂载的全部内置与用户自定义插件及其工具/UI 槽位。",
            {"type": "object", "properties": {}},
            lambda args, ws: self.list_plugins(),
        )
        ctx.register_tool(
            "plugin_create_or_update",
            "在 Creator Mode 下创建或热更新一个 ok-harness 插件（自动语法校验、热挂载并支持无痕卸载）。",
            {
                "type": "object",
                "properties": {
                    "slug": {"type": "string", "description": "英文短标识，如 task_stats"},
                    "name": {"type": "string", "description": "插件显示名称"},
                    "description": {"type": "string"},
                    "code": {"type": "string", "description": "包含 def apply(ctx): 的完整 Python 源码"},
                },
                "required": ["slug", "name", "description", "code"],
            },
            lambda args, ws: self.create_or_update_user_plugin(
                slug=str(args["slug"]),
                name=str(args["name"]),
                description=str(args["description"]),
                code=str(args["code"]),
            ),
        )
        ctx.register_tool(
            "plugin_toggle",
            "启用或停用指定插件（停用时自动回滚其注册的全部工具、提示词与 UI 卡片）。",
            {"type": "object", "properties": {"plugin_id": {"type": "string"}, "enabled": {"type": "boolean"}}, "required": ["plugin_id", "enabled"]},
            lambda args, ws: self.set_plugin_enabled(str(args["plugin_id"]), bool(args["enabled"])),
        )
