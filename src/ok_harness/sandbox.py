"""Zero-pollution sandbox smoke runner, skill aggregator, and safe unittest runner for ok-script projects."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from ok_harness.discovery import inspect_project

SMOKE_WORKER_CODE = r"""
import importlib
import importlib.metadata
import json
import os
import sys
from pathlib import Path

repo_dir = Path(sys.argv[1]).resolve()
sandbox_dir = Path(sys.argv[2]).resolve()
config_target = sys.argv[3]
check_ui = sys.argv[4] == "1"

sys.path.insert(0, str(repo_dir))
os.chdir(repo_dir)

mod_name, attr_name = config_target.split(":", 1) if ":" in config_target else (config_target, "config")
cfg_mod = importlib.import_module(mod_name)
raw_cfg = dict(getattr(cfg_mod, attr_name))

# Redirect mutable directories into temp sandbox so repo configs/ and screenshots/ remain untouched
cfg_sandbox = sandbox_dir / "configs"
shot_sandbox = sandbox_dir / "screenshots"
cfg_sandbox.mkdir(parents=True, exist_ok=True)
shot_sandbox.mkdir(parents=True, exist_ok=True)
raw_cfg["config_folder"] = str(cfg_sandbox)
raw_cfg["screenshots_folder"] = str(shot_sandbox)

import ok

ok_ver = importlib.metadata.version("ok-script")

def _verify_entries(entries):
    loaded = []
    errors = []
    for item in entries or []:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            m_name, c_name = item[0], item[1]
            try:
                m = importlib.import_module(m_name)
                getattr(m, c_name)
                loaded.append(f"{m_name}:{c_name}")
            except Exception as exc:
                errors.append({"entry": f"{m_name}:{c_name}", "error": f"{type(exc).__name__}: {exc}"})
    return loaded, errors

onetime_ok, onetime_err = _verify_entries(raw_cfg.get("onetime_tasks", []))
trigger_ok, trigger_err = _verify_entries(raw_cfg.get("trigger_tasks", []))
tabs_ok, tabs_err = _verify_entries(raw_cfg.get("custom_tabs", []))

ui_probe = {"checked": False}
if check_ui:
    try:
        from PySide6.QtWidgets import QApplication, QWidget
        app = QApplication.instance() or QApplication([])
        ui_probe["checked"] = True
        ui_probe["qpa_platform"] = app.platformName()
        try:
            from ok.ui.qt.kit import theme
            probe_root = QWidget()
            theme.install(probe_root)
            ui_probe["kit_theme_installed"] = True
            probe_root.deleteLater()
            ui_probe["kit_available"] = True
        except ImportError:
            ui_probe["kit_available"] = False
    except Exception as exc:
        ui_probe["error"] = f"{type(exc).__name__}: {exc}"

result = {
    "ok_script_installed": ok_ver,
    "gui_title": raw_cfg.get("gui_title"),
    "onetime_loaded": len(onetime_ok),
    "trigger_loaded": len(trigger_ok),
    "custom_tabs_loaded": len(tabs_ok),
    "import_errors": onetime_err + trigger_err + tabs_err,
    "ui_probe": ui_probe,
}
print("OK_HARNESS_SMOKE_JSON:" + json.dumps(result, ensure_ascii=False))
raise SystemExit(1 if result["import_errors"] else 0)
"""


def _parse_skill_frontmatter(md_path: Path) -> dict[str, str]:
    text = md_path.read_text(encoding="utf-8-sig", errors="replace")
    meta: dict[str, str] = {}
    lines = text.splitlines()
    if lines and lines[0].strip() == "---":
        for line in lines[1:]:
            if line.strip() == "---":
                break
            k, sep, v = line.partition(":")
            if sep:
                meta[k.strip()] = v.strip().strip('"').strip("'")
    return {
        "id": md_path.parent.name,
        "name": meta.get("name", md_path.parent.name),
        "description": meta.get("description", ""),
        "path": str(md_path),
    }


def list_all_skills(project_dir: str | Path) -> dict[str, Any]:
    repo = Path(project_dir).resolve()
    prof = inspect_project(repo)
    local_skills: list[dict[str, str]] = []
    sdir = repo / ".agents" / "skills"
    if sdir.is_dir():
        for md in sorted(sdir.glob("*/SKILL.md")):
            local_skills.append({**_parse_skill_frontmatter(md), "scope": "project-local"})

    framework_skills: list[dict[str, str]] = []
    if prof and prof.venv_python and Path(prof.venv_python).exists():
        code = (
            "import importlib.metadata, json, pathlib, runpy; "
            "ok_dir = pathlib.Path(importlib.metadata.distribution('ok-script').locate_file('ok')); "
            "sp = ok_dir / 'core' / 'skills.py'; "
            "print('OK_SKILLS:' + json.dumps(runpy.run_path(str(sp))['list_skills'](), ensure_ascii=False) if sp.is_file() else 'OK_SKILLS:[]')"
        )
        proc = subprocess.run(
            [prof.venv_python, "-X", "utf8", "-c", code],
            cwd=str(repo),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
        )
        for line in proc.stdout.splitlines():
            if line.startswith("OK_SKILLS:"):
                try:
                    raw_list = json.loads(line[len("OK_SKILLS:") :])
                    for item in raw_list:
                        framework_skills.append({**item, "scope": "ok-script-bundled"})
                except ValueError:
                    pass

    return {
        "project": repo.name,
        "path": str(repo),
        "agents_md": str(repo / "AGENTS.md") if (repo / "AGENTS.md").is_file() else None,
        "local_skills_count": len(local_skills),
        "framework_skills_count": len(framework_skills),
        "local_skills": local_skills,
        "framework_skills": framework_skills,
    }


def _git_status_snapshot(repo: Path) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "status", "--porcelain"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
        return proc.stdout if proc.returncode == 0 else None
    except OSError:
        return None


def run_sandbox_smoke(
    project_dir: str | Path,
    *,
    qpa: str = "offscreen",
    check_ui: bool = True,
    timeout_sec: int = 60,
) -> dict[str, Any]:
    repo = Path(project_dir).resolve()
    prof = inspect_project(repo)
    if prof is None:
        return {"ok": False, "error": f"`{repo}` 未识别为 ok-script 项目。"}
    if not prof.venv_python or not Path(prof.venv_python).exists():
        return {"ok": False, "project": prof.name, "error": "缺少 `.venv` Python 解释器。"}
    if not prof.config_summary.config_module:
        return {"ok": False, "project": prof.name, "error": "未找到 `src/config.py` 或 `config.py`。"}

    git_before = _git_status_snapshot(repo)
    started = time.monotonic()

    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    if qpa:
        env["QT_QPA_PLATFORM"] = qpa

    with tempfile.TemporaryDirectory(prefix="ok_harness_smoke_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        worker_script = tmp_path / "_smoke_worker.py"
        worker_script.write_text(SMOKE_WORKER_CODE, encoding="utf-8")

        try:
            proc = subprocess.run(
                [
                    prof.venv_python,
                    "-X",
                    "utf8",
                    str(worker_script),
                    str(repo),
                    str(tmp_path),
                    prof.config_summary.config_module,
                    "1" if check_ui else "0",
                ],
                cwd=str(tmp_path),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_sec,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "project": prof.name,
                "timed_out": True,
                "duration_sec": round(time.monotonic() - started, 2),
                "error": f"Smoke 验证在 {timeout_sec}s 后超时。",
            }

    git_after = _git_status_snapshot(repo)
    repo_clean_preserved = (git_before == git_after) if (git_before is not None and git_after is not None) else True

    smoke_payload: dict[str, Any] | None = None
    for line in proc.stdout.splitlines():
        if line.startswith("OK_HARNESS_SMOKE_JSON:"):
            try:
                smoke_payload = json.loads(line[len("OK_HARNESS_SMOKE_JSON:") :])
            except ValueError:
                pass

    return {
        "ok": proc.returncode == 0 and smoke_payload is not None and repo_clean_preserved,
        "project": prof.name,
        "exit_code": proc.returncode,
        "duration_sec": round(time.monotonic() - started, 2),
        "qpa_platform": qpa,
        "repo_clean_preserved": repo_clean_preserved,
        "details": smoke_payload,
        "stderr_tail": "\n".join(proc.stderr.splitlines()[-15:]) if proc.returncode != 0 else "",
    }


def run_safe_tests(
    project_dir: str | Path,
    *,
    target: str | None = None,
    start_dir: str = "tests",
    pattern: str = "Test*.py",
    timeout_sec: int = 180,
) -> dict[str, Any]:
    """Run project unittest safely without `-t` flag collision or `ok.test.RunTests` quit crash."""
    repo = Path(project_dir).resolve()
    prof = inspect_project(repo)
    if prof is None or not prof.venv_python or not Path(prof.venv_python).exists():
        return {"ok": False, "error": f"`{repo}` 缺少可用 `.venv` Python 解释器。"}

    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env.setdefault("QT_QPA_PLATFORM", "offscreen")

    if target:
        argv = [prof.venv_python, "-X", "utf8", "-m", "unittest", target, "-v"]
    else:
        argv = [
            prof.venv_python,
            "-X",
            "utf8",
            "-m",
            "unittest",
            "discover",
            "-s",
            start_dir,
            "-p",
            pattern,
            "--top-level-directory",
            str(repo),
        ]

    started = time.monotonic()
    try:
        proc = subprocess.run(
            argv,
            cwd=str(repo),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "project": prof.name,
            "timed_out": True,
            "duration_sec": round(time.monotonic() - started, 2),
            "error": f"测试运行超过 {timeout_sec}s 超时。",
        }

    combined = (proc.stdout + "\n" + proc.stderr).strip()
    tail = "\n".join(combined.splitlines()[-30:])
    return {
        "ok": proc.returncode == 0,
        "project": prof.name,
        "exit_code": proc.returncode,
        "duration_sec": round(time.monotonic() - started, 2),
        "command": argv,
        "output_tail": tail,
    }
