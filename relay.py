#!/usr/bin/env python3
"""
zcode-relay — 把 ZCode 的 Coding Plan 额度转发成标准 API 给其他工具/其他机器使用。

原理：
    ZCode 客户端请求智谱上游时，会注入一组身份标识 header（User-Agent: ZCode/...,
    X-ZCode-Agent: glm, X-ZCode-App-Version 等）。这些 header 是智谱侧识别"请求来自
    ZCode"、从而走 Coding Plan 额度 + 0.67x 折算的依据。
    本服务在转发请求时复刻这组 header，使任何接入本服务的工具都等价于"在 ZCode 内"调用。

端点：
    POST /v1/messages              Anthropic 格式（Claude Code / Cline-Anthropic / ZCode 自身）
    POST /v1/chat/completions      OpenAI 格式（大多数工具默认）
    GET  /v1/models                模型列表
    GET  /healthz                  健康检查

运行：
    python3 relay.py                      # 读同目录 config.json
    python3 relay.py --config /path/cfg   # 指定配置
    python3 relay.py --host 0.0.0.0 --port 8787

依赖：仅 Python 3.8+ 标准库。
"""

from __future__ import annotations

import argparse
import config
import json
import logging
import os
import ssl
import sys
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from upstream import (
    ANTHROPIC_UPSTREAM,
    OPENAI_UPSTREAM,
    build_zcode_headers,
    openai_to_anthropic_body,
    anthropic_to_openai_response,
)
from sse import SSETranslator

# --------------------------------------------------------------------------- #
# 日志
# --------------------------------------------------------------------------- #

log = logging.getLogger("zcode-relay")


def setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-5s [%(threadName)s] %(message)s",
        datefmt="%H:%M:%S",
    )


# --------------------------------------------------------------------------- #
# 请求上下文：一次进来的请求要记录的元信息
# --------------------------------------------------------------------------- #


class RequestContext:
    """一次外部请求的统计信息，用于日志。"""

    __slots__ = ("req_id", "kind", "model", "stream", "t0", "ttfb")

    def __init__(self, kind: str):
        self.req_id = uuid.uuid4().hex[:12]
        self.kind = kind  # "anthropic" | "openai"
        self.model = "-"
        self.stream = False
        self.t0 = time.time()
        self.ttfb = None  # 收到上游首字节的时间戳（秒），None=未到达

    def done(self, status: int, usage: dict | None) -> None:
        dt = (time.time() - self.t0) * 1000
        ttfb_ms = f"{(self.ttfb - self.t0) * 1000:.0f}" if self.ttfb else "-"
        in_tok = out_tok = "-"
        if usage:
            in_tok = usage.get("input_tokens") or usage.get("prompt_tokens") or "-"
            out_tok = usage.get("output_tokens") or usage.get("completion_tokens") or "-"
        # ttfb = relay 收到请求 → 收到上游响应头。小=relay/建连快，慢都在模型生成。
        log.info(
            "%s %s model=%s stream=%s status=%s ttfb=%sms total=%sms in=%s out=%s",
            self.req_id, self.kind, self.model, self.stream, status,
            ttfb_ms, f"{dt:.0f}", in_tok, out_tok,
        )


# --------------------------------------------------------------------------- #
# HTTP handler
# --------------------------------------------------------------------------- #


class RelayHandler(BaseHTTPRequestHandler):
    # 关掉默认 stderr 访问日志，我们自己打
    def log_message(self, fmt, *args):  # noqa: D401
        return

    server_version = "zcode-relay/1.0"
    # 必须用 HTTP/1.1：流式响应无 Content-Length，靠 chunked transfer 编码
    # 明确结束（0\r\n\r\n）。HTTP/1.0 下客户端只能等连接关闭判断结束，
    # 而 keep-alive 不关连接 → 客户端一直等到超时。这是「转发超时」的根因。
    protocol_version = "HTTP/1.1"

    # 客户端在 keep-alive 空闲期、或主动取消请求时断开连接，Windows 上常以
    # ConnectionResetError(10054) / ConnectionAbortedError(10053) 形式抛出。
    # http.server 默认不捕获，会把整段栈打到 stderr，淹没有用日志。这里降为
    # DEBUG，对已成功返回的请求无影响。
    _QUIET_CONN_ERRORS = (
        ConnectionResetError,
        ConnectionAbortedError,
        BrokenPipeError,
    )

    def handle(self) -> None:  # noqa: D401
        try:
            super().handle()
        except self._QUIET_CONN_ERRORS:
            log.debug("client disconnected (connection reset/aborted)", exc_info=True)
        except TimeoutError:
            log.debug("client connection timed out")

    # ---- 公共 ------------------------------------------------------------- #

    @property
    def cfg(self) -> "config.Config":
        return self.server.app_config  # type: ignore[attr-defined]

    def _check_auth(self) -> bool:
        """校验外部调用方带来的管理 key。放在 Authorization 或 x-api-key 头里均可。"""
        mgmt = self.cfg.management_key
        if not mgmt:
            return True  # 未配置则放行
        provided = self.headers.get("Authorization", "")
        if provided.lower().startswith("bearer "):
            provided = provided[7:]
        if not provided:
            provided = self.headers.get("x-api-key", "") or self.headers.get("X-Api-Key", "")
        return provided.strip() == mgmt

    def _send_json(self, status: int, obj: dict) -> None:
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self) -> bytes:
        n = int(self.headers.get("Content-Length", 0) or 0)
        if n <= 0:
            return b""
        return self.rfile.read(n)

    # ---- 路由 ------------------------------------------------------------- #

    def do_GET(self):  # noqa: N802
        path = urlparse(self.path).path
        if path == "/healthz":
            self._send_json(200, {"ok": True, "service": "zcode-relay"})
            return
        if path == "/v1/models":
            self._handle_models()
            return
        self._send_json(404, {"error": {"type": "not_found", "message": f"unknown path {path}"}})

    def do_POST(self):  # noqa: N802
        path = urlparse(self.path).path
        if not self._check_auth():
            self._send_json(401, {"error": {"type": "authentication_error",
                                            "message": "invalid management key"}})
            return
        if path == "/v1/messages" or path.endswith("/v1/messages"):
            self._handle_anthropic()
            return
        if path == "/v1/chat/completions" or path.endswith("/v1/chat/completions"):
            self._handle_openai()
            return
        self._send_json(404, {"error": {"type": "not_found", "message": f"unknown path {path}"}})

    # ---- /v1/models ------------------------------------------------------- #

    def _handle_models(self) -> None:
        if not self._check_auth():
            self._send_json(401, {"error": {"type": "authentication_error",
                                            "message": "invalid management key"}})
            return
        # 从上游实时拉取（带内存缓存），config.models 作为可选白名单。
        # 失败会自动回退，不会让这个端点挂掉。
        models = self.server.model_registry.list_models()  # type: ignore[attr-defined]
        data = {
            "object": "list",
            "data": [
                {"id": m, "object": "model", "created": 0, "owned_by": "zcode-relay"}
                for m in models
            ],
        }
        self._send_json(200, data)

    # ---- Anthropic /v1/messages ------------------------------------------ #

    def _handle_anthropic(self) -> None:
        ctx = RequestContext("anthropic")
        body = self._read_body()
        try:
            payload = json.loads(body) if body else {}
        except json.JSONDecodeError:
            self._send_json(400, {"error": {"type": "invalid_request_error",
                                            "message": "request body is not valid JSON"}})
            return
        ctx.model = payload.get("model", "-")
        ctx.stream = bool(payload.get("stream"))
        upstream_url = ANTHROPIC_UPSTREAM + "/v1/messages"
        zcode_hdrs = build_zcode_headers(self.cfg, kind="anthropic")
        self._forward(ctx, upstream_url, body, zcode_hdrs, translate=False)

    # ---- OpenAI /v1/chat/completions ------------------------------------- #

    def _handle_openai(self) -> None:
        ctx = RequestContext("openai")
        body = self._read_body()
        try:
            payload = json.loads(body) if body else {}
        except json.JSONDecodeError:
            self._send_json(400, {"error": {"type": "invalid_request_error",
                                            "message": "request body is not valid JSON"}})
            return
        ctx.model = payload.get("model", "-")
        ctx.stream = bool(payload.get("stream"))

        # 智谱 coding endpoint 同时提供 OpenAI 兼容路径，直接走它，无需协议转换。
        upstream_url = OPENAI_UPSTREAM + "/chat/completions"
        zcode_hdrs = build_zcode_headers(self.cfg, kind="openai")
        self._forward(ctx, upstream_url, body, zcode_hdrs, translate=False)

    # ---- 通用转发 --------------------------------------------------------- #

    def _forward(self, ctx: RequestContext, upstream_url: str, body: bytes,
                 zcode_hdrs: dict, translate: bool) -> None:
        import http.client
        parsed = urlparse(upstream_url)
        host = parsed.netloc
        path = parsed.path

        # 组装发往上游的 header：客户端透传的协议头 + ZCode 身份头 + 强制项
        out_headers = {}
        # 透传客户端带来的协议头（Anthropic/OpenAI 协议自带的，让 SDK 自己管）
        for h in ("Accept", "anthropic-version", "anthropic-beta"):
            v = self.headers.get(h)
            if v:
                out_headers[h] = v
        out_headers.update(zcode_hdrs)
        # 注入真实 plan key（覆盖客户端可能自带的）
        out_headers["x-api-key"] = self.cfg.api_key
        out_headers["Content-Type"] = "application/json"
        out_headers["Content-Length"] = str(len(body))
        # Anthropic 端点必须带 anthropic-version；客户端没带则兜底默认值
        if ctx.kind == "anthropic" and "anthropic-version" not in out_headers:
            out_headers["anthropic-version"] = "2023-06-01"

        # 建连（HTTPS）
        conn = http.client.HTTPSConnection(host, timeout=self.cfg.upstream_timeout)
        try:
            conn.request("POST", path, body=body, headers=out_headers)
            resp = conn.getresponse()
        except Exception as e:  # noqa: BLE001
            log.warning("%s upstream connect failed: %s", ctx.req_id, e)
            self._send_json(502, {"error": {"type": "upstream_error",
                                            "message": f"failed to reach upstream: {e}"}})
            return
        # 收到上游响应头 → 记录 ttfb（time to first byte）
        ctx.ttfb = time.time()

        status = resp.status
        ctype = resp.getheader("Content-Type", "") or ""

        # ---- 流式 ---- #
        if ctx.stream or "text/event-stream" in ctype.lower():
            self._stream_response(ctx, resp)
            conn.close()
            return

        # ---- 非流式 ---- #
        resp_body = resp.read()
        try:
            self.send_response(status)
            for h, v in resp.getheaders():
                if h.lower() in ("content-length", "transfer-encoding",
                                 "content-encoding", "connection"):
                    continue
                self.send_header(h, v)
            self.send_header("Content-Length", str(len(resp_body)))
            self.end_headers()
            self.wfile.write(resp_body)

            usage = None
            try:
                rj = json.loads(resp_body)
                usage = rj.get("usage") if isinstance(rj, dict) else None
            except Exception:  # noqa: BLE001
                pass
            ctx.done(status, usage)
        finally:
            conn.close()

    # ---- SSE 透传 ---- #
    def _stream_response(self, ctx: RequestContext, resp) -> None:
        ctype = resp.getheader("Content-Type", "") or "text/event-stream; charset=utf-8"
        self.send_response(resp.status)
        for h, v in resp.getheaders():
            if h.lower() in ("content-length", "transfer-encoding",
                             "content-encoding", "connection"):
                continue
            self.send_header(h, v)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-cache")
        # 流式无 Content-Length，用 Connection: close：发完流即关连接，
        # 客户端靠 EOF 判断结束。比 keep-alive+chunked 更简单可靠，
        # 避免 keep-alive 不关连接导致客户端等到超时。
        self.send_header("Connection", "close")
        self.close_connection = True
        self.end_headers()
        flushed = False
        try:
            while True:
                chunk = resp.read(4096)
                if not chunk:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
                flushed = True
            if not flushed:
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            log.debug("%s client disconnected during stream", ctx.req_id)
        ctx.done(resp.status, None)


# --------------------------------------------------------------------------- #
# server
# --------------------------------------------------------------------------- #


class RelayServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, handler, app_config, config_path):
        super().__init__(addr, handler)
        self.app_config = app_config
        # 模型清单：config.models ∪ 上游列表，启动时拉取合并并写回 config.json。
        from models import ModelRegistry
        self.model_registry = ModelRegistry(app_config, config_path)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="zcode-relay: forward ZCode Coding Plan as a standard API.")
    ap.add_argument("--config", "-c", default=None, help="path to config.json (default: same dir as this script)")
    ap.add_argument("--host", default=None, help="bind host (overrides config)")
    ap.add_argument("--port", type=int, default=None, help="bind port (overrides config)")
    args = ap.parse_args(argv)

    # 配置文件查找顺序（前者优先）：
    #   1. --config 显式指定
    #   2. RELAY_CONFIG 环境变量（Docker 用，Dockerfile 里设为 /data/config.json）
    #   3. 脚本同目录的 config.json（本地裸跑的默认行为，保持不变）
    #   4. /data/config.json（容器挂载点的兜底）
    # 本地用户不设环境变量时，命中的是 #3，行为与之前完全一致。
    script_dir = os.path.dirname(os.path.abspath(__file__))
    cfg_path = (
        args.config
        or os.environ.get("RELAY_CONFIG")
        or os.path.join(script_dir, "config.json")
    )
    if not os.path.isfile(cfg_path):
        # 兜底：容器挂载点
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
    setup_logging(cfg.log_level)

    log.info("zcode-relay starting on %s:%s", host, port)
    log.info("upstream: anthropic=%s | openai=%s", ANTHROPIC_UPSTREAM, OPENAI_UPSTREAM)
    log.info("management auth: %s", "ENABLED" if cfg.management_key else "DISABLED (open access)")
    log.info("models in config (authoritative): %s", ", ".join(cfg.models) or "(none)")
    if host == "0.0.0.0":
        log.warning("listening on 0.0.0.0 — ensure management_key is set; other machines on the "
                    "network can reach this service.")

    server = RelayServer((host, port), RelayHandler, cfg, cfg_path)
    # 启动时拉取上游列表，与 config.models 合并去重，写回 config.json。
    server.model_registry.bootstrap()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log.info("shutting down...")
        server.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
