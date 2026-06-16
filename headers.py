"""ZCode 身份 header 构建（对齐真实 ZCode 客户端抓包）。

字段来源：从本机 ZCode 的 model-io rollout 日志抓取的真实请求 header。
这些 header 是智谱侧识别「请求来自 ZCode」、走 Coding Plan 额度的依据。
"""

from __future__ import annotations

import uuid
from typing import Protocol


class HeaderConfig(Protocol):
    """build_zcode_headers 需要的配置接口（结构化类型，避免硬依赖 config.py）。"""
    zcode_app_version: str
    zcode_agent: str
    zcode_title: str
    zcode_referer: str
    zcode_session_id: str


def build_zcode_headers(cfg: HeaderConfig) -> dict[str, str]:
    """构建发往上游的 ZCode 身份 header。

    9 个字段，分两组（与 ZCode 源码 zYn / grt 函数对应）：
      静态身份：HTTP-Referer / User-Agent / X-ZCode-App-Version / X-Title / X-ZCode-Agent
      单次归因：x-request-id / x-zcode-trace-id / x-query-id / x-session-id（纯 UUID）

    注意：不注入 anthropic-version / anthropic-beta。这俩由 Anthropic SDK 管理，
    硬塞（如 fast-mode-2026-02-01）曾干扰 SDK 行为，由转发层透传客户端值即可。
    """
    session_id = cfg.zcode_session_id or str(uuid.uuid4())
    return {
        # ---- 静态身份 ----
        "HTTP-Referer": cfg.zcode_referer,
        "User-Agent": f"ZCode/{cfg.zcode_app_version}",
        "X-ZCode-App-Version": cfg.zcode_app_version,
        "X-Title": cfg.zcode_title,
        "X-ZCode-Agent": cfg.zcode_agent,
        # ---- 单次请求归因（每次调用随机） ----
        "x-request-id": str(uuid.uuid4()),
        "x-zcode-trace-id": str(uuid.uuid4()),
        "x-query-id": str(uuid.uuid4()),
        "x-session-id": session_id,
    }
