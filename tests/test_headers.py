"""ZCode 身份 header 构建测试。

断言基于真实 ZCode 客户端抓包结果（model-io rollout 日志），逐字段对齐。
真实抓包的 9 个 header：
  HTTP-Referer, User-Agent, X-ZCode-App-Version, X-Title, X-ZCode-Agent,
  x-request-id, x-zcode-trace-id, x-query-id, x-session-id
"""

import re

from headers import build_zcode_headers

# UUID 格式正则（用于校验 id 字段格式）
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


class FakeConfig:
    """最小配置，避免依赖 config.py。"""
    zcode_app_version = "3.1.0"
    zcode_agent = "glm"
    zcode_title = "Z Code@electron"
    zcode_referer = "https://zcode.z.ai"
    zcode_session_id = ""


def test_headers_contains_all_zcode_identity_fields():
    """必须包含真实 ZCode 抓包的全部 9 个身份/归因 header。"""
    h = build_zcode_headers(FakeConfig())
    expected = {
        "HTTP-Referer", "User-Agent", "X-ZCode-App-Version",
        "X-Title", "X-ZCode-Agent",
        "x-request-id", "x-zcode-trace-id", "x-query-id", "x-session-id",
    }
    assert expected.issubset(set(h.keys())), f"missing: {expected - set(h.keys())}"


def test_static_identity_values_match_zcode():
    """5 个静态身份字段的值必须与 ZCode 一致。"""
    h = build_zcode_headers(FakeConfig())
    assert h["User-Agent"] == "ZCode/3.1.0"
    assert h["X-ZCode-App-Version"] == "3.1.0"
    assert h["X-ZCode-Agent"] == "glm"
    assert h["X-Title"] == "Z Code@electron"
    assert h["HTTP-Referer"] == "https://zcode.z.ai"


def test_request_ids_are_uuid_format():
    """request-id / trace-id / query-id 必须是纯 UUID（不带 req_/trace_ 前缀）。"""
    h = build_zcode_headers(FakeConfig())
    assert UUID_RE.match(h["x-request-id"]), f"not uuid: {h['x-request-id']}"
    assert UUID_RE.match(h["x-zcode-trace-id"]), f"not uuid: {h['x-zcode-trace-id']}"
    assert UUID_RE.match(h["x-query-id"]), f"not uuid: {h['x-query-id']}"


def test_request_ids_unique_per_call():
    """每次调用生成的 request-id/trace-id/query-id 必须互不相同。"""
    h1 = build_zcode_headers(FakeConfig())
    h2 = build_zcode_headers(FakeConfig())
    assert h1["x-request-id"] != h2["x-request-id"]
    assert h1["x-zcode-trace-id"] != h2["x-zcode-trace-id"]
    assert h1["x-query-id"] != h2["x-query-id"]


def test_session_id_stable_when_configured():
    """config 设了 zcode_session_id 时，应使用它（模拟长期会话）。"""
    class CfgWithSession(FakeConfig):
        zcode_session_id = "11111111-2222-3333-4444-555555555555"
    h = build_zcode_headers(CfgWithSession())
    assert h["x-session-id"] == "11111111-2222-3333-4444-555555555555"


def test_session_id_generated_when_not_configured():
    """config 未设 session_id 时，自动生成一个 UUID 格式的。"""
    h = build_zcode_headers(FakeConfig())
    assert UUID_RE.match(h["x-session-id"]), f"not uuid: {h['x-session-id']}"


def test_no_anthropic_headers_injected():
    """不应硬塞 anthropic-version/anthropic-beta（交给 SDK/透传管）。
    硬塞 beta 曾干扰 SDK 行为，是 bug 根源之一。"""
    h = build_zcode_headers(FakeConfig())
    assert "anthropic-version" not in h
    assert "anthropic-beta" not in h
