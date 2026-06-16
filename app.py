"""FastAPI 应用：把 config + proxy + auth 组装成 HTTP 服务。

端点：
  GET  /healthz
  GET  /v1/models
  POST /v1/messages          → anthropic 上游
  POST /v1/chat/completions  → openai 上游

鉴权：management_key（Bearer / x-api-key）。body 纯透传，不解析不改动。
"""

from __future__ import annotations

import logging
from typing import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from auth import check_auth

log = logging.getLogger("zcode-relay")


def create_app(cfg, proxy, model_registry=None) -> FastAPI:
    """构建 FastAPI 应用。

    cfg:             config.Config 实例
    proxy:           proxy.Proxy 实例
    model_registry:  models.ModelRegistry 实例（可选；None 时 /v1/models 返回 config 清单）
    """
    app = FastAPI(title="zcode-relay", docs_url=None, redoc_url=None)

    # ---- 鉴权辅助 ---- #
    def _authed(request: Request) -> bool:
        return check_auth(
            authorization=request.headers.get("authorization"),
            x_api_key=request.headers.get("x-api-key"),
            expected=cfg.management_key,
        )

    def _extra_headers(request: Request) -> dict[str, str]:
        """透传客户端带来的 Anthropic 协议头（SDK 自管）。"""
        h = {}
        for k in ("accept", "anthropic-version", "anthropic-beta"):
            v = request.headers.get(k)
            if v:
                h[k] = v
        return h

    # ---- healthz ---- #
    @app.get("/healthz")
    async def healthz():
        return {"ok": True, "service": "zcode-relay"}

    # ---- /v1/models ---- #
    @app.get("/v1/models")
    async def list_models(request: Request):
        if not _authed(request):
            return JSONResponse(status_code=401,
                                content={"error": {"type": "authentication_error",
                                                   "message": "invalid management key"}})
        if model_registry is not None:
            models = model_registry.list_models()
        else:
            models = cfg.models
        return {"object": "list",
                "data": [{"id": m, "object": "model", "created": 0, "owned_by": "zcode-relay"}
                         for m in models]}

    # ---- 通用转发处理 ---- #
    async def _handle_forward(request: Request, upstream_url: str, *, kind: str):
        if not _authed(request):
            return JSONResponse(status_code=401,
                                content={"error": {"type": "authentication_error",
                                                   "message": "invalid management key"}})
        body = await request.body()
        # 是否流式：尝试看 body 里有没有 "stream":true
        is_stream = _detect_stream(body)
        extra = _extra_headers(request)
        # anthropic 端点兜底 anthropic-version
        if kind == "anthropic" and "anthropic-version" not in extra:
            extra["anthropic-version"] = "2023-06-01"

        try:
            result = await proxy.forward("POST", upstream_url, body,
                                         stream=is_stream, extra_headers=extra)
        except Exception as e:  # noqa: BLE001
            log.warning("forward failed: %s", e)
            return JSONResponse(status_code=502,
                                content={"error": {"type": "upstream_error",
                                                   "message": f"failed to reach upstream: {e}"}})

        if result.is_stream:
            return StreamingResponse(
                result.byte_stream,
                status_code=result.status,
                media_type=result.headers.get("content-type", "text/event-stream"),
            )
        # 非流式：透传响应（去掉 hop-by-hop 头）
        resp_headers = _filter_response_headers(result.headers)
        return JSONResponse(
            status_code=result.status,
            content=_safe_body(result.body),
            headers=resp_headers,
        )

    @app.post("/v1/messages")
    async def messages(request: Request):
        return await _handle_forward(request, f"{cfg.anthropic_base}/v1/messages", kind="anthropic")

    @app.post("/v1/chat/completions")
    async def completions(request: Request):
        return await _handle_forward(request, f"{cfg.openai_base}/chat/completions", kind="openai")

    return app


def _detect_stream(body: bytes) -> bool:
    """轻量探测 body 是否为流式请求（避免完整解析大 body）。"""
    if b'"stream"' not in body:
        return False
    try:
        import json
        data = json.loads(body)
        return bool(data.get("stream"))
    except Exception:  # noqa: BLE001
        return False


def _filter_response_headers(headers: dict[str, str]) -> dict[str, str]:
    """去掉 hop-by-hop 头，保留有用的（如 x-request-id）。"""
    skip = {"content-length", "transfer-encoding", "content-encoding",
            "connection", "keep-alive", "content-type"}
    return {k: v for k, v in headers.items() if k.lower() not in skip}


def _safe_body(body: bytes):
    """非流式响应体尝试解析为 JSON（JSONResponse 需要 dict/list）。失败则包成 error。"""
    import json
    try:
        return json.loads(body)
    except Exception:  # noqa: BLE001
        return {"error": {"type": "decode_error",
                          "message": "upstream returned non-JSON body",
                          "raw": body.decode("utf-8", errors="replace")[:500]}}
