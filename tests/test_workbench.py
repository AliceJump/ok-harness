"""End-to-end tests for ok-harness v1.0 Workbench: DPAPI, SQLite, reversible plugins, ZNCC Vision Lab, AST Inlay Hints, and HTTP API."""

from __future__ import annotations

import json
import struct
import sys
import tempfile
import threading
import unittest
import urllib.request
import zlib
from http.server import ThreadingHTTPServer
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parents[1] / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from ok_harness.dpapi_store import SecretVault, WorkbenchStore, dpapi_protect, dpapi_unprotect  # noqa: E402
from ok_harness.inspector import inspect_workspace_overview, read_source_with_inlay_hints  # noqa: E402
from ok_harness.plugin_runtime import PluginHost  # noqa: E402
from ok_harness.vision_lab import (  # noqa: E402
    apply_privacy_mask_png,
    decode_png_rgba,
    encode_png_rgba,
    match_template_zncc,
    sync_feature_list_enum,
)
from ok_harness.web_server import STATIC_DIR, WorkbenchContext, _make_handler  # noqa: E402
from ok_harness.workspace_assets import (  # noqa: E402
    export_split_template,
    index_lang_and_ocr,
    index_templates,
    read_png_dimensions,
)


def _make_solid_png(width: int, height: int, rgb: tuple[int, int, int] = (40, 120, 220)) -> bytes:
    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I4s", len(data), tag) + data + struct.pack(">I", crc)

    raw_rows = bytearray()
    row_pixels = bytes(rgb) * width
    for _ in range(height):
        raw_rows.append(0)
        raw_rows.extend(row_pixels)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(bytes(raw_rows))) + _chunk(b"IEND", b"")


def _write_patterned_scene_png(dst: Path, width: int, height: int, target_x: int, target_y: int, tw: int, th: int) -> None:
    rows: list[bytearray] = []
    for y in range(height):
        row = bytearray(width * 4)
        for x in range(width):
            o = x * 4
            if target_x <= x < target_x + tw and target_y <= y < target_y + th:
                lx = x - target_x
                ly = y - target_y
                val = ((lx * 19 + ly * 31) ^ (lx * ly)) & 0xFF
                row[o] = val
                row[o + 1] = (255 - val) & 0xFF
                row[o + 2] = ((lx * 7) & 0xFF)
            else:
                bg = 24 + ((x + y) % 9)
                row[o] = bg
                row[o + 1] = bg + 4
                row[o + 2] = bg + 8
            row[o + 3] = 255
        rows.append(row)
    encode_png_rgba(dst, width, height, rows)


class TestWorkbench(unittest.TestCase):
    def test_dpapi_and_sqlite_store_roundtrip(self) -> None:
        cipher = dpapi_protect("secret-test-token-123")
        self.assertEqual(dpapi_unprotect(cipher), "secret-test-token-123")

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            vault = SecretVault(data_dir)
            store = WorkbenchStore(data_dir)
            try:
                saved_prov = store.upsert_provider(
                    {
                        "id": "deepseek",
                        "name": "DeepSeek API",
                        "protocol": "chat_completions",
                        "base_url": "https://api.deepseek.com/v1",
                        "default_model": "deepseek-chat",
                    },
                    "sk-test-deepseek",
                    vault,
                )
                self.assertTrue(saved_prov["has_key"])
                self.assertEqual(vault.get_secret("deepseek"), "sk-test-deepseek")

                sess = store.create_session(workspace_dir=tmp, provider_id="deepseek", model="deepseek-chat", creator_mode=True)
                self.assertTrue(sess["creator_mode"])
                store.append_message(sess["id"], "user", "你好")
                store.append_message(sess["id"], "assistant", "已就绪", meta={"traces": [{"name": "ok_project_doctor", "duration_ms": 12}]})
                loaded = store.get_session(sess["id"])
                assert loaded is not None
                self.assertEqual(len(loaded["messages"]), 2)
                self.assertEqual(loaded["messages"][1]["meta"]["traces"][0]["name"], "ok_project_doctor")
            finally:
                store.close()

    def test_reversible_plugin_host_and_creator_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            host = PluginHost(Path(tmp), default_workspace=tmp)
            base_tools = {t["name"] for t in host.get_tools_schema()}
            self.assertIn("ok_project_doctor", base_tools)
            self.assertIn("ok_test_template_match", base_tools)
            self.assertIn("ok_inspect_task_registry", base_tools)
            self.assertIn("plugin_create_or_update", base_tools)

            plugin_code = (
                "def apply(ctx):\n"
                "    ctx.register_tool('hello_ok', 'Greet ok-script', {'type': 'object', 'properties': {}}, lambda a, w: {'hello': w})\n"
                "    ctx.register_ui_slot('hello_card', 'Hello Slot', 'Test slot', actions=[{'label': 'Run', 'tool': 'hello_ok'}])\n"
            )
            desc = host.create_or_update_user_plugin(
                slug="hello_plugin",
                name="Hello Plugin",
                description="Test Creator plugin",
                code=plugin_code,
            )
            self.assertIsNone(desc["error"])
            self.assertIn("hello_ok", desc["tools"])
            self.assertEqual(len(host.list_ui_slots()), 1)
            self.assertEqual(host.call_tool("hello_ok", {}, tmp), {"hello": tmp})

            host.set_plugin_enabled("user.hello_plugin", False)
            self.assertNotIn("hello_ok", {t["name"] for t in host.get_tools_schema()})
            self.assertEqual(len(host.list_ui_slots()), 0)

            host.set_plugin_enabled("user.hello_plugin", True)
            self.assertIn("hello_ok", {t["name"] for t in host.get_tools_schema()})
            self.assertEqual(len(host.list_ui_slots()), 1)

    def test_zncc_vision_lab_privacy_mask_and_enum_sync(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "ok-vision"
            (repo / "ok_templates").mkdir(parents=True)
            (repo / "assets" / "lang").mkdir(parents=True)
            (repo / "src" / "tasks").mkdir(parents=True)
            (repo / "pyproject.toml").write_text(
                '[project]\nname="ok-vision"\nversion="0.1.0"\ndependencies=["ok-script[qt]==3.0.19"]\n',
                encoding="utf-8",
            )
            (repo / "src" / "config.py").write_text(
                'config = {\n'
                '    "gui_title": "ok-vision",\n'
                '    "windows": {"exe": ["Game.exe"], "interaction": ["PostMessage"], "capture_method": ["WGC"]},\n'
                '    "onetime_tasks": [["src.tasks.CombatTask", "CombatTask"]],\n'
                '}\n',
                encoding="utf-8",
            )
            (repo / "assets" / "lang" / "battle.json").write_text(
                json.dumps({"start_btn": {"zh_CN": {"string": "开始作战"}, "en_US": {"string": "Start"}}}, ensure_ascii=False),
                encoding="utf-8",
            )
            (repo / "src" / "tasks" / "CombatTask.py").write_text(
                'class CombatTask:\n'
                '    """自动战斗任务"""\n'
                '    def __init__(self):\n'
                '        self.name = "自动战斗"\n'
                '        self.default_config = {"最大轮次": 5}\n'
                '    def run(self):\n'
                '        self.wait_click_feature(fL.lock_reticle)\n'
                '        self.wait_ocr(match=self.lang.battle.start_btn)\n',
                encoding="utf-8",
            )

            scene_path = repo / "ok_templates" / "scene1.png"
            _write_patterned_scene_png(scene_path, 240, 140, target_x=88, target_y=46, tw=36, th=28)

            # 1. Export Split Template + sync FeatureList.py
            exp = export_split_template(
                repo,
                image_rel="ok_templates/scene1.png",
                feature_name="lock_reticle",
                bbox=[88, 46, 36, 28],
            )
            self.assertTrue(exp["ok"])
            enum_res = sync_feature_list_enum(repo)
            self.assertTrue(enum_res["ok"])
            self.assertIn("lock_reticle = 'lock_reticle'", (repo / "FeatureList.py").read_text(encoding="utf-8"))

            # 2. Live ZNCC match locates exact coordinates [88, 46, 36, 28] with ~1.0 score
            zncc = match_template_zncc(
                repo,
                target_image_rel="ok_templates/scene1.png",
                template_name="lock_reticle",
                threshold=0.85,
            )
            self.assertTrue(zncc["ok"])
            self.assertTrue(zncc["passed"])
            self.assertGreater(zncc["best_score"], 0.98)
            self.assertEqual(zncc["candidates"][0]["bbox"], [88, 46, 36, 28])
            self.assertEqual(zncc["uniqueness"], "unique_lock")

            # 3. UID Privacy Mask writes clean masked copy
            masked = apply_privacy_mask_png(repo, image_rel="ok_templates/scene1.png")
            self.assertTrue(masked["ok"])
            mw, mh, _ = decode_png_rgba(repo / masked["rel_path"])
            self.assertEqual((mw, mh), (240, 140))

            # 4. AST Task Overview & Ghost Inlay Hints
            ov = inspect_workspace_overview(repo)
            self.assertTrue(ov["ok"])
            self.assertEqual(len(ov["tasks"]), 1)
            self.assertEqual(ov["tasks"][0]["default_config"]["最大轮次"], 5)

            src_view = read_source_with_inlay_hints(repo, "src/tasks/CombatTask.py")
            self.assertTrue(src_view["ok"])
            all_badges = [h["badge"] for arr in src_view["inlay_hints"].values() for h in arr]
            self.assertIn("fL.lock_reticle (36×28)", all_badges)
            self.assertIn("「开始作战」", all_badges)

            tpls = index_templates(repo)
            self.assertEqual(tpls["count"], 1)
            langs = index_lang_and_ocr(repo, query="作战")
            self.assertEqual(langs["count"], 1)

    def test_frontend_ui_invariants_zero_emoji_and_styled_switches(self) -> None:
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        for banned_emoji in ("🩺", "🧪", "🔍", "⚡", "📸", "🖼", "🌐", "🐛", "⏹"):
            self.assertNotIn(banned_emoji, html)
        # Every checkbox in index.html must use sr-only + custom ok-switch-ui
        self.assertEqual(html.count('type="checkbox"'), html.count('class="sr-only"'))

    def test_live_http_workbench_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws_root = Path(tmp) / "ws"
            proj = ws_root / "ok-mini"
            (proj / "src").mkdir(parents=True)
            (proj / "ok_templates").mkdir(parents=True)
            (proj / "ok_templates" / "f.png").write_bytes(_make_solid_png(160, 90))
            (proj / "pyproject.toml").write_text('[project]\nname="ok-mini"\nversion="0.1.0"\ndependencies=["ok-script==3.0.19"]\n', encoding="utf-8")
            (proj / "src" / "config.py").write_text('config = {"gui_title": "ok-mini", "windows": {"exe": ["m.exe"], "interaction": ["Genshin"], "capture_method": ["WGC"]}}\n', encoding="utf-8")

            ctx = WorkbenchContext(workspace_root=str(ws_root), data_dir=Path(tmp) / "data")
            server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(ctx))
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                base = f"http://127.0.0.1:{port}"
                with urllib.request.urlopen(f"{base}/", timeout=5) as r:
                    html = r.read().decode("utf-8")
                    self.assertIn("ok-harness", html)

                with urllib.request.urlopen(f"{base}/api/bootstrap", timeout=5) as r:
                    boot = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(boot["version"], "1.0.0")
                    self.assertEqual(len(boot["workspaces"]), 1)

                with urllib.request.urlopen(f"{base}/api/workspace/overview?project={urllib.parse.quote(str(proj))}", timeout=5) as r:
                    ov = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(ov["ok"])

                ui_req = urllib.request.Request(
                    f"{base}/api/settings/ui",
                    data=json.dumps({"theme_pack": "sakura", "ambient_adaptive": False}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(ui_req, timeout=5) as r:
                    ui_res = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(ui_res["ui_prefs"]["theme_pack"], "sakura")
                self.assertEqual(read_png_dimensions(proj / "ok_templates" / "f.png"), (160, 90))
            finally:
                server.shutdown()
                server.server_close()
                ctx.close()


if __name__ == "__main__":
    unittest.main()
