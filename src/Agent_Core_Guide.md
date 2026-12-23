# pasAgent Python 本地智能体核心（local_agent）

本页说明 pasAgent v3 新增的 Python 本地智能体核心：`src/local_agent.py`、`src/agent_tools.py` 与统一模型接入层 `src/providers.py`。它把本地大语言模型从“单轮输入输出”升级为真正的多步智能体运行时，默认直接对接 LM Studio 等 OpenAI 兼容本地后端，同时支持 DeepSeek、OpenAI、自定义兼容端点，支持多模态图片输入、多轮会话、工具调用、MCP/Pascal 工具桥与结构化输出。HTTP 中转站见 `src/Relay_Server_Guide.md`。

应用中枢的总体架构、权限审计、上下文记忆、通用 MCP 连接器和多语言扩展契约见 `src/Hub_Architecture_Guide.md`。通过 `src/pasagent_hub.py --config pasagent.hub.json` 可以按配置组装本地智能体、LingoFuse 连接器和任意 stdio MCP 服务。

## 1. 定位与设计目标

这个核心是 pasAgent 后续作为“中枢智能体应用核心”的 Python 底座，重点解决四个问题：

- 智能体循环放在 Python 侧：模型负责推理与决定是否调用工具，Python 负责执行工具、回填结果、继续推理，直到得到最终回答。
- 本地模型优先：默认后端是 `http://127.0.0.1:1234/v1`，只要 LM Studio Local Server 打开即可使用，不需要云端账号。
- 多模态输入：用户消息可以携带本地图片，自动转成 `image_url` data URL 发给视觉模型。
- 可扩展：内置文件、搜索、计算、时间等工具；可以通过 Python API 注册自己的工具；也可以按需挂载 LingoFuse/Pascal 的 MCP 工具，但默认不依赖 LingoFuse 原生库。

已有的 `llm_proxy`、`llm_proxy_tool`、`llm_service`、`mcp_api_tool` 仍然保留，分别服务纯对话代理、Pascal 工具桥、本地嵌入推理与 MCP 网关。`local_agent` 是新增的独立 Python 智能体核心，不替换既有组件的既有协议。

## 2. 环境要求

- Python 3.10 及以上；本机使用 Python 3.14 实测。
- 仅使用 Python 标准库，不需要额外安装 pip 依赖。
- 本地后端为 OpenAI 兼容服务，推荐 LM Studio。
- 纯文本智能体可使用 `qwen3-4b-instruct-2507` 等支持 Function Calling 的模型。
- 图片输入需要加载支持视觉输入的多模态模型，例如 `qwen3-vl-4b-instruct`。

## 3. 快速开始

启动 LM Studio 本地服务并加载文本模型：

```powershell
lms server start --port 1234 --bind 127.0.0.1
lms load qwen3-4b-instruct-2507 -y --gpu max -c 8192
```

确认后端模型列表：

```powershell
python -X utf8 src/local_agent.py --list-models
```

单次执行一个带工具调用的任务：

```powershell
python -X utf8 src/local_agent.py --workspace . --prompt "请使用 calculate 工具计算 (123*45)+7，然后告诉我结果" --max-steps 4 --json
```

进入交互式多轮会话：

```powershell
python -X utf8 src/local_agent.py --workspace . --model qwen3-4b-instruct-2507
```

交互模式中输入 `/help` 查看命令，输入 `/quit` 退出。常用命令包括：

- `/tools` 查看当前工具。
- `/image 图片路径` 暂存下一轮用户消息的图片。
- `/clear` 清空当前会话。
- `/quit` 退出。

## 4. 模型与角色配置

不传 `--model` 时，智能体会调用 `GET /v1/models`，自动跳过名称包含 `embed`、`rerank`、`whisper`、`asr` 的模型，选择第一个可用对话模型。

`--provider` 用于选择模型服务 preset，默认 `local`：

- `--provider local`：本地 OpenAI 兼容服务，默认地址 `http://127.0.0.1:1234/v1`；别名 `lmstudio`、`ollama`、`vllm`。
- `--provider deepseek`：DeepSeek 官方 API，默认地址 `https://api.deepseek.com/v1`，默认模型 `deepseek-chat`，读取 `DEEPSEEK_API_KEY`；别名 `ds`。
- `--provider openai`：OpenAI 官方 API，默认地址 `https://api.openai.com/v1`，默认模型 `gpt-4o-mini`，读取 `OPENAI_API_KEY`。
- `--provider custom`：自定义兼容端点，需要 `--backend-url` 或 `PASAGENT_BACKEND_URL`。

`--backend-url`、`--api-key`、`--model` 仍然可以覆盖 preset 的默认值。查看所有 preset 与当前配置状态（不显示密钥内容）：

```powershell
python -X utf8 src/local_agent.py --list-providers
python -X utf8 src/local_agent.py --provider deepseek --list-providers
```

常用环境变量：

- `PASAGENT_PROVIDER`：默认 provider，默认 `local`。
- `PASAGENT_BACKEND_URL`：本地后端地址，默认 `http://127.0.0.1:1234/v1`。
- `PASAGENT_MODEL`：默认模型标识（本地 provider）。
- `PASAGENT_API_KEY`：本地后端占位密钥，默认 `lm-studio`。
- `DEEPSEEK_API_KEY` / `DEEPSEEK_BASE_URL` / `DEEPSEEK_MODEL`：DeepSeek 配置。
- `OPENAI_API_KEY` / `OPENAI_BASE_URL` / `OPENAI_MODEL`：OpenAI 配置。
- `PASAGENT_PROFILE`：默认角色。

能力判断：`local` 与 `custom` 按模型名和 `/models` 元数据判断视觉能力，无法判断时默认允许尝试；`deepseek` 预设为文本模型、不支持图片，发图会在本地被能力检查拦截；可用 `--vision` 或 `--no-vision` 显式覆盖。交互会话中 `/capabilities` 查看当前判断结果。

内置角色通过 `--profile` 选择：

- `general`：通用本地智能体，默认中文回答。
- `coding`：编程、读代码、改文件、验证。
- `office`：会议、文档、邮件与计划整理。
- `speech`：中文转写纠错与保守润色。
- `vision`：带图片的多模态任务。

还可以通过 `--system "附加指令"` 追加自定义系统提示词。

## 5. 内置工具与安全边界

默认启用工具时，`agent_tools.py` 会在工作区内注册以下工具：

- `get_current_time`：获取本机时间，可传 `Asia/Shanghai` 等 IANA 时区名。
- `list_directory`：列出工作区目录，支持递归，最多返回 200 条，自动跳过 `.git`、`__pycache__` 等目录。
- `read_text_file`：读取工作区 UTF-8 文本，支持起止行与最大字符数限制。
- `write_text_file`：写入或追加工作区文件；`--read-only` 时不注册该工具。
- `search_text`：在工作区文本中搜索关键字，返回文件、行号与匹配行。
- `calculate`：基于 AST 安全求值的数学表达式计算，支持常见运算、幂与 `sqrt`、`sin`、`cos`、`log` 等函数。
- `run_python`：仅在 `--allow-python` 时注册，以子进程运行 Python 代码，默认超时 30 秒，最大 120 秒。
- `run_command`：仅在 `--allow-shell` 时注册，以子进程运行命令，默认超时 30 秒，最大 120 秒。

安全约定：

- 文件工具只允许访问 `--workspace` 目录内的路径，越界路径会被拒绝。
- 默认允许写工作区，但可用 `--read-only` 禁止写工具。
- 默认不允许 Python 代码执行与 Shell 命令，需要显式开启。
- 默认工具关闭时使用 `--no-tools`，模型不会收到任何工具 schema。
- 每轮默认最多 8 个推理步骤、30 次工具调用、单次工具结果最多 12000 字符，可分别用 `--max-steps`、`--max-tool-calls`、`--max-tool-result-chars` 调整。
- 工具参数解析失败会作为失败结果回填模型，不会让进程崩溃；达到最大步骤且模型仍要调用工具时，会如实返回错误并补齐未执行的工具结果消息。

## 6. MCP/Pascal 工具桥

如果已有 LingoFuse 后端与 Pascal 工具提供者，可以挂载 MCP 工具。默认是 `--mcp auto`：检测到可用 MCP 工具提供者就接入，未检测到则静默使用内置工具：

```powershell
python -X utf8 src/local_agent.py --workspace . --list-tools
```

强制尝试并在失败时输出警告：

```powershell
python -X utf8 src/local_agent.py --workspace . --mcp on --list-tools
```

`--enable-mcp` 等价于 `--mcp on`，保留兼容；`--no-mcp` 或 `--mcp off` 关闭 MCP。默认参数是 `--mcp-endpoint ipc:agent`、`--mcp-timeout-ms 5000`、`--mcp-reg-agent-app local_agent`；也可以显式传工具提供者应用名和 API 名。`auto` 模式下连接超时最多 1500 毫秒，避免离线时拖慢启动。

当 LingoFuse 服务未启动时，连接失败不会阻断内置工具：标准错误会给出警告（`--mcp on` 时），标准输出仍然只包含内置工具清单或 JSON 结果。LingoFuse 原生库会直接向标准输出写日志，本核心在加载、调用和关闭阶段都做了标准输出隔离，保证 `--json` 输出可解析。

## 7. 多模态图片输入

使用 `--image` 传入本地图片，可重复多次：

```powershell
python -X utf8 src/local_agent.py --workspace . --model qwen3-vl-4b-instruct --profile vision --image screenshot.png --prompt "请描述图片内容并读出其中的文字" --json
```

支持格式为 `.png`、`.jpg`、`.jpeg`、`.webp`，单张图片默认上限 20 MB。图片会按扩展名生成 `data:image/...;base64,...` 并作为 OpenAI 多模态消息的 `image_url` 内容发送。`--image-detail` 可取 `auto`、`low`、`high`，默认 `auto`。

要让 LM Studio 识别带视觉投影的 GGUF 模型，需要把主权重与 `mmproj` 文件放在同一个模型目录下。本机实测有效的目录结构是：

```text
Qwen/Qwen3-VL-4B-Instruct-GGUF/
  Qwen3-VL-4B-Instruct-Q4_K_M.gguf
  mmproj-Qwen3VL-4B-Instruct-F16.gguf
```

`lms ls --json` 中该模型的 `vision` 字段应为 `true`。加载后使用 `--model qwen3-vl-4b-instruct --profile vision` 即可。若当前加载的是纯文本模型，图片消息会被后端拒绝或忽略，这不是本地智能体本身的问题。

默认保存会话时不会保留图片 base64，只写入占位文本，避免会话文件膨胀；如果确实需要保留，加 `--persist-images`。

## 8. 会话持久化与执行轨迹

多轮会话用 `--session-file` 指定 JSON 文件：

```powershell
python -X utf8 src/local_agent.py --workspace . --session-file sessions/demo.json --prompt "请记住暗号：青龙-42" --json
python -X utf8 src/local_agent.py --workspace . --session-file sessions/demo.json --prompt "我刚才让你记住的暗号是什么" --json
```

每轮回答结束后自动保存，下次启动时自动加载。会话文件只保存消息列表，不保存模型密钥。

`--trace-file` 会把每次运行的提示词、模型、图片列表、结果与工具调用事件追加为 JSONL，便于排查智能体往返过程：

```powershell
python -X utf8 src/local_agent.py --workspace . --prompt "读取 hello.txt 并总结" --trace-file traces/run.jsonl --json
```

## 9. 作为 Python 模块使用

可以直接在 Python 中导入 `LocalAgent`，把它嵌入自己的应用或后续中枢服务：

```python
import sys
from pathlib import Path

sys.path.insert(0, str(Path("src").resolve()))

from agent_tools import ToolRegistry, ToolSpec
from local_agent import AgentConfig, LocalAgent

config = AgentConfig(
    backend_url="http://127.0.0.1:1234/v1",
    model="qwen3-4b-instruct-2507",
    workspace=".",
    profile="general",
    max_steps=6,
)
agent = LocalAgent(config)
result = agent.run_turn("请读取 hello.txt 并总结")
print(result.ok, result.answer, result.steps, result.tool_calls)
agent.close()
```

注册自定义工具时，构造 `ToolSpec` 并注册到 `ToolRegistry`，再传给 `LocalAgent(config, registry=registry)`。处理器接收一个字典参数并返回字典或可 JSON 序列化对象；返回值会被 `tool_result_to_text` 序列化与截断。

多模态调用可以传图片路径列表：

```python
result = agent.run_turn("这张图里写了什么？", image_paths=["screenshot.png"])
```

也可以传入 `on_event` 回调接收 `stage`、`content`、`reasoning`、`tool_call`、`tool_result`、`turn_end` 等事件，用于流式界面或日志。

## 10. 本机实测记录

2026-12-23 在本地 Windows 环境配合 LM Studio 做了以下真实验证：

- 文本模型 `qwen3-4b-instruct-2507`：提示“请使用 calculate 工具计算 (123*45)+7，然后告诉我结果”，智能体完成 2 步，工具返回 `5542`，最终回答正确。
- 文件工具：提示读取工作区 `hello.txt`，智能体调用 `read_text_file` 并正确总结为“你好 pasAgent”。
- 会话持久化：同一 `--session-file` 连续两轮，第一轮记住“青龙-42”，第二轮正确回答“青龙-42”。
- 视觉模型 `qwen3-vl-4b-instruct`：对测试图片正确读出英文 `PASAGENT 2026` 并描述右侧红色圆形。
- 视觉加工具：读取图片中的数字 `2026`，再调用 `calculate` 计算 `2026 * 2`，得到 `4052`。
- 统一 provider 后的真实回归：`--provider local --model qwen3-vl-4b-instruct --mcp off` 完成文本工具调用得到 `5542`；图片加工具识别 `PASAGENT 2026` 并得到 `4052`。
- 结构化输出：`--provider local --response-format json_object` 返回 `{"answer": 42}`，结果中 `structured_ok=true`。LM Studio 不接受裸 `json_object`，统一层已自动包装为宽松 `json_schema`。
- MCP 离线回退：LingoFuse 后端未启动时，`--mcp auto` 静默回退到内置工具，`--mcp on` 在标准错误给出警告，标准输出仍是可解析 JSON。
- 单元测试：`python -X utf8 -m unittest discover -s tests -v` 共 16 项全部通过，覆盖原有 6 项智能体测试，以及 provider 解析、DeepSeek 能力与结构化降级、本地模型路由、多模态能力拦截、MCP 工具循环、HTTP 健康检查、模型列表与流式输出。
- DeepSeek 与 OpenAI：当前测试环境未配置真实云端密钥，路由、鉴权解析、DeepSeek `json_schema` 降级与 MCP 工具循环通过协议级模拟上游验证；真实云端调用需配置 `DEEPSEEK_API_KEY` / `OPENAI_API_KEY` 后复测。

## 11. 统一 Provider 与结构化输出

`src/providers.py` 统一管理 provider preset、环境变量、能力判断、模型路由与结构化输出兼容：

- `--provider local|deepseek|openai|custom` 选择服务；默认 `local`。
- `--list-providers` 查看所有 preset、默认地址、默认模型、密钥环境变量与能力摘要，不显示密钥内容。
- `--list-models` 查询当前 provider 后端模型，并给出探测模型的能力判断。
- `--vision` / `--no-vision` 覆盖视觉能力判断；`--mcp auto|on|off` 控制 MCP 工具桥。
- `--response-format json_object`、内联 JSON 或 `@文件` 控制结构化输出。
- `ERROR`：`--provider deepseek` 未配置 `DEEPSEEK_API_KEY` 时会在启动阶段直接报配置错误，不会构造网络请求。

结构化输出兼容规则：

- DeepSeek：`json_schema` 自动降级为 `json_object`，原始 schema 作为系统指令注入；`text` 视为不启用结构化输出。
- 本地 provider：`json_object` 自动包装为宽松 `json_schema`，兼容 LM Studio；已有 `json_schema` 原样发送。
- OpenAI 与自定义 provider：保持请求的 `response_format` 原样发送。
- 最终回答不是合法 JSON 时，`local_agent` 返回 `ok=false`、`structured_ok=false` 与明确错误，不会把坏结果当作成功。

## 12. pasAgent 中转站

`src/relay_server.py` 是面向客户端的 HTTP 中转站，客户端使用与本地模型服务一致的 OpenAI 兼容协议，上游可以接 `local`、`deepseek`、`openai`、`custom`：

```powershell
# 单本地 provider
python -X utf8 src/relay_server.py --provider local --port 19100

# 同时接本地、DeepSeek、OpenAI
python -X utf8 src/relay_server.py --providers local,deepseek,openai --default-provider local --port 19100
```

- 模型路由：`provider/model` 或 `provider:model`；不带已知前缀时走默认 provider。
- 接口：`GET /health`、`GET /v1/models`、`GET /v1/capabilities`、`POST /v1/chat/completions`。
- 支持普通 JSON、SSE 流式、多模态图片、结构化输出、客户端 tools 透传、服务端 MCP 工具注入与多轮工具循环。
- 请求带 `response_format` 时默认不注入 MCP 工具；显式传 `"pasagent_mcp": true` 可同时启用结构化输出与 MCP。
- 详细接口、请求字段、实测记录与边界见 `src/Relay_Server_Guide.md`。

## 13. 常见问题

模型连不上：先运行 `python -X utf8 src/local_agent.py --list-models`，确认 LM Studio Local Server 已启动并且端口是 1234；也可以用 `curl.exe http://127.0.0.1:1234/v1/models` 检查。

模型不调用工具：确认加载的模型支持 Function Calling，并且没有传 `--no-tools`；也可以先用 `--max-steps 4 --trace-file` 观察模型是否给出工具调用。

图片没有被理解：确认已加载视觉模型，并且 `lms ls --json` 中该模型 `vision` 为 `true`；同时使用 `--profile vision` 与 `--image`。如果路由到 `deepseek` 文本模型，会在本地收到 `vision_unsupported`。

结构化输出失败：本地 provider 的裸 `json_object` 已自动转成 `json_schema`；自定义端点请直接传 `json_schema`。确认模型本身支持 JSON 输出，必要时用 `--no-strict-structured` 放宽校验。

中文输出乱码：Python 启动建议加 `-X utf8`，本机实测命令均使用该参数。

工作区报错：确认 `--workspace` 指向存在的目录；文件工具不会接受工作区之外的路径。

MCP 连接失败：`--mcp auto` 会自动回退到内置工具；需要 Pascal 工具时，先启动 `pascal_agent_service` 与工具提供者，再用 `--mcp on` 或 `--enable-mcp` 启动。

## 14. 后续扩展方向

- 在 `agent_tools.py` 中继续增加业务工具，或把现有 Pascal API 通过 MCP 挂载进来。
- 在应用层基于 `LocalAgent.run_turn` 与 `on_event` 封装桌面界面或工作流编排；桌面界面必须使用 Delphi/Lazarus 官方设计器与代码结合，不得纯代码拼 UI。
- 扩展 `PROFILES` 或通过 `AgentConfig(system_prompt=...)` 定制行业角色。
- 基于 `--session-file` 与 `--trace-file` 做会话管理、审计和评测集回归。