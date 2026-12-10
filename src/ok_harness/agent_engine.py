"""Autonomous multi-turn tool-calling Agent Loop with SSE event streaming and workspace context."""

from __future__ import annotations

import json
import queue
import threading
import time
from pathlib import Path
from typing import Any

from ok_harness.discovery import inspect_project
from ok_harness.dpapi_store import SecretVault, WorkbenchStore
from ok_harness.plugin_runtime import PluginHost
from ok_harness.providers import TurnResponse, stream_chat_completions_api, stream_responses_api


class SessionEventBus:
    """Pub/sub SSE broadcaster per session."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: dict[str, list[queue.Queue[dict[str, Any] | None]]] = {}

    def subscribe(self, session_id: str) -> queue.Queue[dict[str, Any] | None]:
        q: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=500)
        with self._lock:
            self._subscribers.setdefault(session_id, []).append(q)
        return q

    def unsubscribe(self, session_id: str, q: queue.Queue[dict[str, Any] | None]) -> None:
        with self._lock:
            subs = self._subscribers.get(session_id, [])
            if q in subs:
                subs.remove(q)

    def publish(self, session_id: str, event_type: str, payload: dict[str, Any]) -> None:
        msg = {"type": event_type, "ts": time.time(), **payload}
        with self._lock:
            subs = list(self._subscribers.get(session_id, []))
        for q in subs:
            try:
                q.put_nowait(msg)
            except queue.Full:
                pass


class AgentEngine:
    """Coordinates the autonomous coding loop across providers, workspace context, and PluginHost tools."""

    def __init__(self, store: WorkbenchStore, vault: SecretVault, plugins: PluginHost) -> None:
        self.store = store
        self.vault = vault
        self.plugins = plugins
        self.bus = SessionEventBus()
        self._lock = threading.Lock()
        self._active_cancels: dict[str, threading.Event] = {}

    def is_running(self, session_id: str) -> bool:
        with self._lock:
            return session_id in self._active_cancels

    def stop_session(self, session_id: str) -> bool:
        with self._lock:
            ev = self._active_cancels.get(session_id)
            if ev:
                ev.set()
                return True
        return False

    def build_system_instructions(self, session: dict[str, Any]) -> str:
        ws = Path(session["workspace_dir"]).resolve()
        prof = inspect_project(ws)
        parts = [
            "你是 **ok-harness** —— 专精于 `ok-script` 游戏与桌面自动化生态的独立 Agent 编码工作台（类 DeepSeek Harness 可插拔架构）。",
            "请直接使用简体中文与开发者高效协作：结论先行、修改准确、验证闭环，绝不臆造不存在的框架方法、模板名或语言键。",
            f"当前绑定工作区目录: `{ws}`",
        ]
        if prof:
            parts.append(
                f"工作区画像: name=`{prof.name}`, kind=`{prof.kind}`, ok-script=`{prof.ok_script_version}` ({prof.generation}), "
                f"UI=`{prof.ui_stack}`, OCR=`{prof.ocr_stack}`, config=`{prof.config_summary.config_module}`, "
                f"tasks={len(prof.config_summary.onetime_tasks)} onetime / {len(prof.config_summary.trigger_tasks)} trigger / {len(prof.config_summary.custom_tabs)} tabs."
            )
        agents_md = ws / "AGENTS.md"
        if agents_md.is_file():
            try:
                snippet = agents_md.read_text(encoding="utf-8-sig", errors="replace")[:3500]
                parts.append(f"=== 当前仓库 AGENTS.md 强制规范摘要 ===\n{snippet}")
            except OSError:
                pass

        for sec in self.plugins.get_prompt_sections():
            parts.append(sec)

        if session.get("creator_mode"):
            parts.append(
                "【⚡ Creator Mode 已激活】用户当前开启了插件创造者模式！若用户提出新增工具、工作流按钮、统计卡片或自定义检查器，"
                "请优先通过 `plugin_create_or_update` 编写并热挂载一个新的 `ok-harness` 插件（包含 `apply(ctx)`、工具与 `ctx.register_ui_slot` 交互卡片），随后实测验证。"
            )
        return "\n\n".join(parts)

    def submit_user_message(self, session_id: str, text: str) -> dict[str, Any]:
        sess = self.store.get_session(session_id)
        if not sess:
            raise KeyError(f"会话不存在: {session_id}")
        with self._lock:
            if session_id in self._active_cancels:
                raise RuntimeError("该会话正在执行任务，请等待完成或先点击停止。")
            cancel_ev = threading.Event()
            self._active_cancels[session_id] = cancel_ev

        clean_text = text.strip()
        if sess["title"] in ("新会话", "New Session") and clean_text:
            self.store.update_session(session_id, title=clean_text[:36])

        user_msg = self.store.append_message(session_id, "user", clean_text)
        self.bus.publish(session_id, "user_message", {"message": user_msg})

        thread = threading.Thread(
            target=self._run_loop_thread,
            args=(session_id, clean_text, cancel_ev),
            name=f"ok-agent-{session_id[-6:]}",
            daemon=True,
        )
        thread.start()
        return {"ok": True, "session_id": session_id, "message": user_msg}

    def _rebuild_chat_history_from_ui_messages(self, ui_messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for m in ui_messages:
            if m["role"] in ("user", "assistant") and m["content"]:
                out.append({"role": m["role"], "content": m["content"]})
        return out

    def _run_loop_thread(self, session_id: str, user_text: str, cancel_ev: threading.Event) -> None:
        self.bus.publish(session_id, "turn_started", {"session_id": session_id})
        try:
            sess = self.store.get_session(session_id)
            if not sess:
                return
            providers = {p["id"]: p for p in self.store.list_providers(self.vault)}
            prov = providers.get(sess["provider_id"])
            if not prov:
                raise RuntimeError(f"未找到模型服务配置: {sess['provider_id']}")
            api_key = self.vault.get_secret(prov["id"])
            if not api_key:
                raise RuntimeError(
                    f"模型服务 `{prov['name']}` 尚未配置 API Key。请点击左下角「模型与 API 设置」填入密钥，或启动本机 codex-muti。"
                )

            protocol = prov.get("protocol", "chat_completions")
            instructions = self.build_system_instructions(sess)
            tools_schema = self.plugins.get_tools_schema()
            ws_dir = sess["workspace_dir"]

            stored_hist = sess.get("api_history") or {}
            if not isinstance(stored_hist, dict) or stored_hist.get("protocol") != protocol:
                base_msgs = self._rebuild_chat_history_from_ui_messages((sess.get("messages") or [])[:-1])
                history_items: list[dict[str, Any]] = base_msgs
            else:
                history_items = list(stored_hist.get("items") or [])

            history_items.append({"role": "user", "content": user_text})

            traces_for_turn: list[dict[str, Any]] = []
            max_steps = 25

            for step_idx in range(1, max_steps + 1):
                if cancel_ev.is_set():
                    raise InterruptedError("已按用户请求停止执行。")

                self.bus.publish(session_id, "step_started", {"step": step_idx})

                def _on_delta(kind: str, delta: str, cur_step: int = step_idx) -> None:
                    self.bus.publish(session_id, f"{kind}_delta", {"delta": delta, "step": cur_step})

                if protocol == "responses":
                    turn_res: TurnResponse = stream_responses_api(
                        base_url=prov["base_url"],
                        api_key=api_key,
                        session_id=session_id,
                        model=sess["model"],
                        instructions=instructions,
                        input_items=history_items,
                        tools_schema=tools_schema,
                        effort=sess.get("effort", "medium"),
                        cancel_event=cancel_ev,
                        on_delta=_on_delta,
                    )
                    history_items.extend(turn_res.raw_output_items)
                else:
                    turn_res = stream_chat_completions_api(
                        base_url=prov["base_url"],
                        api_key=api_key,
                        model=sess["model"],
                        instructions=instructions,
                        messages_history=history_items,
                        tools_schema=tools_schema,
                        cancel_event=cancel_ev,
                        on_delta=_on_delta,
                    )
                    history_items.extend(turn_res.raw_output_items)

                if not turn_res.tool_calls:
                    final_text = turn_res.text or "（已完成操作）"
                    saved_msg = self.store.append_message(
                        session_id,
                        "assistant",
                        final_text,
                        meta={
                            "reasoning": turn_res.reasoning_summary,
                            "traces": traces_for_turn,
                            "usage": turn_res.usage,
                            "model": sess["model"],
                        },
                    )
                    self.store.update_session(session_id, api_history={"protocol": protocol, "items": history_items[-80:]})
                    self.bus.publish(session_id, "assistant_message", {"message": saved_msg})
                    break

                for tc in turn_res.tool_calls:
                    if cancel_ev.is_set():
                        raise InterruptedError("已按用户请求停止工具执行。")
                    t0 = time.monotonic()
                    try:
                        parsed_args = json.loads(tc.arguments_json) if tc.arguments_json.strip() else {}
                    except ValueError:
                        parsed_args = {"_raw": tc.arguments_json}

                    self.bus.publish(
                        session_id,
                        "tool_call_started",
                        {"call_id": tc.call_id, "name": tc.name, "arguments": parsed_args},
                    )
                    is_err = False
                    try:
                        raw_out = self.plugins.call_tool(tc.name, parsed_args, ws_dir)
                        out_str = json.dumps(raw_out, ensure_ascii=False) if not isinstance(raw_out, str) else raw_out
                    except Exception as exc:
                        is_err = True
                        raw_out = {"error": f"{type(exc).__name__}: {exc}"}
                        out_str = json.dumps(raw_out, ensure_ascii=False)

                    elapsed_ms = int((time.monotonic() - t0) * 1000)
                    capped_str = out_str if len(out_str) <= 24000 else (out_str[:24000] + "\n...[truncated]")

                    trace_entry = {
                        "call_id": tc.call_id,
                        "name": tc.name,
                        "arguments": parsed_args,
                        "output_preview": capped_str[:4000],
                        "is_error": is_err,
                        "duration_ms": elapsed_ms,
                    }
                    traces_for_turn.append(trace_entry)
                    self.bus.publish(session_id, "tool_call_finished", trace_entry)

                    if protocol == "responses":
                        history_items.append(
                            {
                                "type": "function_call_output",
                                "call_id": tc.call_id,
                                "output": capped_str,
                            }
                        )
                    else:
                        history_items.append(
                            {
                                "role": "tool",
                                "tool_call_id": tc.call_id,
                                "content": capped_str,
                            }
                        )
            else:
                msg = self.store.append_message(
                    session_id,
                    "assistant",
                    "已达到单轮最大工具调用步数（25 步），请确认当前进展后发送继续指令。",
                    meta={"traces": traces_for_turn},
                )
                self.store.update_session(session_id, api_history={"protocol": protocol, "items": history_items[-80:]})
                self.bus.publish(session_id, "assistant_message", {"message": msg})

        except InterruptedError as exc:
            msg = self.store.append_message(session_id, "system", f"⏹ {exc}")
            self.bus.publish(session_id, "turn_error", {"error": str(exc), "cancelled": True, "message": msg})
        except Exception as exc:
            msg = self.store.append_message(session_id, "system", f"⚠️ {exc}")
            self.bus.publish(session_id, "turn_error", {"error": str(exc), "cancelled": False, "message": msg})
        finally:
            with self._lock:
                self._active_cancels.pop(session_id, None)
            self.bus.publish(session_id, "turn_finished", {"session_id": session_id})
