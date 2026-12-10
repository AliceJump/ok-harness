"""Command-line interface and Web/Desktop Workbench launcher for ok-harness."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from ok_harness.discovery import discover_workspace
from ok_harness.doctor import check_config_migrations_against_git, run_doctor
from ok_harness.mcp_bridge import discover_live_mcp_records, proxy_call_live_mcp, serve_stdio_mcp
from ok_harness.sandbox import list_all_skills, run_safe_tests, run_sandbox_smoke
from ok_harness.web_server import run_web_workbench


def _load_local_config() -> dict[str, Any]:
    repo_root = Path(__file__).resolve().parents[2]
    cfg_path = Path(os.environ.get("OK_HARNESS_CONFIG", str(repo_root / "config.json")))
    if cfg_path.is_file():
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def _default_workspace() -> str:
    env_ws = os.environ.get("OK_HARNESS_WORKSPACE", "").strip()
    if env_ws:
        p = Path(env_ws).expanduser().resolve()
        if p.is_dir():
            return str(p)
    repo_root = Path(__file__).resolve().parents[2]
    cfg = _load_local_config()
    cfg_ws = str(cfg.get("workspace") or "").strip()
    if cfg_ws:
        cand = Path(cfg_ws).expanduser()
        if not cand.is_absolute():
            cand = (repo_root / cand).resolve()
        if cand.is_dir():
            return str(cand)
    parent_dir = repo_root.parent
    if parent_dir.is_dir() and any(d.is_dir() and d.name.lower().startswith("ok-") for d in parent_dir.iterdir()):
        return str(parent_dir)
    return str(Path.cwd())


def _emit(data: Any, as_json: bool) -> None:
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    if isinstance(data, list):
        for item in data:
            print(json.dumps(item, ensure_ascii=False))
    elif isinstance(data, dict):
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(data)


def _print_discover_table(profiles: list[Any]) -> None:
    if not profiles:
        print("未在目标工作区发现 ok-script 相关项目。")
        return
    print(f"共发现 {len(profiles)} 个 ok-script 生态项目/工作树：\n")
    header = f"{'项目名':<34} {'类型':<20} {'ok-script':<12} {'代际':<13} {'UI 技术栈':<36} {'任务(1x/Trig/Tab)'}"
    print(header)
    print("-" * len(header))
    for p in profiles:
        cs = p.config_summary
        counts = f"{len(cs.onetime_tasks)}/{len(cs.trigger_tasks)}/{len(cs.custom_tabs)}"
        ver = p.ok_script_version or "-"
        print(f"{p.name:<34} {p.kind:<20} {ver:<12} {p.generation:<13} {p.ui_stack:<36} {counts}")


def _print_doctor_report(rep: dict[str, Any]) -> None:
    badge = {"healthy": "[HEALTHY]", "warn": "[WARN]", "error": "[ERROR]"}.get(rep.get("status", ""), "[?]")
    print(
        f"{badge} {rep.get('project')} | ok-script={rep.get('ok_script_version') or '-'} "
        f"({rep.get('generation')}) | UI={rep.get('ui_stack')}"
    )
    findings = rep.get("findings") or []
    if not findings:
        print("  ✓ 全部静态契约、虚拟环境冲突、模板几何命名与 i18n 校验通过。")
        return
    for f in findings:
        print(f"  - [{f['severity']}] {f['rule_id']}: {f['message']}")
        if f.get("location"):
            print(f"      位置: {f['location']}")
        if f.get("remediation"):
            print(f"      建议: {f['remediation']}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ok-harness",
        description="Standalone dsh-style Web/Desktop Agent Coding Workbench & CLI for ok-script.",
    )
    parser.add_argument("--json", action="store_true", help="Output structured JSON")
    sub = parser.add_subparsers(dest="command", required=True)

    p_web = sub.add_parser("web", help="Launch the standalone Web/Desktop Agent Coding Workbench (like `dsh web`)")
    p_web.add_argument("--workspace", default=_default_workspace(), help="Root workspace directory containing ok-* repos")
    p_web.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    p_web.add_argument("--port", type=int, default=4328, help="Bind port (default: 4328)")
    p_web.add_argument("--open", action="store_true", help="Open workbench in default browser")
    p_web.add_argument("--desktop", action="store_true", help="Open workbench in Chrome/Edge standalone desktop --app window")

    p_disc = sub.add_parser("discover", help="Scan workspace for ok-script apps, worktrees, toolkits, and derivatives")
    p_disc.add_argument("workspace", nargs="?", default=_default_workspace(), help="Workspace directory path")

    p_doc = sub.add_parser("doctor", help="Audit an ok-script project (or all projects in workspace with --all)")
    p_doc.add_argument("target", nargs="?", default=os.getcwd(), help="Project or workspace directory")
    p_doc.add_argument("--all", action="store_true", help="Audit all discovered ok-script apps in target workspace")
    p_doc.add_argument("--against-ref", help="Git ref (e.g. origin/master or HEAD~1) to verify config_key_migrations")

    p_mig = sub.add_parser("migration-check", help="Check removed/renamed default_config keys against a git ref")
    p_mig.add_argument("project", help="Project directory")
    p_mig.add_argument("--ref", default="HEAD", help="Baseline git ref (default: HEAD)")

    p_sk = sub.add_parser("skills", help="List both project-local and ok-script wheel-bundled agent skills")
    p_sk.add_argument("project", nargs="?", default=os.getcwd(), help="Project directory")

    p_sm = sub.add_parser("smoke", help="Run zero-pollution sandbox smoke verification (imports + Qt kit theme check)")
    p_sm.add_argument("project", nargs="?", default=os.getcwd(), help="Project directory")
    p_sm.add_argument("--qpa", default="offscreen", help="Qt platform plugin (default: offscreen; use windows for real GUI)")
    p_sm.add_argument("--no-ui", action="store_true", help="Skip QApplication / ok.ui.qt.kit check")
    p_sm.add_argument("--timeout", type=int, default=60, help="Timeout in seconds")

    p_ts = sub.add_parser("test", help="Run project unittest suite safely under local .venv")
    p_ts.add_argument("project", nargs="?", default=os.getcwd(), help="Project directory")
    p_ts.add_argument("--target", help="Specific dotted unittest module/class, e.g. tests.TestMain")
    p_ts.add_argument("--pattern", default="Test*.py", help="Discovery filename pattern (default: Test*.py)")
    p_ts.add_argument("--timeout", type=int, default=180, help="Timeout in seconds")

    p_ms = sub.add_parser("mcp-status", help="Discover live localhost ok-script MCP servers")
    p_ms.add_argument("target", nargs="?", default=_default_workspace(), help="Project or workspace directory")

    p_mc = sub.add_parser("mcp-call", help="Proxy a tool call to a project's live ok-script MCP server")
    p_mc.add_argument("project", help="Project directory")
    p_mc.add_argument("tool", help="MCP tool name (e.g. list_tasks, screenshot, reload_tasks)")
    p_mc.add_argument("--args", default="{}", help="JSON object of tool arguments")

    p_sv = sub.add_parser("serve-mcp", help="Run ok-harness as a persistent Stdio MCP server for external agents")
    p_sv.add_argument("--workspace", default=_default_workspace(), help="Default workspace root")

    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if not raw_argv:
        raw_argv = ["web", "--open"]
    args = build_parser().parse_args(raw_argv)

    if args.command == "web":
        return run_web_workbench(
            workspace_root=args.workspace,
            host=args.host,
            port=args.port,
            open_browser=args.open,
            desktop_mode=args.desktop,
        )

    if args.command == "discover":
        profiles = discover_workspace(args.workspace)
        if args.json:
            _emit([p.to_dict() for p in profiles], True)
        else:
            _print_discover_table(profiles)
        return 0

    if args.command == "doctor":
        if args.all:
            profiles = [p for p in discover_workspace(args.target) if p.kind in ("ok-script-app", "ok-script-worktree")]
            reports = [run_doctor(p.path, against_ref=args.against_ref) for p in profiles]
            if args.json:
                _emit(reports, True)
            else:
                for rep in reports:
                    _print_doctor_report(rep)
            return 1 if any(r["status"] == "error" for r in reports) else 0
        rep = run_doctor(args.target, against_ref=args.against_ref)
        if args.json:
            _emit(rep, True)
        else:
            _print_doctor_report(rep)
        return 1 if rep["status"] == "error" else 0

    if args.command == "migration-check":
        findings = [f.to_dict() for f in check_config_migrations_against_git(Path(args.project), args.ref)]
        _emit({"project": args.project, "ref": args.ref, "ok": len(findings) == 0, "findings": findings}, True)
        return 1 if findings else 0

    if args.command == "skills":
        _emit(list_all_skills(args.project), True)
        return 0

    if args.command == "smoke":
        res = run_sandbox_smoke(args.project, qpa=args.qpa, check_ui=not args.no_ui, timeout_sec=args.timeout)
        _emit(res, True)
        return 0 if res.get("ok") else 1

    if args.command == "test":
        res = run_safe_tests(args.project, target=args.target, pattern=args.pattern, timeout_sec=args.timeout)
        _emit(res, True)
        return 0 if res.get("ok") else 1

    if args.command == "mcp-status":
        _emit(discover_live_mcp_records(args.target, include_secret=False), True)
        return 0

    if args.command == "mcp-call":
        parsed_args = json.loads(args.args)
        res = proxy_call_live_mcp(args.project, args.tool, parsed_args)
        _emit(res, True)
        return 0 if res.get("ok") else 1

    if args.command == "serve-mcp":
        return serve_stdio_mcp(args.workspace)

    return 2
