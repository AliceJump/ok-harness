"""Deep Workspace AST Task Registry, Convention Resolution Chain, Source Reader with Ghost Inlay Hints, and Git Diff Inspector."""

from __future__ import annotations

import ast
import json
import re
import subprocess
import warnings
from pathlib import Path
from typing import Any

from ok_harness.discovery import inspect_project
from ok_harness.workspace_assets import index_lang_and_ocr, index_templates, safe_resolve_in_repo

LANG_REF_RE = re.compile(r"\bself\.lang\.([A-Za-z0-9_]+)\.([A-Za-z0-9_]+)\b")
TPL_REF_RE = re.compile(r"\b(?:fL|FeatureList|Labels)\.([A-Za-z_][A-Za-z0-9_]*)\b")


def _module_to_rel_path(repo: Path, module_name: str) -> str | None:
    clean = module_name.strip().strip("\"'")
    if not clean:
        return None
    rel_py = Path(*clean.split(".")).with_suffix(".py")
    if (repo / rel_py).is_file():
        return str(rel_py).replace("\\", "/")
    rel_init = Path(*clean.split(".")) / "__init__.py"
    if (repo / rel_init).is_file():
        return str(rel_init).replace("\\", "/")
    return None


def _literal_preview(node: ast.AST) -> Any:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            return ast.literal_eval(node)
    except Exception:
        return ast.unparse(node) if hasattr(ast, "unparse") else "<expr>"


def _inspect_task_class_file(repo: Path, rel_path: str, class_name: str, kind: str) -> dict[str, Any]:
    full = repo / rel_path
    info: dict[str, Any] = {
        "kind": kind,
        "class_name": class_name,
        "rel_path": rel_path,
        "line": 1,
        "doc": "",
        "name_label": class_name,
        "description_label": "",
        "default_config": {},
        "migrations": {},
        "templates_used": [],
        "lang_keys_used": [],
    }
    if not full.is_file():
        return info
    try:
        src = full.read_text(encoding="utf-8-sig", errors="replace")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            tree = ast.parse(src, filename=str(full))
    except Exception:
        return info

    info["templates_used"] = sorted(set(TPL_REF_RE.findall(src)))[:24]
    info["lang_keys_used"] = sorted({f"{m}.{k}" for m, k in LANG_REF_RE.findall(src)})[:24]

    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            info["line"] = node.lineno
            info["doc"] = (ast.get_docstring(node) or "").strip().splitlines()[0] if ast.get_docstring(node) else ""
            for sub in ast.walk(node):
                if isinstance(sub, ast.Assign):
                    for t in sub.targets:
                        attr = (
                            t.attr
                            if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == "self"
                            else (t.id if isinstance(t, ast.Name) else None)
                        )
                        if attr == "name" and isinstance(sub.value, ast.Constant) and isinstance(sub.value.value, str):
                            info["name_label"] = sub.value.value
                        elif attr == "description" and isinstance(sub.value, ast.Constant) and isinstance(sub.value.value, str):
                            info["description_label"] = sub.value.value
                        elif attr == "default_config" and isinstance(sub.value, ast.Dict):
                            for k, v in zip(sub.value.keys, sub.value.values, strict=False):
                                if isinstance(k, ast.Constant) and isinstance(k.value, str) and v is not None:
                                    info["default_config"][k.value] = _literal_preview(v)
                        elif attr == "config_key_migrations" and isinstance(sub.value, ast.Dict):
                            for k, v in zip(sub.value.keys, sub.value.values, strict=False):
                                if isinstance(k, ast.Constant) and isinstance(k.value, str) and v is not None:
                                    info["migrations"][k.value] = _literal_preview(v)
                elif (
                    isinstance(sub, ast.Call)
                    and isinstance(sub.func, ast.Attribute)
                    and sub.func.attr == "update"
                    and isinstance(sub.func.value, ast.Attribute)
                    and sub.func.value.attr == "default_config"
                ):
                    for arg in sub.args:
                        if isinstance(arg, ast.Dict):
                            for k, v in zip(arg.keys, arg.values, strict=False):
                                if isinstance(k, ast.Constant) and isinstance(k.value, str) and v is not None:
                                    info["default_config"][k.value] = _literal_preview(v)
            break
    return info


def resolve_convention_chain(repo: Path) -> list[dict[str, str]]:
    """Resolve active conventions with transparent layer provenance (ok-script-toolkit.json > config.py > default)."""
    prof = inspect_project(repo)
    cs = prof.config_summary if prof else None
    tk: dict[str, Any] = {}
    tk_path = repo / "ok-script-toolkit.json"
    if tk_path.is_file():
        try:
            tk = json.loads(tk_path.read_text(encoding="utf-8-sig"))
        except Exception:
            tk = {}

    rows: list[dict[str, str]] = []

    def _add(key: str, label: str, tk_val: str | None, cfg_val: str | None, default_val: str) -> None:
        if tk_val:
            rows.append({"key": key, "label": label, "value": tk_val, "source": "toolkit.json"})
        elif cfg_val:
            rows.append({"key": key, "label": label, "value": cfg_val, "source": "config.py"})
        else:
            rows.append({"key": key, "label": label, "value": default_val, "source": "默认"})

    tpl_cfg = tk.get("templates") if isinstance(tk.get("templates"), dict) else {}
    le_cfg = tk.get("labelEnum") if isinstance(tk.get("labelEnum"), dict) else {}
    i18n_cfg = tk.get("i18n") if isinstance(tk.get("i18n"), dict) else {}

    _add("config_module", "配置入口", None, cs.config_module if cs else None, "src.config:config")
    _add(
        "exe_targets",
        "客户端进程",
        None,
        ", ".join(cs.exe_targets) if cs and cs.exe_targets else None,
        "(未声明)",
    )
    _add(
        "capture_method",
        "窗口捕获",
        None,
        f"{', '.join(cs.capture_methods)} ({'list ✓' if cs.capture_is_sequence else 'scalar ⚠'})" if cs and cs.capture_methods else None,
        "WGC, BitBlt (list ✓)",
    )
    _add(
        "interaction",
        "输入驱动",
        None,
        f"{', '.join(cs.interactions)} ({'list ✓' if cs.interaction_is_sequence else 'scalar ⚠'})" if cs and cs.interactions else None,
        "PostMessage (list ✓)",
    )
    _add(
        "coco_annotations",
        "运行时 COCO",
        tpl_cfg.get("cocoAnnotations"),
        cs.coco_feature_json if cs else None,
        "assets/coco_annotations.json",
    )
    _add(
        "template_folder",
        "Split 目录",
        None,
        cs.template_folder if cs else None,
        "assets/templates",
    )
    _add("ok_templates_dir", "标注源图", tpl_cfg.get("directory"), None, "ok_templates")
    _add("label_enum", "模板枚举", le_cfg.get("path"), None, "FeatureList.py")
    _add("lang_dir", "self.lang", i18n_cfg.get("langDirectory"), None, "assets/lang")
    _add("po_dir", "PO 词库", i18n_cfg.get("poDirectory"), None, "i18n")
    return rows


def read_git_status_and_diff(project_dir: str | Path, rel_path: str | None = None) -> dict[str, Any]:
    repo = Path(project_dir).resolve()
    branch = "detached"
    dirty_files: list[dict[str, str]] = []
    try:
        st = subprocess.run(
            ["git", "-C", str(repo), "status", "--porcelain=v1", "-b"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
            check=False,
        )
        for idx, line in enumerate(st.stdout.splitlines()):
            if idx == 0 and line.startswith("## "):
                branch = line[3:].split("...")[0].strip()
            elif len(line) >= 4:
                code = line[:2].strip() or "M"
                fpath = line[3:].strip().strip('"')
                if " -> " in fpath:
                    fpath = fpath.split(" -> ", 1)[1]
                dirty_files.append({"status": code, "path": fpath})
    except OSError:
        pass

    diff_cmd = ["git", "-C", str(repo), "diff", "--no-color"]
    if rel_path:
        safe_resolve_in_repo(repo, rel_path)
        diff_cmd.extend(["--", rel_path])
    diff_text = ""
    try:
        df = subprocess.run(
            diff_cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
        diff_text = df.stdout[:120_000]
    except OSError:
        pass

    return {
        "project": repo.name,
        "branch": branch,
        "clean": len(dirty_files) == 0,
        "dirty_count": len(dirty_files),
        "dirty_files": dirty_files[:80],
        "diff": diff_text,
    }


def inspect_workspace_overview(project_dir: str | Path) -> dict[str, Any]:
    """Build high-density engineering overview of an ok-script repository: tasks, config schemas, conventions, and Git health."""
    repo = Path(project_dir).resolve()
    prof = inspect_project(repo)
    git_info = read_git_status_and_diff(repo)
    if prof is None:
        return {"ok": False, "error": f"未识别为 ok-script 相关项目: {repo.name}", "git": git_info}

    tasks: list[dict[str, Any]] = []
    cs = prof.config_summary
    for kind, raw_list in (
        ("onetime", cs.onetime_tasks),
        ("trigger", cs.trigger_tasks),
        ("tab", cs.custom_tabs),
    ):
        for entry in raw_list:
            if ":" in entry:
                mod_name, cls_name = entry.split(":", 1)
                rel_py = _module_to_rel_path(repo, mod_name)
                if rel_py:
                    tasks.append(_inspect_task_class_file(repo, rel_py, cls_name, kind))
                else:
                    tasks.append(
                        {
                            "kind": kind,
                            "class_name": cls_name,
                            "rel_path": mod_name,
                            "line": 1,
                            "doc": "",
                            "name_label": cls_name,
                            "description_label": "",
                            "default_config": {},
                            "migrations": {},
                            "templates_used": [],
                            "lang_keys_used": [],
                        }
                    )

    quick_files: list[str] = []
    for cand in ("src/config.py", "config.py", "pyproject.toml", "pyappify.yml", "ok-script-toolkit.json", "AGENTS.md", "README.md", "build.ps1"):
        if (repo / cand).is_file():
            quick_files.append(cand)
    for t in tasks:
        rp = t["rel_path"]
        if rp.endswith(".py") and rp not in quick_files:
            quick_files.append(rp)

    return {
        "ok": True,
        "profile": prof.to_dict(),
        "git": {
            "branch": git_info["branch"],
            "clean": git_info["clean"],
            "dirty_count": git_info["dirty_count"],
            "dirty_files": git_info["dirty_files"],
        },
        "conventions": resolve_convention_chain(repo),
        "tasks": tasks,
        "quick_files": quick_files[:60],
    }


def read_source_with_inlay_hints(project_dir: str | Path, rel_path: str, max_lines: int = 650) -> dict[str, Any]:
    """Read a workspace text file and attach ok-script-toolkit style Ghost Inlay Hints for `self.lang` and `fL.` references."""
    repo = Path(project_dir).resolve()
    target = safe_resolve_in_repo(repo, rel_path)
    if not target.is_file():
        return {"ok": False, "error": f"文件不存在: {rel_path}"}

    raw_text = target.read_text(encoding="utf-8-sig", errors="replace")
    all_lines = raw_text.splitlines()
    shown_lines = all_lines[:max_lines]

    inlay_by_line: dict[str, list[dict[str, Any]]] = {}
    if target.suffix.lower() == ".py":
        lang_idx = {it["expr"]: it for it in index_lang_and_ocr(repo, limit=1500)["items"]}
        tpl_idx = {it["name"]: it for it in index_templates(repo, limit=1500)["items"]}

        for idx, line in enumerate(shown_lines, 1):
            hints: list[dict[str, Any]] = []
            for mod, key in LANG_REF_RE.findall(line):
                expr = f"self.lang.{mod}.{key}"
                entry = lang_idx.get(expr)
                if entry:
                    vals = entry.get("values") or {}
                    preview = vals.get("zh_CN") or vals.get("en_US") or next(iter(vals.values()), "")
                    wrapped = f"~{preview}~" if entry.get("kind") == "pattern" else f"「{preview}」"
                    hints.append(
                        {
                            "kind": "lang",
                            "expr": expr,
                            "badge": wrapped,
                            "locales": vals,
                        }
                    )
                else:
                    hints.append({"kind": "lang_missing", "expr": expr, "badge": "⚠ 未定义语言键"})

            for tname in TPL_REF_RE.findall(line):
                tentry = tpl_idx.get(tname)
                if tentry:
                    bw, bh = tentry["bbox"][2], tentry["bbox"][3]
                    hints.append(
                        {
                            "kind": "tpl",
                            "expr": f"fL.{tname}",
                            "name": tname,
                            "badge": f"fL.{tname} ({bw}×{bh})",
                            "image_rel": tentry["image_rel"],
                            "bbox": tentry["bbox"],
                            "format": tentry["format"],
                        }
                    )
            if hints:
                inlay_by_line[str(idx)] = hints

    return {
        "ok": True,
        "rel_path": str(target.relative_to(repo)).replace("\\", "/"),
        "total_lines": len(all_lines),
        "truncated": len(all_lines) > max_lines,
        "lines": shown_lines,
        "inlay_hints": inlay_by_line,
    }
