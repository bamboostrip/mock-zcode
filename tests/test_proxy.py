"""proxy 转发核心测试（用 respx mock httpx 上游）。

覆盖之前出 bug 的三个关键行为：
  1. body 完整透传（thinking/effort 字段不丢）
  2. 重试触发（429 → 退避 → 重试 → 成功）
  3. ZCode 身份 header 注入
  4. 流式正确返回（iter_bytes 透传）
"""

import json

import httpx
import pytest
import respx

from proxy import Proxy, ProxyConfig


UPSTREAM = "https://open.bigmodel.cn/api/anthropic"
MESSAGES_URL = f"{UPSTREAM}/v1/messages"


class FakeConfig:
    zcode_app_version = "3.1.0"
    zcode_agent = "glm"
    zcode_title = "Z Code@electron"
    zcode_referer = "https://zcode.z.ai"
    zcode_session_id = ""
    api_key = "test-plan-key"
    upstream_timeout = 30.0


def make_proxy(**overrides):
    cfg = FakeConfig()
    defaults = {"max_retries": 3, "initial_delay": 0.0}  # delay=0 加速测试
    defaults.update(overrides)
    pcfg = ProxyConfig(**defaults)
    return Proxy(cfg, pcfg)


# ---- 非流式：成功转发 + body 透传 + header 注入 ---------------------------- #


@respx.mock
@pytest.mark.asyncio
async def test_non_stream_success_passes_body_and_injects_headers():
    """非流式成功：上游收到透传的 body（含 thinking 字段）+ ZCode 身份 header。"""
    captured = {}

    def handler(request):
        captured["body"] = json.loads(request.content)
        captured["headers"] = dict(request.headers)
        return httpx.Response(200, json={"id": "msg1", "content": [{"type": "text", "text": "hi"}],
                                         "usage": {"input_tokens": 5, "output_tokens": 2}})

    respx.post(MESSAGES_URL).mock(side_effect=handler)
    proxy = make_proxy()

    body = json.dumps({"model": "GLM-5.2", "thinking": {"type": "enabled", "budget_tokens": 1000},
                       "output_config": {"effort": "max"}, "messages": []}).encode()

    result = await proxy.forward("POST", MESSAGES_URL, body, stream=False)

    # body 完整透传（thinking/effort 不丢）
    assert captured["body"]["thinking"]["budget_tokens"] == 1000
    assert captured["body"]["output_config"]["effort"] == "max"
    # ZCode 身份 header 注入
    assert captured["headers"]["user-agent"] == "ZCode/3.1.0"
    assert captured["headers"]["x-zcode-agent"] == "glm"
    # plan key 注入
    assert captured["headers"]["x-api-key"] == "test-plan-key"
    # 结果返回
    assert result.status == 200
    assert json.loads(result.body)["id"] == "msg1"


# ---- 非流式：429 重试后成功 ------------------------------------------------ #


@respx.mock
@pytest.mark.asyncio
async def test_retries_on_429_then_succeeds():
    """上游先 429，重试后 200 → 应返回 200，且请求了 2 次。"""
    route = respx.post(MESSAGES_URL).mock(
        side_effect=[httpx.Response(429, json={"error": "rate"}),
                     httpx.Response(200, json={"id": "msg1"})]
    )
    proxy = make_proxy(initial_delay=0.0)
    body = json.dumps({"model": "GLM-5.2", "messages": []}).encode()

    result = await proxy.forward("POST", MESSAGES_URL, body, stream=False)

    assert result.status == 200
    assert route.call_count == 2  # 第 1 次 429，第 2 次成功


# ---- 非流式：重试耗尽 ----------------------------------------------------- #


@respx.mock
@pytest.mark.asyncio
async def test_retries_exhausted_returns_last_error():
    """上游一直 503，重试 max_retries 次后返回最后的 503。"""
    route = respx.post(MESSAGES_URL).mock(
        return_value=httpx.Response(503, json={"error": "unavailable"})
    )
    proxy = make_proxy(max_retries=2, initial_delay=0.0)
    body = json.dumps({"model": "GLM-5.2", "messages": []}).encode()

    result = await proxy.forward("POST", MESSAGES_URL, body, stream=False)

    assert result.status == 503
    assert route.call_count == 3  # 初始 1 次 + 重试 2 次


# ---- 非流式：非重试状态码不重试 ------------------------------------------- #


@respx.mock
@pytest.mark.asyncio
async def test_no_retry_on_400():
    """400 不重试，直接返回。"""
    route = respx.post(MESSAGES_URL).mock(
        return_value=httpx.Response(400, json={"error": {"type": "bad_request"}})
    )
    proxy = make_proxy()
    body = json.dumps({"model": "GLM-5.2", "messages": []}).encode()

    result = await proxy.forward("POST", MESSAGES_URL, body, stream=False)

    assert result.status == 400
    assert route.call_count == 1


# ---- 流式：正确返回 byte stream ------------------------------------------- #


@respx.mock
@pytest.mark.asyncio
async def test_stream_returns_byte_iterator():
    """流式请求返回 async byte 迭代器，内容完整透传。"""
    sse_lines = [
        b'data: {"choices":[{"delta":{"content":"hello"}}]}\n\n',
        b'data: {"choices":[{"delta":{"content":" world"}}]}\n\n',
        b'data: [DONE]\n\n',
    ]
    respx.post(MESSAGES_URL).mock(
        return_value=httpx.Response(200, content=b"".join(sse_lines),
                                    headers={"content-type": "text/event-stream"})
    )
    proxy = make_proxy()
    body = json.dumps({"model": "GLM-5.2", "stream": True, "messages": []}).encode()

    result = await proxy.forward("POST", MESSAGES_URL, body, stream=True)

    assert result.status == 200
    assert result.is_stream
    # 消费流，验证内容完整
    received = b""
    async for chunk in result.byte_stream:
        received += chunk
    assert b"hello" in received
    assert b"[DONE]" in received


# ---- 流式：首字节前失败可重试，开始后不重试 ------------------------------- #


@respx.mock
@pytest.mark.asyncio
async def test_stream_retry_before_first_byte():
    """流式请求在收到响应头前 503 → 重试 → 200 流。"""
    sse = b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n'
    route = respx.post(MESSAGES_URL).mock(
        side_effect=[httpx.Response(503, json={"error": "x"}),
                     httpx.Response(200, content=sse, headers={"content-type": "text/event-stream"})]
    )
    proxy = make_proxy(initial_delay=0.0)
    body = json.dumps({"model": "GLM-5.2", "stream": True, "messages": []}).encode()

    result = await proxy.forward("POST", MESSAGES_URL, body, stream=True)

    assert result.status == 200
    assert route.call_count == 2  # 503 重试后成功
    async for _ in result.byte_stream:
        pass
