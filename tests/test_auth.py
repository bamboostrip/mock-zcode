"""鉴权逻辑测试。

管理 key 可放在 Authorization: Bearer xxx 或 x-api-key 头里。
"""

from auth import check_auth


def test_no_expected_key_allows_all():
    """未配置 management_key 时，任何请求都放行。"""
    assert check_auth(authorization=None, x_api_key=None, expected="") is True
    assert check_auth(authorization="anything", x_api_key=None, expected="") is True


def test_bearer_token_accepted():
    """正确的 Bearer token 放行。"""
    assert check_auth(authorization="Bearer secret123",
                      x_api_key=None, expected="secret123") is True


def test_bearer_token_case_insensitive_scheme():
    """bearer 前缀大小写不敏感。"""
    assert check_auth(authorization="bearer secret123",
                      x_api_key=None, expected="secret123") is True


def test_x_api_key_accepted():
    """正确 x-api-key 放行。"""
    assert check_auth(authorization=None,
                      x_api_key="secret123", expected="secret123") is True


def test_wrong_key_rejected():
    """错误 key 拒绝。"""
    assert check_auth(authorization="Bearer wrong",
                      x_api_key=None, expected="secret123") is False


def test_missing_credentials_rejected():
    """配了 expected 但请求没带任何凭证 → 拒绝。"""
    assert check_auth(authorization=None,
                      x_api_key=None, expected="secret123") is False


def test_bearer_takes_precedence_over_x_api_key():
    """同时带两个头时，用 Authorization。"""
    # Authorization 正确，x-api-key 错误 → 应放行（以 Authorization 为准）
    assert check_auth(authorization="Bearer secret123",
                      x_api_key="wrong", expected="secret123") is True


def test_whitespace_in_key_trimmed():
    """key 前后空白应被忽略。"""
    assert check_auth(authorization="Bearer  secret123  ",
                      x_api_key=None, expected="secret123") is True
