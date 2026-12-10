"""Dynamic ok-script MCP connection discovery, Streamable HTTP client, and unified Stdio MCP server."""

from __future__ import annotations

import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from ok_harness.discovery import discover_workspace, probe_tcp_alive
from ok_harness.doctor import check_config_migrations_against_git, run_doctor
from ok_harness.sandbox import list_all_skills, run_safe_tests, run_sandbox_smoke


def discover_live_mcp_records(target_path: str | Path, *, include_secret: bool = False) -> list[dict[str, Any]]:
    root = Path(target_path).resolve()
    profiles = discover_workspace(root)
    repo_dirs = [Path(p.path) for p in profiles] if profiles else [root]

    records: list[dict[str, Any]] = []
    seen: set[tuple[int, str]] = set()
    for repo in repo_dirs:
        conn_dir = repo / "logs" / "mcp" / "connections"
        files: list[Path] = []
        if conn_dir.is_dir():
            files.extend(sorted(conn_dir.glob("*.json")))
        fallback = repo / "logs" / "mcp" / "connection.json"
        if fallback.is_file():
            files.append(fallback)
        for p in files:
            try:
                rec = json.loads(p.read_text(encoding="utf-8"))
                url = str(rec.get("url", ""))
                pid = int(rec.get("pid", 0))
                token = str(rec.get("token", ""))
                m = re.match(r"^http://(127\.0\.0\.1|localhost):(\d+)/mcp$", url)
                if not m or pid <= 0 or not token:
                    continue
                host, port = m.group(1), int(m.group(2))
                if not probe_tcp_alive(host, port):
                    continue
                key = (pid, url)
                if key in seen:
                    continue
                seen.add(key)
                entry: dict[str, Any] = {
                    "project": repo.name,
                    "project_directory": str(rec.get("project_directory", repo)),
                    "url": url,
                    "pid": pid,
                    "connection_file": str(p),
                    "token_preview": f"{token[:6]}...{token[-4:]}" if len(token) > 12 else "***",
                }
                if include_secret:
                    entry["token"] = token
                records.append(entry)
            except Exception:
                continue
    return records


class OkMcpClient:
    """Minimal Streamable HTTP JSON-RPC 2.0 client for ok-script's LocalMcpServer."""

    def __init__(self, url: str, token: str, timeout: float = 30.0) -> None:
        self.url = url
        self.token = token
        self.timeout = timeout
        self._session_id: str | None = None
        self._next_id = 1
        self._initialized = False

    def _post(self, payload: dict[str, Any], *, expect_reply: bool = True) -> dict[str, Any] | None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {self.token}",
        }
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        req = urllib.request.Request(self.url, data=body, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            sid = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id")
            if sid:
                self._session_id = sid
            raw = resp.read().decode("utf-8", errors="replace")
            if not expect_reply or not raw.strip():
                return None
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "text/event-stream" in ctype:
                for line in raw.splitlines():
                    if line.startswith("data:"):
                        data_str = line[len("data:") :].strip()
                        if data_str:
                            return json.loads(data_str)
                return None
            return json.loads(raw)

    def ensure_initialized(self) -> None:
        if self._initialized:
            return
        req_id = self._next_id
        self._next_id += 1
        self._post(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "ok-harness", "version": "0.1.0"},
                },
            },
            expect_reply=True,
        )
        try:
            self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, expect_reply=False)
        except urllib.error.HTTPError:
            pass
        self._initialized = True

    def list_tools(self) -> Any:
        self.ensure_initialized()
        req_id = self._next_id
        self._next_id += 1
        resp = self._post({"jsonrpc": "2.0", "id": req_id, "method": "tools/list", "params": {}})
        return (resp or {}).get("result", resp)

    def call_tool(self, tool_name: str, arguments: dict[str, Any] | None = None) -> Any:
        self.ensure_initialized()
        req_id = self._next_id
        self._next_id += 1
        resp = self._post(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": arguments or {}},
            }
        )
        if resp and "error" in resp:
            raise RuntimeError(f"MCP error calling {tool_name}: {resp['error']}")
        return (resp or {}).get("result", resp)


def proxy_call_live_mcp(
    project_dir: str | Path,
    tool_name: str,
    arguments: dict[str, Any] | None = None,
) -> dict[str, Any]:
    records = discover_live_mcp_records(project_dir, include_secret=True)
    if not records:
        return {
            "ok": False,
            "error": f"未在 `{project_dir}` 发现运行中的 ok-script MCP 服务（可运行 `.venv\\Scripts\\python.exe -m ok mcp --config src.config:config` 启动）。",
        }
    target = records[0]
    client = OkMcpClient(target["url"], target["token"])
    result = client.call_tool(tool_name, arguments or {})
    return {
        "ok": True,
        "project": target["project"],
        "url": target["url"],
        "pid": target["pid"],
        "tool": tool_name,
        "result": result,
    }


MCP_TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "name": "ok_discover_projects",
        "description": "Scan a workspace directory and profile all ok-script apps, git worktrees, IDE toolkits, and native derivatives.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_dir": {"type": "string", "description": "Workspace or project directory path."},
            },
        },
    },
    {
        "name": "ok_project_doctor",
        "description": "Run static, dependency, template-geometry, i18n, PyAppify lockfile, and optional git config-migration checks on an ok-script project.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_dir": {"type": "string", "description": "Path to the target ok-script repository."},
                "against_ref": {"type": "string", "description": "Optional git ref (e.g. origin/master or HEAD~1) to verify persisted config_key_migrations."},
            },
            "required": ["project_dir"],
        },
    },
    {
        "name": "ok_check_config_migrations",
        "description": "Compare task default_config keys against a git ref to ensure removed/renamed persisted keys are protected by config_key_migrations.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_dir": {"type": "string"},
                "git_ref": {"type": "string", "default": "HEAD"},
            },
            "required": ["project_dir"],
        },
    },
    {
        "name": "ok_list_skills",
        "description": "List both project-local (.agents/skills) and ok-script wheel-bundled skills without starting Qt GUI.",
        "inputSchema": {
            "type": "object",
            "properties": {"project_dir": {"type": "string"}},
            "required": ["project_dir"],
        },
    },
    {
        "name": "ok_sandbox_smoke",
        "description": "Run zero-pollution sandbox smoke verification (config import, all task/tab imports, and optional ok.ui.qt.kit light/dark QSS check) without touching repo configs/.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_dir": {"type": "string"},
                "qpa": {"type": "string", "default": "offscreen"},
                "check_ui": {"type": "boolean", "default": True},
            },
            "required": ["project_dir"],
        },
    },
    {
        "name": "ok_run_unit_tests",
        "description": "Run the project's unittest suite safely under its local .venv (offscreen Qt, avoiding -t flag collision and ok.test.RunTests crash).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_dir": {"type": "string"},
                "target": {"type": "string", "description": "Optional dotted unittest target, e.g. tests.TestMain."},
                "pattern": {"type": "string", "default": "Test*.py"},
            },
            "required": ["project_dir"],
        },
    },
    {
        "name": "ok_mcp_connections",
        "description": "Discover live localhost ok-script MCP servers across a project or workspace without exposing raw Bearer tokens.",
        "inputSchema": {
            "type": "object",
            "properties": {"target_path": {"type": "string"}},
        },
    },
    {
        "name": "ok_mcp_proxy_call",
        "description": "Dynamically forward a tool call (screenshot, list_tasks, reload_tasks, run_task, run_code, get_run_status, stop_task, list_skills, get_skill) to a project's live ok-script MCP server using its rotating connection token.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_dir": {"type": "string"},
                "tool_name": {"type": "string"},
                "arguments": {"type": "object"},
            },
            "required": ["project_dir", "tool_name"],
        },
    },
]


def _dispatch_mcp_tool(name: str, args: dict[str, Any], default_workspace: str) -> Any:
    if name == "ok_discover_projects":
        ws = args.get("workspace_dir") or default_workspace
        return [p.to_dict() for p in discover_workspace(ws)]
    if name == "ok_project_doctor":
        return run_doctor(args["project_dir"], against_ref=args.get("against_ref"))
    if name == "ok_check_config_migrations":
        findings = check_config_migrations_against_git(Path(args["project_dir"]), args.get("git_ref") or "HEAD")
        return {"findings": [f.to_dict() for f in findings], "ok": len(findings) == 0}
    if name == "ok_list_skills":
        return list_all_skills(args["project_dir"])
    if name == "ok_sandbox_smoke":
        return run_sandbox_smoke(
            args["project_dir"],
            qpa=str(args.get("qpa", "offscreen")),
            check_ui=bool(args.get("check_ui", True)),
        )
    if name == "ok_run_unit_tests":
        return run_safe_tests(
            args["project_dir"],
            target=args.get("target"),
            pattern=str(args.get("pattern", "Test*.py")),
        )
    if name == "ok_mcp_connections":
        return discover_live_mcp_records(args.get("target_path") or default_workspace, include_secret=False)
    if name == "ok_mcp_proxy_call":
        return proxy_call_live_mcp(args["project_dir"], args["tool_name"], args.get("arguments"))
    raise ValueError(f"Unknown tool: {name}")


def serve_stdio_mcp(default_workspace: str) -> int:
    """Serve JSON-RPC 2.0 MCP over stdio (auto-detecting newline-delimited vs Content-Length framing)."""
    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer

    def _write_msg(msg: dict[str, Any], framed: bool) -> None:
        raw = json.dumps(msg, ensure_ascii=False).encode("utf-8")
        if framed:
            header = f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii")
            stdout.write(header + raw)
        else:
            stdout.write(raw + b"\n")
        stdout.flush()

    while True:
        first_line = stdin.readline()
        if not first_line:
            return 0
        stripped = first_line.strip()
        if not stripped:
            continue

        use_framed = False
        if stripped.lower().startswith(b"content-length:"):
            use_framed = True
            length = int(stripped.split(b":", 1)[1].strip())
            while True:
                hdr = stdin.readline()
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break
            body_bytes = stdin.read(length)
            req = json.loads(body_bytes.decode("utf-8"))
        else:
            req = json.loads(stripped.decode("utf-8"))

        method = req.get("method", "")
        req_id = req.get("id")
        if req_id is None:
            continue  # notification

        try:
            if method == "initialize":
                result: Any = {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "ok-harness", "version": "0.1.0"},
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": MCP_TOOLS_SCHEMA}
            elif method == "tools/call":
                params = req.get("params") or {}
                out = _dispatch_mcp_tool(params.get("name", ""), params.get("arguments") or {}, default_workspace)
                result = {
                    "content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False, indent=2)}],
                    "isError": False,
                }
            else:
                _write_msg(
                    {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}},
                    use_framed,
                )
                continue
            _write_msg({"jsonrpc": "2.0", "id": req_id, "result": result}, use_framed)
        except Exception as exc:
            _write_msg(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}],
                        "isError": True,
                    },
                },
                use_framed,
            )
