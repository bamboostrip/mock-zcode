"""上游转发核心：httpx 异步客户端 + 重试 + SSE 流式。

设计要点：
- 全局 httpx.AsyncClient（连接池 + keep-alive，复用 TLS）。
- 重试：对非流式和「流式首字节前」的瞬时错误（429/5xx/连接错误）重试，
  指数退避（对齐 ZCode）。流式一旦开始传输（首字节已发）就不再重试，
  避免向客户端重复输出。
- body 原样透传（不解析、不改动 → thinking/effort 等字段完整到达智谱）。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import AsyncIterator, Protocol

import httpx

from headers import build_zcode_headers
from retry import compute_backoff, should_retry

log = logging.getLogger("zcode-relay")


class ProxyAppConfig(Protocol):
    """Proxy 需要的配置接口。"""
    api_key: str
    zcode_app_version: str
    zcode_agent: str
    zcode_title: str
    zcode_referer: str
    zcode_session_id: str
    upstream_timeout: float


@dataclass
class ProxyConfig:
    """重试相关配置。"""
    max_retries: int = 10          # 对齐 ZCode UI「10 次机会」
    initial_delay: float = 2.0
    factor: float = 2.0
    max_delay: float = 20.0
    jitter: float = 1.0


@dataclass
class ProxyResult:
    """转发结果。非流式含 body；流式含 byte_stream。"""
    status: int
    headers: dict[str, str]
    body: bytes
    is_stream: bool
    byte_stream: AsyncIterator[bytes] | None


class Proxy:
    """异步上游转发器。持有 httpx.AsyncClient（连接池）。"""

    def __init__(self, cfg: ProxyAppConfig, pcfg: ProxyConfig | None = None) -> None:
        self._cfg = cfg
        self._pcfg = pcfg or ProxyConfig()
        self._client: httpx.AsyncClient | None = None

    async def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                http2=True,
                timeout=httpx.Timeout(self._cfg.upstream_timeout, connect=10.0),
                limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
            )
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _build_headers(self) -> dict[str, str]:
        """ZCode 身份 header + plan key + content-type。"""
        h = build_zcode_headers(self._cfg)
        h["x-api-key"] = self._cfg.api_key
        h["Content-Type"] = "application/json"
        return h

    async def forward(
        self, method: str, url: str, body: bytes, *, stream: bool,
        extra_headers: dict[str, str] | None = None,
    ) -> ProxyResult:
        """转发请求，带重试。

        stream=True 时：首字节前失败会重试；一旦开始流式传输则不重试。
        """
        client = await self._ensure_client()
        headers = self._build_headers()
        if extra_headers:
            headers.update(extra_headers)

        last_exc: Exception | None = None
        attempts = self._pcfg.max_retries + 1  # 初始 1 次 + 重试 N 次

        for attempt in range(1, attempts + 1):
            try:
                if stream:
                    # 流式：用 stream() 上下文。首字节前失败可重试。
                    return await self._forward_stream(client, method, url, headers, body)
                else:
                    return await self._forward_nonstream(client, method, url, headers, body)
            except _RetryableError as e:
                last_exc = e
                if attempt >= attempts:
                    log.warning("retry exhausted after %d attempts: %s", attempt, e)
                    break
                delay = compute_backoff(
                    attempt, initial=self._pcfg.initial_delay,
                    factor=self._pcfg.factor, max_delay=self._pcfg.max_delay,
                    jitter=self._pcfg.jitter, retry_after=e.retry_after,
                )
                log.info("attempt %d got %s, retrying in %.1fs", attempt, e, delay)
                await asyncio.sleep(delay)
            except Exception as e:
                # 非预期错误：不重试，直接抛
                log.warning("non-retryable error: %s", e)
                raise

        # 重试耗尽：构造一个错误结果返回（不抛异常给上层，让 app 决定怎么响应）
        if last_exc is not None:
            return ProxyResult(
                status=last_exc.status, headers={}, body=last_exc.body,
                is_stream=False, byte_stream=None,
            )
        raise RuntimeError("unreachable: retry loop ended without result or error")

    async def _forward_nonstream(
        self, client: httpx.AsyncClient, method: str, url: str,
        headers: dict[str, str], body: bytes,
    ) -> ProxyResult:
        resp = await client.request(method, url, content=body, headers=headers)
        if should_retry(resp.status_code):
            raise _RetryableError(resp.status_code, resp.content)
        return ProxyResult(
            status=resp.status_code,
            headers={k: v for k, v in resp.headers.items()},
            body=resp.content,
            is_stream=False,
            byte_stream=None,
        )

    async def _forward_stream(
        self, client: httpx.AsyncClient, method: str, url: str,
        headers: dict[str, str], body: bytes,
    ) -> ProxyResult:
        # stream() 上下文：进入后 resp 已拿到响应头（首字节前）。
        # 在这里检查状态码，可重试则关闭重试。
        ctx = client.stream(method, url, content=body, headers=headers)
        resp = await ctx.__aenter__()
        if should_retry(resp.status_code):
            # 首字节前失败：读取并关闭，抛 _RetryableError 触发重试
            err_body = await resp.aread()
            await ctx.__aexit__(None, None, None)
            raise _RetryableError(resp.status_code, err_body)
        # 成功：返回 byte_stream，但要保持 ctx 打开直到流消费完。
        # 用一个 async generator 包装，消费完关闭 ctx。
        async def _gen():
            try:
                async for chunk in resp.aiter_raw():
                    yield chunk
            finally:
                await ctx.__aexit__(None, None, None)

        return ProxyResult(
            status=resp.status_code,
            headers={k: v for k, v in resp.headers.items()},
            body=b"",
            is_stream=True,
            byte_stream=_gen(),
        )


class _RetryableError(Exception):
    """可重试的上游错误（瞬时状态码）。"""

    def __init__(self, status: int, body: bytes, retry_after: float | None = None) -> None:
        self.status = status
        self.body = body
        self.retry_after = retry_after
        super().__init__(f"HTTP {status}")

    @classmethod
    def from_response(cls, resp: httpx.Response) -> "_RetryableError":
        retry_after = None
        ra = resp.headers.get("retry-after")
        if ra:
            try:
                retry_after = float(ra)
            except ValueError:
                pass
        return cls(resp.status_code, resp.content, retry_after)
