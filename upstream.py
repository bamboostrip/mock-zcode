"""上游端点定义 + ZCode 身份 header 构建。

header 拼装逻辑逆向自 ZCode 客户端（zcode.cjs 中的 zYn / grt / createDefaultProviderHeaders
函数）。这些 header 是智谱侧识别"请求来自 ZCode 客户端"的依据，转发时必须复刻。
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from config import Config

# 上游端点（智谱 Coding Plan 指定 baseurl）
ANTHROPIC_UPSTREAM = "https://open.bigmodel.cn/api/anthropic"
OPENAI_UPSTREAM = "https://open.bigmodel.cn/api/coding/paas/v4"


def build_zcode_headers(cfg: "Config", *, kind: str) -> dict[str, str]:
    """构建发往上游的身份标识 header。

    对应 ZCode 源码中的两组 header：
      1. 静态身份头（createDefaultProviderHeaders / zYn）:
         User-Agent / X-ZCode-App-Version / X-Title / X-ZCode-Agent / HTTP-Referer
      2. 单次请求归因头（createModelRequestAttributionHeaders / grt）:
         x-request-id / x-zcode-trace-id / x-session-id / x-query-id

    session_id 在一个 relay 进程内保持稳定，模拟一个长期 ZCode 会话。
    """
    request_id = f"req_{uuid.uuid4().hex[:24]}"
    trace_id = f"trace_{uuid.uuid4().hex[:24]}"
    session_id = cfg.zcode_session_id or f"sess_{uuid.uuid4()}"

    headers = {
        # ---- 静态身份 ----
        "User-Agent": f"ZCode/{cfg.zcode_app_version}",
        "X-ZCode-App-Version": cfg.zcode_app_version,
        "X-ZCode-Agent": cfg.zcode_agent,
        "X-Title": cfg.zcode_title,
        "HTTP-Referer": cfg.zcode_referer,
        # ---- 单次请求归因 ----
        "x-request-id": request_id,
        "x-zcode-trace-id": trace_id,
        "x-session-id": session_id,
    }

    if kind == "anthropic":
        headers["anthropic-version"] = "2023-06-01"
        headers["anthropic-beta"] = "fine-grained-tool-streaming-2025-05-14"
    elif kind == "openai":
        # OpenAI 兼容路径同样带上身份头，保持来源标识一致
        pass

    return headers


# --------------------------------------------------------------------------- #
# OpenAI <-> Anthropic 协议转换
# （本版默认各走各的原生端点，无需转换；下列函数预留给未来需要互通的场景。）
# --------------------------------------------------------------------------- #


def openai_to_anthropic_body(openai_payload: dict) -> dict:
    """把 OpenAI chat/completions 请求体转成 Anthropic /v1/messages 请求体。"""
    messages = []
    system_text = None
    for m in openai_payload.get("messages", []):
        role = m.get("role", "user")
        content = m.get("content", "")
        if role == "system":
            system_text = (system_text + "\n" + content) if system_text else content
            continue
        if isinstance(content, list):
            # OpenAI 多模态片段 -> Anthropic content blocks
            blocks = []
            for part in content:
                t = part.get("type")
                if t == "text":
                    blocks.append({"type": "text", "text": part.get("text", "")})
                elif t == "image_url":
                    url = (part.get("image_url") or {}).get("url", "")
                    blocks.append({"type": "image", "source": {"type": "url", "url": url}})
            content = blocks or ""
        messages.append({"role": role if role in ("user", "assistant") else "user",
                         "content": content})

    body = {
        "model": openai_payload.get("model", "GLM-5.2"),
        "messages": messages,
    }
    if system_text:
        body["system"] = system_text
    if "max_tokens" in openai_payload:
        body["max_tokens"] = openai_payload["max_tokens"]
    elif "max_completion_tokens" in openai_payload:
        body["max_tokens"] = openai_payload["max_completion_tokens"]
    else:
        body["max_tokens"] = 8192
    if openai_payload.get("temperature") is not None:
        body["temperature"] = openai_payload["temperature"]
    if openai_payload.get("top_p") is not None:
        body["top_p"] = openai_payload["top_p"]
    if openai_payload.get("stream"):
        body["stream"] = True
    # tools
    tools = openai_payload.get("tools")
    if tools:
        body["tools"] = [
            {
                "name": t["function"]["name"],
                "description": t["function"].get("description", ""),
                "input_schema": t["function"].get("parameters", {"type": "object"}),
            }
            for t in tools
            if t.get("type") == "function"
        ]
    return body


def anthropic_to_openai_response(anthropic_resp: dict) -> dict:
    """把 Anthropic /v1/messages 响应转成 OpenAI chat/completions 响应格式。"""
    text_parts = []
    tool_calls = []
    for block in anthropic_resp.get("content", []):
        if block.get("type") == "text":
            text_parts.append(block.get("text", ""))
        elif block.get("type") == "tool_use":
            tool_calls.append({
                "id": block.get("id"),
                "type": "function",
                "function": {
                    "name": block.get("name"),
                    "arguments": json_dumps(block.get("input", {})),
                },
            })

    message = {"role": "assistant", "content": "".join(text_parts) or None}
    if tool_calls:
        message["tool_calls"] = tool_calls

    finish_map = {
        "end_turn": "stop",
        "tool_use": "tool_calls",
        "max_tokens": "length",
        "stop_sequence": "stop",
    }
    return {
        "id": anthropic_resp.get("id", f"chatcmpl-{uuid.uuid4().hex[:24]}"),
        "object": "chat.completion",
        "created": 0,
        "model": anthropic_resp.get("model", "GLM-5.2"),
        "choices": [{
            "index": 0,
            "message": message,
            "finish_reason": finish_map.get(anthropic_resp.get("stop_reason"), "stop"),
        }],
        "usage": {
            "prompt_tokens": (anthropic_resp.get("usage") or {}).get("input_tokens", 0),
            "completion_tokens": (anthropic_resp.get("usage") or {}).get("output_tokens", 0),
            "total_tokens": sum((anthropic_resp.get("usage") or {}).get(k, 0)
                                for k in ("input_tokens", "output_tokens")),
        },
    }


def json_dumps(obj) -> str:
    import json
    return json.dumps(obj, ensure_ascii=False)
