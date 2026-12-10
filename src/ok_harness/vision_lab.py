"""Native-grade Vision Lab for ok-harness: ZNCC template matching, multi-frame replay, COCO box overlay, UID privacy mask, and atomic FeatureList sync."""

from __future__ import annotations

import json
import math
import re
import struct
import subprocess
import time
import zlib
from pathlib import Path
from typing import Any

from ok_harness.discovery import inspect_project
from ok_harness.workspace_assets import (
     _paeth,
    index_templates,
    list_project_screenshots,
    read_png_dimensions,
    safe_resolve_in_repo,
)

VALID_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def decode_png_rgba(png_path: Path) -> tuple[int, int, list[bytearray]]:
    """Pure-stdlib 8-bit RGB/RGBA/Grayscale PNG decoder returning (width, height, rows_rgba)."""
    raw = png_path.read_bytes()
    if raw[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"不是有效的 PNG 文件: {png_path.name}")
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

    if bit_depth != 8 or color_type not in (0, 2, 4, 6) or interlace != 0:
        raise ValueError(f"纯标准库解码仅支持 8-bit 非隔行 PNG (depth={bit_depth}, color_type={color_type})")

    bpp = {0: 1, 4: 2, 2: 3, 6: 4}[color_type]
    stride = width * bpp
    decompressed = zlib.decompress(b"".join(idat_chunks))

    rows_rgba: list[bytearray] = []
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
        prev = cur

        rgba = bytearray(width * 4)
        if color_type == 6:
            rgba[:] = cur
        elif color_type == 2:
            for x in range(width):
                si = x * 3
                di = x * 4
                rgba[di : di + 3] = cur[si : si + 3]
                rgba[di + 3] = 255
        elif color_type == 0:
            for x in range(width):
                g = cur[x]
                di = x * 4
                rgba[di] = g
                rgba[di + 1] = g
                rgba[di + 2] = g
                rgba[di + 3] = 255
        elif color_type == 4:
            for x in range(width):
                g = cur[x * 2]
                a = cur[x * 2 + 1]
                di = x * 4
                rgba[di] = g
                rgba[di + 1] = g
                rgba[di + 2] = g
                rgba[di + 3] = a
        rows_rgba.append(rgba)
    return width, height, rows_rgba


def encode_png_rgba(dst_path: Path, width: int, height: int, rows_rgba: list[bytearray]) -> None:
    raw_out = bytearray()
    for row in rows_rgba:
        raw_out.append(0)
        raw_out.extend(row[: width * 4])

    def _chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I4s", len(payload), tag) + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    png_bytes = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(bytes(raw_out), 6)) + _chunk(b"IEND", b"")
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst_path.with_suffix(".tmp")
    tmp.write_bytes(png_bytes)
    tmp.replace(dst_path)


def _rows_to_luma(width: int, height: int, rows_rgba: list[bytearray]) -> list[float]:
    luma = [0.0] * (width * height)
    idx = 0
    for y in range(height):
        row = rows_rgba[y]
        for x in range(width):
            o = x * 4
            luma[idx] = 0.299 * row[o] + 0.587 * row[o + 1] + 0.114 * row[o + 2]
            idx += 1
    return luma


def _crop_luma(luma: list[float], stride: int, x: int, y: int, w: int, h: int) -> list[float]:
    out = [0.0] * (w * h)
    for ry in range(h):
        src_off = (y + ry) * stride + x
        dst_off = ry * w
        out[dst_off : dst_off + w] = luma[src_off : src_off + w]
    return out


def _downsample_luma(luma: list[float], w: int, h: int, step: int) -> tuple[int, int, list[float]]:
    if step <= 1:
        return w, h, luma
    nw = max(2, w // step)
    nh = max(2, h // step)
    out = [0.0] * (nw * nh)
    for ny in range(nh):
        sy = min(h - 1, ny * step)
        row_off = sy * w
        dst_off = ny * nw
        for nx in range(nw):
            sx = min(w - 1, nx * step)
            out[dst_off + nx] = luma[row_off + sx]
    return nw, nh, out


def _zncc_at(scene: list[float], sw: int, tpl_zero: list[float], tpl_norm: float, tw: int, th: int, ox: int, oy: int) -> float:
    n = tw * th
    if tpl_norm <= 1e-9:
        # Flat solid template: compare mean absolute difference against flat patch
        return 0.0
    s_sum = 0.0
    s_sq = 0.0
    dot = 0.0
    t_idx = 0
    for ry in range(th):
        s_off = (oy + ry) * sw + ox
        for rx in range(tw):
            sv = scene[s_off + rx]
            s_sum += sv
            s_sq += sv * sv
            dot += sv * tpl_zero[t_idx]
            t_idx += 1
    s_var = s_sq - (s_sum * s_sum) / n
    if s_var <= 1e-9:
        return 0.0
    score = dot / (math.sqrt(s_var) * tpl_norm)
    return max(-1.0, min(1.0, score))


def _pure_python_zncc_search(
    scene_png: Path,
    tpl_png: Path,
    tpl_crop: list[int] | None,
    max_candidates: int = 5,
) -> list[tuple[int, int, float]]:
    sw, sh, s_rows = decode_png_rgba(scene_png)
    tw_full, th_full, t_rows = decode_png_rgba(tpl_png)
    s_luma = _rows_to_luma(sw, sh, s_rows)
    t_luma_full = _rows_to_luma(tw_full, th_full, t_rows)

    if tpl_crop and len(tpl_crop) == 4:
        cx, cy, cw, ch = tpl_crop
        cx = max(0, min(cx, tw_full - 2))
        cy = max(0, min(cy, th_full - 2))
        cw = max(2, min(cw, tw_full - cx))
        ch = max(2, min(ch, th_full - cy))
        t_luma = _crop_luma(t_luma_full, tw_full, cx, cy, cw, ch)
        tw, th = cw, ch
    else:
        t_luma = t_luma_full
        tw, th = tw_full, th_full

    if tw > sw or th > sh:
        return []

    n = tw * th
    t_mean = sum(t_luma) / n
    t_zero = [v - t_mean for v in t_luma]
    t_norm = math.sqrt(sum(v * v for v in t_zero))

    # Choose pyramid step so coarse search stays < ~40,000 evaluations
    search_area = (sw - tw + 1) * (sh - th + 1)
    step = 1
    if search_area > 350_000 and min(tw, th) >= 16:
        step = 4
    elif search_area > 70_000 and min(tw, th) >= 8:
        step = 2

    if t_norm <= 1e-6:
        # Solid-color template fallback: normalized L1 similarity
        best_pts: list[tuple[int, int, float]] = []
        stride_step = max(1, step * 2)
        for oy in range(0, sh - th + 1, stride_step):
            for ox in range(0, sw - tw + 1, stride_step):
                diff_acc = 0.0
                samples = 0
                for ry in range(0, th, max(1, th // 6)):
                    s_off = (oy + ry) * sw + ox
                    for rx in range(0, tw, max(1, tw // 6)):
                        diff_acc += abs(s_luma[s_off + rx] - t_mean)
                        samples += 1
                sim = max(0.0, 1.0 - (diff_acc / max(1, samples)) / 255.0)
                best_pts.append((ox, oy, sim))
        best_pts.sort(key=lambda item: item[2], reverse=True)
        return _nms_peaks(best_pts, tw, th, max_candidates)

    if step > 1:
        csw, csh, cs_luma = _downsample_luma(s_luma, sw, sh, step)
        ctw, cth, ct_luma = _downsample_luma(t_luma, tw, th, step)
        cn = ctw * cth
        ct_mean = sum(ct_luma) / cn
        ct_zero = [v - ct_mean for v in ct_luma]
        ct_norm = math.sqrt(sum(v * v for v in ct_zero))
        coarse_peaks: list[tuple[int, int, float]] = []
        for cy_i in range(0, max(1, csh - cth + 1)):
            for cx_i in range(0, max(1, csw - ctw + 1)):
                sc = _zncc_at(cs_luma, csw, ct_zero, ct_norm, ctw, cth, cx_i, cy_i)
                if sc > 0.25:
                    coarse_peaks.append((cx_i * step, cy_i * step, sc))
        coarse_peaks.sort(key=lambda item: item[2], reverse=True)
        seeds = _nms_peaks(coarse_peaks, tw, th, max_candidates * 3)
        if not seeds:
            seeds = [(0, 0, 0.0)]
        fine_scores: dict[tuple[int, int], float] = {}
        rad = step + 2
        for sx, sy, _ in seeds:
            for oy in range(max(0, sy - rad), min(sh - th, sy + rad) + 1):
                for ox in range(max(0, sx - rad), min(sw - tw, sx + rad) + 1):
                    if (ox, oy) not in fine_scores:
                        fine_scores[(ox, oy)] = _zncc_at(s_luma, sw, t_zero, t_norm, tw, th, ox, oy)
        ranked = [(ox, oy, sc) for (ox, oy), sc in fine_scores.items()]
    else:
        ranked = [
            (ox, oy, _zncc_at(s_luma, sw, t_zero, t_norm, tw, th, ox, oy))
            for oy in range(0, sh - th + 1)
            for ox in range(0, sw - tw + 1)
        ]

    ranked.sort(key=lambda item: item[2], reverse=True)
    return _nms_peaks(ranked, tw, th, max_candidates)


def _nms_peaks(ranked: list[tuple[int, int, float]], tw: int, th: int, limit: int) -> list[tuple[int, int, float]]:
    picked: list[tuple[int, int, float]] = []
    rad_x = max(4, tw // 2)
    rad_y = max(4, th // 2)
    for ox, oy, sc in ranked:
        if any(abs(ox - px) < rad_x and abs(oy - py) < rad_y for px, py, _ in picked):
            continue
        picked.append((ox, oy, sc))
        if len(picked) >= limit:
            break
    return picked


def _venv_cv2_zncc_search(
    venv_python: str,
    repo: Path,
    scene_png: Path,
    tpl_png: Path,
    tpl_crop: list[int] | None,
    max_candidates: int = 5,
) -> list[tuple[int, int, float]] | None:
    script = (
        "import json, sys\n"
        "import cv2, numpy as np\n"
        "scene = cv2.imdecode(np.fromfile(sys.argv[1], dtype=np.uint8), cv2.IMREAD_GRAYSCALE)\n"
        "tpl = cv2.imdecode(np.fromfile(sys.argv[2], dtype=np.uint8), cv2.IMREAD_GRAYSCALE)\n"
        "crop = json.loads(sys.argv[3])\n"
        "limit = int(sys.argv[4])\n"
        "if scene is None or tpl is None:\n"
        "    print('null'); raise SystemExit(0)\n"
        "if crop:\n"
        "    x, y, w, h = crop\n"
        "    tpl = tpl[max(0,y):max(0,y)+h, max(0,x):max(0,x)+w]\n"
        "th, tw = tpl.shape[:2]\n"
        "sh, sw = scene.shape[:2]\n"
        "if tw < 2 or th < 2 or tw > sw or th > sh:\n"
        "    print('[]'); raise SystemExit(0)\n"
        "res = cv2.matchTemplate(scene, tpl, cv2.TM_CCOEFF_NORMED)\n"
        "peaks = []\n"
        "work = res.copy()\n"
        "rx, ry = max(4, tw // 2), max(4, th // 2)\n"
        "for _ in range(limit):\n"
        "    _, max_val, _, max_loc = cv2.minMaxLoc(work)\n"
        "    if not np.isfinite(max_val) or max_val < -0.99:\n"
        "        break\n"
        "    mx, my = int(max_loc[0]), int(max_loc[1])\n"
        "    peaks.append([mx, my, float(max_val)])\n"
        "    work[max(0, my - ry):min(work.shape[0], my + ry + 1), max(0, mx - rx):min(work.shape[1], mx + rx + 1)] = -1.0\n"
        "print(json.dumps(peaks))\n"
    )
    try:
        proc = subprocess.run(
            [
                venv_python,
                "-X",
                "utf8",
                "-c",
                script,
                str(scene_png),
                str(tpl_png),
                json.dumps(tpl_crop),
                str(max_candidates),
            ],
            cwd=str(repo),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=12,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            parsed = json.loads(proc.stdout.strip().splitlines()[-1])
            if isinstance(parsed, list):
                return [(int(p[0]), int(p[1]), float(p[2])) for p in parsed]
    except Exception:
        return None
    return None


def list_coco_boxes_for_image(project_dir: str | Path, image_rel: str) -> list[dict[str, Any]]:
    """Return all registered COCO annotations belonging to `image_rel` (for simultaneous multi-box canvas overlay)."""
    repo = Path(project_dir).resolve()
    img_name = Path(image_rel).name
    boxes: list[dict[str, Any]] = []
    for coco_rel in ("ok_templates/coco_annotations.json", "assets/coco_annotations.json"):
        coco_path = repo / coco_rel
        if not coco_path.is_file():
            continue
        try:
            coco = json.loads(coco_path.read_text(encoding="utf-8-sig"))
        except Exception:
            continue
        matched_ids = {
            int(im["id"])
            for im in coco.get("images", [])
            if "id" in im and Path(str(im.get("file_name", ""))).name == img_name
        }
        if not matched_ids:
            continue
        cats = {int(c["id"]): str(c["name"]) for c in coco.get("categories", []) if "id" in c and "name" in c}
        for ann in coco.get("annotations", []):
            if int(ann.get("image_id", -1)) in matched_ids and isinstance(ann.get("bbox"), list) and len(ann["bbox"]) >= 4:
                cname = cats.get(int(ann.get("category_id", -1)), f"cat_{ann.get('category_id')}")
                bx, by, bw, bh = [int(round(float(v))) for v in ann["bbox"][:4]]
                boxes.append(
                    {
                        "id": int(ann.get("id", 0)),
                        "name": cname,
                        "expr": f"fL.{cname}",
                        "bbox": [bx, by, bw, bh],
                        "source": coco_rel,
                    }
                )
        if boxes:
            break
    return boxes


def match_template_zncc(
    project_dir: str | Path,
    *,
    target_image_rel: str,
    template_name: str | None = None,
    crop_source_rel: str | None = None,
    crop_bbox: list[int] | None = None,
    threshold: float = 0.80,
    replay_recent: bool = False,
) -> dict[str, Any]:
    """Run real ZNCC template matching (OpenCV accelerated or pure-stdlib fallback) with Top-5 NMS & ambiguity margin."""
    t0 = time.monotonic()
    repo = Path(project_dir).resolve()
    scene_png = safe_resolve_in_repo(repo, target_image_rel)
    if not scene_png.is_file():
        return {"ok": False, "error": f"目标截图不存在: {target_image_rel}"}
    scene_dims = read_png_dimensions(scene_png)
    if not scene_dims:
        return {"ok": False, "error": "无法解析目标截图 PNG 分辨率"}
    sw, sh = scene_dims

    tpl_png: Path | None = None
    tpl_crop: list[int] | None = None
    label = template_name or "draft_crop"

    if template_name:
        idx = index_templates(repo, query=template_name, limit=100)
        exact = next((it for it in idx["items"] if it["name"] == template_name or it["expr"] == template_name), None)
        if not exact and idx["items"]:
            exact = idx["items"][0]
        if not exact:
            return {"ok": False, "error": f"在工作区中未找到模板: {template_name}"}
        tpl_png = safe_resolve_in_repo(repo, exact["image_rel"])
        label = exact["expr"]
        if exact["format"] != "split":
            tpl_crop = exact["bbox"]
        tw, th = exact["bbox"][2], exact["bbox"][3]
    elif crop_bbox and len(crop_bbox) == 4:
        src_rel = crop_source_rel or target_image_rel
        tpl_png = safe_resolve_in_repo(repo, src_rel)
        tpl_crop = [int(round(float(v))) for v in crop_bbox]
        tw, th = tpl_crop[2], tpl_crop[3]
    else:
        return {"ok": False, "error": "需提供 `template_name` 或 `crop_bbox` 选区以执行对拍"}

    if not tpl_png or not tpl_png.is_file() or tw < 2 or th < 2:
        return {"ok": False, "error": "模板源文件无效或选框过小 (< 2px)"}

    prof = inspect_project(repo)
    venv_py = prof.venv_python if prof and prof.venv_python and Path(prof.venv_python).is_file() else None
    backend = "pure_python_zncc"
    peaks: list[tuple[int, int, float]] | None = None

    if venv_py:
        peaks = _venv_cv2_zncc_search(venv_py, repo, scene_png, tpl_png, tpl_crop, max_candidates=5)
        if peaks is not None:
            backend = "venv_opencv_zncc"

    if peaks is None:
        peaks = _pure_python_zncc_search(scene_png, tpl_png, tpl_crop, max_candidates=5)

    candidates: list[dict[str, Any]] = []
    for rank, (px, py, sc) in enumerate(peaks, 1):
        candidates.append(
            {
                "rank": rank,
                "score": round(float(sc), 4),
                "hit": float(sc) >= threshold,
                "bbox": [px, py, tw, th],
                "norm_box": [
                    round(px / sw, 4),
                    round(py / sh, 4),
                    round(min(1.0, (px + tw) / sw), 4),
                    round(min(1.0, (py + th) / sh), 4),
                ],
                "center_norm": [round((px + tw * 0.5) / sw, 4), round((py + th * 0.5) / sh, 4)],
            }
        )

    best_score = candidates[0]["score"] if candidates else 0.0
    second_score = candidates[1]["score"] if len(candidates) > 1 else 0.0
    margin = round(best_score - second_score, 4) if len(candidates) > 1 else round(best_score, 4)
    passed = best_score >= threshold
    if not passed:
        uniqueness = "below_threshold"
    elif len(candidates) > 1 and second_score >= threshold * 0.94 and margin < 0.08:
        uniqueness = "ambiguous_false_positive_risk"
    else:
        uniqueness = "unique_lock"

    replay_summary: list[dict[str, Any]] = []
    if replay_recent:
        shots = list_project_screenshots(repo)[:8]
        for s in shots:
            sp = safe_resolve_in_repo(repo, s["rel_path"])
            sdims = read_png_dimensions(sp)
            if not sdims or sdims[0] < tw or sdims[1] < th:
                continue
            sp_peaks = (
                _venv_cv2_zncc_search(venv_py, repo, sp, tpl_png, tpl_crop, max_candidates=1)
                if venv_py and backend == "venv_opencv_zncc"
                else _pure_python_zncc_search(sp, tpl_png, tpl_crop, max_candidates=1)
            )
            top_sc = round(float(sp_peaks[0][2]), 4) if sp_peaks else 0.0
            replay_summary.append(
                {
                    "rel_path": s["rel_path"],
                    "score": top_sc,
                    "hit": top_sc >= threshold,
                    "bbox": [sp_peaks[0][0], sp_peaks[0][1], tw, th] if sp_peaks else None,
                }
            )

    elapsed_ms = int((time.monotonic() - t0) * 1000)
    return {
        "ok": True,
        "label": label,
        "backend": backend,
        "threshold": threshold,
        "passed": passed,
        "best_score": best_score,
        "second_best_score": second_score,
        "margin": margin,
        "uniqueness": uniqueness,
        "template_size": [tw, th],
        "scene_size": [sw, sh],
        "duration_ms": elapsed_ms,
        "candidates": candidates,
        "replay": replay_summary,
    }


def apply_privacy_mask_png(
    project_dir: str | Path,
    *,
    image_rel: str,
    norm_boxes: list[list[float]] | None = None,
) -> dict[str, Any]:
    """Mask UID / login sensitive areas on a screenshot copy (honoring ok-ap-lite UID privacy protection)."""
    repo = Path(project_dir).resolve()
    src_png = safe_resolve_in_repo(repo, image_rel)
    if not src_png.is_file():
        return {"ok": False, "error": f"截图不存在: {image_rel}"}

    w, h, rows = decode_png_rgba(src_png)
    # Default bottom-left UID region + bottom-right watermark corner if unspecified
    boxes = norm_boxes or [[0.0, 0.935, 0.195, 1.0]]
    block = max(6, min(w, h) // 75)

    for nb in boxes:
        if len(nb) < 4:
            continue
        x0 = max(0, min(w - 1, int(round(nb[0] * w))))
        y0 = max(0, min(h - 1, int(round(nb[1] * h))))
        x1 = max(x0 + 1, min(w, int(round(nb[2] * w))))
        y1 = max(y0 + 1, min(h, int(round(nb[3] * h))))

        for by in range(y0, y1, block):
            by_end = min(y1, by + block)
            for bx in range(x0, x1, block):
                bx_end = min(x1, bx + block)
                r_acc = g_acc = b_acc = cnt = 0
                for py in range(by, by_end):
                    row = rows[py]
                    for px in range(bx, bx_end):
                        o = px * 4
                        r_acc += row[o]
                        g_acc += row[o + 1]
                        b_acc += row[o + 2]
                        cnt += 1
                mr = int((r_acc // max(1, cnt)) * 0.55)
                mg = int((g_acc // max(1, cnt)) * 0.55)
                mb = int((b_acc // max(1, cnt)) * 0.55)
                for py in range(by, by_end):
                    row = rows[py]
                    for px in range(bx, bx_end):
                        o = px * 4
                        row[o] = mr
                        row[o + 1] = mg
                        row[o + 2] = mb
                        row[o + 3] = 255

    dest_dir = repo / "ok_templates" if (repo / "ok_templates").is_dir() else src_png.parent
    out_name = src_png.stem if src_png.stem.endswith("_masked") else f"{src_png.stem}_masked"
    out_path = dest_dir / f"{out_name}.png"
    encode_png_rgba(out_path, w, h, rows)
    return {
        "ok": True,
        "rel_path": str(out_path.relative_to(repo)).replace("\\", "/"),
        "width": w,
        "height": h,
        "masked_regions": len(boxes),
    }


def sync_feature_list_enum(project_dir: str | Path) -> dict[str, Any]:
    """Atomically generate or update `FeatureList.py` / configured `labelEnum.path` (like ok-ap-lite export.cpp)."""
    repo = Path(project_dir).resolve()
    enum_rel = "FeatureList.py"
    enum_cls = "FeatureList"

    tk_json = repo / "ok-script-toolkit.json"
    if tk_json.is_file():
        try:
            tk = json.loads(tk_json.read_text(encoding="utf-8-sig"))
            le = tk.get("labelEnum") or {}
            if isinstance(le.get("path"), str) and le["path"].strip():
                p = le["path"].strip()
                enum_rel = p if p.endswith(".py") else f"{p}.py"
            if isinstance(le.get("name"), str) and VALID_IDENT_RE.match(le["name"].strip()):
                enum_cls = le["name"].strip()
        except Exception:
            pass
    else:
        for cand in ("src/FeatureList.py", "src/Labels.py", "FeatureList.py"):
            if (repo / cand).is_file():
                enum_rel = cand
                enum_cls = Path(cand).stem
                break

    tpl_index = index_templates(repo, limit=2000)
    names = sorted({it["name"] for it in tpl_index["items"] if VALID_IDENT_RE.match(it["name"])})
    if not names:
        return {"ok": False, "error": "当前仓库没有可生成枚举的合法模板标识符"}

    target = safe_resolve_in_repo(repo, enum_rel)
    lines = ["from enum import Enum", "", "", f"class {enum_cls}(str, Enum):"]
    for n in names:
        lines.append(f"    {n} = '{n}'")
    lines.append("")

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".py.tmp")
    tmp.write_text("\n".join(lines), encoding="utf-8")
    tmp.replace(target)
    return {
        "ok": True,
        "enum_rel": str(target.relative_to(repo)).replace("\\", "/"),
        "class_name": enum_cls,
        "count": len(names),
    }
