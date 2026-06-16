"""重试退避逻辑（对齐 ZCode 的 Anthropic SDK 策略）。

ZCode 源码（zcode.cjs）中的重试配置：
  retryWithExponentialBackoffRespectingRetryHeaders:
    maxRetries=2, initialDelayInMs=2000, backoffFactor=2
relay 把 maxRetries 提升到 10（对齐 ZCode UI「重新连接中，10 次机会」），
退避公式保持一致：每次 delay *= factor，封顶 max_delay，尊重 Retry-After 头。
"""

from __future__ import annotations

import random

# 可重试的 HTTP 状态码（瞬时错误）
RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})


def should_retry(status_code: int) -> bool:
    """判断给定 HTTP 状态码是否应重试。"""
    return status_code in RETRYABLE_STATUS


def compute_backoff(
    attempt: int,
    *,
    initial: float = 2.0,
    factor: float = 2.0,
    max_delay: float = 20.0,
    jitter: float = 1.0,
    retry_after: float | None = None,
) -> float:
    """计算第 attempt 次重试前的退避秒数。

    指数退避：base = initial * factor^(attempt-1)，封顶 max_delay。
    jitter: 在 base 上叠加 [0, jitter] 的随机量，避免重试风暴（默认 1s）。
    retry_after: 如果上游返回 Retry-After 头（秒），取 max(计算值, retry_after)。
    """
    base = initial * (factor ** (attempt - 1))
    base = min(base, max_delay)
    if jitter > 0:
        base += random.uniform(0, jitter)
    if retry_after is not None:
        base = max(base, retry_after)
    return base
