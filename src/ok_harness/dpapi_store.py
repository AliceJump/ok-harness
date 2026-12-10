"""Windows DPAPI credential protection and SQLite session/trace persistence for ok-harness."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import json
import os
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any


def default_data_dir() -> Path:
    override = os.environ.get("OK_HARNESS_DATA_DIR")
    if override:
        p = Path(override).resolve()
    else:
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home())
        p = base / "OkHarness"
    p.mkdir(parents=True, exist_ok=True)
    return p


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", ctypes.wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def dpapi_protect(plaintext: str) -> bytes:
    raw = plaintext.encode("utf-8")
    if os.name != "nt":
        return raw
    buf = ctypes.create_string_buffer(raw, len(raw))
    in_blob = _DATA_BLOB(len(raw), buf)
    out_blob = _DATA_BLOB()
    if not ctypes.windll.crypt32.CryptProtectData(ctypes.byref(in_blob), None, None, None, None, 0, ctypes.byref(out_blob)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out_blob.pbData)


def dpapi_unprotect(cipher: bytes) -> str:
    if os.name != "nt":
        return cipher.decode("utf-8")
    buf = ctypes.create_string_buffer(cipher, len(cipher))
    in_blob = _DATA_BLOB(len(cipher), buf)
    out_blob = _DATA_BLOB()
    if not ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(in_blob), None, None, None, None, 0, ctypes.byref(out_blob)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData).decode("utf-8")
    finally:
        ctypes.windll.kernel32.LocalFree(out_blob.pbData)


class SecretVault:
    """DPAPI-backed write-only secret store, with read-only reuse of local AgentDesk codex-muti key."""

    def __init__(self, data_dir: Path | None = None) -> None:
        self.data_dir = data_dir or default_data_dir()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.vault_file = self.data_dir / "providers.dpapi"
        self._lock = threading.RLock()

    def _load_map(self) -> dict[str, str]:
        if not self.vault_file.is_file():
            return {}
        try:
            text = dpapi_unprotect(self.vault_file.read_bytes())
            data = json.loads(text)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_map(self, mapping: dict[str, str]) -> None:
        raw = dpapi_protect(json.dumps(mapping, ensure_ascii=False))
        tmp = self.vault_file.with_suffix(".tmp")
        tmp.write_bytes(raw)
        tmp.replace(self.vault_file)

    def set_secret(self, provider_id: str, api_key: str) -> None:
        with self._lock:
            m = self._load_map()
            if api_key:
                m[provider_id] = api_key.strip()
            else:
                m.pop(provider_id, None)
            self._save_map(m)

    def get_secret(self, provider_id: str) -> str | None:
        with self._lock:
            m = self._load_map()
            if provider_id in m and m[provider_id]:
                return m[provider_id]
        if provider_id == "codex-muti":
            env_key = os.environ.get("OK_HARNESS_CODEX_MUTI_KEY") or os.environ.get("AGENTDESK_API_KEY")
            if env_key:
                return env_key.strip()
            agentdesk_dpapi = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "AgentDesk" / "api-key.dpapi"
            if agentdesk_dpapi.is_file():
                try:
                    return dpapi_unprotect(agentdesk_dpapi.read_bytes()).strip()
                except Exception:
                    return None
        return None

    def has_secret(self, provider_id: str) -> bool:
        return bool(self.get_secret(provider_id))


DEFAULT_PROVIDERS: list[dict[str, Any]] = [
    {
        "id": "codex-muti",
        "name": "本机 Codex Pool (codex-muti)",
        "protocol": "responses",
        "base_url": "http://127.0.0.1:3210/api/v1",
        "default_model": "gpt-5.2-codex",
        "builtin": True,
    },
    {
        "id": "deepseek",
        "name": "DeepSeek Official API",
        "protocol": "chat_completions",
        "base_url": "https://api.deepseek.com/v1",
        "default_model": "deepseek-chat",
        "builtin": True,
    },
    {
        "id": "openai-custom",
        "name": "自定义 OpenAI 兼容接口",
        "protocol": "chat_completions",
        "base_url": "https://api.openai.com/v1",
        "default_model": "gpt-4.1",
        "builtin": True,
    },
]


class WorkbenchStore:
    """Thread-safe SQLite store for sessions, messages, tool traces, providers, and plugin toggles."""

    def __init__(self, data_dir: Path | None = None) -> None:
        self.data_dir = data_dir or default_data_dir()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "ok_harness.sqlite"
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._init_schema()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                workspace_dir TEXT NOT NULL,
                provider_id TEXT NOT NULL,
                model TEXT NOT NULL,
                effort TEXT NOT NULL DEFAULT 'medium',
                creator_mode INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                api_history_json TEXT NOT NULL DEFAULT '[]'
            );
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                meta_json TEXT NOT NULL DEFAULT '{}',
                created_at REAL NOT NULL
            );
            """
        )
        self._conn.commit()
        if self.get_setting("providers") is None:
            self.set_setting("providers", DEFAULT_PROVIDERS)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def get_setting(self, key: str, default: Any = None) -> Any:
        with self._lock:
            row = self._conn.execute("SELECT value_json FROM settings WHERE key = ?", (key,)).fetchone()
            return json.loads(row["value_json"]) if row else default

    def set_setting(self, key: str, value: Any) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO settings(key, value_json) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                (key, json.dumps(value, ensure_ascii=False)),
            )
            self._conn.commit()

    def list_providers(self, vault: SecretVault) -> list[dict[str, Any]]:
        providers = self.get_setting("providers", DEFAULT_PROVIDERS)
        out: list[dict[str, Any]] = []
        for p in providers:
            out.append({**p, "has_key": vault.has_secret(p["id"])})
        return out

    def upsert_provider(self, provider: dict[str, Any], api_key: str | None, vault: SecretVault) -> dict[str, Any]:
        providers: list[dict[str, Any]] = list(self.get_setting("providers", DEFAULT_PROVIDERS))
        pid = str(provider.get("id") or f"custom-{uuid.uuid4().hex[:8]}").strip()
        clean = {
            "id": pid,
            "name": str(provider.get("name") or pid).strip(),
            "protocol": str(provider.get("protocol") or "chat_completions").strip(),
            "base_url": str(provider.get("base_url") or "").strip().rstrip("/"),
            "default_model": str(provider.get("default_model") or "").strip(),
            "builtin": bool(provider.get("builtin", False)),
        }
        replaced = False
        for idx, existing in enumerate(providers):
            if existing["id"] == pid:
                clean["builtin"] = existing.get("builtin", False)
                providers[idx] = clean
                replaced = True
                break
        if not replaced:
            providers.append(clean)
        self.set_setting("providers", providers)
        if api_key is not None and api_key.strip():
            vault.set_secret(pid, api_key.strip())
        return {**clean, "has_key": vault.has_secret(pid)}

    def create_session(
        self,
        *,
        workspace_dir: str,
        provider_id: str = "codex-muti",
        model: str = "gpt-5.2-codex",
        effort: str = "medium",
        creator_mode: bool = False,
        title: str = "新会话",
    ) -> dict[str, Any]:
        sid = f"sess_{uuid.uuid4().hex[:16]}"
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO sessions(id, title, workspace_dir, provider_id, model, effort, creator_mode, created_at, updated_at)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (sid, title, workspace_dir, provider_id, model, effort, 1 if creator_mode else 0, now, now),
            )
            self._conn.commit()
        return self.get_session(sid)  # type: ignore[return-value]

    def list_sessions(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, title, workspace_dir, provider_id, model, effort, creator_mode, created_at, updated_at FROM sessions ORDER BY updated_at DESC"
            ).fetchall()
            return [{**dict(r), "creator_mode": bool(r["creator_mode"])} for r in rows]

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
            if not row:
                return None
            msgs = self._conn.execute(
                "SELECT id, role, content, meta_json, created_at FROM messages WHERE session_id = ? ORDER BY id ASC",
                (session_id,),
            ).fetchall()
            d = dict(row)
            d["creator_mode"] = bool(d["creator_mode"])
            d["api_history"] = json.loads(d.pop("api_history_json") or "[]")
            d["messages"] = [
                {
                    "id": m["id"],
                    "role": m["role"],
                    "content": m["content"],
                    "meta": json.loads(m["meta_json"] or "{}"),
                    "created_at": m["created_at"],
                }
                for m in msgs
            ]
            return d

    def update_session(self, session_id: str, **fields: Any) -> dict[str, Any] | None:
        allowed = {"title", "workspace_dir", "provider_id", "model", "effort", "creator_mode", "api_history"}
        sets: list[str] = ["updated_at = ?"]
        vals: list[Any] = [time.time()]
        for k, v in fields.items():
            if k not in allowed:
                continue
            if k == "creator_mode":
                sets.append("creator_mode = ?")
                vals.append(1 if v else 0)
            elif k == "api_history":
                sets.append("api_history_json = ?")
                vals.append(json.dumps(v, ensure_ascii=False))
            else:
                sets.append(f"{k} = ?")
                vals.append(v)
        vals.append(session_id)
        with self._lock:
            self._conn.execute(f"UPDATE sessions SET {', '.join(sets)} WHERE id = ?", vals)
            self._conn.commit()
        return self.get_session(session_id)

    def delete_session(self, session_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
            self._conn.commit()

    def append_message(self, session_id: str, role: str, content: str, meta: dict[str, Any] | None = None) -> dict[str, Any]:
        now = time.time()
        meta_str = json.dumps(meta or {}, ensure_ascii=False)
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO messages(session_id, role, content, meta_json, created_at) VALUES(?, ?, ?, ?, ?)",
                (session_id, role, content, meta_str, now),
            )
            self._conn.execute("UPDATE sessions SET updated_at = ? WHERE id = ?", (now, session_id))
            self._conn.commit()
            mid = cur.lastrowid
        return {"id": mid, "role": role, "content": content, "meta": meta or {}, "created_at": now}
