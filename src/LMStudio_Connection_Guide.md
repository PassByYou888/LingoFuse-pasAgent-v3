# Pascal Agent v3 × LM Studio 本地大模型连接指南

本页说明如何把 LM Studio 作为 Pascal Agent v3 的本地大语言模型后端，并接通纯对话代理、工具桥、MCP 网关、Pascal 客户端与中文听写润色客户端。

## 1. 默认连接契约

- LM Studio Local Server 默认地址：`http://127.0.0.1:1234/v1`
- 本地后端不校验密钥，`llm_proxy` / `llm_proxy_tool` 默认使用 `lm-studio` 占位即可。
- 模型标识以 `GET http://127.0.0.1:1234/v1/models` 返回的 `data[].id` 为准；也可在启动代理时用 `--backend-model` 显式指定。
- `llm_proxy.py` 与 `llm_proxy_tool.py` 的 `--backend-url` 默认值已统一为 `http://127.0.0.1:1234/v1`，本地 LM Studio 场景可不传该参数。
- `ipc:llm_service` 同一时刻只能运行 `llm_service`、`llm_proxy`、`llm_proxy_tool` 中的一个；需要共存时用 `--endpoint` 与 `--app-name` 区分。

## 2. 准备 LM Studio 本地服务

在 LM Studio 界面中加载一个对话模型并打开 Local Server（端口 1234），或者使用 LM Studio 附带的 `lms` 命令行。Windows 默认位置是 `%USERPROFILE%\.lmstudioin\lms.exe`，macOS / Linux 通常可直接调用 `lms`。

```powershell
# 启动 LM Studio 本地 OpenAI 兼容服务
lms server start --port 1234 --bind 127.0.0.1

# 如模型尚未加载，按模型标识加载；模型标识用 lms ls 查看
lms load qwen3-4b-instruct-2507 -y --gpu max -c 8192

# 验证模型列表
curl.exe http://127.0.0.1:1234/v1/models
```

本机已实测的本地模型标识示例是 `qwen3-4b-instruct-2507`；中文对话、OpenAI 兼容 SSE 与原生 `tool_calls` 均可用。换用自己的模型时，把下文的模型标识替换成 `/v1/models` 返回的实际值。

## 3. 路径 B：工具桥 `llm_proxy_tool`（推荐）

适合 Pascal GUI、SDK 等不支持 MCP 的客户端，由服务端自动完成工具调用闭环。

```powershell
# 终端 1：信标
pascal_agent_service.exe

# 终端 2：工具提供者（示例提供 add / sub / mul / div）
pascal_agent_api.exe

# 终端 3：LTB，默认连接 http://127.0.0.1:1234/v1
python -X utf8 src/llm_proxy_tool.py --backend-model qwen3-4b-instruct-2507
```

先用 Python 客户端验证中文对话与工具调用：

```powershell
python -X utf8 src/llm_test.py --content "请用中文回答：5 加 7 等于几？必须调用 add 工具计算，然后只给出结果。"
```

实测中模型先返回 `add({"a":5,"b":7})`，LTB 通过 LingoFuse 调用 Pascal 工具提供者并得到 `{"result":12}`，再由模型生成最终回答 `12`。工具调用在服务端完成，客户端只收到最终文本与流式片段。

## 4. 路径 A：LM Studio MCP 连接 `mcp_api_tool`

LM Studio 作为 MCP 客户端时，启动方式仍是独立的 `mcp_api_tool` stdio 进程，LM Studio 只需要读取 `~/.lmstudio/mcp.json`。

1. 启动 `pascal_agent_service` 与工具提供者（同上）。
2. 用配置生成器生成 MCP 配置并合并进 LM Studio 的 `mcp.json`：

```powershell
python -X utf8 src/generate_agent_json.py `
  --server-script src/mcp_api_tool.py `
  --output-dir ./mcp_configs `
  --install-lmstudio
```

生成器会把名为 `lingofuse-backend` 的服务写入 `~/.lmstudio/mcp.json`，保留原有其他 MCP 服务，并在覆盖前留一份 `mcp.json.bak`。重启 LM Studio 后即可在 MCP 设置中看到 `lingofuse-backend`。

3. 如果使用打包后的可执行文件，把 `--server-script` 换成 `mcp_api_tool.exe` 并加上 `--is-exe`；也可加 `--python-exe` 指定 Python 解释器路径。

说明：旧版本 `mcp_api_tool.py` 在导入 LingoFuse 原生库时会向 stdout 打印一行加载日志，污染 stdio 的 JSON-RPC 通道。本仓库已把导入期状态输出重定向到 stderr，实测初始化、`tools/list`、`tools/call` 的 stdout 全部是合法 JSON-RPC。

## 5. 纯对话代理 `llm_proxy`

只需要纯文本转发时：

```powershell
python -X utf8 src/llm_proxy.py

# 另一个终端
python -X utf8 src/llm_test.py --content "请用一句中文回答：中国的首都是哪里？"
```

不传 `--backend-model` 时 `llm_proxy` 会自动读取 `/v1/models` 并选择可用模型，启动日志会显示 `Auto-selected backend model: ...`。

## 6. Pascal 客户端与 GUI

`src/llm_client_v3.pas` 与 `src/llm_tool_v3_frm.lfm` / `src/llm_tool_v3_frm.pas` 保持既有窗体设计文件与 `.pas` 配对方式，连接目标仍是 `ipc:llm_service` 的 `LLM_Service` 应用。先启动 `llm_proxy_tool` 或 `llm_proxy`，再打开 `llm_tool_v3`，点击连接即可直接使用 LM Studio 提供的模型与工具能力；切换后端只需改 `--backend-url` 与 `--backend-model`，Pascal 客户端无需改动。

## 7. 中文听写润色 `asr_polish`

`asr_polish.py` 同样通过 LingoFuse 端点调用 `LLM_Service`，因此 LM Studio 后端可以直接复用：

```powershell
python -X utf8 src/asr_polish.py `
  --style dictation `
  --context "上下文：豆包办公、Pascal Agent v3、LingoFuse、中文听写。" `
  --text "我们今天把豆包办公这条线接上，然后看帕斯卡 agent v 三的本地大模型连接，五点加七等于十二。"
```

实测输出会结合上下文把 `帕斯卡 agent v 三` 规范为 `帕斯卡 Agent v3`，并保留原意与数字内容。需要结构化结果时使用 `--result-file <路径>`，避免 LingoFuse 原生日志混入 stdout。

## 8. 常见问题

- 连接被拒绝：确认 LM Studio Local Server 已在 `127.0.0.1:1234` 启动，并用 `/v1/models` 检查。
- 模型未加载：先 `lms load <模型标识>`，或在 LM Studio 界面加载模型。
- 工具不触发：确认模型支持 `tool_calls`，并检查 `llm_proxy_tool` 日志中是否出现 `MCP tools loaded` 与 `executing ... tool call(s)`。
- MCP 握手失败：检查 LM Studio `mcp.json` 中 `lingofuse-backend` 的 `command` 与参数路径是否指向本机真实的 Python 与 `mcp_api_tool.py`；确认 `pascal_agent_service` 正在运行。
- 中文乱码或模型答非所问：Pascal 控制台测试程序需保存为 UTF-8 并加 `{$CODEPAGE UTF8}`，否则中文字符串在发送前已变成乱码。

## 9. Python 本地智能体核心 `local_agent`

除了通过 LingoFuse 端点转发，pasAgent v3 还提供纯 Python 的本地智能体核心 `src/local_agent.py`。它通过 `src/providers.py` 统一接入模型服务，默认连接 LM Studio 的 OpenAI 兼容接口，也支持 `--provider deepseek`、`--provider openai` 与自定义端点；由 Python 执行多步工具循环，支持内置文件、搜索、计算、时间工具，支持 `--image` 多模态图片输入，支持 `--session-file` 多轮会话持久化、`--response-format` 结构化输出，以及 `--mcp auto|on|off` 控制 LingoFuse/Pascal 工具桥。

```powershell
# 文本模型：多步工具调用
python -X utf8 src/local_agent.py --workspace . --provider local --prompt "请用 calculate 工具计算 (123*45)+7" --json

# 查看本地模型与能力判断
python -X utf8 src/local_agent.py --provider local --list-providers
python -X utf8 src/local_agent.py --provider local --list-models

# 视觉模型：把主权重与 mmproj 放在 LM Studio 同一模型目录后加载
lms load qwen3-vl-4b-instruct -y --gpu max -c 8192
python -X utf8 src/local_agent.py --workspace . --provider local --model qwen3-vl-4b-instruct --profile vision --image screenshot.png --prompt "描述这张图片"

# 结构化输出与 DeepSeek 路由
python -X utf8 src/local_agent.py --provider local --response-format json_object --prompt "用 JSON 返回 {\"answer\": 42}"
python -X utf8 src/local_agent.py --provider deepseek --prompt "用三句话介绍 pasAgent v3"
```

默认 `--mcp auto` 会在 LingoFuse 工具可用时自动接入，未检测到时静默使用内置工具；`--mcp on`（兼容 `--enable-mcp`）会强制尝试并在失败时向标准错误给出警告，标准输出保持干净 JSON。DeepSeek 未配置 `DEEPSEEK_API_KEY` 时会在启动阶段明确报错。完整说明、参数与实测记录见 `src/Agent_Core_Guide.md`；HTTP 中转站与多 provider 配置见 `src/Relay_Server_Guide.md`。
