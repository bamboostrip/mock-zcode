"""模型列表管理：从上游实时拉取 + 内存缓存 + 可选白名单过滤。

设计要点：
- 缓存纯内存，绝不写任何文件 —— 宿主机的 config.json 不会被本程序修改，
  因此 docker-compose 的 :ro 只读挂载完全安全。
- config.json 的 models 字段语义升级为「可选白名单」：
    [] / 未填  → 返回上游全部可用模型（省心，无需维护）
    ["GLM-5.2"] → 只返回白名单内、且上游确实存在的模型（精准控制暴露范围）
- 上游 /v1/models 列表存在滞后（实测不含最新的 GLM-5.2，但 plan 实际可用），
  故 EXTRA_MODELS 作为兜底补充，确保高阶模型始终可见。
"""

from __future__ import annotations

import json
import logging
import threading
import time
from http import client as httpclient
from typing import TYPE_CHECKING
from urllib.parse import urlparse

if TYPE_CHECKING:
    from config import Config

log = logging.getLogger("zcode-relay")

# 上游 Anthropic 兼容的模型列表端点（与转发用的 messages 端点同根）。
UPSTREAM_MODELS_PATH = "/v1/models"

# 兜底补充：上游 /v1/models 列表滞后，常缺最新高阶模型，但 plan 实际可调。
# 这些会被无条件并入结果（去重）。
EXTRA_MODELS = ["GLM-5.2"]

# 缓存有效期（秒）。到期后下一次请求触发重新拉取。
CACHE_TTL = 600


class ModelRegistry:
    """线程安全的模型列表缓存。"""

    def __init__(self, cfg: "Config") -> None:
        self._cfg = cfg
        self._lock = threading.Lock()
        self._cache: list[str] | None = None  # None = 未加载
        self._expires_at: float = 0.0

    def list_models(self) -> list[str]:
        """返回当前应暴露的模型 id 列表。失败时回退到 config 白名单或 EXTRA。"""
        upstream = self._get_or_refresh()
        whitelist = [m for m in self._cfg.models if m]  # 白名单（可能为空）

        if whitelist:
            # 白名单模式：只保留白名单里出现且上游可用的，再补 EXTRA 中属于白名单的
            allowed = set(whitelist)
            result = [m for m in upstream if m in allowed]
            # 白名单里指定但上游列表没有的（如 GLM-5.2），只要在 EXTRA 里也保留
            for m in whitelist:
                if m in EXTRA_MODELS and m not in result:
                    result.append(m)
            return result
        else:
            # 全量模式：直接返回上游列表（已含 EXTRA）
            return upstream

    def _get_or_refresh(self) -> list[str]:
        now = time.time()
        with self._lock:
            if self._cache is not None and now < self._expires_at:
                return self._cache
        # 缓存 miss / 过期：拉取（不加全局锁，避免阻塞其它请求；最坏多拉一次无妨）
        fresh = self._fetch_upstream()
        with self._lock:
            self._cache = fresh
            self._expires_at = now + CACHE_TTL
        return fresh

    def _fetch_upstream(self) -> list[str]:
        """从智谱拉取模型列表。失败则回退。"""
        parsed = urlparse(self._cfg.anthropic_base)
        host = parsed.netloc
        # anthropic_base 形如 https://open.bigmodel.cn/api/anthropic，
        # models 端点路径 = base 的 path(/api/anthropic) + /v1/models。
        base_path = parsed.path.rstrip("/")
        full_path = base_path + UPSTREAM_MODELS_PATH
        headers = {
            "x-api-key": self._cfg.api_key,
            "anthropic-version": "2023-06-01",
        }
        try:
            conn = httpclient.HTTPSConnection(host, timeout=15)
            conn.request("GET", full_path, headers=headers)
            resp = conn.getresponse()
            body = resp.read()
            conn.close()
            if resp.status != 200:
                log.warning("upstream /v1/models returned %s, fallback to defaults",
                            resp.status)
                return self._fallback()
            data = json.loads(body)
            ids = [item["id"] for item in data.get("data", []) if item.get("id")]
            ids = self._merge_extra(ids)
            log.info("fetched %d models from upstream: %s", len(ids), ", ".join(ids))
            return ids
        except Exception as e:  # noqa: BLE001
            log.warning("failed to fetch upstream models (%s), fallback to defaults", e)
            return self._fallback()

    @staticmethod
    def _merge_extra(ids: list[str]) -> list[str]:
        """把 EXTRA_MODELS 并入（去重、保持上游顺序在前）。"""
        seen = set(ids)
        for m in EXTRA_MODELS:
            if m not in seen:
                ids.append(m)
                seen.add(m)
        return ids

    def _fallback(self) -> list[str]:
        """上游不可达时的回退：EXTRA + config 白名单（去重）。"""
        fb: list[str] = []
        for m in EXTRA_MODELS + [m for m in self._cfg.models if m]:
            if m not in fb:
                fb.append(m)
        return fb or list(EXTRA_MODELS)
