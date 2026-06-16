# zcode-relay

把 **ZCode Coding Plan 的额度**（GLM-5.2 / GLM-5-Turbo，含非高峰期 0.67x 折算）
转发成一个**标准 API 服务**，让其他工具、其他电脑也能用。

## 它解决什么问题

- ZCode 只有 Windows/Mac 桌面端，**没有 CLI、没有 Linux 版**。
- Coding Plan 的折算额度默认只在 ZCode 内才享受。
- 本服务在转发请求时复刻 ZCode 客户端的身份标识 header，使任何接入它的工具都
  等价于"在 ZCode 内"调用 → 走 Coding Plan 额度 + 折算。
- 跑在任意一台机器（你的 Windows 或 Linux 服务器）上，局域网/内网其他设备连它即可。

## 工作原理

```
[你的工具 / 其他电脑]
        │  POST /v1/messages 或 /v1/chat/completions
        │  带 management_key
        ▼
[ zcode-relay ]  ← 注入 ZCode 身份 header + plan key
        │
        ▼
[ 智谱 open.bigmodel.cn ]  → 识别为 ZCode 来源，走 plan 额度
```

身份 header（`User-Agent: ZCode/...`、`X-ZCode-Agent: glm`、`x-zcode-trace-id` 等）
逆向自 ZCode 客户端，见 `upstream.py`。

## 端点

| 方法 | 路径 | 格式 | 适用工具 |
|------|------|------|---------|
| POST | `/v1/messages` | Anthropic | Claude Code、Cline(Anthropic)、ZCode 自身 |
| POST | `/v1/chat/completions` | OpenAI | Cline、Continue、OpenWebUI、自研程序等 |
| GET | `/v1/models` | OpenAI | 模型列表 |
| GET | `/healthz` | - | 健康检查 |

支持 **SSE 流式**透传。

## 快速开始

两种部署方式任选其一：
- **方式 A：本地裸跑**（开发 / 单机）— Python 3.11+ + uv
- **方式 B：Docker 部署**（推荐用于服务器）— 只需 Docker

### 前置
- 方式 A：Python 3.11+、[uv](https://docs.astral.sh/uv/)（`uv sync` 装依赖：fastapi/uvicorn/httpx）
- 方式 B：Docker + Docker Compose

#### 方式 A：本地裸跑

### 1. 配置
```bash
cp config.example.json config.json
```
编辑 `config.json`：
- `api_key`: 填 `"auto"`（在本机装了 ZCode 时自动读取），或直接粘贴你的 plan key
- `management_key`: **务必设一个长随机串**（外部工具调用本服务时带这个 key）
- `host`: `0.0.0.0`（允许其他机器连）或 `127.0.0.1`（仅本机）
- `port`: 默认 8787

### 2. 启动
**Linux/macOS/Windows（用 uv）：**
```bash
uv sync                 # 装依赖（首次）
uv run python relay.py  # 启动
```

**Windows：** 双击 `start.bat`，或
```cmd
python relay.py
```

**Linux 开机自启：** 见 `zcode-relay.service`（按文件内注释安装）。

#### 方式 B：Docker 部署（推荐用于服务器）

```bash
# 1. 准备配置（config.json 不会被打进镜像，只挂载进去）
cp config.example.json config.json
$EDITOR config.json     # 填 api_key、management_key；host 保持 0.0.0.0

# 2. 构建并后台启动
docker compose up -d --build

# 3. 看日志 / 重启 / 停止
docker compose logs -f
docker compose restart      # 改完 config.json 后这样重启生效
docker compose down
```

要点：
- `config.json` 以**可写** volume 挂载进容器 `/data/config.json`（服务会把合并后的模型清单写回它），**改完宿主机文件 `docker compose restart` 即生效**，无需重新 build。
- config.json **不进镜像层**，真实 key 不会泄漏到镜像里。
- 已设 `mem_limit: 128m`（实测 5 并发峰值约 30MB），服务器内存紧张可放心。
- 内置 `HEALTHCHECK`，`docker ps` 会显示健康状态。

### 3. 测试
```bash
# 健康检查
curl http://本机IP:8787/healthz

# Anthropic 格式
curl http://127.0.0.1:8787/v1/messages \
  -H "Authorization: Bearer 你的management_key" \
  -H "Content-Type: application/json" \
  -d '{"model":"GLM-5.2","max_tokens":50,"messages":[{"role":"user","content":"说一个字"}]}'

# OpenAI 格式
curl http://127.0.0.1:8787/v1/chat/completions \
  -H "Authorization: Bearer 你的management_key" \
  -H "Content-Type: application/json" \
  -d '{"model":"GLM-5.2","messages":[{"role":"user","content":"说一个字"}]}'
```

## 各工具接入示例

假设 relay 跑在 `192.168.1.206:8787`，management_key = `sk-relay-xxx`。

### Claude Code（Anthropic 格式）
```bash
export ANTHROPIC_BASE_URL=http://192.168.1.206:8787
export ANTHROPIC_API_KEY=sk-relay-xxx
# 或用 cc-switch 写入 ~/.claude 配置
```

### Cline / Continue / 任意 OpenAI 兼容工具
- Base URL: `http://192.168.1.206:8787/v1`
- API Key: `sk-relay-xxx`
- Model: `GLM-5.2`

## 配置项说明

| 字段 | 说明 | 默认 |
|------|------|------|
| `api_key` | Coding Plan 的 API key，或 `"auto"` | 必填 |
| `management_key` | 外部调用方鉴权 key | 强烈建议设 |
| `host` / `port` | 监听地址 | `0.0.0.0` / `8787` |
| `anthropic_base` / `openai_base` | 智谱上游端点 | 已填好 |
| `zcode_app_version` | 伪装的 ZCode 版本 | `3.1.0` |
| `zcode_agent` / `zcode_title` / `zcode_referer` | ZCode 身份字段 | 已填好 |
| `zcode_session_id` | 会话 id，留空则启动时随机 | `""` |
| `models` | 权威清单：你确定可用的模型。启动时与上游 `/v1/models` 并集去重后写回本文件。新模型加一行即可，无需改代码 | `GLM-5.2, glm-5-turbo` |
| `upstream_timeout` | 上游超时秒数 | `300` |
| `log_level` | 日志级别 | `INFO` |

## 文件结构

```
zcode-relay/
├── relay.py              主程序（HTTP 服务 + 路由 + 转发）
├── config.py             配置加载与校验（含自动读取本机 ZCode key）
├── upstream.py           上游端点 + ZCode 身份 header 构建（核心）
├── sse.py                SSE 流式工具
├── models.py             模型列表（上游实时拉取+内存缓存+白名单）
├── config.example.json   配置模板
├── start.bat / start.sh  启动脚本（本地裸跑）
├── zcode-relay.service   systemd 服务文件（本地裸跑开机自启）
├── Dockerfile            Docker 镜像（方式 B）
├── docker-compose.yml    Docker 部署编排（方式 B）
└── .dockerignore
```

## 注意事项

- `management_key` 是本服务自己的鉴权。不设它 = 任何能连到端口的人都能用你的额度。
- 真实的 plan key 由 relay 注入上游，不暴露给调用方。
- 如果折算未生效，先用单条请求对照智谱后台费用明细确认（见下）。
- 版本号/身份字段若智谱升级识别规则，更新 `upstream.py::build_zcode_headers` 即可。

## 验证额度是否走了 Coding Plan

在智谱后台「费用中心 → 账单」对比：
1. 通过本 relay 发一条 → 看抵扣资源是否为"编码套餐"
2. 与你在 ZCode 内发的对比，应为同一额度池
