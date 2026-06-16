"""FastAPI app 路由集成测试。

用 TestClient（httpx 驱动）+ respx（mock 上游智谱）测端到端：
  healthz / models / 鉴权 / 转发 / 流式
"""

import json

import httpx
import respx
from fastapi.testclient import TestClient

from app import create_app
from config import Config
from proxy import Proxy, ProxyConfig

MGMT_KEY = "test-mgmt-key"
ANTHROPIC = "https://open.bigmodel.cn/api/anthropic"
OPENAI = "https://open.bigmodel.cn/api/coding/paas/v4"
MESSAGES_URL = f"{ANTHROPIC}/v1/messages"
COMPLETIONS_URL = f"{OPENAI}/chat/completions"


def make_config(**overrides) -> Config:
    defaults = dict(
        api_key="test-plan-key",
        anthropic_base=ANTHROPIC,
        openai_base=OPENAI,
        zcode_app_version="3.1.0",
        zcode_agent="glm",
        zcode_title="Z Code@electron",
        zcode_referer="https://zcode.z.ai",
        zcode_session_id="",
        host="127.0.0.1",
        port=8787,
        management_key=MGMT_KEY,
        models=["GLM-5.2"],
        upstream_timeout=30.0,
        log_level="INFO",
    )
    defaults.update(overrides)
    return Config(**defaults)


def make_client(**overrides) -> TestClient:
    cfg = make_config(**overrides)
    proxy = Proxy(cfg, ProxyConfig(max_retries=3, initial_delay=0.0))
    app = create_app(cfg, proxy)
    return TestClient(app)


# ---- healthz --------------------------------------------------------------- #


def test_healthz_returns_ok():
    client = make_client()
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"ok": True, "service": "zcode-relay"}


# ---- 鉴权 ----------------------------------------------------------------- #


def test_post_without_auth_returns_401():
    client = make_client()
    r = client.post("/v1/messages", json={"model": "GLM-5.2", "messages": []})
    assert r.status_code == 401


def test_post_with_wrong_auth_returns_401():
    client = make_client()
    r = client.post("/v1/messages", json={"model": "GLM-5.2", "messages": []},
                    headers={"Authorization": "Bearer wrong"})
    assert r.status_code == 401


# ---- 转发：Anthropic /v1/messages ----------------------------------------- #


@respx.mock
def test_post_messages_forwards_to_anthropic_upstream():
    """/v1/messages 转发到智谱 anthropic 端点，返回响应。"""
    respx.post(MESSAGES_URL).mock(
        return_value=httpx.Response(200, json={"id": "msg1", "content": [{"type": "text", "text": "hi"}]})
    )
    client = make_client()
    r = client.post("/v1/messages",
                    headers={"Authorization": f"Bearer {MGMT_KEY}"},
                    json={"model": "GLM-5.2", "max_tokens": 10, "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200
    assert r.json()["id"] == "msg1"


# ---- 转发：OpenAI /v1/chat/completions ------------------------------------ #


@respx.mock
def test_post_completions_forwards_to_openai_upstream():
    """/v1/chat/completions 转发到智谱 openai 端点。"""
    respx.post(COMPLETIONS_URL).mock(
        return_value=httpx.Response(200, json={"id": "chat1", "choices": [{"message": {"content": "hi"}}]})
    )
    client = make_client()
    r = client.post("/v1/chat/completions",
                    headers={"Authorization": f"Bearer {MGMT_KEY}"},
                    json={"model": "GLM-5.2", "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200
    assert r.json()["id"] == "chat1"


# ---- 流式 ----------------------------------------------------------------- #


@respx.mock
def test_streaming_response_returns_sse():
    """流式请求返回 SSE，内容完整。"""
    sse = b'data: {"choices":[{"delta":{"content":"hi"}}]}\n\ndata: [DONE]\n\n'
    respx.post(COMPLETIONS_URL).mock(
        return_value=httpx.Response(200, content=sse, headers={"content-type": "text/event-stream"})
    )
    client = make_client()
    with client.stream("POST", "/v1/chat/completions",
                       headers={"Authorization": f"Bearer {MGMT_KEY}"},
                       json={"model": "GLM-5.2", "stream": True,
                             "messages": [{"role": "user", "content": "hi"}]}) as r:
        assert r.status_code == 200
        body = b"".join(r.iter_bytes())
        assert b"hi" in body
        assert b"[DONE]" in body


# ---- 模型列表 ------------------------------------------------------------- #


def test_models_returns_list():
    client = make_client(models=["GLM-5.2", "glm-5-turbo"])
    r = client.get("/v1/models", headers={"Authorization": f"Bearer {MGMT_KEY}"})
    assert r.status_code == 200
    ids = [m["id"] for m in r.json()["data"]]
    assert "GLM-5.2" in ids
    assert "glm-5-turbo" in ids


# ---- body 透传：thinking 字段不被破坏 ------------------------------------- #


@respx.mock
def test_thinking_field_passes_through_to_upstream():
    """客户端发的 thinking/effort 字段必须原样到达上游（不丢不改）。"""
    captured = {}

    def handler(request):
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"id": "msg1", "content": [{"type": "text", "text": "ok"}]})

    respx.post(MESSAGES_URL).mock(side_effect=handler)
    client = make_client()
    client.post("/v1/messages",
                headers={"Authorization": f"Bearer {MGMT_KEY}"},
                json={"model": "GLM-5.2", "max_tokens": 100,
                      "thinking": {"type": "enabled", "budget_tokens": 32000},
                      "output_config": {"effort": "max"},
                      "messages": [{"role": "user", "content": "think"}]})
    assert captured["body"]["thinking"]["budget_tokens"] == 32000
    assert captured["body"]["output_config"]["effort"] == "max"
