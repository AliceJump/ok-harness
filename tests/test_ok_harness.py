"""Unit tests for ok-harness discovery, doctor rules, migration guard, and MCP stdio framing."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parents[1] / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from ok_harness.discovery import classify_generation, discover_workspace, inspect_project  # noqa: E402
from ok_harness.doctor import check_config_migrations_against_git, run_doctor  # noqa: E402


class TestOkHarness(unittest.TestCase):
    def test_classify_generation(self) -> None:
        self.assertEqual(classify_generation("0.0.543"), "1.x-fluent")
        self.assertEqual(classify_generation("1.0.180"), "1.x-fluent")
        self.assertEqual(classify_generation("2.0.5"), "2.x-pre-mcp")
        self.assertEqual(classify_generation("2.0.17"), "2.x-mcp")
        self.assertEqual(classify_generation("3.0.19"), "3.x-kit")

    def test_doctor_catches_sequence_trap_split_geom_and_ocr_fix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "ok-demo"
            (repo / "src").mkdir(parents=True)
            (repo / "assets" / "templates").mkdir(parents=True)
            (repo / "assets" / "ocr_fix").mkdir(parents=True)
            (repo / "i18n" / "zh_CN" / "LC_MESSAGES").mkdir(parents=True)

            (repo / "pyproject.toml").write_text(
                '[project]\nname = "ok-demo"\nversion = "0.1.0"\ndependencies = ["ok-script[qt]==3.0.19"]\n',
                encoding="utf-8",
            )
            (repo / "pyappify.yml").write_text('requirements: "requirements.txt"\npip_args: "--no-deps"\n', encoding="utf-8")
            (repo / "requirements.txt").write_text("ok-script==3.0.14\n", encoding="utf-8")

            (repo / "src" / "config.py").write_text(
                'config = {\n'
                '    "gui_title": "ok-demo",\n'
                '    "windows": {"exe": ["Demo.exe"], "interaction": "Genshin", "capture_method": ["WGC"]},\n'
                '    "onetime_tasks": [["src.tasks.Daily", "DailyTask"]],\n'
                '}\n',
                encoding="utf-8",
            )
            (repo / "assets" / "templates" / "hand_cropped.png").write_bytes(b"PNG")
            (repo / "assets" / "templates" / "start_btn_1920x1080_100_200.png").write_bytes(b"PNG")
            (repo / "assets" / "ocr_fix" / "ocr_text_fix.json").write_text(
                json.dumps({"错字": "三个字"}, ensure_ascii=False),
                encoding="utf-8",
            )
            (repo / "i18n" / "zh_CN" / "LC_MESSAGES" / "ok.po").write_text(
                'msgid ""\nmsgstr ""\n\nmsgid "日常任务"\nmsgstr "日常任务"\n\nmsgid "日常任务"\nmsgstr "重复"\n',
                encoding="utf-8",
            )

            prof = inspect_project(repo)
            self.assertIsNotNone(prof)
            assert prof is not None
            self.assertEqual(prof.generation, "3.x-kit")
            self.assertEqual(len(prof.config_summary.onetime_tasks), 1)

            ws = discover_workspace(tmp)
            self.assertEqual(len(ws), 1)

            rep = run_doctor(repo)
            self.assertEqual(rep["status"], "error")
            rule_ids = {f["rule_id"] for f in rep["findings"]}
            self.assertIn("CFG-SEQUENCE-TRAP", rule_ids)
            self.assertIn("PYAPPIFY-SYNC", rule_ids)
            self.assertIn("TPL-SPLIT-GEOM", rule_ids)
            self.assertIn("OCR-FIX-LEN", rule_ids)
            self.assertIn("I18N-DUP-MSGID", rule_ids)

    def test_config_migration_guard_against_git_head(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "ok-mig"
            (repo / "src" / "tasks").mkdir(parents=True)
            subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)

            task_file = repo / "src" / "tasks" / "DailyTask.py"
            task_file.write_text(
                "class DailyTask:\n"
                "    def __init__(self):\n"
                '        self.default_config = {"体力上限": 180, "自动领奖": True}\n',
                encoding="utf-8",
            )
            subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

            task_file.write_text(
                "class DailyTask:\n"
                "    def __init__(self):\n"
                '        self.default_config = {"最大体力": 180, "自动领奖": True}\n',
                encoding="utf-8",
            )
            findings = check_config_migrations_against_git(repo, "HEAD")
            self.assertEqual(len(findings), 1)
            self.assertIn("体力上限", findings[0].message)

            task_file.write_text(
                "class DailyTask:\n"
                '    config_key_migrations = {"体力上限": "最大体力"}\n'
                "    def __init__(self):\n"
                '        self.default_config = {"最大体力": 180, "自动领奖": True}\n',
                encoding="utf-8",
            )
            findings_after = check_config_migrations_against_git(repo, "HEAD")
            self.assertEqual(len(findings_after), 0)

    def test_stdio_mcp_server_initialize_and_list_tools(self) -> None:
        requests = "\n".join(
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
            ]
        ) + "\n"
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", "-m", "ok_harness", "serve-mcp", "--workspace", str(SRC_ROOT.parent)],
            input=requests,
            env={**dict(__import__("os").environ), "PYTHONPATH": str(SRC_ROOT)},
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
            check=True,
        )
        lines = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0]["result"]["serverInfo"]["name"], "ok-harness")
        tool_names = {t["name"] for t in lines[1]["result"]["tools"]}
        self.assertIn("ok_discover_projects", tool_names)
        self.assertIn("ok_project_doctor", tool_names)
        self.assertIn("ok_sandbox_smoke", tool_names)
        self.assertIn("ok_mcp_proxy_call", tool_names)


if __name__ == "__main__":
    unittest.main()
