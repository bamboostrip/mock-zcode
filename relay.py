#!/usr/bin/env python3
"""
zcode-relay — 把 ZCode Coding Plan 额度转发成标准 API。

基于 FastAPI + httpx + uvicorn。启动方式：
  uv run uvicorn app:app ...      # 开发
  python relay.py                  # 生产（读取 config.json）

详见 README.md。
"""

from __future__ import annotations

import argparse
import logging
import os
import sys

import config
import uvicorn
from app import create_app
from proxy import Proxy, ProxyConfig

log = logging.getLogger("zcode-relay")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="zcode-relay: forward ZCode Coding Plan as a standard API.")
    ap.add_argument("--config", "-c", default=None)
    ap.add_argument("--host", default=None)
    ap.add_argument("--port", type=int, default=None)
    args = ap.parse_args(argv)

    # 配置查找顺序：--config > RELAY_CONFIG > 脚本同目录 > /data/config.json
    script_dir = os.path.dirname(os.path.abspath(__file__))
    cfg_path = (args.config or os.environ.get("RELAY_CONFIG")
                or os.path.join(script_dir, "config.json"))
    if not os.path.isfile(cfg_path):
        data_cfg = "/data/config.json"
        if os.path.isfile(data_cfg):
            cfg_path = data_cfg

    try:
        cfg = config.load(cfg_path)
    except FileNotFoundError:
        print(f"config.json not found at {cfg_path}\n"
              "copy config.example.json to config.json and edit it first.", file=sys.stderr)
        return 2
    except config.ConfigError as e:
        print(f"config error: {e}", file=sys.stderr)
        return 2

    host = args.host or cfg.host
    port = args.port or cfg.port
    logging.basicConfig(level=getattr(logging, cfg.log_level.upper(), logging.INFO),
                        format="%(asctime)s %(levelname)-5s [%(name)s] %(message)s",
                        datefmt="%H:%M:%S")

    log.info("zcode-relay starting on %s:%s", host, port)
    log.info("upstream: anthropic=%s | openai=%s", cfg.anthropic_base, cfg.openai_base)
    log.info("management auth: %s", "ENABLED" if cfg.management_key else "DISABLED (open access)")
    log.info("models in config: %s", ", ".join(cfg.models) or "(none)")
    if host in ("0.0.0.0", "::") and not cfg.management_key:
        log.warning("listening on %s without management_key — anyone can use your quota", host)

    # 模型清单：config ∪ 上游，写回 config.json（复用现有 models.py）
    model_registry = None
    try:
        from models import ModelRegistry
        model_registry = ModelRegistry(cfg, cfg_path)
        model_registry.bootstrap()
    except Exception as e:  # noqa: BLE001
        log.warning("model registry bootstrap failed (%s); /v1/models falls back to config", e)

    # 上游转发代理（连接池 + 重试）
    proxy = Proxy(cfg, ProxyConfig(max_retries=10))
    app = create_app(cfg, proxy, model_registry)

    uvicorn.run(app, host=host, port=port, log_level="warning",
                timeout_keep_alive=75, h11_max_incomplete_event_size=0)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
