# pasAgent 中转站与统一模型接入指南（relay_server / providers）

本页说明 pasAgent v3 的统一模型接入层：`src/providers.py` 与 `src/relay_server.py`。目标是把“本地模型、DeepSeek、OpenAI、自定义 OpenAI 兼容端点”收敛为一套统一配置、统一能力判断、统一请求协议，让 `local_agent.py`、`llm_proxy.py`、`llm_proxy_tool.py` 与 HTTP 中转站使用同一种接入方式。

## 1. 定位

pasAgent 的中转站不是另一套协议栈，而是把本地模型服务已有的调用方式原样保留，同时允许把它背后接到云端或其他兼容服务：

- 对客户端：继续使用标准 OpenAI 兼容 HTTP 接口，与连接本地模型服务一致。
- 对上游：支持本地 OpenAI 兼容服务、DeepSeek、OpenAI、自定义端点。
- 对 Python 智能体：同一套 provider 解析逻辑同时服务于 `local_agent.py`、`llm_proxy.py` 和 `llm_proxy_tool.py`。
- 对能力：统一处理多模态图片、结构化输出、客户端 tools、服务端 MCP 工具注入与多轮智能体循环。

只依赖 Python 标准库，不需要额外安装 pip 依赖。

## 2. 内置 provider

内置四类 provider，并支持常用别名：

- `local`：本地 OpenAI 兼容服务（LM Studio、Ollama、vLLM 等），默认地址 `http://127.0.0.1:1234/v1`，默认占位密钥 `lm-studio`。别名包括 `lmstudio`、`lm-studio`、`ollama`、`vllm`、`local-openai`。
- `deepseek`：DeepSeek 官方 OpenAI 兼容 API，默认地址 `https://api.deepseek.com/v1`，默认模型 `deepseek-chat`，需要 `DEEPSEEK_API_KEY`。别名 `ds`。
- `openai`：OpenAI 官方 API，默认地址 `https://api.openai.com/v1`，默认模型 `gpt-4o-mini`，需要 `OPENAI_API_KEY`。
- `custom`：自定义 OpenAI 兼容端点，需要显式提供 `--backend-url` 或 `PASAGENT_BACKEND_URL`，默认无密钥要求。别名 `openai-compatible`、`compatible`。

能力模型包含 `vision`、`tools`、`structured_output`、`json_schema`、`mcp` 五项。DeepSeek 官方文本模型预设为不支持图片、不支持 `json_schema`，但支持 tools 与 MCP；OpenAI 默认按视觉模型处理；本地模型按模型名和 `/models` 元数据自动判断，无法判断时默认允许尝试，可用 `--vision` / `--no-vision` 显式覆盖。

## 3. 环境变量

通用本地 provider：

- `PASAGENT_PROVIDER`：默认 provider 名称，默认 `local`。
- `PASAGENT_BACKEND_URL`：本地或自定义后端地址。
- `PASAGENT_API_KEY`：本地或自定义后端密钥。
- `PASAGENT_MODEL`：默认模型标识。

DeepSeek：

- `DEEPSEEK_API_KEY` 或 `PASAGENT_DEEPSEEK_API_KEY`。
- `DEEPSEEK_BASE_URL` 或 `PASAGENT_DEEPSEEK_BASE_URL`。
- `DEEPSEEK_MODEL` 或 `PASAGENT_DEEPSEEK_MODEL`。

OpenAI：

- `OPENAI_API_KEY` 或 `PASAGENT_OPENAI_API_KEY`。
- `OPENAI_BASE_URL` 或 `PASAGENT_OPENAI_BASE_URL`。
- `OPENAI_MODEL` 或 `PASAGENT_OPENAI_MODEL`。

`llm_proxy.py` 与 `llm_proxy_tool.py` 额外兼容原有 `LLM_PROXY_PROVIDER`、`LLM_PROXY_BACKEND_URL`、`LLM_PROXY_BACKEND_MODEL`、`LLM_PROXY_BACKEND_KEY`、`LLM_PROXY_BACKEND_KEY_FILE`。旧参数与旧环境变量仍然有效，并作为 provider preset 的显式覆盖。

## 4. 本地智能体统一接入

`local_agent.py` 现在通过 `--provider` 选择模型服务。默认仍然是本地 provider，所以原有命令不变：

```powershell
python -X utf8 src/local_agent.py --list-providers
python -X utf8 src/local_agent.py --provider local --list-models
python -X utf8 src/local_agent.py --provider local --model qwen3-vl-4b-instruct --workspace . --prompt "请用一句话说明本地模型是否可用" --json
```

使用 DeepSeek：

```powershell
$env:DEEPSEEK_API_KEY = "你的 DeepSeek API Key"
python -X utf8 src/local_agent.py --provider deepseek --workspace . --prompt "用三句话介绍 pasAgent v3" --json
```

DeepSeek 官方当前是文本模型，发图片会在本地就被能力检查拦截并给出明确错误，不会发出无效请求。需要图片时使用 `--provider openai`（默认视觉模型）或 `--provider local --model <视觉模型>`。

结构化输出：

```powershell
python -X utf8 src/local_agent.py --provider local --model qwen3-vl-4b-instruct --response-format json_object --prompt "计算 6*7，用 JSON 对象返回，格式为 {\"answer\": 数字}" --json
```

`--response-format` 支持 `json_object`、内联 JSON 或 `@文件`。本地 provider 会把 `json_object` 自动包装成宽松 `json_schema`（LM Studio 接受 `json_schema` / `text`，不接受裸 `json_object`）；DeepSeek 的 `json_schema` 会自动降级为 `json_object` 并把原始 schema 作为系统指令注入；返回内容不合法时结果中会带 `structured_ok=false` 与明确错误。

MCP 与内置工具：

- `--mcp auto` 是默认值：检测到 LingoFuse/Pascal MCP 工具就接入，未检测到则静默回退到内置工具。
- `--mcp on` 或旧参数 `--enable-mcp`：强制尝试，失败时在标准错误输出警告。
- `--mcp off` 或旧参数 `--no-mcp`：关闭 MCP，只使用内置工具。
- 交互会话中可用 `/capabilities` 查看当前 provider、模型与能力判断结果。

## 5. LingoFuse 代理接入 DeepSeek 与其他 provider

`llm_proxy.py` 与 `llm_proxy_tool.py` 新增 `--provider`，默认 `local`，保持原有本地 LM Studio 启动方式不变。

使用 DeepSeek 的 LingoFuse 工具桥：

```powershell
$env:DEEPSEEK_API_KEY = "你的 DeepSeek API Key"
python -X utf8 src/llm_proxy_tool.py --provider deepseek --backend-model deepseek-chat --log-level INFO
```

使用 DeepSeek 的纯文本代理：

```powershell
python -X utf8 src/llm_proxy.py --provider deepseek --backend-model deepseek-chat
```

`llm_proxy_tool.py` 的 `options.response_format` 现在会按当前 provider 能力做兼容处理：DeepSeek 的 `json_schema` 在每个工具轮次都会降级为 `json_object` 并附带 schema 系统指令；本地 provider 保持 `json_schema`。原有的 `--backend-url`、`--backend-model`、`--backend-key` 仍然可以覆盖 preset。

## 6. 启动 HTTP 中转站

中转站默认监听 `127.0.0.1:19100`，提供与本地模型服务一致的 OpenAI 兼容 HTTP 路径。

只接本地模型：

```powershell
python -X utf8 src/relay_server.py --provider local --port 19100
```

同时接入本地、DeepSeek、OpenAI：

```powershell
$env:DEEPSEEK_API_KEY = "你的 DeepSeek API Key"
$env:OPENAI_API_KEY = "你的 OpenAI API Key"
python -X utf8 src/relay_server.py --providers local,deepseek,openai --default-provider local --port 19100
```

检查配置而不启动：

```powershell
python -X utf8 src/relay_server.py --list-providers
python -X utf8 src/relay_server.py --providers local,deepseek,openai --check
```

接入应用中枢配置（推荐用于统一工具、权限与上下文）：

```powershell
python -X utf8 src/relay_server.py --providers local,deepseek --default-provider local --hub-config pasagent.hub.json --port 19100
python -X utf8 src/relay_server.py --providers local --hub-config pasagent.hub.json --check
```

启用 `--hub-config` 后，中转站不再自行只连 LingoFuse，而是通过 Hub 运行时加载完整连接器（内置工具、LingoFuse、MCP stdio/HTTP、计划与记忆工具），使用 Hub 的权限策略校验服务端工具调用，并把 Hub 能力清单放进 `status()`、`/health` 和 `/v1/capabilities` 的 `hub` 字段。未配置 `--hub-config` 时保持原有 `--mcp auto|on|off` 行为不变。

可选地用 `--server-api-key` 或 `PASAGENT_RELAY_API_KEY` 保护 `/v1` 接口；请求需带 `Authorization: Bearer <key>` 或 `X-API-Key`。服务默认只监听本机回环地址，不会打印或记录密钥。

## 7. 中转站接口

- `GET /health`：服务、provider、MCP 状态与能力摘要；启用 `--hub-config` 时附带 `hub` 能力清单与连接器诊断。
- `GET /v1/models`：列出各 provider 的模型，模型 ID 使用 `provider/model` 形式，并附带能力字段。
- `GET /v1/capabilities`：列出 provider 配置与视觉、tools、结构化输出、MCP 能力；启用 Hub 时附带 `hub` 清单、连接器语言/传输/风险等级和已注册工具。
- `POST /v1/chat/completions`：支持普通 JSON、SSE 流式、多模态图片、结构化输出、客户端 tools、服务端 MCP 工具循环。

模型路由规则：请求的 `model` 可以是 `deepseek/deepseek-chat`、`openai/gpt-4o-mini`、`local/qwen3-vl-4b-instruct`，也可以用 `deepseek:deepseek-chat`；不带已知 provider 前缀时使用 `--default-provider`，模型名原样传给默认 provider。

普通对话示例：

```powershell
@'
import json, urllib.request
payload = {
    "model": "local/qwen3-vl-4b-instruct",
    "messages": [{"role": "user", "content": "用一句话介绍你自己"}],
}
req = urllib.request.Request(
    "http://127.0.0.1:19100/v1/chat/completions",
    data=json.dumps(payload).encode("utf-8"),
    headers={"Content-Type": "application/json"},
    method="POST",
)
with urllib.request.urlopen(req, timeout=120) as resp:
    print(resp.read().decode("utf-8"))
'@ | Set-Content -Encoding utf8 relay_chat_demo.py
python -X utf8 relay_chat_demo.py
```

## 8. 多模态、结构化输出与 MCP 行为

多模态：消息使用标准 `image_url` 内容块。中转站会统计图片数量并按路由后的模型能力检查；DeepSeek 文本模型会返回 `vision_unsupported`，本地视觉模型和 OpenAI 视觉模型按能力放行。本地模型名无法判断能力时默认允许尝试。

结构化输出：支持 `response_format` 的 `json_object` 与 `json_schema`。DeepSeek 自动降级为 `json_object` 并注入 schema 指令；本地 provider 把 `json_object` 转成宽松 `json_schema`；中转站默认校验最终内容为合法 JSON，不合法时返回 `structured_output_invalid`。可以用 `--no-strict-structured` 放宽校验。

MCP 与智能体循环：

- 中转站启动时按 `--mcp auto|on|off` 连接 LingoFuse/Pascal MCP 工具提供者；默认 `auto`，连接失败不影响普通路由。
- 传入 `--hub-config` 时，由 Hub 运行时决定可用工具：内置工具、上下文工具、LingoFuse 以及配置的 MCP stdio/HTTP 服务都会进入服务端工具循环，并统一经过 Hub 的权限策略与审计；无审批回调的自动化流程默认拒绝 `requires_approval` 工具。
- 普通请求默认开启 `pasagent_mcp`，会把 MCP 工具合并注入上游 `tools`。当模型返回的工具调用全部属于中转站持有的 MCP 工具时，中转站在服务端执行工具、回填 `role=tool` 消息并继续推理，直到得到最终回答。
- 如果模型返回的工具调用属于客户端自带的 `tools`，中转站不执行，而是把 `tool_calls` 原样返回给客户端，保持标准 OpenAI 工具调用流程。
- 请求带 `response_format` 时，`pasagent_mcp` 默认关闭，避免结构化输出与工具调用互相竞争；需要二者同时使用时，在请求里显式传 `"pasagent_mcp": true`。
- 可以用 `"pasagent_mcp": false` 关闭 MCP 注入，或用 `"pasagent_agent_loop": false` 只注入工具 schema 但不执行服务端工具循环。
- 非流式响应和流式最终块会附带 `pasagent` 字段，包含 provider、上游模型、能力、MCP 状态、工具轨迹与结构化校验结果，便于排查。

## 9. 实测记录与边界

2026-12-23 在本地 GPU 环境配合 LM Studio 的实测：

- 统一 provider 与中转站单元测试共 16 项全部通过，覆盖 provider 解析、DeepSeek 能力与结构化降级、本地 provider 模型路由、多模态能力拦截、MCP 注入与工具循环、HTTP 健康检查、模型列表与流式输出。
- 本地模型 `qwen3-vl-4b-instruct`：`local_agent.py` 文本工具调用计算 `123*45+7` 得到 `5542`；图片加工具调用识别 `PASAGENT 2026` 并计算 `2026*2=4052`。
- 本地模型 `qwen3-vl-4b-instruct`：`local_agent.py --response-format json_object` 正常返回 `{"answer": 42}`，`structured_ok=true`。
- HTTP 中转站：`/health`、`/v1/models`、普通对话、SSE 流式、图片请求与结构化输出均在本地真实模型上跑通。
- DeepSeek 与 OpenAI 路径：当前环境未配置真实云端密钥，已通过协议级模拟上游完成路由、鉴权解析、DeepSeek 结构化降级与 MCP 工具循环验证；真实云端调用需要在配置对应 `DEEPSEEK_API_KEY` / `OPENAI_API_KEY` 后自行复测。DeepSeek 图片请求在本地能力层被明确拦截；OpenAI 默认按视觉模型放行。
- `llm_proxy.py` 与 `llm_proxy_tool.py`：已验证 `--provider deepseek` 能解析到 DeepSeek 默认地址与 `deepseek-chat`，默认 provider 仍为本地 `http://127.0.0.1:1234/v1`；由于没有真实 DeepSeek 密钥，未宣称真实云端工具循环已实测。

## 10. 常见问题

- 启动时报 `provider=deepseek 缺少 API Key`：设置 `DEEPSEEK_API_KEY` 或传 `--api-key`。缺少密钥时不会构造请求。
- 请求图片报 `vision_unsupported`：当前路由的 provider/模型被判定为不支持图片。改路由到视觉模型，或在明确确认模型支持视觉时用 `--vision` 覆盖。
- LM Studio 报 `response_format.type must be json_schema or text`：本地 provider 已自动把 `json_object` 包装成 `json_schema`；若是自定义 provider，请直接传 `json_schema`。
- 模型该调 MCP 工具却没调：确认中转站日志或 `/health` 中 MCP 已连接，且工具已注册；结构化输出请求需要显式 `pasagent_mcp: true`。
- 客户端自己的工具调用没有执行：这是预期行为；中转站只执行自己持有的 MCP 工具，客户端 tools 原样返回给客户端执行。
- 端口被占用：换 `--port`；或用 `--server-api-key` 保护接口后放在内网。