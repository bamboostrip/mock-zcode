"""管理鉴权：校验外部调用方带来的 management key。

key 可放在 Authorization: Bearer xxx 或 x-api-key 头里（Authorization 优先）。
未配置 expected 时放行所有请求（不鉴权）。
"""

from __future__ import annotations


def check_auth(authorization: str | None, x_api_key: str | None,
               expected: str) -> bool:
    """返回是否通过鉴权。

    authorization: 请求的 Authorization 头值（可能 "Bearer xxx"）。
    x_api_key: 请求的 x-api-key 头值。
    expected: 配置的 management_key；为空则放行。
    """
    if not expected:
        return True  # 未配置 → 不鉴权

    provided = None
    # Authorization 优先
    if authorization:
        val = authorization.strip()
        low = val.lower()
        if low.startswith("bearer "):
            provided = val[7:].strip()
        else:
            provided = val
    # Authorization 没有有效值时，回退到 x-api-key
    if not provided and x_api_key:
        provided = x_api_key.strip()

    if not provided:
        return False
    return provided == expected
