"""Workspace scanner and convention resolver across ok-script 1.x / 2.x / 3.x repositories."""

from __future__ import annotations

import ast
import json
import os
import re
import socket
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

OK_DEP_RE = re.compile(r"^ok-script(?:\[([^\]]+)\])?\s*(?:==|>=|~=|>|<|<=)\s*([0-9A-Za-z._-]+)", re.IGNORECASE)


@dataclass
class TaskConfigSummary:
    config_module: str | None = None
    gui_title: str | None = None
    exe_targets: list[str] = field(default_factory=list)
    capture_methods: list[str] = field(default_factory=list)
    interactions: list[str] = field(default_factory=list)
    interaction_is_sequence: bool | None = None
    capture_is_sequence: bool | None = None
    onetime_tasks: list[str] = field(default_factory=list)
    trigger_tasks: list[str] = field(default_factory=list)
    custom_tabs: list[str] = field(default_factory=list)
    coco_feature_json: str | None = None
    template_folder: str | None = None


@dataclass
class ProjectProfile:
    name: str
    path: str
    kind: str  # ok-script-app | ok-script-worktree | ok-script-ide-toolkit | ok-native-derivative
    is_worktree: bool
    git_common_dir: str | None
    ok_script_version: str | None
    ok_script_extras: list[str]
    generation: str  # 1.x-fluent | 2.x-pre-mcp | 2.x-mcp | 3.x-kit | ide-toolkit | native-win32 | unknown
    ui_stack: str
    ocr_stack: str | None
    pyappify_version: str | None
    has_uv_lock: bool
    has_pyappify_yml: bool
    has_toolkit_json: bool
    has_agents_md: bool
    venv_python: str | None
    local_skills: list[str]
    config_summary: TaskConfigSummary
    live_mcp_urls: list[str]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _parse_version_tuple(ver: str | None) -> tuple[int, int, int]:
    if not ver:
        return (0, 0, 0)
    nums = [int(x) for x in re.findall(r"\d+", ver)[:3]]
    while len(nums) < 3:
        nums.append(0)
    return (nums[0], nums[1], nums[2])


def classify_generation(ver: str | None) -> str:
    if not ver:
        return "unknown"
    major, minor, patch = _parse_version_tuple(ver)
    if major >= 3:
        return "3.x-kit"
    if major == 2:
        if (minor, patch) >= (0, 17):
            return "2.x-mcp"
        return "2.x-pre-mcp"
    if major == 1 or (major == 0 and ver.startswith("0.")):
        return "1.x-fluent"
    return "unknown"


def _inspect_git_worktree(repo_dir: Path) -> tuple[bool, str | None]:
    dot_git = repo_dir / ".git"
    if dot_git.is_file():
        try:
            raw = dot_git.read_text(encoding="utf-8", errors="replace").strip()
            if raw.lower().startswith("gitdir:"):
                gitdir = Path(raw.split(":", 1)[1].strip())
                if not gitdir.is_absolute():
                    gitdir = (repo_dir / gitdir).resolve()
                return True, str(gitdir.parent.parent if gitdir.parent.name == "worktrees" else gitdir)
        except OSError:
            pass
        return True, None
    if dot_git.is_dir():
        return False, str(dot_git)
    return False, None


def _extract_deps_from_pyproject(pyproject_path: Path) -> list[str]:
    if not pyproject_path.is_file():
        return []
    try:
        data = tomllib.loads(pyproject_path.read_text(encoding="utf-8-sig"))
    except Exception:
        return []
    deps: list[str] = list(data.get("project", {}).get("dependencies", []) or [])
    for group_deps in (data.get("dependency-groups") or {}).values():
        if isinstance(group_deps, list):
            deps.extend(str(x) for x in group_deps if isinstance(x, str))
    for extra_deps in (data.get("project", {}).get("optional-dependencies") or {}).values():
        if isinstance(extra_deps, list):
            deps.extend(str(x) for x in extra_deps if isinstance(x, str))
    return deps


def _extract_deps_from_requirements(repo_dir: Path) -> list[str]:
    for fname in ("requirements.txt", "requirements.in"):
        req_path = repo_dir / fname
        if req_path.is_file():
            try:
                lines = []
                for line in req_path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
                    s = line.strip()
                    if s and not s.startswith("#") and not s.startswith("-"):
                        lines.append(s)
                if lines:
                    return lines
            except OSError:
                continue
    return []


def _ast_node_to_str(node: ast.AST) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_ast_node_to_str(node.value)}.{node.attr}"
    if isinstance(node, ast.Call):
        func_name = _ast_node_to_str(node.func)
        if func_name.endswith("join") and all(isinstance(a, ast.Constant) and isinstance(a.value, str) for a in node.args):
            return "/".join(a.value for a in node.args)  # type: ignore[attr-defined]
    return ast.unparse(node) if hasattr(ast, "unparse") else "<expr>"


def parse_config_py(repo_dir: Path) -> TaskConfigSummary:
    summary = TaskConfigSummary()
    candidates = [
        ("src.config:config", repo_dir / "src" / "config.py"),
        ("config:config", repo_dir / "config.py"),
    ]
    cfg_path: Path | None = None
    for mod_target, path in candidates:
        if path.is_file():
            summary.config_module = mod_target
            cfg_path = path
            break
    if cfg_path is None:
        return summary

    try:
        tree = ast.parse(cfg_path.read_text(encoding="utf-8-sig", errors="replace"), filename=str(cfg_path))
    except SyntaxError:
        return summary

    config_dict: ast.Dict | None = None
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "config" and isinstance(node.value, ast.Dict):
                    config_dict = node.value
                    break

    if config_dict is None:
        return summary

    def _dict_map(d: ast.Dict) -> dict[str, ast.AST]:
        out: dict[str, ast.AST] = {}
        for k, v in zip(d.keys, d.values, strict=False):
            if isinstance(k, ast.Constant) and isinstance(k.value, str) and v is not None:
                out[k.value] = v
        return out

    top = _dict_map(config_dict)
    if "gui_title" in top:
        summary.gui_title = _ast_node_to_str(top["gui_title"])

    if "windows" in top and isinstance(top["windows"], ast.Dict):
        win = _dict_map(top["windows"])
        if "exe" in win:
            exe_node = win["exe"]
            if isinstance(exe_node, (ast.List, ast.Tuple)):
                summary.exe_targets = [_ast_node_to_str(e) for e in exe_node.elts]
            else:
                summary.exe_targets = [_ast_node_to_str(exe_node)]
        if "capture_method" in win:
            cm_node = win["capture_method"]
            summary.capture_is_sequence = isinstance(cm_node, (ast.List, ast.Tuple))
            if isinstance(cm_node, (ast.List, ast.Tuple)):
                summary.capture_methods = [_ast_node_to_str(e) for e in cm_node.elts]
            else:
                summary.capture_methods = [_ast_node_to_str(cm_node)]
        if "interaction" in win:
            in_node = win["interaction"]
            summary.interaction_is_sequence = isinstance(in_node, (ast.List, ast.Tuple))
            if isinstance(in_node, (ast.List, ast.Tuple)):
                summary.interactions = [_ast_node_to_str(e) for e in in_node.elts]
            else:
                summary.interactions = [_ast_node_to_str(in_node)]

    for field_key, attr_name in (
        ("onetime_tasks", "onetime_tasks"),
        ("trigger_tasks", "trigger_tasks"),
        ("custom_tabs", "custom_tabs"),
    ):
        node = top.get(field_key)
        if isinstance(node, (ast.List, ast.Tuple)):
            parsed_items: list[str] = []
            for elt in node.elts:
                if isinstance(elt, (ast.List, ast.Tuple)) and len(elt.elts) >= 2:
                    parsed_items.append(f"{_ast_node_to_str(elt.elts[0])}:{_ast_node_to_str(elt.elts[1])}")
                else:
                    parsed_items.append(_ast_node_to_str(elt))
            setattr(summary, attr_name, parsed_items)

    if "template_matching" in top and isinstance(top["template_matching"], ast.Dict):
        tm = _dict_map(top["template_matching"])
        if "coco_feature_json" in tm:
            summary.coco_feature_json = _ast_node_to_str(tm["coco_feature_json"])
        if "template_folder" in tm:
            summary.template_folder = _ast_node_to_str(tm["template_folder"])

    return summary


def probe_tcp_alive(host: str, port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def find_live_mcp_urls(repo_dir: Path) -> list[str]:
    conn_dir = repo_dir / "logs" / "mcp" / "connections"
    candidates: list[Path] = []
    if conn_dir.is_dir():
        candidates.extend(sorted(conn_dir.glob("*.json")))
    fallback = repo_dir / "logs" / "mcp" / "connection.json"
    if fallback.is_file():
        candidates.append(fallback)
    urls: list[str] = []
    seen: set[str] = set()
    for p in candidates:
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
            url = str(rec.get("url", ""))
            m = re.match(r"^http://(127\.0\.0\.1|localhost):(\d+)/mcp$", url)
            if m and url not in seen and probe_tcp_alive(m.group(1), int(m.group(2))):
                seen.add(url)
                urls.append(url)
        except Exception:
            continue
    return urls


def inspect_project(repo_dir: Path) -> ProjectProfile | None:
    repo_dir = repo_dir.resolve()
    if not repo_dir.is_dir() or repo_dir.name == "ok-harness":
        return None

    pkg_json = repo_dir / "package.json"
    if pkg_json.is_file():
        try:
            pkg = json.loads(pkg_json.read_text(encoding="utf-8"))
            if "ok-script-toolkit" in str(pkg.get("name", "")).lower():
                is_wt, common = _inspect_git_worktree(repo_dir)
                skills_dir = repo_dir / ".agents" / "skills"
                local_skills = sorted(p.name for p in skills_dir.iterdir() if (p / "SKILL.md").is_file()) if skills_dir.is_dir() else []
                return ProjectProfile(
                    name=repo_dir.name,
                    path=str(repo_dir),
                    kind="ok-script-ide-toolkit",
                    is_worktree=is_wt,
                    git_common_dir=common,
                    ok_script_version=str(pkg.get("version", "")),
                    ok_script_extras=[],
                    generation="ide-toolkit",
                    ui_stack="VS Code Webview + JetBrains Swing/Kotlin",
                    ocr_stack=None,
                    pyappify_version=None,
                    has_uv_lock=False,
                    has_pyappify_yml=False,
                    has_toolkit_json=False,
                    has_agents_md=(repo_dir / "AGENTS.md").is_file(),
                    venv_python=None,
                    local_skills=local_skills,
                    config_summary=TaskConfigSummary(),
                    live_mcp_urls=[],
                )
        except Exception:
            pass

    if (repo_dir / "build.ps1").is_file() and repo_dir.name.lower().startswith("ok-ap-lite"):
        is_wt, common = _inspect_git_worktree(repo_dir)
        venv_py = repo_dir / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        return ProjectProfile(
            name=repo_dir.name,
            path=str(repo_dir),
            kind="ok-native-derivative",
            is_worktree=is_wt,
            git_common_dir=common,
            ok_script_version=None,
            ok_script_extras=[],
            generation="native-win32",
            ui_stack="Native Win32 Tray + Glass HUD Capsule (C++/Zig)",
            ocr_stack="Native PP-OCR + OpenCV (.okpkg)",
            pyappify_version=None,
            has_uv_lock=(repo_dir / "uv.lock").is_file(),
            has_pyappify_yml=False,
            has_toolkit_json=False,
            has_agents_md=(repo_dir / "AGENTS.md").is_file(),
            venv_python=str(venv_py) if venv_py.exists() else None,
            local_skills=[],
            config_summary=TaskConfigSummary(),
            live_mcp_urls=[],
        )

    pyproject_deps = _extract_deps_from_pyproject(repo_dir / "pyproject.toml")
    all_deps = pyproject_deps if pyproject_deps else _extract_deps_from_requirements(repo_dir)

    ok_ver: str | None = None
    ok_extras: list[str] = []
    for d in all_deps:
        m = OK_DEP_RE.match(d.strip())
        if m:
            if m.group(1):
                ok_extras = [x.strip() for x in m.group(1).split(",") if x.strip()]
            ok_ver = m.group(2)
            break

    cfg_summary = parse_config_py(repo_dir)
    has_toolkit = (repo_dir / "ok-script-toolkit.json").is_file()
    has_pyappify = (repo_dir / "pyappify.yml").is_file()

    if ok_ver is None and cfg_summary.config_module is None and not has_toolkit and not has_pyappify:
        return None

    dep_lower = " | ".join(all_deps).lower()
    has_fluent = "fluent-widgets" in dep_lower
    has_minimal = "ok-pyside-minimal" in dep_lower or ("qt" in ok_extras and _parse_version_tuple(ok_ver)[0] >= 3)
    if _parse_version_tuple(ok_ver)[0] >= 3 and has_fluent:
        ui_stack = "ok.ui.qt.kit + Legacy Fluent Skin (Hybrid)"
    elif _parse_version_tuple(ok_ver)[0] >= 3 or has_minimal:
        ui_stack = "ok.ui.qt.kit (ok-pyside-minimal)"
    elif has_fluent:
        ui_stack = "PySide6-Fluent-Widgets"
    else:
        ui_stack = "Headless / Default"

    ocr_stack: str | None = None
    for pat in (r"(onnxocr-ppocrv\d+(?:\[[^\]]+\])?(?:==[0-9.]+)?)", r"(rapidocr[^\s,;]*)", r"(paddleocr[^\s,;]*)"):
        om = re.search(pat, dep_lower)
        if om:
            ocr_stack = om.group(1)
            break

    pyappify_ver: str | None = None
    pm = re.search(r"pyappify(?:\[[^\]]+\])?\s*(?:==|>=)\s*([0-9A-Za-z._-]+)", dep_lower)
    if pm:
        pyappify_ver = pm.group(1)

    is_wt, common = _inspect_git_worktree(repo_dir)
    venv_py = repo_dir / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    skills_dir = repo_dir / ".agents" / "skills"
    local_skills = sorted(p.name for p in skills_dir.iterdir() if (p / "SKILL.md").is_file()) if skills_dir.is_dir() else []

    return ProjectProfile(
        name=repo_dir.name,
        path=str(repo_dir),
        kind="ok-script-worktree" if is_wt else "ok-script-app",
        is_worktree=is_wt,
        git_common_dir=common,
        ok_script_version=ok_ver,
        ok_script_extras=ok_extras,
        generation=classify_generation(ok_ver),
        ui_stack=ui_stack,
        ocr_stack=ocr_stack,
        pyappify_version=pyappify_ver,
        has_uv_lock=(repo_dir / "uv.lock").is_file(),
        has_pyappify_yml=has_pyappify,
        has_toolkit_json=has_toolkit,
        has_agents_md=(repo_dir / "AGENTS.md").is_file(),
        venv_python=str(venv_py) if venv_py.exists() else None,
        local_skills=local_skills,
        config_summary=cfg_summary,
        live_mcp_urls=find_live_mcp_urls(repo_dir),
    )


def discover_workspace(workspace_dir: str | Path) -> list[ProjectProfile]:
    root = Path(workspace_dir).resolve()
    if not root.exists():
        return []
    direct = inspect_project(root)
    if direct is not None:
        return [direct]

    profiles: list[ProjectProfile] = []
    for child in sorted(root.iterdir(), key=lambda p: p.name.lower()):
        if not child.is_dir() or child.name.startswith((".", "_")):
            continue
        prof = inspect_project(child)
        if prof is not None:
            profiles.append(prof)
    return profiles
