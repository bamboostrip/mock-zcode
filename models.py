"""模型列表管理：config.models（权威清单）∪ 上游列表，并集去重后写回 config.json。

设计（用户敲定的语义）：
- config.json 的 models 字段是「权威清单」：用户手填确定一定可用的模型
  （如 GLM-5.2、glm-5-turbo）。上游列表滞后的新模型靠这里保留。
- 服务启动时拉取上游 /v1/models，与 config.models 做并集去重，结果写回
  config.json 的 models 字段（覆盖）。这样：
    * 官方列表以后补了 GLM-5.2 → 自动并入，代码零改动，无需重打包。
    * 出了全新模型 → 用户在 config.models 加一行即可，不用改代码。
    * 上游接口挂了 → config.models 仍在，服务照常返回它。
- /v1/models 返回这个合并清单（同时作为「可代理转发的模型集合」）。

注意：会写回 config.json，故 docker-compose 挂载不能是只读（:ro 需去掉）。
写入时保留 config.json 的其它字段，只替换 models。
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

UPSTREAM_MODELS_PATH = "/v1/models"

# 运行期内存缓存有效期（秒）。到期后下一次 /v1/models 请求触发重新拉取并写回。
CACHE_TTL = 600


class ModelRegistry:
    """线程安全的模型清单管理：config ∪ 上游，结果持久化回 config.json。"""

    def __init__(self, cfg: "Config", config_path: str) -> None:
        self._cfg = cfg
        self._config_path = config_path
        self._lock = threading.Lock()
        # 当前生效的清单（已合并）。None = 尚未初始化。
        self._models: list[str] | None = None
        self._expires_at: float = 0.0

    # ---- 对外 ------------------------------------------------------------- #

    def bootstrap(self) -> list[str]:
        """启动时调用一次：拉取上游 → 合并 config.models → 写回 config.json。"""
        upstream = self._fetch_upstream()
        merged = self._merge(self._cfg.models, upstream)
        # 若合并结果与 config 现值不同，写回
        if set(merged) != set(self._cfg.models):
            self._write_back(merged)
            self._cfg.models = list(merged)
        else:
            self._cfg.models = list(merged)
        with self._lock:
            self._models = list(merged)
            self._expires_at = time.time() + CACHE_TTL
        log.info("models ready (%d): %s", len(merged), ", ".join(merged))
        return merged

    def list_models(self) -> list[str]:
        """返回当前清单；缓存过期则后台刷新（刷新失败沿用旧值，不报错给调用方）。"""
        now = time.time()
        with self._lock:
            if self._models is not None and now < self._expires_at:
                return list(self._models)
        # 过期：尝试刷新。失败不致命，沿用现有清单。
        try:
            self.refresh()
        except Exception as e:  # noqa: BLE001
            log.debug("models refresh failed, keep current list: %s", e)
        with self._lock:
            return list(self._models) if self._models is not None else list(self._cfg.models)

    def refresh(self) -> list[str]:
        """主动刷新：重新拉取上游并合并写回。"""
        upstream = self._fetch_upstream()
        merged = self._merge(self._cfg.models, upstream)
        if set(merged) != set(self._cfg.models):
            self._write_back(merged)
            self._cfg.models = list(merged)
        with self._lock:
            self._models = list(merged)
            self._expires_at = time.time() + CACHE_TTL
        return merged

    # ---- 内部 ------------------------------------------------------------- #

    @staticmethod
    def _merge(config_models: list[str], upstream_models: list[str]) -> list[str]:
        """并集去重。config 里手填的排在前（保留用户优先级），上游的补在后。"""
        seen: set[str] = set()
        merged: list[str] = []
        for m in config_models:
            if m and m not in seen:
                merged.append(m)
                seen.add(m)
        for m in upstream_models:
            if m and m not in seen:
                merged.append(m)
                seen.add(m)
        return merged

    def _fetch_upstream(self) -> list[str]:
        """从智谱拉取模型列表。失败返回空列表（不阻断，靠 config 兜底）。"""
        parsed = urlparse(self._cfg.anthropic_base)
        host = parsed.netloc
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
                log.warning("upstream /v1/models returned %s, use config.models only",
                            resp.status)
                return []
            data = json.loads(body)
            ids = [item["id"] for item in data.get("data", []) if item.get("id")]
            log.info("fetched %d models from upstream: %s", len(ids), ", ".join(ids))
            return ids
        except Exception as e:  # noqa: BLE001
            log.warning("failed to fetch upstream models (%s), use config.models only", e)
            return []

    def _write_back(self, models: list[str]) -> None:
        """把合并后的 models 写回 config.json，保留其它字段。失败仅告警，不中断。"""
        try:
            with open(self._config_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, json.JSONDecodeError) as e:
            log.warning("cannot read config.json for write-back (%s), skip persisting models", e)
            return
        raw["models"] = list(models)
        try:
            with open(self._config_path, "w", encoding="utf-8") as f:
                json.dump(raw, f, ensure_ascii=False, indent=2)
                f.write("\n")
            log.info("merged models written back to config.json")
        except OSError as e:
            log.warning("cannot write config.json (%s). If running in Docker, ensure the "
                        "volume is NOT mounted read-only (:ro).", e)
