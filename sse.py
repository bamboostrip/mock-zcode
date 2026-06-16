"""SSE 流式处理工具。

当前实现下，两个端点各自走原生上游（Anthropic / OpenAI 兼容），SSE 直接透传字节流，
不需要做事件级转换。本模块提供一个轻量的透传 reader，以及在需要跨格式转换时可直接
扩展的 SSETranslator 占位。
"""

from __future__ import annotations

from typing import Iterator


class SSETranslator:
    """SSE 流转换器。

    当前为透传模式：原样产出上游的 SSE 行。如果未来需要把 Anthropic SSE 事件
    翻译成 OpenAI chat.completion.chunk 格式（或反之），在此类的 parse()/format()
    中实现即可，调用方无需改动。
    """

    def __init__(self) -> None:
        self._buf = b""

    def feed(self, chunk: bytes) -> bytes:
        """喂入一段原始字节，返回当前可立即向下发的字节（透传模式即原样返回）。"""
        return chunk

    def flush(self) -> bytes:
        return b""


def iter_sse_lines(chunks: Iterator[bytes]) -> Iterator[str]:
    """把一段段字节流解析成 SSE 文本行（保留 'data: ' 前缀）。工具函数。"""
    buf = ""
    for chunk in chunks:
        buf += chunk.decode("utf-8", errors="replace")
        while "\n" in buf:
            line, buf = buf.split("\n", 1)
            yield line.rstrip("\r")
