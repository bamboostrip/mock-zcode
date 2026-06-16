"""重试退避逻辑测试。

对齐 ZCode 的 Anthropic SDK 重试策略：
  initialDelayInMs=2000, backoffFactor=2, 指数退避, 尊重 Retry-After。
relay 在此基础上把 maxRetries 从 2 提升到 10（用户指定，对齐 ZCode UI「10 次机会」）。
"""

import pytest

from retry import compute_backoff, should_retry


# ---- should_retry ---------------------------------------------------------- #


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_should_retry_transients(status):
    """5xx 和 429 这些瞬时错误应该可重试。"""
    assert should_retry(status) is True


@pytest.mark.parametrize("status", [200, 400, 401, 403, 404])
def test_should_not_retry_non_transients(status):
    """2xx 和 4xx（除 429）不重试。"""
    assert should_retry(status) is False


# ---- compute_backoff ------------------------------------------------------- #


def test_backoff_first_attempt_is_initial_delay():
    """第 1 次重试的退避 = initial delay（2s）（关掉 jitter 才能精确断言）。"""
    delay = compute_backoff(attempt=1, initial=2.0, factor=2.0, max_delay=20.0, jitter=0.0)
    assert delay == pytest.approx(2.0, abs=0.01)


def test_backoff_grows_exponentially():
    """指数增长：2, 4, 8, 16。"""
    delays = [compute_backoff(a, initial=2.0, factor=2.0, max_delay=20.0, jitter=0.0)
              for a in range(1, 5)]
    assert delays == [2.0, 4.0, 8.0, 16.0]


def test_backoff_capped_at_max_delay():
    """退避封顶：attempt=5 时本应是 32s，但被 max_delay=20 截断。"""
    delay = compute_backoff(attempt=5, initial=2.0, factor=2.0, max_delay=20.0, jitter=0.0)
    assert delay == pytest.approx(20.0, abs=0.01)


def test_backoff_with_jitter_stays_in_range():
    """带 jitter 时，返回值应在 [base, base+jitter] 范围内且 < base+jitter。"""
    import random
    random.seed(42)
    base = 4.0
    for _ in range(100):
        delay = compute_backoff(attempt=2, initial=2.0, factor=2.0, max_delay=20.0, jitter=1.0)
        assert base <= delay <= base + 1.0


def test_backoff_respects_retry_after_header():
    """如果有 Retry-After 头（秒），退避应取 max(计算值, retry_after)。"""
    delay = compute_backoff(attempt=1, initial=2.0, factor=2.0, max_delay=20.0,
                            retry_after=15.0)
    assert delay == pytest.approx(15.0, abs=0.01)
