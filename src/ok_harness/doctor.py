"""Static & environment doctor for ok-script 1.x / 2.x / 3.x repositories and migrations."""

from __future__ import annotations

import ast
import json
import re
import subprocess
import warnings
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from ok_harness.discovery import OK_DEP_RE, _parse_version_tuple, inspect_project

SPLIT_TEMPLATE_RE = re.compile(r"^.+_\d+x\d+_\d+_\d+\.png$", re.IGNORECASE)


@dataclass
class Finding:
    rule_id: str
    severity: str  # ERROR | WARN | INFO
    message: str
    location: str | None = None
    remediation: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _list_site_dist_infos(venv_python: str) -> dict[str, str]:
    py_path = Path(venv_python)
    site_packages = py_path.parent.parent / "Lib" / "site-packages"
    if not site_packages.is_dir():
        for cand in py_path.parent.parent.glob("lib/python*/site-packages"):
            site_packages = cand
            break
    dists: dict[str, str] = {}
    if not site_packages.is_dir():
        return dists
    for entry in site_packages.iterdir():
        if entry.name.endswith(".dist-info"):
            stem = entry.name[: -len(".dist-info")]
            if "-" in stem:
                pkg, ver = stem.rsplit("-", 1)
                norm = re.sub(r"[-_.]+", "-", pkg).lower()
                dists[norm] = ver
    return dists


def _check_venv_and_collisions(repo: Path, findings: list[Finding], pinned_ok: str | None) -> None:
    venv_py = repo / ".venv" / "Scripts" / "python.exe"
    if not venv_py.exists():
        venv_py = repo / ".venv" / "bin" / "python"
    if not venv_py.exists():
        findings.append(
            Finding(
                rule_id="ENV-VENV",
                severity="WARN",
                message="未检测到仓库本地 `.venv` 虚拟环境。",
                location=str(repo / ".venv"),
                remediation="执行 `uv sync` 或使用目标 Python 3.12 创建 `.venv`。",
            )
        )
        return

    dists = _list_site_dist_infos(str(venv_py))
    installed_ok = dists.get("ok-script")
    if pinned_ok and installed_ok and installed_ok != pinned_ok:
        findings.append(
            Finding(
                rule_id="ENV-OK-DRIFT",
                severity="ERROR",
                message=f"`.venv` 中安装的 `ok-script=={installed_ok}` 与项目声明的 `{pinned_ok}` 不一致。",
                location=str(venv_py),
                remediation="在仓库根目录执行 `uv sync` 或重新同步锁定依赖。",
            )
        )

    qt_pkgs = [k for k in ("ok-pyside-minimal", "pyside6", "pyside6-essentials", "pyside6-addons") if k in dists]
    if "ok-pyside-minimal" in qt_pkgs and len(qt_pkgs) > 1:
        findings.append(
            Finding(
                rule_id="ENV-QT-COLLISION",
                severity="ERROR",
                message=f"`.venv` 同时存在冲突的 Qt 发行包：{', '.join(f'{k}=={dists[k]}' for k in qt_pkgs)}，它们共用 `Lib/site-packages/PySide6` 目录会导致二进制损坏。",
                location=str(venv_py),
                remediation="卸载 `PySide6` / `PySide6-Essentials` / `PySide6-Addons` 并重建虚拟环境后再安装 `ok-pyside-minimal`。",
            )
        )
    elif _parse_version_tuple(pinned_ok or installed_ok)[0] >= 3 and "pyside6-fluent-widgets" in dists:
        findings.append(
            Finding(
                rule_id="ENV-QT-HYBRID",
                severity="INFO",
                message=f"项目运行在 `ok-script {pinned_ok or installed_ok}` (3.x `ok.ui.qt.kit`)，同时保留了 `{dists['pyside6-fluent-widgets']}` Fluent 混合皮肤栈。",
                location=str(repo / "pyproject.toml"),
                remediation="若需裁剪约 200MB 安装体积，可将剩余自定义 Tab 全部迁移至 `ok.ui.qt.kit` 并切换为 `ok-pyside-minimal`。",
            )
        )

    cv_pkgs = [k for k in dists if k.startswith("opencv-")]
    if len(cv_pkgs) > 1:
        findings.append(
            Finding(
                rule_id="ENV-OPENCV-DUP",
                severity="ERROR",
                message=f"`.venv` 同时安装了多个 OpenCV 变体：{', '.join(cv_pkgs)}，会互相覆盖 `cv2` 命名空间。",
                location=str(venv_py),
                remediation="仅保留唯一一个 OpenCV 变体（如 `opencv-python` 或 `opencv-python-headless`）。",
            )
        )


def _check_config_traps(repo: Path, findings: list[Finding], pinned_ok: str | None) -> None:
    prof = inspect_project(repo)
    if prof is None or prof.config_summary.config_module is None:
        return
    cs = prof.config_summary
    is_v3 = _parse_version_tuple(pinned_ok)[0] >= 3
    if cs.interaction_is_sequence is False:
        findings.append(
            Finding(
                rule_id="CFG-SEQUENCE-TRAP",
                severity="ERROR" if is_v3 else "WARN",
                message=f"`windows.interaction` 配置为标量 `{cs.interactions}` 而非列表 `list`；在 ok-script 3.x Qt「捕获」设置页中调用 `len()` 会触发 `TypeError`。",
                location=cs.config_module,
                remediation="将 `windows['interaction']` 改为列表形式，例如 `[GfInteraction]`。",
            )
        )
    if cs.capture_is_sequence is False:
        findings.append(
            Finding(
                rule_id="CFG-SEQUENCE-TRAP",
                severity="WARN",
                message=f"`windows.capture_method` 配置为标量 `{cs.capture_methods}` 而非列表 `list`。",
                location=cs.config_module,
                remediation="建议统一使用列表形式，例如 `['WGC', 'BitBlt_RenderFull']`。",
            )
        )


def _check_pyappify_sync(repo: Path, findings: list[Finding], pinned_ok: str | None) -> None:
    pyappify_yml = repo / "pyappify.yml"
    if not pyappify_yml.is_file() or not pinned_ok:
        return
    raw = pyappify_yml.read_text(encoding="utf-8-sig", errors="replace")
    req_files = set(re.findall(r'requirements\s*:\s*["\']?([^"\'\r\n#]+)["\']?', raw))
    has_no_deps = "--no-deps" in raw
    for req_rel in sorted(req_files):
        req_path = repo / req_rel.strip()
        if not req_path.is_file():
            findings.append(
                Finding(
                    rule_id="PYAPPIFY-SYNC",
                    severity="ERROR",
                    message=f"`pyappify.yml` 引用的锁定依赖文件 `{req_rel}` 不存在。",
                    location=str(pyappify_yml),
                )
            )
            continue
        req_ok: str | None = None
        for line in req_path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            m = OK_DEP_RE.match(s)
            if m:
                req_ok = m.group(2)
                break
        if req_ok and req_ok != pinned_ok:
            findings.append(
                Finding(
                    rule_id="PYAPPIFY-SYNC",
                    severity="ERROR",
                    message=f"`{req_rel}` 中锁定的 `ok-script=={req_ok}` 与 `pyproject.toml` 的 `{pinned_ok}` 不一致（`--no-deps={has_no_deps}` 安装器将部署旧版框架）。",
                    location=str(req_path),
                    remediation="使用项目的锁定导出脚本或 `uv export` 重新生成 `requirements.txt`。",
                )
            )


def _check_templates(repo: Path, findings: list[Finding]) -> None:
    for rel_dir in ("assets/templates", "ok_tasks/assets/templates"):
        tdir = repo / rel_dir
        if not tdir.is_dir():
            continue
        bad_names = [
            p.name for p in tdir.iterdir() if p.is_file() and (p.suffix.lower() != ".png" or not SPLIT_TEMPLATE_RE.match(p.name))
        ]
        if bad_names:
            sample = ", ".join(bad_names[:5])
            findings.append(
                Finding(
                    rule_id="TPL-SPLIT-GEOM",
                    severity="ERROR",
                    message=f"`{rel_dir}` 中发现 {len(bad_names)} 个不符合 Split 模板几何命名契约 (`<name>_<W>x<H>_<x>_<y>.png`) 的文件：{sample}",
                    location=str(tdir),
                    remediation="禁止手裁 PNG 放入 `templates/`；应通过 `CocoTemplateStore` + `generate_templates` 或 ok-script Toolkit 导出。",
                )
            )

    for coco_rel in ("assets/coco_annotations.json", "ok_templates/coco_annotations.json"):
        coco_path = repo / coco_rel
        if coco_path.is_file():
            try:
                data = json.loads(coco_path.read_text(encoding="utf-8-sig"))
                if not isinstance(data, dict) or "images" not in data or "annotations" not in data:
                    findings.append(
                        Finding(
                            rule_id="TPL-COCO-JSON",
                            severity="ERROR",
                            message=f"`{coco_rel}` 缺少标准 COCO `images` 或 `annotations` 顶层字段。",
                            location=str(coco_path),
                        )
                    )
            except ValueError as exc:
                findings.append(
                    Finding(
                        rule_id="TPL-COCO-JSON",
                        severity="ERROR",
                        message=f"`{coco_rel}` JSON 解析失败（注意：`CocoTemplateStore.load()` 会将损坏 JSON 静默视为空库！）：{exc}",
                        location=str(coco_path),
                    )
                )


def ast_str_or_raw(token: str) -> str:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            val = ast.literal_eval(token)
        return val if isinstance(val, str) else token
    except Exception:
        return token.strip('"')


def _parse_po_msgids(po_path: Path) -> list[str]:
    msgids: list[str] = []
    lines = po_path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if line.startswith("msgid "):
            parts = [ast_str_or_raw(line[len("msgid ") :].strip())]
            i += 1
            while i < len(lines) and lines[i].strip().startswith('"'):
                parts.append(ast_str_or_raw(lines[i].strip()))
                i += 1
            full = "".join(parts)
            if full:
                msgids.append(full)
            continue
        i += 1
    return msgids


def _check_i18n_and_ocr_fix(repo: Path, findings: list[Finding]) -> None:
    i18n_dir = repo / "i18n"
    if i18n_dir.is_dir():
        for po_path in sorted(i18n_dir.glob("*/LC_MESSAGES/*.po")):
            msgids = _parse_po_msgids(po_path)
            seen: set[str] = set()
            dups: list[str] = []
            for m in msgids:
                if m in seen and m not in dups:
                    dups.append(m)
                seen.add(m)
            if dups:
                findings.append(
                    Finding(
                        rule_id="I18N-DUP-MSGID",
                        severity="ERROR",
                        message=f"`{po_path.relative_to(repo)}` 存在 {len(dups)} 个重复 `msgid`（例如 `{dups[0][:40]}`）。",
                        location=str(po_path),
                        remediation="合并或移除重复 `msgid` 后重新编译 `.mo`。",
                    )
                )
            mo_path = po_path.with_suffix(".mo")
            if not mo_path.is_file():
                findings.append(
                    Finding(
                        rule_id="I18N-MO-MISSING",
                        severity="WARN",
                        message=f"`{po_path.relative_to(repo)}` 缺少编译产物 `{mo_path.name}`。",
                        location=str(po_path),
                        remediation="运行项目的 i18n 编译脚本生成 `.mo` 文件。",
                    )
                )
            elif mo_path.stat().st_mtime + 1.0 < po_path.stat().st_mtime:
                findings.append(
                    Finding(
                        rule_id="I18N-MO-STALE",
                        severity="WARN",
                        message=f"`{mo_path.relative_to(repo)}` 修改时间早于 `{po_path.name}`，运行时可能加载旧翻译。",
                        location=str(mo_path),
                        remediation="重新编译 `.po` -> `.mo`。",
                    )
                )

    ocr_fix_path = repo / "assets" / "ocr_fix" / "ocr_text_fix.json"
    if ocr_fix_path.is_file():
        try:
            fix_map = json.loads(ocr_fix_path.read_text(encoding="utf-8-sig"))
            if isinstance(fix_map, dict):
                bad_pairs = [(k, v) for k, v in fix_map.items() if not isinstance(v, str) or len(str(k)) != len(v)]
                if bad_pairs:
                    k0, v0 = bad_pairs[0]
                    findings.append(
                        Finding(
                            rule_id="OCR-FIX-LEN",
                            severity="ERROR",
                            message=f"`ocr_text_fix.json` 存在 {len(bad_pairs)} 组长度不等的纠错映射（如 `{k0}` -> `{v0}`），违反 `OCR.fix_match_regex` 等长替换约束。",
                            location=str(ocr_fix_path),
                            remediation="确保 `ocr_text_fix.json` 中每组 `{错字: 正确字}` 字符长度严格一致。",
                        )
                    )
        except ValueError as exc:
            findings.append(
                Finding(
                    rule_id="OCR-FIX-JSON",
                    severity="ERROR",
                    message=f"`ocr_text_fix.json` JSON 解析失败：{exc}",
                    location=str(ocr_fix_path),
                )
            )


def _extract_task_config_keys_from_source(source: str) -> tuple[dict[str, set[str]], set[str]]:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        default_keys_by_class: dict[str, set[str]] = {}
        migrated_old_keys: set[str] = set()
        try:
            tree = ast.parse(source)
        except SyntaxError:
            return default_keys_by_class, migrated_old_keys

    def _collect_dict_str_keys(d: ast.AST) -> set[str]:
        out: set[str] = set()
        if isinstance(d, ast.Dict):
            for k in d.keys:
                if isinstance(k, ast.Constant) and isinstance(k.value, str):
                    out.add(k.value)
        elif isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and d.func.attr == "update":
            for arg in d.args:
                out.update(_collect_dict_str_keys(arg))
        return out

    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            cls_keys: set[str] = set()
            for sub in ast.walk(node):
                if isinstance(sub, ast.Assign):
                    for t in sub.targets:
                        t_name = (
                            t.attr
                            if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == "self"
                            else (t.id if isinstance(t, ast.Name) else None)
                        )
                        if t_name == "default_config":
                            cls_keys.update(_collect_dict_str_keys(sub.value))
                        elif t_name == "config_key_migrations":
                            migrated_old_keys.update(_collect_dict_str_keys(sub.value))
                elif (
                    isinstance(sub, ast.Call)
                    and isinstance(sub.func, ast.Attribute)
                    and sub.func.attr == "update"
                    and isinstance(sub.func.value, ast.Attribute)
                    and sub.func.value.attr == "default_config"
                ):
                    for arg in sub.args:
                        cls_keys.update(_collect_dict_str_keys(arg))
                elif (
                    isinstance(sub, ast.Assign)
                    and len(sub.targets) == 1
                    and isinstance(sub.targets[0], ast.Subscript)
                    and isinstance(sub.targets[0].value, ast.Attribute)
                    and sub.targets[0].value.attr == "default_config"
                    and isinstance(sub.targets[0].slice, ast.Constant)
                    and isinstance(sub.targets[0].slice.value, str)
                ):
                    cls_keys.add(sub.targets[0].slice.value)
            if cls_keys:
                default_keys_by_class[node.name] = cls_keys
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id in ("config_key_migrations", "DAILY_SPLIT_IMPORTS"):
                    for lit in ast.walk(node.value):
                        if isinstance(lit, ast.Constant) and isinstance(lit.value, str):
                            migrated_old_keys.add(lit.value)

    return default_keys_by_class, migrated_old_keys


def check_config_migrations_against_git(repo: Path, git_ref: str = "HEAD") -> list[Finding]:
    repo = repo.resolve()
    findings: list[Finding] = []
    tasks_root = repo / "src"
    if not tasks_root.is_dir():
        return findings

    curr_classes: dict[str, tuple[set[str], str]] = {}
    all_migrated: set[str] = set()
    for py_file in sorted(tasks_root.rglob("*.py")):
        src = py_file.read_text(encoding="utf-8-sig", errors="replace")
        cls_map, mig = _extract_task_config_keys_from_source(src)
        all_migrated.update(mig)
        for cname, keys in cls_map.items():
            prev = curr_classes.get(cname, (set(), str(py_file)))[0]
            curr_classes[cname] = (prev | keys, str(py_file.relative_to(repo)))

    try:
        ls_proc = subprocess.run(
            ["git", "-C", str(repo), "ls-tree", "-r", "--name-only", git_ref, "src"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
        )
        if ls_proc.returncode != 0:
            return findings
        old_files = [line.strip() for line in ls_proc.stdout.splitlines() if line.strip().endswith(".py")]
    except OSError:
        return findings

    old_classes: dict[str, set[str]] = {}
    for rel_path in old_files:
        show_proc = subprocess.run(
            ["git", "-C", str(repo), "show", f"{git_ref}:{rel_path}"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
        if show_proc.returncode == 0:
            cls_map, _ = _extract_task_config_keys_from_source(show_proc.stdout)
            for cname, keys in cls_map.items():
                old_classes.setdefault(cname, set()).update(keys)

    for cname, old_keys in sorted(old_classes.items()):
        if cname not in curr_classes:
            continue
        curr_keys, loc = curr_classes[cname]
        removed = sorted(k for k in (old_keys - curr_keys) if not k.startswith("_") and k not in all_migrated)
        if removed:
            findings.append(
                Finding(
                    rule_id="CFG-MIGRATION-GUARD",
                    severity="ERROR",
                    message=f"任务类 `{cname}` 相较 `{git_ref}` 移除了持久化配置键 {removed}，且未在 `config_key_migrations` / `DAILY_SPLIT_IMPORTS` 中登记；`Config.verify_config` 启动时将静默删除用户数据！",
                    location=loc,
                    remediation="在同一提交中补充 `config_key_migrations = {'旧键': '新键'}`（以及多账号覆盖迁移）并编写迁移单测。",
                )
            )
    return findings


def run_doctor(project_dir: str | Path, against_ref: str | None = None) -> dict[str, Any]:
    repo = Path(project_dir).resolve()
    prof = inspect_project(repo)
    findings: list[Finding] = []
    if prof is None:
        findings.append(
            Finding(
                rule_id="PRJ-NOT-OK",
                severity="ERROR",
                message=f"`{repo}` 未识别为 ok-script 相关仓库。",
                location=str(repo),
            )
        )
        return {"project": str(repo), "status": "error", "findings": [f.to_dict() for f in findings]}

    if prof.kind in ("ok-script-app", "ok-script-worktree"):
        _check_venv_and_collisions(repo, findings, prof.ok_script_version)
        _check_config_traps(repo, findings, prof.ok_script_version)
        _check_pyappify_sync(repo, findings, prof.ok_script_version)
        _check_templates(repo, findings)
        _check_i18n_and_ocr_fix(repo, findings)
        if against_ref:
            findings.extend(check_config_migrations_against_git(repo, against_ref))

    errors = sum(1 for f in findings if f.severity == "ERROR")
    warns = sum(1 for f in findings if f.severity == "WARN")
    status = "error" if errors else ("warn" if warns else "healthy")
    return {
        "project": prof.name,
        "path": prof.path,
        "kind": prof.kind,
        "ok_script_version": prof.ok_script_version,
        "generation": prof.generation,
        "ui_stack": prof.ui_stack,
        "status": status,
        "summary": {"errors": errors, "warnings": warns, "infos": len(findings) - errors - warns},
        "findings": [f.to_dict() for f in findings],
    }
