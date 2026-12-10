"""Standalone HTTP + SSE Web/Desktop workbench server for ok-harness."""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import queue
import shutil
import subprocess
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from ok_harness import __version__
from ok_harness.agent_engine import AgentEngine
from ok_harness.discovery import discover_workspace
from ok_harness.doctor import check_config_migrations_against_git, run_doctor
from ok_harness.dpapi_store import SecretVault, WorkbenchStore, default_data_dir
from ok_harness.inspector import (
    inspect_workspace_overview,
    read_git_status_and_diff,
    read_source_with_inlay_hints,
)
from ok_harness.mcp_bridge import discover_live_mcp_records, proxy_call_live_mcp
from ok_harness.plugin_runtime import PluginHost
from ok_harness.providers import probe_provider_models
from ok_harness.sandbox import list_all_skills, run_safe_tests, run_sandbox_smoke
from ok_harness.vision_lab import (
    apply_privacy_mask_png,
    list_coco_boxes_for_image,
    match_template_zncc,
    sync_feature_list_enum,
)
from ok_harness.workspace_assets import (
    export_split_template,
    index_lang_and_ocr,
    index_templates,
    list_project_screenshots,
    read_png_dimensions,
    safe_resolve_in_repo,
    start_project_mcp_runtime,
    stop_project_mcp_runtime,
)

STATIC_DIR = Path(__file__).resolve().parent / "web_static"


class WorkbenchContext:
    def __init__(self, workspace_root: str, data_dir: Path | None = None) -> None:
        self.workspace_root = str(Path(workspace_root).resolve())
        self.data_dir = data_dir or default_data_dir()
        self.vault = SecretVault(self.data_dir)
        self.store = WorkbenchStore(self.data_dir)
        self.plugins = PluginHost(self.data_dir, default_workspace=self.workspace_root)
        self.engine = AgentEngine(self.store, self.vault, self.plugins)

    def close(self) -> None:
        self.store.close()


def _make_handler(ctx: WorkbenchContext) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _send_json(self, data: Any, status: int = 200) -> None:
            raw = json.dumps(data, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _send_bytes(self, raw: bytes, content_type: str, status: int = 200) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(raw)

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return {}
            if length > 25_000_000:
                raise ValueError("请求体超过 25MB 限制")
            raw = self.rfile.read(length).decode("utf-8")
            return json.loads(raw) if raw.strip() else {}

        def _serve_static(self, rel_name: str) -> None:
            target = (STATIC_DIR / rel_name).resolve()
            if os.path.commonpath([str(STATIC_DIR), str(target)]) != str(STATIC_DIR) or not target.is_file():
                self._send_json({"error": "Not found"}, 404)
                return
            mime, _ = mimetypes.guess_type(str(target))
            ctype = mime or "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
                ctype += "; charset=utf-8"
            self._send_bytes(target.read_bytes(), ctype)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            try:
                if path == "/" or path == "/index.html":
                    return self._serve_static("index.html")
                if path.startswith("/static/"):
                    return self._serve_static(path[len("/static/") :])
                if path == "/api/health":
                    return self._send_json(
                        {
                            "ok": True,
                            "version": __version__,
                            "pid": os.getpid(),
                            "workspace_root": ctx.workspace_root,
                        }
                    )

                if path == "/api/bootstrap":
                    workspaces = [p.to_dict() for p in discover_workspace(ctx.workspace_root)]
                    sessions = ctx.store.list_sessions()
                    if not sessions:
                        preferred_ws = ctx.workspace_root
                        for w in workspaces:
                            if w["kind"] in ("ok-script-app", "ok-script-worktree") and w["generation"] == "3.x-kit":
                                preferred_ws = w["path"]
                                break
                        elif_ws = next((w["path"] for w in workspaces if w["kind"] in ("ok-script-app", "ok-script-worktree")), preferred_ws)
                        if preferred_ws == ctx.workspace_root:
                            preferred_ws = elif_ws
                        created = ctx.store.create_session(workspace_dir=preferred_ws, title="ok-script 编码工作台")
                        sessions = [created]
                    providers = ctx.store.list_providers(ctx.vault)
                    ui_prefs = ctx.store.get_setting("ui_prefs", {"theme_pack": "astral", "ambient_adaptive": True})
                    return self._send_json(
                        {
                            "version": __version__,
                            "workspace_root": ctx.workspace_root,
                            "workspaces": workspaces,
                            "sessions": sessions,
                            "active_session": ctx.store.get_session(sessions[0]["id"]),
                            "providers": providers,
                            "plugins": ctx.plugins.list_plugins(),
                            "ui_slots": ctx.plugins.list_ui_slots(),
                            "ui_prefs": ui_prefs,
                        }
                    )

                if path == "/api/workspaces/discover":
                    root = qs.get("root", [ctx.workspace_root])[0]
                    return self._send_json([p.to_dict() for p in discover_workspace(root)])

                if path == "/api/workspace/overview":
                    proj = unquote(qs.get("project", [""])[0])
                    return self._send_json(inspect_workspace_overview(proj))

                if path == "/api/workspace/source":
                    proj = unquote(qs.get("project", [""])[0])
                    rel = unquote(qs.get("path", [""])[0])
                    return self._send_json(read_source_with_inlay_hints(proj, rel))

                if path == "/api/workspace/git-diff":
                    proj = unquote(qs.get("project", [""])[0])
                    rel = unquote(qs.get("path", [""])[0]) or None
                    return self._send_json(read_git_status_and_diff(proj, rel_path=rel))

                if path == "/api/workspace/file":
                    proj = unquote(qs.get("project", [""])[0])
                    rel = unquote(qs.get("path", [""])[0])
                    target = safe_resolve_in_repo(Path(proj), rel)
                    if not target.is_file():
                        return self._send_json({"error": f"文件不存在: {rel}"}, 404)
                    mime, _ = mimetypes.guess_type(str(target))
                    return self._send_bytes(target.read_bytes(), mime or "application/octet-stream")

                if path == "/api/vision/coco-boxes":
                    proj = unquote(qs.get("project", [""])[0])
                    rel = unquote(qs.get("image_rel", [""])[0])
                    return self._send_json({"boxes": list_coco_boxes_for_image(proj, rel)})

                if path == "/api/assets/templates":
                    proj = unquote(qs.get("project", [""])[0])
                    q = unquote(qs.get("q", [""])[0])
                    return self._send_json(index_templates(proj, query=q))

                if path == "/api/assets/lang":
                    proj = unquote(qs.get("project", [""])[0])
                    q = unquote(qs.get("q", [""])[0])
                    return self._send_json(index_lang_and_ocr(proj, query=q))

                if path == "/api/assets/screenshots":
                    proj = unquote(qs.get("project", [""])[0])
                    return self._send_json(list_project_screenshots(proj))

                if path == "/api/assets/skills":
                    proj = unquote(qs.get("project", [""])[0])
                    return self._send_json(list_all_skills(proj))

                if path == "/api/ok-mcp/status":
                    proj = unquote(qs.get("project", [ctx.workspace_root])[0])
                    return self._send_json(discover_live_mcp_records(proj, include_secret=False))

                if path == "/api/plugins":
                    return self._send_json({"plugins": ctx.plugins.list_plugins(), "ui_slots": ctx.plugins.list_ui_slots()})

                if path == "/api/providers":
                    return self._send_json(ctx.store.list_providers(ctx.vault))

                if path == "/api/providers/models":
                    pid = unquote(qs.get("provider_id", ["codex-muti"])[0])
                    provs = {p["id"]: p for p in ctx.store.list_providers(ctx.vault)}
                    prov = provs.get(pid)
                    if not prov:
                        return self._send_json({"reachable": False, "error": "未知 Provider", "models": []}, 404)
                    key = ctx.vault.get_secret(pid)
                    probe = probe_provider_models(prov["base_url"], key)
                    return self._send_json({**probe, "has_key": bool(key), "default_model": prov.get("default_model")})

                if path == "/api/sessions":
                    return self._send_json(ctx.store.list_sessions())

                if path.startswith("/api/sessions/") and path.endswith("/stream"):
                    sid = path.split("/")[3]
                    return self._handle_sse_stream(sid)

                if path.startswith("/api/sessions/"):
                    sid = path.split("/")[3]
                    sess = ctx.store.get_session(sid)
                    if not sess:
                        return self._send_json({"error": "会话不存在"}, 404)
                    sess["running"] = ctx.engine.is_running(sid)
                    return self._send_json(sess)

                return self._send_json({"error": f"Unknown GET route: {path}"}, 404)
            except Exception as exc:
                return self._send_json({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 500)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            origin = self.headers.get("Origin")
            if origin and not (origin.startswith("http://127.0.0.1:") or origin.startswith("http://localhost:")):
                return self._send_json({"error": "Cross-origin POST forbidden"}, HTTPStatus.FORBIDDEN)

            try:
                body = self._read_json_body()

                if path == "/api/settings/ui":
                    cur = ctx.store.get_setting("ui_prefs", {"theme_pack": "astral", "ambient_adaptive": True})
                    updated = {**cur, **{k: v for k, v in body.items() if k in ("theme_pack", "ambient_adaptive")}}
                    ctx.store.set_setting("ui_prefs", updated)
                    return self._send_json({"ok": True, "ui_prefs": updated})

                if path == "/api/sessions/create":
                    sess = ctx.store.create_session(
                        workspace_dir=str(body.get("workspace_dir") or ctx.workspace_root),
                        provider_id=str(body.get("provider_id") or "codex-muti"),
                        model=str(body.get("model") or "gpt-5.2-codex"),
                        effort=str(body.get("effort") or "medium"),
                        creator_mode=bool(body.get("creator_mode", False)),
                        title=str(body.get("title") or "新会话"),
                    )
                    return self._send_json(sess)

                if path.startswith("/api/sessions/") and path.endswith("/update"):
                    sid = path.split("/")[3]
                    updated = ctx.store.update_session(sid, **body)
                    return self._send_json(updated)

                if path.startswith("/api/sessions/") and path.endswith("/delete"):
                    sid = path.split("/")[3]
                    ctx.engine.stop_session(sid)
                    ctx.store.delete_session(sid)
                    return self._send_json({"ok": True})

                if path.startswith("/api/sessions/") and path.endswith("/message"):
                    sid = path.split("/")[3]
                    res = ctx.engine.submit_user_message(sid, str(body.get("text") or ""))
                    return self._send_json(res)

                if path.startswith("/api/sessions/") and path.endswith("/stop"):
                    sid = path.split("/")[3]
                    return self._send_json({"ok": ctx.engine.stop_session(sid)})

                if path == "/api/providers/save":
                    saved = ctx.store.upsert_provider(body, body.get("api_key"), ctx.vault)
                    return self._send_json({"ok": True, "provider": saved, "providers": ctx.store.list_providers(ctx.vault)})

                if path == "/api/workspace/upload-shot":
                    proj = Path(str(body["project"])).resolve()
                    b64 = str(body["data_url"]).split(",", 1)[-1]
                    raw_png = base64.b64decode(b64)
                    dest_dir = proj / "ok_templates" if (proj / "ok_templates").is_dir() else (proj / "screenshots")
                    dest_dir.mkdir(parents=True, exist_ok=True)
                    fname = f"harness_shot_{int(time.time() * 1000)}.png"
                    out_file = dest_dir / fname
                    out_file.write_bytes(raw_png)
                    dims = read_png_dimensions(out_file)
                    return self._send_json(
                        {
                            "ok": True,
                            "rel_path": str(out_file.relative_to(proj)).replace("\\", "/"),
                            "width": dims[0] if dims else None,
                            "height": dims[1] if dims else None,
                        }
                    )

                if path == "/api/vision/export-split":
                    res = export_split_template(
                        body["project"],
                        image_rel=str(body["image_rel"]),
                        feature_name=str(body["feature_name"]),
                        bbox=[int(v) for v in body["bbox"]],
                        target_rel_folder=str(body.get("target_rel_folder") or "assets/templates"),
                    )
                    if res.get("ok") and body.get("sync_enum"):
                        res["enum_sync"] = sync_feature_list_enum(body["project"])
                    return self._send_json(res, 200 if res.get("ok") else 400)

                if path == "/api/vision/match-test":
                    res = match_template_zncc(
                        body["project"],
                        target_image_rel=str(body["target_image_rel"]),
                        template_name=body.get("template_name") or None,
                        crop_source_rel=body.get("crop_source_rel") or None,
                        crop_bbox=[int(v) for v in body["crop_bbox"]] if body.get("crop_bbox") else None,
                        threshold=float(body.get("threshold") or 0.80),
                        replay_recent=bool(body.get("replay_recent", False)),
                    )
                    return self._send_json(res, 200 if res.get("ok") else 400)

                if path == "/api/vision/privacy-mask":
                    res = apply_privacy_mask_png(
                        body["project"],
                        image_rel=str(body["image_rel"]),
                        norm_boxes=body.get("norm_boxes"),
                    )
                    return self._send_json(res, 200 if res.get("ok") else 400)

                if path == "/api/vision/sync-enum":
                    res = sync_feature_list_enum(body["project"])
                    return self._send_json(res, 200 if res.get("ok") else 400)

                if path == "/api/ok-mcp/start":
                    return self._send_json(start_project_mcp_runtime(body["project"], port=int(body.get("port") or 8765)))

                if path == "/api/ok-mcp/stop":
                    return self._send_json(stop_project_mcp_runtime(body["project"]))

                if path == "/api/ok-mcp/call":
                    res = proxy_call_live_mcp(body["project"], str(body["tool_name"]), body.get("arguments") or {})
                    return self._send_json(res)

                if path == "/api/gate/doctor":
                    return self._send_json(run_doctor(body["project"], against_ref=body.get("against_ref") or None))

                if path == "/api/gate/migration":
                    ref = str(body.get("git_ref") or "HEAD")
                    findings = [f.to_dict() for f in check_config_migrations_against_git(Path(body["project"]), ref)]
                    return self._send_json({"ok": len(findings) == 0, "ref": ref, "findings": findings})

                if path == "/api/gate/smoke":
                    return self._send_json(run_sandbox_smoke(body["project"], qpa=str(body.get("qpa") or "offscreen")))

                if path == "/api/gate/test":
                    return self._send_json(
                        run_safe_tests(
                            body["project"],
                            target=body.get("target") or None,
                            pattern=str(body.get("pattern") or "Test*.py"),
                        )
                    )

                if path == "/api/plugins/toggle":
                    desc = ctx.plugins.set_plugin_enabled(str(body["plugin_id"]), bool(body["enabled"]))
                    return self._send_json({"ok": True, "plugin": desc, "plugins": ctx.plugins.list_plugins(), "ui_slots": ctx.plugins.list_ui_slots()})

                if path == "/api/plugins/reload":
                    desc = ctx.plugins.reload_plugin(str(body["plugin_id"]))
                    return self._send_json({"ok": True, "plugin": desc, "plugins": ctx.plugins.list_plugins(), "ui_slots": ctx.plugins.list_ui_slots()})

                if path == "/api/plugins/create":
                    desc = ctx.plugins.create_or_update_user_plugin(
                        slug=str(body["slug"]),
                        name=str(body["name"]),
                        description=str(body.get("description") or ""),
                        code=str(body["code"]),
                    )
                    return self._send_json({"ok": True, "plugin": desc, "plugins": ctx.plugins.list_plugins(), "ui_slots": ctx.plugins.list_ui_slots()})

                if path == "/api/plugins/invoke-tool":
                    out = ctx.plugins.call_tool(str(body["tool"]), body.get("args") or {}, str(body.get("project") or ctx.workspace_root))
                    return self._send_json({"ok": True, "result": out})

                return self._send_json({"error": f"Unknown POST route: {path}"}, 404)
            except Exception as exc:
                return self._send_json({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 500)

        def _handle_sse_stream(self, session_id: str) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()

            q = ctx.engine.bus.subscribe(session_id)
            try:
                hello = json.dumps({"type": "connected", "session_id": session_id, "running": ctx.engine.is_running(session_id)})
                self.wfile.write(f"data: {hello}\n\n".encode())
                self.wfile.flush()
                while True:
                    try:
                        ev = q.get(timeout=15.0)
                        if ev is None:
                            break
                        payload = json.dumps(ev, ensure_ascii=False)
                        self.wfile.write(f"data: {payload}\n\n".encode())
                        self.wfile.flush()
                    except queue.Empty:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                ctx.engine.bus.unsubscribe(session_id, q)

    return Handler


def launch_desktop_app_window(url: str, data_dir: Path | None = None) -> bool:
    profile_dir = (data_dir or default_data_dir()) / "desktop-window-profile"
    profile_dir.mkdir(parents=True, exist_ok=True)
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        shutil.which("msedge"),
        shutil.which("chrome"),
    ]
    for exe in candidates:
        if exe and Path(exe).is_file():
            subprocess.Popen(
                [
                    exe,
                    f"--user-data-dir={profile_dir}",
                    f"--app={url}",
                    "--window-size=1540,940",
                    "--no-first-run",
                    "--no-default-browser-check",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
    return webbrowser.open(url)


def run_web_workbench(
    *,
    workspace_root: str,
    host: str = "127.0.0.1",
    port: int = 4328,
    open_browser: bool = False,
    desktop_mode: bool = False,
) -> int:
    ctx = WorkbenchContext(workspace_root=workspace_root)
    server = ThreadingHTTPServer((host, port), _make_handler(ctx))
    actual_port = server.server_address[1]
    url = f"http://{host}:{actual_port}"
    pid_file = ctx.data_dir / "server.json"
    pid_file.write_text(
        json.dumps({"pid": os.getpid(), "url": url, "port": actual_port, "version": __version__}, indent=2),
        encoding="utf-8",
    )
    print(f"ok-harness Web/Desktop Workbench v{__version__} ready at {url} (PID={os.getpid()})")
    print(f"Workspace root: {ctx.workspace_root} | Data dir: {ctx.data_dir}")

    if desktop_mode:
        launch_desktop_app_window(url, ctx.data_dir)
    elif open_browser:
        webbrowser.open(url)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down ok-harness workbench...")
    finally:
        server.server_close()
        ctx.close()
        pid_file.unlink(missing_ok=True)
    return 0
