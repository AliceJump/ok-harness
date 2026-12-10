"""Unified multi-provider streaming LLM adapter (codex-muti Responses SSE & OpenAI/DeepSeek Chat Completions SSE)."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ToolCallRequest:
    call_id: str
    name: str
    arguments_json: str


@dataclass
class TurnResponse:
    text: str = ""
    reasoning_summary: str = ""
    tool_calls: list[ToolCallRequest] = field(default_factory=list)
    raw_output_items: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)


def probe_provider_models(base_url: str, api_key: str | None, timeout: float = 4.0) -> dict[str, Any]:
    url = f"{base_url.rstrip('/')}/models"
    headers = {"User-Agent": "OkHarness/0.2.0", "Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
        headers["originator"] = "agentdesk"
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            raw_list = data.get("data") or data.get("models") or []
            models = sorted(
                {str(m.get("id") or m.get("slug")) for m in raw_list if isinstance(m, dict) and (m.get("id") or m.get("slug"))}
            )
            return {"reachable": True, "models": models}
    except urllib.error.HTTPError as exc:
        return {"reachable": True, "http_status": exc.code, "error": f"HTTP {exc.code}", "models": []}
    except Exception as exc:
        return {"reachable": False, "error": str(exc), "models": []}


def _iter_sse_lines(resp: Any, cancel_event: threading.Event):
    event_name = ""
    data_lines: list[str] = []
    while True:
        if cancel_event.is_set():
            raise InterruptedError("用户已停止本轮生成。")
        raw_line = resp.readline()
        if not raw_line:
            if data_lines:
                yield event_name or "message", "\n".join(data_lines)
            break
        line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
        if not line:
            if data_lines:
                yield event_name or "message", "\n".join(data_lines)
                data_lines = []
            event_name = ""
        elif line.startswith("event:"):
            event_name = line[6:].strip()
        elif line.startswith("data:"):
            val = line[5:]
            if val.startswith(" "):
                val = val[1:]
            data_lines.append(val)


def stream_responses_api(
    *,
    base_url: str,
    api_key: str,
    session_id: str,
    model: str,
    instructions: str,
    input_items: list[dict[str, Any]],
    tools_schema: list[dict[str, Any]],
    effort: str,
    cancel_event: threading.Event,
    on_delta: Callable[[str, str], None],
) -> TurnResponse:
    """Stream OpenAI / codex-muti `/responses` endpoint (preserving encrypted reasoning & prompt cache headers)."""
    url = f"{base_url.rstrip('/')}/responses"
    resp_tools = [
        {
            "type": "function",
            "name": t["name"],
            "description": t.get("description", ""),
            "parameters": t.get("parameters", {"type": "object", "properties": {}}),
        }
        for t in tools_schema
    ]
    payload: dict[str, Any] = {
        "model": model,
        "instructions": instructions,
        "input": input_items,
        "stream": True,
        "store": False,
        "tools": resp_tools,
        "tool_choice": "auto",
        "parallel_tool_calls": False,
    }
    if effort in ("low", "medium", "high"):
        payload["reasoning"] = {"effort": effort}
        payload["include"] = ["reasoning.encrypted_content"]

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
        "session-id": session_id,
        "thread-id": session_id,
        "originator": "agentdesk",
        "User-Agent": "AgentDesk/1.0.0 OkHarness/0.2.0",
    }
    req = urllib.request.Request(url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers=headers, method="POST")

    out = TurnResponse()
    finished_items: dict[int, dict[str, Any]] = {}
    completed_resp: dict[str, Any] | None = None

    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "text/event-stream" not in ctype:
                body = json.loads(resp.read().decode("utf-8", errors="replace"))
                completed_resp = body
            else:
                for ev_name, data_str in _iter_sse_lines(resp, cancel_event):
                    if data_str == "[DONE]":
                        continue
                    parsed = json.loads(data_str)
                    etype = parsed.get("type") or ev_name
                    if etype == "response.output_text.delta":
                        delta = parsed.get("delta", "")
                        if delta:
                            out.text += delta
                            on_delta("text", delta)
                    elif etype in ("response.reasoning_summary_text.delta", "response.reasoning.delta"):
                        rdelta = parsed.get("delta", "")
                        if rdelta:
                            out.reasoning_summary += rdelta
                            on_delta("reasoning", rdelta)
                    elif etype == "response.output_item.done" and isinstance(parsed.get("item"), dict):
                        idx = parsed.get("output_index", len(finished_items))
                        finished_items[int(idx)] = parsed["item"]
                    elif etype in ("error", "response.failed", "response.incomplete"):
                        err = parsed.get("error") or (parsed.get("response") or {}).get("error") or parsed
                        raise RuntimeError(f"上游 Responses 流返回错误: {err}")
                    elif etype == "response.completed":
                        completed_resp = parsed.get("response") or {}
                        break
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"模型接口 HTTP {exc.code}: {detail}") from exc

    items = (completed_resp or {}).get("output") or []
    if not items and finished_items:
        items = [finished_items[k] for k in sorted(finished_items)]
    out.raw_output_items = items
    out.usage = (completed_resp or {}).get("usage") or {}

    if not out.text:
        for item in items:
            if item.get("type") == "message":
                for c in item.get("content") or []:
                    if c.get("type") in ("output_text", "text") and c.get("text"):
                        out.text += c["text"]

    for item in items:
        if item.get("type") == "function_call":
            out.tool_calls.append(
                ToolCallRequest(
                    call_id=str(item.get("call_id") or item.get("id") or ""),
                    name=str(item.get("name") or ""),
                    arguments_json=str(item.get("arguments") or "{}"),
                )
            )
    return out


def stream_chat_completions_api(
    *,
    base_url: str,
    api_key: str,
    model: str,
    instructions: str,
    messages_history: list[dict[str, Any]],
    tools_schema: list[dict[str, Any]],
    cancel_event: threading.Event,
    on_delta: Callable[[str, str], None],
) -> TurnResponse:
    """Stream standard OpenAI / DeepSeek `/chat/completions` endpoint."""
    url = f"{base_url.rstrip('/')}/chat/completions"
    chat_tools = [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t.get("description", ""),
                "parameters": t.get("parameters", {"type": "object", "properties": {}}),
            },
        }
        for t in tools_schema
    ]
    full_messages = [{"role": "system", "content": instructions}, *messages_history]
    payload: dict[str, Any] = {
        "model": model,
        "messages": full_messages,
        "stream": True,
    }
    if chat_tools:
        payload["tools"] = chat_tools
        payload["tool_choice"] = "auto"

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
        "User-Agent": "OkHarness/0.2.0",
    }
    req = urllib.request.Request(url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers=headers, method="POST")

    out = TurnResponse()
    tc_acc: dict[int, dict[str, str]] = {}

    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "text/event-stream" not in ctype:
                body = json.loads(resp.read().decode("utf-8", errors="replace"))
                choice = ((body.get("choices") or [{}])[0]).get("message") or {}
                out.text = choice.get("content") or ""
                out.reasoning_summary = choice.get("reasoning_content") or ""
                for tc in choice.get("tool_calls") or []:
                    fn = tc.get("function") or {}
                    out.tool_calls.append(
                        ToolCallRequest(
                            call_id=str(tc.get("id") or ""),
                            name=str(fn.get("name") or ""),
                            arguments_json=str(fn.get("arguments") or "{}"),
                        )
                    )
                out.usage = body.get("usage") or {}
            else:
                for _, data_str in _iter_sse_lines(resp, cancel_event):
                    if data_str == "[DONE]":
                        break
                    chunk = json.loads(data_str)
                    if chunk.get("usage"):
                        out.usage = chunk["usage"]
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    if delta.get("reasoning_content"):
                        rc = delta["reasoning_content"]
                        out.reasoning_summary += rc
                        on_delta("reasoning", rc)
                    if delta.get("content"):
                        c = delta["content"]
                        out.text += c
                        on_delta("text", c)
                    for tc_delta in delta.get("tool_calls") or []:
                        idx = int(tc_delta.get("index", 0))
                        slot = tc_acc.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                        if tc_delta.get("id"):
                            slot["id"] += tc_delta["id"]
                        fn = tc_delta.get("function") or {}
                        if fn.get("name"):
                            slot["name"] += fn["name"]
                        if fn.get("arguments"):
                            slot["arguments"] += fn["arguments"]
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"模型接口 HTTP {exc.code}: {detail}") from exc

    for idx in sorted(tc_acc):
        s = tc_acc[idx]
        if s["name"]:
            out.tool_calls.append(
                ToolCallRequest(
                    call_id=s["id"] or f"call_{idx}",
                    name=s["name"],
                    arguments_json=s["arguments"] or "{}",
                )
            )

    assistant_msg: dict[str, Any] = {"role": "assistant", "content": out.text or None}
    if out.tool_calls:
        assistant_msg["tool_calls"] = [
            {
                "id": tc.call_id,
                "type": "function",
                "function": {"name": tc.name, "arguments": tc.arguments_json},
            }
            for tc in out.tool_calls
        ]
    out.raw_output_items = [assistant_msg]
    return out
