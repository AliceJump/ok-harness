"""Workspace asset indexer (self.lang, PO, COCO & Split templates), PNG cropper, and live ok-script MCP manager."""

from __future__ import annotations

import json
import os
import re
import struct
import subprocess
import time
import zlib
from pathlib import Path
from typing import Any

from ok_harness.discovery import inspect_project
from ok_harness.doctor import _parse_po_msgids
from ok_harness.mcp_bridge import discover_live_mcp_records, proxy_call_live_mcp

SPLIT_FILENAME_RE = re.compile(r"^(?P<name>.+)_(?P<w>\d+)x(?P<h>\d+)_(?P<x>\d+)_(?P<y>\d+)\.png$", re.IGNORECASE)

# Track managed `python -m ok mcp` child processes keyed by normalized repo path
_MANAGED_MCP_PROCS: dict[str, subprocess.Popen[str]] = {}


def safe_resolve_in_repo(repo_dir: Path, rel_path: str) -> Path:
    repo = repo_dir.resolve()
    candidate = (repo / rel_path).resolve()
    if os.path.commonpath([str(repo), str(candidate)]) != str(repo):
        raise PermissionError(f"路径越界被拒绝: {rel_path}")
    return candidate


def read_png_dimensions(png_path: Path) -> tuple[int, int] | None:
    try:
        with png_path.open("rb") as f:
            header = f.read(24)
        if len(header) >= 24 and header[:8] == b"\x89PNG\r\n\x1a\n" and header[12:16] == b"IHDR":
            w, h = struct.unpack(">II", header[16:24])
            return int(w), int(h)
    except OSError:
        pass
    return None


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def pure_python_crop_png(src_png: Path, dst_png: Path, x: int, y: int, w: int, h: int) -> None:
    """Pure-stdlib 8-bit RGB/RGBA PNG cropper fallback when target .venv lacks Pillow/ok-script."""
    raw = src_png.read_bytes()
    if raw[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("不是有效的 PNG 文件")
    pos = 8
    width = height = bit_depth = color_type = interlace = 0
    idat_chunks: list[bytes] = []
    while pos + 8 <= len(raw):
        length, ctype = struct.unpack(">I4s", raw[pos : pos + 8])
        chunk_data = raw[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            width, height, bit_depth, color_type, _, _, interlace = struct.unpack(">IIBBBBB", chunk_data)
        elif ctype == b"IDAT":
            idat_chunks.append(chunk_data)
        elif ctype == b"IEND":
            break

    if bit_depth != 8 or color_type not in (2, 6) or interlace != 0:
        raise ValueError(f"纯标准库裁剪仅支持 8-bit 非隔行 RGB/RGBA PNG (got depth={bit_depth}, type={color_type})")

    bpp = 3 if color_type == 2 else 4
    stride = width * bpp
    decompressed = zlib.decompress(b"".join(idat_chunks))

    rows: list[bytearray] = []
    offset = 0
    prev = bytearray(stride)
    for _ in range(height):
        ftype = decompressed[offset]
        offset += 1
        cur = bytearray(decompressed[offset : offset + stride])
        offset += stride
        if ftype == 1:
            for i in range(bpp, stride):
                cur[i] = (cur[i] + cur[i - bpp]) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                cur[i] = (cur[i] + prev[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                left = cur[i - bpp] if i >= bpp else 0
                cur[i] = (cur[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                left = cur[i - bpp] if i >= bpp else 0
                up = prev[i]
                up_left = prev[i - bpp] if i >= bpp else 0
                cur[i] = (cur[i] + _paeth(left, up, up_left)) & 0xFF
        rows.append(cur)
        prev = cur

    x0 = max(0, min(x, width - 1))
    y0 = max(0, min(y, height - 1))
    x1 = max(x0 + 1, min(x0 + w, width))
    y1 = max(y0 + 1, min(y0 + h, height))
    out_w = x1 - x0
    out_h = y1 - y0

    raw_out = bytearray()
    for ry in range(y0, y1):
        raw_out.append(0)  # Filter type 0 (None)
        raw_out.extend(rows[ry][x0 * bpp : x1 * bpp])

    def _chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I4s", len(payload), tag) + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", out_w, out_h, 8, color_type, 0, 0, 0)
    png_bytes = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(bytes(raw_out), 6)) + _chunk(b"IEND", b"")
    dst_png.parent.mkdir(parents=True, exist_ok=True)
    dst_png.write_bytes(png_bytes)


def index_lang_and_ocr(project_dir: str | Path, query: str = "", limit: int = 300) -> dict[str, Any]:
    repo = Path(project_dir).resolve()
    q = query.strip().lower()
    entries: list[dict[str, Any]] = []

    # 1. assets/lang/*.json -> self.lang.<module>.<key>
    lang_dir = repo / "assets" / "lang"
    if lang_dir.is_dir():
        for jf in sorted(lang_dir.glob("*.json")):
            mod_name = jf.stem
            try:
                data = json.loads(jf.read_text(encoding="utf-8-sig"))
            except Exception:
                continue
            if not isinstance(data, dict):
                continue
            for key, locales in data.items():
                if not isinstance(locales, dict):
                    continue
                values: dict[str, str] = {}
                kind = "string"
                for loc, node in locales.items():
                    if isinstance(node, dict):
                        if "pattern" in node:
                            kind = "pattern"
                            values[loc] = str(node["pattern"])
                        elif "string" in node:
                            values[loc] = str(node["string"])
                    elif isinstance(node, str):
                        values[loc] = node
                expr = f"self.lang.{mod_name}.{key}"
                hay = f"{expr} {' '.join(values.values())}".lower()
                if q and q not in hay:
                    continue
                entries.append(
                    {
                        "source": "lang_json",
                        "module": mod_name,
                        "key": key,
                        "expr": expr,
                        "kind": kind,
                        "values": values,
                        "file": str(jf.relative_to(repo)).replace("\\", "/"),
                    }
                )
                if len(entries) >= limit:
                    break
            if len(entries) >= limit:
                break

    # 2. i18n/*/LC_MESSAGES/ocr.po
    i18n_dir = repo / "i18n"
    if len(entries) < limit and i18n_dir.is_dir():
        po_map: dict[str, dict[str, str]] = {}
        for po_file in sorted(i18n_dir.glob("*/LC_MESSAGES/ocr.po")):
            locale = po_file.parent.parent.name
            for msgid in _parse_po_msgids(po_file):
                po_map.setdefault(msgid, {})[locale] = msgid
        for msgid, loc_vals in sorted(po_map.items()):
            if q and q not in msgid.lower():
                continue
            entries.append(
                {
                    "source": "ocr_po",
                    "module": "ocr.po",
                    "key": msgid,
                    "expr": json.dumps(msgid, ensure_ascii=False),
                    "kind": "po",
                    "values": loc_vals,
                    "file": "i18n/*/LC_MESSAGES/ocr.po",
                }
            )
            if len(entries) >= limit:
                break

    return {"project": repo.name, "count": len(entries), "items": entries}


def index_templates(project_dir: str | Path, query: str = "", limit: int = 300) -> dict[str, Any]:
    repo = Path(project_dir).resolve()
    q = query.strip().lower()
    items: list[dict[str, Any]] = []
    seen_names: set[str] = set()

    # 1. Split templates in assets/templates and ok_tasks/assets/templates
    for rel_folder in ("assets/templates", "ok_tasks/assets/templates"):
        folder = repo / rel_folder
        if not folder.is_dir():
            continue
        for png in sorted(folder.glob("*.png")):
            m = SPLIT_FILENAME_RE.match(png.name)
            feat_name = m.group("name") if m else png.stem
            if q and q not in feat_name.lower():
                continue
            dims = read_png_dimensions(png) or (0, 0)
            rel_img = str(png.relative_to(repo)).replace("\\", "/")
            seen_names.add(feat_name)
            items.append(
                {
                    "name": feat_name,
                    "expr": f"fL.{feat_name}",
                    "format": "split",
                    "image_rel": rel_img,
                    "bbox": [0, 0, dims[0], dims[1]],
                    "source_resolution": f"{m.group('w')}x{m.group('h')}" if m else None,
                    "anchor": [int(m.group("x")), int(m.group("y"))] if m else None,
                }
            )
            if len(items) >= limit:
                return {"project": repo.name, "count": len(items), "items": items}

    # 2. COCO templates in assets/coco_annotations.json & ok_templates/coco_annotations.json
    for coco_rel, base_dir in (("assets/coco_annotations.json", "assets"), ("ok_templates/coco_annotations.json", "ok_templates")):
        coco_path = repo / coco_rel
        if not coco_path.is_file():
            continue
        try:
            coco = json.loads(coco_path.read_text(encoding="utf-8-sig"))
        except Exception:
            continue
        images = {int(img["id"]): img for img in coco.get("images", []) if "id" in img}
        cats = {int(cat["id"]): str(cat["name"]) for cat in coco.get("categories", []) if "id" in cat and "name" in cat}
        for ann in coco.get("annotations", []):
            cat_name = cats.get(int(ann.get("category_id", -1)))
            img_info = images.get(int(ann.get("image_id", -1)))
            bbox = ann.get("bbox")
            if not cat_name or not img_info or not isinstance(bbox, list) or len(bbox) < 4:
                continue
            if cat_name in seen_names and base_dir == "ok_templates":
                continue
            if q and q not in cat_name.lower():
                continue
            raw_fname = str(img_info.get("file_name", "")).replace("\\", "/")
            img_candidate = repo / base_dir / raw_fname
            if not img_candidate.is_file():
                img_candidate = repo / raw_fname
            if not img_candidate.is_file():
                continue
            rel_img = str(img_candidate.relative_to(repo)).replace("\\", "/")
            seen_names.add(cat_name)
            items.append(
                {
                    "name": cat_name,
                    "expr": f"fL.{cat_name}",
                    "format": f"coco ({base_dir})",
                    "image_rel": rel_img,
                    "bbox": [int(round(float(x))) for x in bbox[:4]],
                    "source_resolution": f"{img_info.get('width', '?')}x{img_info.get('height', '?')}",
                    "anchor": [int(round(float(bbox[0]))), int(round(float(bbox[1])))],
                }
            )
            if len(items) >= limit:
                break

    return {"project": repo.name, "count": len(items), "items": items}


def list_project_screenshots(project_dir: str | Path) -> list[dict[str, Any]]:
    repo = Path(project_dir).resolve()
    results: list[dict[str, Any]] = []
    search_dirs = [
        ("mcp_observation", repo / "logs" / "mcp" / "observations"),
        ("error_screenshot", repo / "screenshots" / "error"),
        ("screenshots", repo / "screenshots"),
        ("ok_templates", repo / "ok_templates"),
        ("assets_images", repo / "assets" / "images"),
    ]
    for kind, folder in search_dirs:
        if not folder.is_dir():
            continue
        pngs = sorted(
            (p for p in folder.glob("*.png") if p.is_file()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for p in pngs[:25]:
            dims = read_png_dimensions(p)
            results.append(
                {
                    "kind": kind,
                    "name": p.name,
                    "rel_path": str(p.relative_to(repo)).replace("\\", "/"),
                    "width": dims[0] if dims else None,
                    "height": dims[1] if dims else None,
                    "mtime": int(p.stat().st_mtime),
                }
            )
    return results


def export_split_template(
    project_dir: str | Path,
    *,
    image_rel: str,
    feature_name: str,
    bbox: list[int],
    target_rel_folder: str = "assets/templates",
) -> dict[str, Any]:
    """Export a marked rectangle `[x, y, w, h]` into Split format `<name>_<W>x<H>_<x>_<y>.png` and register in COCO."""
    repo = Path(project_dir).resolve()
    if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", feature_name):
        return {"ok": False, "error": f"模板名称 `{feature_name}` 需为合法 Python 标识符（字母/下划线开头）。"}
    src_img = safe_resolve_in_repo(repo, image_rel)
    if not src_img.is_file():
        return {"ok": False, "error": f"源截图不存在: {image_rel}"}

    dims = read_png_dimensions(src_img)
    if not dims:
        return {"ok": False, "error": "无法读取 PNG 分辨率。"}
    src_w, src_h = dims
    bx, by, bw, bh = [int(round(float(v))) for v in bbox[:4]]
    if bw <= 1 or bh <= 1:
        return {"ok": False, "error": "选框宽高必须大于 1 像素。"}

    out_dir = safe_resolve_in_repo(repo, target_rel_folder)
    out_filename = f"{feature_name}_{src_w}x{src_h}_{bx}_{by}.png"
    out_path = out_dir / out_filename

    prof = inspect_project(repo)
    used_backend = "pure_python"

    # Prefer target .venv Pillow / CocoTemplateStore when available
    if prof and prof.venv_python and Path(prof.venv_python).exists():
        code = (
            "import json, pathlib, sys\n"
            "from PIL import Image\n"
            "src, dst, x, y, w, h = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4]), int(sys.argv[5]), int(sys.argv[6])\n"
            "im = Image.open(src)\n"
            "pathlib.Path(dst).parent.mkdir(parents=True, exist_ok=True)\n"
            "im.crop((x, y, x + w, y + h)).save(dst)\n"
        )
        proc = subprocess.run(
            [prof.venv_python, "-X", "utf8", "-c", code, str(src_img), str(out_path), str(bx), str(by), str(bw), str(bh)],
            cwd=str(repo),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if proc.returncode == 0 and out_path.is_file():
            used_backend = "venv_pillow"

    if not out_path.is_file():
        pure_python_crop_png(src_img, out_path, bx, by, bw, bh)

    # Also copy source frame into ok_templates/ if not already there and update ok_templates/coco_annotations.json
    ok_tpl_dir = repo / "ok_templates"
    coco_registered = False
    if ok_tpl_dir.is_dir():
        dst_src = ok_tpl_dir / src_img.name
        if not dst_src.exists():
            try:
                dst_src.write_bytes(src_img.read_bytes())
            except OSError:
                pass
        coco_file = ok_tpl_dir / "coco_annotations.json"
        try:
            coco_data = (
                json.loads(coco_file.read_text(encoding="utf-8-sig"))
                if coco_file.is_file()
                else {"images": [], "annotations": [], "categories": []}
            )
            images = coco_data.setdefault("images", [])
            anns = coco_data.setdefault("annotations", [])
            cats = coco_data.setdefault("categories", [])

            img_entry = next((im for im in images if Path(str(im.get("file_name", ""))).name == src_img.name), None)
            if img_entry is None:
                next_img_id = max((int(im.get("id", 0)) for im in images), default=0) + 1
                img_entry = {"id": next_img_id, "file_name": src_img.name, "width": src_w, "height": src_h}
                images.append(img_entry)

            cat_entry = next((c for c in cats if c.get("name") == feature_name), None)
            if cat_entry is None:
                next_cat_id = max((int(c.get("id", 0)) for c in cats), default=0) + 1
                cat_entry = {"id": next_cat_id, "name": feature_name, "supercategory": ""}
                cats.append(cat_entry)

            existing_ann = next(
                (a for a in anns if a.get("image_id") == img_entry["id"] and a.get("category_id") == cat_entry["id"]),
                None,
            )
            if existing_ann:
                existing_ann["bbox"] = [bx, by, bw, bh]
                existing_ann["area"] = bw * bh
            else:
                next_ann_id = max((int(a.get("id", 0)) for a in anns), default=0) + 1
                anns.append(
                    {
                        "id": next_ann_id,
                        "image_id": img_entry["id"],
                        "category_id": cat_entry["id"],
                        "bbox": [bx, by, bw, bh],
                        "area": bw * bh,
                        "iscrowd": 0,
                    }
                )
            tmp_coco = coco_file.with_suffix(".tmp")
            tmp_coco.write_text(json.dumps(coco_data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp_coco.replace(coco_file)
            coco_registered = True
        except Exception:
            coco_registered = False

    return {
        "ok": True,
        "feature_name": feature_name,
        "expr": f"fL.{feature_name}",
        "output_rel": str(out_path.relative_to(repo)).replace("\\", "/"),
        "source_resolution": f"{src_w}x{src_h}",
        "bbox": [bx, by, bw, bh],
        "coco_registered": coco_registered,
        "backend": used_backend,
    }


def start_project_mcp_runtime(project_dir: str | Path, port: int = 8765) -> dict[str, Any]:
    """Start `python -m ok mcp --config <target>` in background if not already running, and wait for connection file."""
    repo = Path(project_dir).resolve()
    existing = discover_live_mcp_records(repo, include_secret=False)
    if existing:
        return {"ok": True, "reused": True, "connection": existing[0]}

    prof = inspect_project(repo)
    if prof is None or not prof.venv_python or not Path(prof.venv_python).exists():
        return {"ok": False, "error": "目标仓库缺少可用的 `.venv` Python 解释器。"}
    if prof.generation in ("1.x-fluent", "2.x-pre-mcp"):
        return {
            "ok": False,
            "error": f"该项目锁定的 `ok-script=={prof.ok_script_version}` 早于 `2.0.17`，尚未内置 `ok mcp` 服务。",
        }
    cfg_target = prof.config_summary.config_module or "src.config:config"

    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    proc = subprocess.Popen(
        [prof.venv_python, "-X", "utf8", "-m", "ok", "mcp", "--config", cfg_target, "--port", str(port)],
        cwd=str(repo),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    _MANAGED_MCP_PROCS[str(repo)] = proc

    deadline = time.monotonic() + 14.0
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            err_out = proc.stderr.read() if proc.stderr else ""
            return {"ok": False, "error": f"MCP 进程提前退出 (code={proc.returncode}): {err_out[-500:]}"}
        live = discover_live_mcp_records(repo, include_secret=False)
        if live:
            return {"ok": True, "started": True, "connection": live[0]}
        time.sleep(0.35)

    return {"ok": False, "error": "等待 `logs/mcp/connections/` 就绪超时（14s）。"}


def stop_project_mcp_runtime(project_dir: str | Path, reason: str = "Stopped from ok-harness workbench") -> dict[str, Any]:
    repo = Path(project_dir).resolve()
    live = discover_live_mcp_records(repo, include_secret=True)
    if live:
        try:
            res = proxy_call_live_mcp(repo, "exit_process", {"reason": reason})
            _MANAGED_MCP_PROCS.pop(str(repo), None)
            return {"ok": True, "via": "mcp_exit_process", "result": res}
        except Exception:
            pass
    proc = _MANAGED_MCP_PROCS.pop(str(repo), None)
    if proc and proc.poll() is None:
        proc.terminate()
        return {"ok": True, "via": "process_terminate"}
    return {"ok": False, "error": "当前没有运行中的受管 MCP 实例。"}
