"""配置加载与校验。"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field


class ConfigError(Exception):
    pass


# 模块级默认值常量（dataclass 字段默认值不能再用 dataclass 字段类属性去引用，
# 故集中定义在此，供 Config 默认值与 load() 回退值共用）。
DEFAULT_ANTHROPIC_BASE = "https://open.bigmodel.cn/api/anthropic"
DEFAULT_OPENAI_BASE = "https://open.bigmodel.cn/api/coding/paas/v4"
DEFAULT_ZCODE_APP_VERSION = "3.1.0"
DEFAULT_ZCODE_AGENT = "glm"
DEFAULT_ZCODE_TITLE = "Z Code@electron"
DEFAULT_ZCODE_REFERER = "https://zcode.z.ai"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8787
# models 是「权威清单」：用户手填确定一定可用的模型（上游列表滞后时靠它保留，
# 如 GLM-5.2）。启动时与上游拉取的列表并集去重后写回 config.json。
# 新模型出现时往这里加一行即可，无需改代码。
DEFAULT_MODELS = ["GLM-5.2", "glm-5-turbo"]
DEFAULT_UPSTREAM_TIMEOUT = 300.0
DEFAULT_LOG_LEVEL = "INFO"


@dataclass
class Config:
    # 上游 & 鉴权
    api_key: str
    anthropic_base: str = DEFAULT_ANTHROPIC_BASE
    openai_base: str = DEFAULT_OPENAI_BASE

    # ZCode 身份伪装参数
    zcode_app_version: str = DEFAULT_ZCODE_APP_VERSION
    zcode_agent: str = DEFAULT_ZCODE_AGENT
    zcode_title: str = DEFAULT_ZCODE_TITLE
    zcode_referer: str = DEFAULT_ZCODE_REFERER
    zcode_session_id: str = ""  # 留空则每次启动随机生成一个稳定值

    # 监听
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    management_key: str = ""  # 外部调用方需要携带的 key；留空=不鉴权

    # 行为
    models: list = field(default_factory=lambda: list(DEFAULT_MODELS))
    upstream_timeout: float = DEFAULT_UPSTREAM_TIMEOUT
    log_level: str = DEFAULT_LOG_LEVEL


def _read_zcode_plan_key() -> str | None:
    """尝试从本机 ZCode 的 config.json 里自动读取 bigmodel-coding-plan 的 apiKey。

    成功返回 key，找不到返回 None。
    """
    candidates = []
    home = os.path.expanduser("~")
    candidates.append(os.path.join(home, ".zcode", "v2", "config.json"))
    candidates.append(os.path.join(home, "AppData", "Roaming", "ZCode", "config.json"))
    for path in candidates:
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue
        providers = data.get("provider") or {}
        for pid in ("builtin:bigmodel-coding-plan", "bigmodel-coding-plan"):
            prov = providers.get(pid) or {}
            opts = prov.get("options") or {}
            key = opts.get("apiKey")
            if isinstance(key, str) and key:
                return key
    return None


def load(path: str) -> Config:
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    with open(path, "r", encoding="utf-8") as f:
        raw = json.load(f)

    api_key = raw.get("api_key", "")
    if not api_key or api_key.startswith("auto"):
        auto = _read_zcode_plan_key()
        if auto:
            api_key = auto
        elif api_key == "auto":
            # 显式要求自动读但读不到 → 报错提示
            raise ConfigError(
                "api_key=auto but could not find ZCode Coding Plan key on this machine. "
                "Run this relay on the Windows machine where ZCode is installed, "
                "or set api_key explicitly in config.json."
            )

    if not api_key:
        raise ConfigError("api_key is required (set it in config.json or use 'auto').")

    cfg = Config(
        api_key=api_key,
        anthropic_base=raw.get("anthropic_base", DEFAULT_ANTHROPIC_BASE),
        openai_base=raw.get("openai_base", DEFAULT_OPENAI_BASE),
        zcode_app_version=raw.get("zcode_app_version", DEFAULT_ZCODE_APP_VERSION),
        zcode_agent=raw.get("zcode_agent", DEFAULT_ZCODE_AGENT),
        zcode_title=raw.get("zcode_title", DEFAULT_ZCODE_TITLE),
        zcode_referer=raw.get("zcode_referer", DEFAULT_ZCODE_REFERER),
        zcode_session_id=raw.get("zcode_session_id", ""),
        host=raw.get("host", DEFAULT_HOST),
        port=int(raw.get("port", DEFAULT_PORT)),
        management_key=raw.get("management_key", ""),
        models=list(raw.get("models", DEFAULT_MODELS)),
        upstream_timeout=float(raw.get("upstream_timeout", DEFAULT_UPSTREAM_TIMEOUT)),
        log_level=str(raw.get("log_level", DEFAULT_LOG_LEVEL)),
    )

    if cfg.host in ("0.0.0.0", "::") and not cfg.management_key:
        print(
            "WARNING: listening on a public interface (0.0.0.0) without management_key.\n"
            "         Anyone who can reach this port can use your Coding Plan quota.\n"
            "         Set management_key in config.json.",
            file=sys.stderr,
        )
    return cfg
