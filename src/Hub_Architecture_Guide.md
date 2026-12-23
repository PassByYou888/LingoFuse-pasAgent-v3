# pasAgent v3 应用中枢规划与扩展契约

本文档定义 pasAgent v3 从“本地智能体内核 + 统一模型中转站”升级为“应用中枢（Application Hub）”的总体架构、分期路线和扩展边界。核心约束只有一条：中枢不把某一种模型、某一种工具协议或 Pascal 这一门语言写死。LingoFuse 当前接 Pascal，未来接 30 种编程语言时，新增语言应只增加连接器配置或语言提供者包，不修改智能体主循环、权限模型和上下文体系。

## 一、当前基线与真实缺口

第一阶段启动时已经具备：

- Python 标准库实现的本地智能体内核，支持多步工具调用、图片多模态输入、会话文件、JSONL 轨迹和结构化输出校验。
- 统一 Provider 层，支持本地 OpenAI 兼容服务、DeepSeek、OpenAI 和自定义端点，并统一处理能力判断与结构化输出降级。
- HTTP 中转站 `src/relay_server.py`，提供模型路由、能力查询、MCP 工具循环和流式输出。
- LingoFuse 语言中间件桥，当前可把 Pascal 侧工具作为 MCP 工具挂入智能体。

当时识别出的应用中枢缺口（第一阶段已补齐中枢地基，第二阶段已补齐 MCP HTTP/SSE、连接器健康检查、配置热重载、中转站能力接入，以及多模型 fallback、超时重试、限流与令牌统计；第三阶段补齐安全与可靠执行；第四阶段补齐任务编排、子智能体、工作流与触发器；第五阶段补齐 TUI、Web 控制台、HTTP API 服务、令牌角色与租户隔离；第六阶段补齐结构化追踪、轨迹回放、真实任务基准、成功率与成本报表、连接器兼容矩阵和回归门禁；第七阶段补齐向外部智能体暴露中枢工具的 MCP 服务端，包括 stdio 与 HTTP `/mcp` 两种传输；第八阶段补齐持久化多轮会话、会话 CRUD API 与 Web 控制台会话管理；第九阶段补齐任务事件总线、SSE 实时流式输出与 MCP resources/prompts 能力）：


- 统一的连接器描述与能力清单，无法一眼看清当前挂了哪些语言、协议、工具和风险等级。
- 通用 MCP 客户端，当前 MCP 桥主要服务 LingoFuse，无法通过配置挂载任意语言实现的 stdio MCP 服务。
- 权限策略与审计，工具风险等级、危险命令拦截、只读模式和审批回调尚未形成统一策略层。
- 上下文体系，缺少项目规则自动加载、长期记忆、计划清单和真正的历史压缩。
- 可扩展的接口与治理，后续 TUI、Web、桌面端、多租户、队列和评测体系还没有稳定契约。

## 二、目标架构

1. 接口层。CLI、HTTP 中转站、未来的 TUI、Web 和桌面应用只调用中枢运行时，不直接操作具体模型或工具。桌面界面若使用 Delphi 或 Lazarus，必须遵守“设计器 + 代码”红线，窗体设计文件与源码成对提交。
2. 运行时编排层。`LocalAgent` 负责多步循环、工具调用、结构化输出和多模态；`HubRuntime` 负责把配置组装成可运行实例。编排能力（计划、子智能体、后台任务、工作流）在这一层扩展。
3. 模型网关层。`providers.py` 统一模型接入，`relay_server.py` 对外提供 OpenAI 兼容接口，`relay_gateway.py` 提供重试、fallback、限流与统计。后续只在此层继续增加成本预算、缓存和更复杂的路由策略。
4. 工具与连接器层。所有工具最终注册为 `ToolSpec`，附带来源、连接器、语言、风险等级和是否需要审批。连接器有三种形态：Python 内置工具、LingoFuse 语言桥、标准 MCP 服务。
5. 上下文与记忆层。`HubContext` 统一组装系统提示、项目规则、计划、长期记忆和压缩后的历史。后续可在不改变工具协议的前提下替换为向量检索或更强的摘要器。
6. 治理与观测层。`PermissionPolicy` 负责风险分级、危险命令拦截、审批回调和 JSONL 审计；后续扩展沙箱、检查点、回滚、令牌与成本统计。
7. 扩展契约层。`ConnectorDescriptor`、`CapabilityManifest`、`ToolSpec` 和 `HubConfig` 是稳定边界。任何语言、模型、存储或界面都按契约接入，核心循环不感知具体实现。

## 三、多语言扩展模型

目标不是为 30 种语言各写一套智能体，而是让每一种语言只提供“工具提供者”或“MCP 服务”。

接入路径一：LingoFuse 语言提供者。语言侧实现 LingoFuse 工具提供者并暴露 MCP 工具。中枢配置 `sources.lingofuse.language` 指向该语言，`endpoint` 和工具提供者应用名保持可配置。Pascal 只是 `language: "pascal"` 的一个实例。

接入路径二：标准 MCP 服务。支持两种传输：

- stdio：任意语言实现一个按行 JSON-RPC 的 MCP stdio 服务，在 `sources.mcp_servers` 中声明 `id`、`language`、`command`、`args`、`risk` 和超时时间即可挂载。
- Streamable HTTP：声明 `transport: "http"`（也接受 `streamable-http`、`mcp-http`、`http-sse`、`sse` 别名）、`url`、可选 `headers` 和 `timeout_s`。客户端通过 POST 发送 JSON-RPC，支持普通 JSON 或 `text/event-stream` 的 `data:` 响应，并自动记忆和回传 `Mcp-Session-Id`。`headers` 的值可用 `env:变量名` 引用环境变量，避免把密钥写进配置文件。

中枢自动完成初始化、工具枚举、命名空间隔离、调用转发和结果转换。

接入路径三：Python 原生工具。仅用于中枢自身能力，例如时间、文件、计划、记忆和计算，不用于承载其他语言的业务工具。

扩展规则：

- 新增语言只需要新增配置项或语言提供者包，不修改 `local_agent.py` 主循环。
- 工具名自动带连接器前缀，避免不同语言同名工具冲突；LingoFuse 桥继续使用原有兼容命名。
- 每个连接器必须声明风险等级 `read`、`write` 或 `execute`，并进入权限策略和审计。
- 能力清单 `manifest` 自动汇总已启用语言、连接器、传输协议和模型信息，供 CLI、中转站和未来界面展示。
- 每新增一种语言，至少补一个模拟工具调用测试和一次 manifest 断言，确保连接器可被发现、可被授权、可被审计。

## 四、分期路线图

第一阶段，中枢地基，已在本轮落地。交付配置驱动的 `HubConfig`、`HubRuntime`、能力清单、权限策略与审计、项目规则、长期记忆、计划工具、通用 stdio MCP 客户端和 `pasagent_hub.py` CLI。目标是把扩展边界固定下来。

第二阶段，模型网关与连接器增强，已完成。已交付：MCP Streamable HTTP 传输（JSON 与 SSE 响应）、连接器健康检查、配置热重载、Hub 能力清单与工具注册接入 HTTP 中转站，以及中转站多模型 fallback、超时重试与指数退避、按 provider 限流、请求与令牌统计（`/v1/stats`）。

第三阶段，安全与可靠执行，已完成。已交付：工作区外写入默认拒绝与显式开启后的二次确认、Shell 命令白名单与元字符拦截、进程级隔离执行（净化环境变量、无 Shell argv 启动、工作区目录与超时约束）、文件写入检查点与回滚（`--checkpoints` 与 `--rollback`）、`env:`/`file:` 密钥引用与清单脱敏，以及按工具、风险、路径和命令匹配的细粒度 `allow`/`ask`/`deny` 审批规则。所有高风险操作默认拒绝，用户显式开启后才允许。

第四阶段，任务编排与多智能体，已完成。已交付：持久化任务记录与 JSONL 审计（`TaskStore`）、后台任务与等待/取消/恢复、命名子智能体工厂与工具子集限制、工作流 DAG（依赖拓扑、就绪节点并行、`{{input}}`/`{{nodes.<id>.answer}}`/`{{nodes.<id>.result}}` 模板、失败/取消后跳过已成功节点的恢复）、`LocalAgent` 并行只读工具调用与协作式取消，以及 interval / once / event 三类触发器与可启停调度器（`TriggerManager`）。编排状态落在工作区 `.pasagent/` 下的任务 JSON、审计 JSONL 和触发器状态 JSON 中。

第五阶段，多端交互与部署，已完成。已交付：进程内终端控制台 `src/hub_tui.py`；仅依赖 Python 标准库的本地 Web 控制台与 HTTP API 服务 `src/hub_server.py` 及 `src/console_assets/` 静态资源；`deployment` 配置段的监听地址、端口、令牌与租户映射；`hub_auth.py` 的 Bearer 令牌鉴权与 `viewer < operator < admin` 角色层级；按令牌租户映射隔离 `HubRuntime` 与任务存储。桌面外壳尚未纳入本轮实现；如后续采用 Delphi 或 Lazarus，必须使用官方 UI 设计器并提交成对的设计文件与源码。

第六阶段，评测与运营，已完成。已交付：统一评测与运营模块 `src/hub_eval.py`；任务结构化追踪（`.pasagent/traces.jsonl`）与确定性轨迹回放一致性校验；JSON 基准套件（agent、workflow、tool 用例与断言）及 `min_success_rate`、`max_failures`、`max_avg_duration_ms`、`max_cost_usd`、`no_regressions` 回归门禁；按任务、智能体、工作流、模型、日期聚合的成功率、耗时、令牌与定价成本报表；从能力清单和实时健康合成的连接器兼容矩阵；以及 CLI、HTTP API 与 TUI 的统一入口。没有评测数据的优化不进入默认路径。

第七阶段，MCP 服务端，已完成。已交付：`src/hub_mcp_server.py` 实现无会话状态的 MCP JSON-RPC 2.0 服务，支持 `initialize`、`notifications/initialized`、`ping`、`tools/list`、`tools/call`、`resources/list`、`prompts/list` 与协议版本协商（`2025-06-18`、`2025-03-26`、`2024-11-05`）；工具定义直接来自 `HubRuntime.registry`，覆盖内置工具、LingoFuse 语言工具、外部 MCP 工具与编排工具；`tools/call` 统一经过 `runtime.registry.call(..., policy=runtime.policy)`，沿用权限策略、审批、审计与检查点，并返回标准 `content`、`structuredContent` 与 `isError`。stdio 入口为 `python src/pasagent_hub.py --config pasagent.hub.json --mcp-server` 或 `python src/hub_mcp_server.py --config pasagent.hub.json`；HTTP 入口为 `hub_server.py` 的 `POST /mcp`，复用现有 Bearer 鉴权与租户隔离，`tools/list` 需要 `viewer`，`tools/call` 需要 `operator`。能力清单升到 `0.9.0`，新增 `mcp_server` 摘要段，`interfaces` 增加 `mcp-server`、`http-api` 与 `tui`。

第八阶段，持久化多轮会话，已完成。已交付：`src/hub_sessions.py` 的 `ChatSessionManager` 把每个会话保存为工作区 `.pasagent/sessions/<session_id>.json`，包含 `id`、`title`、`agent`、`created_at`、`updated_at`、`turn_count`、`model`、`profile`、`metadata` 与 OpenAI 风格 `messages`；支持创建、列表、读取、重命名、清空与删除，按会话加锁串行执行，成功轮次才提交历史，图片内容落盘前自动剥离。`Orchestrator.submit_chat` 把每轮消息纳入任务记录、审计与评测链路，支持后台执行、取消以及失败/取消任务恢复；`HubRuntime.build_child_agent(..., session=...)` 允许会话注入历史而不影响普通子智能体的隔离。`hub_server.py` 新增 `/api/sessions`、`/api/sessions/<id>`、`/api/sessions/<id>/clear` 与 `/api/sessions/<id>/messages`，`/api/chat` 兼容 `session_id`；Web 控制台对话页增加会话选择、新建、清空、删除与历史加载。能力清单升到 `0.10.0`，新增 `chat_sessions` 摘要段；新增 6 项测试，全量 102 项通过。

第九阶段，实时流式与 MCP 资源/提示能力，已完成。已交付：新增 `src/hub_events.py` 的 `TaskEventBus`，为每个任务维护有界有序事件缓冲（默认每任务 2000 条、最多 128 个任务），支持 `publish`、`snapshot(after=...)`、阻塞 `wait` 与 `close/reopen`；`Orchestrator` 在 chat 与 agent 任务执行期间将 `task_started`、`stage`、`content`、`reasoning`、`tool_call`、`tool_result`、`agent_error`、`turn_end`、`task_finished` 发布到事件总线，保留原有 JSONL 审计与任务记录不变；`hub_server.py` 新增 `GET /api/tasks/<id>/events` SSE 端点，支持 `after=<seq>` 断点重放、15 秒心跳、结束后发送 `stream_end` 并关闭连接，沿用 Bearer 鉴权（`viewer` 可订阅）与租户隔离；Web 控制台对话页改用 fetch + `ReadableStream` 读取 SSE，实时拼接回答文本并显示工具调用进度；`hub_mcp_server.py` 新增 `resources/list`、`resources/templates/list`、`resources/read`、`prompts/list` 与 `prompts/get`，资源覆盖 `hub://manifest`、`health`、`tools`、`workflows`、`subagents`、`sessions`、`tasks` 以及参数化 `sessions/{id}`、`tasks/{id}`、`tasks/{id}/events`、`traces/{id}`，提示模板覆盖 `hub_subagent_task`、`hub_workflow_run` 与 `hub_tool_use`；能力清单升到 `0.11.0`，新增 `sse-events` 接口和 `chat_sessions.streaming`、`chat_sessions.events_path`、`mcp_server.resources`、`mcp_server.resource_templates`、`mcp_server.prompts` 声明；新增 6 项测试，全量 108 项通过。

## 五、第一至第九阶段已落地模块

- `src/hub_contracts.py`：连接器描述与能力清单契约，版本 `0.11.0`，能力清单含 `orchestration`、`chat_sessions`、`deployment`、`evaluation` 与 `mcp_server` 摘要段，`interfaces` 声明 `cli`、`http-relay`、`openai-compatible`、`mcp-server`、`http-api`、`sse-events` 与 `tui`。
- `src/hub_auth.py`：部署令牌鉴权 `HubAuthManager`、主体 `AuthPrincipal`、`viewer < operator < admin` 角色层级与 401/403 状态提示；令牌通过 `SecretResolver` 支持 `env:`/`file:` 引用。
- `src/hub_server.py`：仅用标准库的 `HubServerApp`、多线程 HTTP 服务器与 JSON API；提供 `/api/whoami`、`/api/health`、`/api/manifest`、`/api/tools`、`/api/workflows`、`/api/subagents`、`/api/metrics`、`/api/compat-matrix`、`/api/tasks/<id>/replay`、`/api/traces/<id>`、`/api/tasks`（列表、详情、创建、取消、恢复）、`/api/chat`、工作流运行、触发器与事件、检查点查询与回滚、配置热重载；第七阶段新增 `POST /mcp` 作为 MCP 服务端 HTTP 传输；第八阶段新增 `/api/sessions` 与会话消息、重命名、清空、删除接口，并在 `/api/chat` 中支持 `session_id`；第九阶段新增 `GET /api/tasks/<id>/events` SSE 流式事件接口；均沿用 Bearer 鉴权、角色与租户隔离；另提供公开 `/healthz` 与静态控制台资源。`--no-auth` 仅允许绑定回环地址；非回环部署必须启用鉴权。
- `src/hub_eval.py`：结构化追踪读取、任务轨迹回放与一致性校验（`replay_task`）、基准套件加载与执行（`run_benchmark`，支持 `status`、`contains`、`not_contains`、`equals`、`regex`、`max_duration_ms`、`max_steps`、`tool_calls_contains`、`error_contains` 断言）、回归门禁（`evaluate_gate` 与 `compare_baseline`）、运营指标聚合（`build_metrics`）与连接器兼容矩阵（`build_compat_matrix`）。
- `benchmarks/hub_smoke.json`：离线可运行的内置工具基准套件，默认配置可直接执行并通过零成本门禁；接入真实模型后可追加 agent/workflow 用例。
- `src/console_assets/`：`index.html`、`styles.css`、`app.js`、`favicon.svg`，实现登录、总览、对话、任务列表与详情、工作流运行、触发器事件、系统信息、检查点回滚和配置重载；对话页支持多会话选择、新建、清空、删除、历史加载与基于 fetch 的 SSE 实时回答渲染；脚本与样式外链，满足服务端下发的 CSP（禁止内联脚本和样式）。
- `src/hub_tui.py`：进程内终端控制台，支持总览、`chat`、`submit`、`tasks`、`task`、`cancel`、`resume`、`workflows`、`workflow`、`triggers`、`run-due`、`event`、`checkpoints`、`rollback`、`metrics`、`compat`、`trace`、`replay`、`reload`，并提供 `--once`、`--command`、`--no-color` 自动化入口。
- `src/hub_orchestrator.py`：任务持久化与审计 `TaskStore`（可选镜像结构化追踪 JSONL）、任务并发与取消恢复 `Orchestrator`、子智能体调度、工作流 DAG 校验与执行、模板渲染；第八阶段新增 `submit_chat` 与 `chat` 类型任务，把多轮会话消息纳入任务审计并支持失败恢复；第九阶段新增内置 `TaskEventBus`（`self.events`）与 `_agent_event_sink`，把 chat/agent 执行进度发布给 SSE 订阅者；智能体与工作流结果保留 `model`、`provider`、`usage`，工作流额外汇总 `model_breakdown` 以支持按模型核算成本；以及 `spawn_subagent`、`run_workflow`、`list_orchestration_tasks`、`get_orchestration_task`、`cancel_orchestration_task`、`resume_orchestration_task`、`list_subagents`、`list_workflows` 工具。
- `src/hub_triggers.py`：interval / once / event 触发器校验、持久化状态、`run_due`、`emit_event`、后台调度器与 `list_hub_triggers`、`emit_hub_event`、`run_due_triggers` 工具。
- `src/hub_config.py`：`pasagent.hub.json` 加载、校验和能力清单生成，含安全策略、密钥引用声明、第四阶段 `orchestration` 段、第五阶段 `deployment` 段（`host`、`port`、`auth`、`tokens`、`tenants`）与第六阶段 `evaluation` 段（`enabled`、`trace_file`、`report_dir`、`benchmark_file`、`pricing`、`gate`）；第七阶段能力清单新增 `mcp_server` 摘要段并声明 `mcp-server` 接口；第八阶段支持 `orchestration.sessions_dir`（默认 `.pasagent/sessions`），能力清单新增 `chat_sessions` 摘要段；第九阶段能力清单新增 `sse-events` 接口、`chat_sessions.streaming`/`events_path` 与 `mcp_server.resources`/`resource_templates`/`prompts` 声明；启用鉴权但无启用令牌、非回环未启用鉴权与回环外网络暴露会在 `check()` 中给出 warning 或 issue。
- `src/hub_policy.py`：只读、标准、询问、信任四种权限模式，危险命令拦截、命令白名单、工作区外写入二次确认、细粒度审批规则和 JSONL 审计。
- `src/hub_secrets.py`：`env:NAME` 与 `file:path` 密钥引用解析，清单只输出引用标签不输出明文。
- `src/hub_checkpoint.py`：工具写入前的文件检查点、失败自动恢复、显式回滚与历史清理。
- `src/hub_execution.py`：进程级隔离执行，净化子进程环境、拒绝 Shell 元字符、显式 argv 启动与超时。
- `src/hub_context.py`：项目规则加载、长期记忆读写与检索、计划清单工具、历史压缩。
- `src/hub_mcp.py`：通用 MCP 客户端（stdio 与 Streamable HTTP，支持 JSON/SSE 响应和会话头）和工具注册，HTTP headers 与 stdio env 支持密钥引用。
- `src/hub_mcp_server.py`：MCP 服务端 `HubMCPHandler` 与 stdio 服务循环 `serve_stdio`；按行 JSON-RPC 2.0 协议实现初始化、工具枚举与调用、资源枚举/模板/读取、提示枚举/读取、协议版本协商和标准错误帧，严格保持 stdout 只输出 JSON-RPC、诊断写入 stderr；HTTP 传输由 `hub_server.py` 的 `HubServerApp.dispatch_mcp` 复用同一 handler。
- `src/hub_events.py`：任务事件总线 `TaskEventBus`，提供有界任务事件缓冲、`publish`、`snapshot(after=...)`、`wait`、`close`、`clear` 与统计；用于 SSE 断点重放和实时订阅。
- `src/hub_sessions.py`：持久化多轮会话管理器 `ChatSessionManager`，按会话加锁、原子写入 JSON 会话文件、图片落盘剥离，提供 `create`、`list`、`get`、`rename`、`clear`、`delete` 与 `run_turn`；`run_turn` 通过 `agent_factory(agent_name, session=...)` 把历史交给 `LocalAgent`，仅在成功时提交消息，并透传 `on_event` 供任务事件流使用。
- `src/hub_runtime.py`：把配置组装为带策略和上下文的 `LocalAgent`；提供 `health()` 连接器健康检查与 `reload()` 配置热重载；第四阶段新增 `build_child_agent()` 隔离任务会话并按子智能体配置裁剪模型参数与工具子集，组装 `Orchestrator` 与 `TriggerManager`，健康检查和诊断输出任务、工作流、子智能体与触发状态；第八阶段创建 `ChatSessionManager`、允许 `build_child_agent(..., session=...)` 注入会话历史，并在健康信息中报告会话数量与目录。
- `src/pasagent_hub.py`：`--manifest`、`--check`、`--list-tools`、`--health`、`--checkpoints`、`--rollback`、`--prompt`、`--interactive` 与第七阶段 `--mcp-server` 入口；第四阶段新增 `--workflows`、`--list-tasks`、`--task`、`--cancel-task`、`--resume-task`、`--run-workflow`、`--spawn-agent`、`--agent`、`--workflow-input`、`--background`、`--triggers`、`--run-due`、`--emit-event`、`--event-payload`、`--watch-triggers`；第六阶段新增 `--metrics`、`--trace-task`、`--replay-task`、`--compat-matrix`、`--benchmark [SUITE_JSON]`、`--benchmark-output`、`--benchmark-baseline` 与 `--no-gate`；交互模式支持 `/tasks`、`/task`、`/cancel`、`/resume`、`/workflows`、`/workflow`、`/triggers` 与 `/run-due`。
- `src/local_agent.py`：第四阶段新增 `AgentConfig.parallel_tool_calls` 与 `max_parallel_tool_calls`，对同一波多个只读工具并行执行，并支持 `run_turn(..., cancel_event=...)` 协作式取消（步骤间与工具执行前检查）；第六阶段在 `AgentResult` 中累计模型 `usage`（prompt/completion/total tokens）。
- `src/hub_config.py`：新增 `orchestration` 段解析与校验（`enabled`、`auto_start_triggers`、任务/审计/触发器状态路径、并发上限、`subagents`、`workflows`、`triggers`），工作流环与触发器引用在加载配置时即拒绝。
- `tests/test_hub_orchestration.py`：任务持久化与审计、后台取消与恢复、工作流并行 DAG 与工具节点、失败/取消恢复跳过已成功节点、触发器 interval/once/event 与调度器、编排工具权限门禁、HubRuntime 与 CLI 集成测试。
- `src/relay_server.py`：新增 `--hub-config`，把 Hub 能力清单、工具注册与权限策略接入 HTTP 中转站，`/health` 与 `/v1/capabilities` 返回 `hub` 清单；新增 `--fallback`、`--max-retries`、`--retry-backoff-ms`、`--rate-limit-rpm`，暴露 `/v1/stats`，响应附带 `pasagent.gateway`。
- `src/relay_gateway.py`：纯标准库重试策略、滑动窗口限流器、令牌用量归一化与网关统计器。
- `pasagent.hub.example.json`：可直接复制修改的示例配置，含完整 `security` 段。
- `tests/test_hub_core.py`：中枢契约、权限、上下文、计划、记忆、MCP 和运行时集成测试。
- `tests/test_hub_security.py`：工作区外写入、命令白名单、细粒度审批、密钥引用、检查点回滚和隔离执行测试。
- `tests/test_local_agent.py`：新增并行只读工具调用与取消事件测试。
- `tests/test_hub_ui_deploy.py`：令牌解析与角色鉴权、`deployment` 配置校验、HTTP API 读写路径与角色边界、静态控制台资源与安全响应头、`--no-auth` 回环限制与非回环启动保护、多租户运行时与任务存储隔离、TUI 命令与 CLI 入口测试。
- `tests/test_hub_eval.py`：`evaluation` 配置校验与能力清单、令牌用量累计、任务与工作流结构化追踪、轨迹回放与状态不一致检测、成功率/耗时/令牌/成本报表、基准断言与失败用例、基线回归对比与门禁退出码、CLI 评测入口、连接器兼容矩阵降级检测，以及 HTTP API 与 TUI 评测入口测试。
- `tests/test_hub_mcp_server.py`：MCP 服务端协议协商、通知无响应、工具枚举与调用、资源/资源模板/提示枚举与读取、参数与解析错误帧、stdio 多消息循环、`pasagent_hub.py --mcp-server` 子进程端到端、HTTP `/mcp` 的 Bearer 鉴权与角色边界、通告 202 空响应、GET 405 拒绝，以及用 `HttpMCPClient` 真实往返调用中枢工具。
- `tests/test_hub_sessions.py`：会话 CRUD 与持久化、多轮上下文跨轮与跨运行时延续、失败轮次不污染历史并支持任务恢复、未知智能体/会话错误、HTTP 会话接口的角色边界、`/api/chat` 的 `session_id` 兼容与 Web 控制台会话控件。
- `tests/test_hub_streaming.py`：任务事件总线裁剪/关闭/重开、chat 任务事件序列与内容拼接、`GET /api/tasks/<id>/events` 的 SSE 输出/鉴权/断点重放/缺失任务边界、能力清单流式声明与 Web 控制台流式客户端资源检查。
- `tests/test_relay_gateway.py`：重试、fallback、限流、流式首包前容错、工具副作用保护、令牌统计与 CLI 配置测试。

## 六、配置与使用示例

```json
{
  "version": 1,
  "workspace": ".",
  "agent": {
    "provider": "local",
    "model": "",
    "permission_mode": "standard"
  },
  "context": {
    "rules": ["PASAGENT.md", "AGENTS.md"],
    "memory_file": ".pasagent/memory.jsonl",
    "plan_file": ".pasagent/plan.json",
    "audit_file": ".pasagent/audit.jsonl"
  },
  "security": {
    "allow_outside_workspace": false,
    "command_mode": "allowlist",
    "command_allowlist": ["git", "python"],
    "approval_rules": [
      {"tool": "write_text_file", "path_prefix": "docs/", "action": "allow"}
    ],
    "execution": {
      "isolation": true,
      "inherit_env": false,
      "env": {}
    },
    "checkpoints": {
      "enabled": true,
      "dir": ".pasagent/checkpoints",
      "max_entries": 50,
      "auto_restore_on_failure": true
    },
    "secrets": {"allow_env": true, "allow_file": true}
  },
  "deployment": {
    "host": "127.0.0.1",
    "port": 19200,
    "auth": {
      "enabled": true,
      "tokens": [
        {"token": "env:PASAGENT_HUB_ADMIN_TOKEN", "user": "admin", "role": "admin", "tenant": "default"},
        {"token": "env:PASAGENT_HUB_OPERATOR_TOKEN", "user": "operator", "role": "operator", "tenant": "default"},
        {"token": "env:PASAGENT_HUB_VIEWER_TOKEN", "user": "viewer", "role": "viewer", "tenant": "default"}
      ]
    },
    "tenants": {}
  },
  "evaluation": {
    "enabled": true,
    "trace_file": ".pasagent/traces.jsonl",
    "report_dir": ".pasagent/reports",
    "benchmark_file": "benchmarks/hub_smoke.json",
    "pricing": {
      "default": {"prompt_per_1k": 0.0, "completion_per_1k": 0.0}
    },
    "gate": {
      "min_success_rate": 1.0,
      "max_failures": 0,
      "max_avg_duration_ms": 60000,
      "max_cost_usd": 0.0,
      "no_regressions": true
    }
  },
  "sources": {
    "builtin": {"enabled": true, "allow_write": true},
    "lingofuse": {"enabled": "auto", "endpoint": "ipc:agent", "language": "pascal", "risk": "execute"},
    "mcp_servers": [
      {
        "id": "my-language-tools",
        "language": "rust",
        "transport": "stdio",
        "command": ["my-mcp-server"],
        "args": ["--stdio"],
        "risk": "read",
        "enabled": true
      },
      {
        "id": "remote-tools",
        "language": "go",
        "transport": "http",
        "url": "http://127.0.0.1:9000/mcp",
        "headers": {"Authorization": "env:MCP_TOKEN"},
        "timeout_s": 20,
        "risk": "read",
        "enabled": true
      }
    ]
  }
}
```

常用命令：

```powershell
python -X utf8 src\pasagent_hub.py --config pasagent.hub.json --check
python -X utf8 src\pasagent_hub.py --config pasagent.hub.json --manifest
python -X utf8 src\pasagent_hub.py --config pasagent.hub.json --list-tools
python -X utf8 src\pasagent_hub.py --config pasagent.hub.json --health
python -X utf8 src\pasagent_hub.py --config pasagent.hub.json --checkpoints
python -X utf8 src\pasagent_hub.py --config pasagent.hub.json --rollback cp_20261223_120000_ab12cd34
python -X utf8 src\pasagent_hub.py --config pasagent.hub.json --prompt "检查工作区状态"
python -X utf8 src\pasagent_hub.py --config pasagent.hub.json --workflows
python -X utf8 src\pasagent_hub.py --config pasagent.hub.json --list-tasks
python -X utf8 src\pasagent_hub.py --config pasagent.hub.json --task task_20261223_120000_ab12cd34
python -X utf8 src\pasagent_hub.py --config pasagent.hub.json --cancel-task task_20261223_120000_ab12cd34
python -X utf8 src\pasagent_hub.py --config pasagent.hub.json --resume-task task_20261223_120000_ab12cd34
python -X utf8 src\pasagent_hub.py --config pasagent.hub.json --run-workflow research_brief --workflow-input "主题"
python -X utf8 src\pasagent_hub.py --config pasagent.hub.json --spawn-agent "分析项目结构" --agent researcher --background
python -X utf8 src\pasagent_hub.py --config pasagent.hub.json --triggers
python -X utf8 src\pasagent_hub.py --config pasagent.hub.json --run-due
python -X utf8 src\pasagent_hub.py --config pasagent.hub.json --emit-event task.failed --event-payload "{\"task\":\"demo\"}"
python -X utf8 src\pasagent_hub.py --config pasagent.hub.json --watch-triggers
python -X utf8 src\hub_tui.py --config pasagent.hub.json --once
python -X utf8 src\hub_tui.py --config pasagent.hub.json
python -X utf8 src\hub_tui.py --config pasagent.hub.json --command "tasks"
python -X utf8 src\hub_server.py --config pasagent.hub.json --check
python -X utf8 src\hub_server.py --config pasagent.hub.json --no-auth
python -X utf8 src\hub_server.py --config pasagent.hub.json --host 127.0.0.1 --port 19200
python -X utf8 src\pasagent_hub.py --config pasagent.hub.json --metrics
python -X utf8 src\pasagent_hub.py --config pasagent.hub.json --compat-matrix
python -X utf8 src\pasagent_hub.py --config pasagent.hub.json --trace-task task_20261223_120000_ab12cd34
python -X utf8 src\pasagent_hub.py --config pasagent.hub.json --replay-task task_20261223_120000_ab12cd34
python -X utf8 src\pasagent_hub.py --config pasagent.hub.json --benchmark
python -X utf8 src\pasagent_hub.py --config pasagent.hub.json --benchmark benchmarks\hub_smoke.json --benchmark-output .pasagent\reports\smoke.json --benchmark-baseline .pasagent\reports\smoke.json
python -X utf8 src\pasagent_hub.py --config pasagent.hub.json --mcp-server
python -X utf8 src\hub_mcp_server.py --config pasagent.hub.json
python -X utf8 src\relay_server.py --providers local --hub-config pasagent.hub.json --check
python -X utf8 src\relay_server.py --providers local,deepseek --hub-config pasagent.hub.json --fallback deepseek/deepseek-chat --max-retries 2 --rate-limit-rpm 60 --check
```

交互模式中输入 `/health` 查看连接器健康状态，输入 `/reload` 重新读取配置文件、重建连接器与工具注册表并关闭旧连接；输入 `/checkpoints` 查看写入检查点，输入 `/rollback CHECKPOINT_ID` 回滚到指定检查点的文件状态。第四阶段交互命令：`/tasks`、`/task TASK_ID`、`/cancel TASK_ID`、`/resume TASK_ID`、`/workflows`、`/workflow NAME [输入]`、`/triggers` 与 `/run-due`。

第四阶段编排配置说明：

- `orchestration.enabled` 默认为 `true`。禁用后不创建编排器、不注册编排工具，`--workflows` 等命令返回未启用。
- `orchestration.subagents.<name>` 可配置 `description`、`profile`、`system_prompt`、`model`、`max_steps`、`max_tool_calls`、`max_tool_result_chars`、`parallel_tool_calls`、`max_parallel_tool_calls`、`temperature`、`max_tokens`、`enable_tools`、`json_output`、`response_format` 与 `tools`。每个任务获得全新会话与轨迹，避免并发会话串线；`tools` 是白名单子集，引用未知工具会被拒绝；子智能体共享 Hub 的模型网关凭据与策略。
- `orchestration.workflows.<name>.nodes` 支持 `agent` 与 `tool` 节点，`depends_on` 定义 DAG 依赖，拓扑就绪节点按 `max_parallel_nodes` 并行执行；模板变量支持 `{{input}}`、`{{nodes.<id>.answer}}`、`{{nodes.<id>.result}}` 及 `output` 模板。工作流或任务失败/取消后可用恢复接口继续，已成功节点不会重复执行。
- `orchestration.triggers` 支持 `interval`（`every_seconds`，首次检查即触发，之后按间隔，上一次任务仍运行时跳过避免重叠）、`once`（`run_at` ISO 时间）与 `event`（`event` 名称，负载可经 `{{payload}}`、`{{event}}` 模板引用）。触发器默认 `enabled: false`，必须显式启用；`auto_start_triggers` 默认 `false`，需常驻自动调度时可用 `--watch-triggers` 或将 `auto_start_triggers` 设为 `true`。
- 任务记录保存在 `orchestration.tasks_dir`（默认 `.pasagent/tasks`），审计事件追加到 `orchestration.audit_file`（默认 `.pasagent/orchestration.jsonl`），触发器状态写入 `orchestration.trigger_state_file`（默认 `.pasagent/triggers.json`）。
- 并行工具调用默认关闭，可在 `agent.parallel_tool_calls` 与 `agent.max_parallel_tool_calls` 开启；只对同一波中参数解析成功且风险等级为 `read` 的工具并行执行，写/执行工具仍顺序经过权限策略与检查点。取消是协作式的：智能体在步骤间和工具执行前检查取消信号，已经阻塞在模型或外部工具调用中的请求在返回后才结束。

第五阶段部署与界面配置说明：

- `deployment.host` 默认为 `127.0.0.1`，`deployment.port` 默认为 `19200`。非回环地址部署必须启用 `deployment.auth`，`--no-auth` 只允许绑定回环地址用于本机调试。
- `deployment.auth.enabled` 默认为 `true`。`tokens` 的每项包含 `token`（必填，支持 `env:`/`file:`）、`user`、`role`（`admin` / `operator` / `viewer`）、`tenant`（默认 `default`）和 `enabled`（默认 `true`）。能力清单只输出令牌数量与角色，不输出令牌明文或引用原文。
- `deployment.tenants` 把租户名映射到独立 Hub 配置路径，默认始终包含 `default` 指向当前配置文件。每个租户拥有独立 `HubRuntime`、工具注册表、任务目录与审计文件；令牌引用未知租户会在配置加载时拒绝。
- `viewer` 可查询健康、清单、工具、工作流、子智能体、任务、触发器与检查点；`operator` 可创建与取消/恢复任务、对话、运行工作流、触发事件与投递事件；检查点回滚与配置热重载仅允许 `admin`。
- Web 控制台使用 `Authorization: Bearer` 或 `X-Hub-Token`；页面通过 `sessionStorage` 在当前标签页保存令牌，所有 `/api/*` 响应附带 `Cache-Control: no-store`，控制台响应带 CSP、`X-Frame-Options: DENY` 与 `X-Content-Type-Options: nosniff`。
- `hub_tui.py` 直接使用 `HubRuntime`，适合 SSH 或无浏览器环境；`hub_server.py` 与 Web 控制台适合本机浏览器和受控局域网访问。两者复用同一套编排、触发器、检查点与权限策略。
- 桌面外壳尚未在本阶段交付。未来若引入 Delphi 或 Lazarus 界面，必须采用官方 UI 设计器生成 `.dfm/.fmx/.lfm` 窗体文件并与 `.pas` 源码成对提交，禁止纯代码创建全部控件拼布局。

第六阶段评测与运营配置说明：

- `evaluation.enabled` 默认 `true`，启用后 `TaskStore` 在写入审计事件时同步镜像结构化追踪记录到 `evaluation.trace_file`（默认 `.pasagent/traces.jsonl`，含 `schema_version`、`trace_id`、`task_id`、`event`、`ts`、`attributes` 与 `source`）。结构遵循扁平 span 语义，便于未来接入外部 OpenTelemetry 导出器。
- `evaluation.report_dir` 默认 `.pasagent/reports`，跑基准时写入带时间戳的 `benchmark_<suite>_<时间>.json` 并更新 `latest_benchmark.json`；可用 `--benchmark-output` 指定路径。
- `evaluation.benchmark_file` 默认 `benchmarks/hub_smoke.json`；套件用例的 `kind` 支持 `agent`（`agent`、`prompt`）、`workflow`（`workflow`、`input`、`variables`）与 `tool`（`tool`、`arguments`）。`expect` 支持 `status`、`contains`、`not_contains`、`equals`、`regex`、`ignore_case`、`max_duration_ms`、`max_steps`、`tool_calls_contains` 与 `error_contains`。仓内冒烟套件只使用离线内置工具，便于无模型环境做基础门禁；接入真实模型后应补充 agent 与 workflow 用例。
- `evaluation.pricing` 按 `provider/model`、`model`、`provider` 或 `default` 匹配每千令牌单价（`prompt_per_1k`、`completion_per_1k`，也接受 `input_per_1k`、`output_per_1k` 别名），用于估算任务成本；未配置或单价为 0 时成本记 0。`usage` 取自模型响应的 `usage` 事件；流式多步调用按次累计，工作流按智能体节点汇总 `model_breakdown`。
- `evaluation.gate` 默认 `min_success_rate: 1.0`、`max_failures: 0`、`max_avg_duration_ms: 0` 与 `max_cost_usd: 0`（0 表示不限制该阈值）、`no_regressions: true`。`--benchmark` 默认以门禁结果决定退出码（通过返回 0，未通过返回 1）；`--benchmark-baseline` 对比历史报告，任一先前通过用例缺失或不再通过即视为回归；`--no-gate` 仅生成报告并返回 0，适合排查阶段。
- `--metrics` 聚合任务总数、成功/失败/取消数、成功率、平均与 P95 耗时、prompt/completion/total 令牌与成本，并按智能体、工作流、任务类型、模型与日期分组，列出最近失败任务。`--replay-task` 结合任务记录、审计事件、结构化追踪与工作流节点时间线重建轨迹，并校验终止事件状态、节点终态、起止时间及追踪事件数量一致性；发现不一致时返回非零退出码。
- `--compat-matrix` 把能力清单的连接器契约与实时健康状态合成兼容矩阵，输出各连接器的类型、语言、传输、风险、能力、已注册工具、错误与 `ToolSpec`/`ConnectorDescriptor` 约束，以及 `mcp_stdio`、`mcp_http`、`lingofuse_bridge` 等特性支持情况；任一启用连接器不健康时矩阵标记为 `degraded` 并返回非零退出码。HTTP API 以 `viewer` 角色提供只读 `/api/metrics`、`/api/compat-matrix`、`/api/tasks/<id>/replay` 与 `/api/traces/<id>`；TUI 提供 `metrics`、`compat`、`trace <id>` 与 `replay <id>`。

第七阶段 MCP 服务端配置与接入说明：

- 服务端是中枢现有 `HubRuntime.registry` 的 MCP 投影，不是第二套工具系统。工具枚举按名称排序，输出 `name`、`description`、`inputSchema` 和只读/破坏性提示（`annotations.readOnlyHint`、`annotations.destructiveHint`）；内置工具、LingoFuse 语言桥工具、外部 MCP 工具与编排工具只要已注册就自动出现。
- `tools/call` 必须传 `name` 与 JSON 对象 `arguments`，服务端调用 `runtime.registry.call(name, arguments, policy=runtime.policy)`；风险分级、只读模式、命令白名单、工作区外写入确认、细粒度审批、JSONL 审计与写入检查点全部沿用，不因入口变为 MCP 而绕过。工具失败以 `isError: true` 的 MCP 工具结果返回，未知工具也作为工具错误返回，便于模型自我修正；协议级错误才返回 JSON-RPC `error`（`-32700` 解析错误、`-32600` 请求非法、`-32601` 方法不存在、`-32602` 参数非法）。
- stdio 传输：`python -X utf8 src\pasagent_hub.py --config pasagent.hub.json --mcp-server`，或独立入口 `python -X utf8 src\hub_mcp_server.py --config pasagent.hub.json`。stdout 只写按行 JSON-RPC 响应，通知消息不输出，日志与错误写 stderr，适合 LM Studio、Claude Desktop 等仅支持 stdio 的 MCP 客户端。
- MCP 客户端配置示例（路径按本机实际位置替换）：

```json
{
  "mcpServers": {
    "pasagent-hub": {
      "command": "python",
      "args": [
        "-X", "utf8",
        "src/pasagent_hub.py",
        "--config", "pasagent.hub.json",
        "--mcp-server"
      ]
    }
  }
}
```

- HTTP 传输：先启动 `python -X utf8 src\hub_server.py --config pasagent.hub.json --host 127.0.0.1 --port 19200`，MCP 客户端把 Streamable HTTP 端点设为 `http://127.0.0.1:19200/mcp` 并在请求头带 `Authorization: Bearer <token>`（或 `X-Hub-Token`）。启用鉴权时 `initialize`、`tools/list` 等只读请求允许 `viewer`，`tools/call` 需要 `operator` 及以上；`notifications/*` 返回 HTTP 202 空体，非 POST 返回 405；`--no-auth` 仅可用于回环地址本机调试。HTTP 与 stdio 共用 `HubMCPHandler`。
- 协议版本：客户端传入 `2025-06-18`、`2025-03-26` 或 `2024-11-05` 时原样协商，传入未知版本时回落到 `2025-06-18`。第九阶段起 `resources/list` 与 `prompts/list` 返回中枢资源与内置提示模板；`initialize` 的 `capabilities` 声明 `tools`、`resources` 与 `prompts`。HTTP 模式仍为无状态单请求处理，不签发 `Mcp-Session-Id`，也不需要粘性会话。
- 能力清单的 `mcp_server` 段声明 `enabled`、`transports`（`stdio`、`http`）、`http_path`（`/mcp`）、`protocol_version`、`supported_protocol_versions`、`http_auth_enabled`、`policy_enforced`、`tool_source`、`resources`、`resource_templates` 与 `prompts`；`interfaces` 包含 `mcp-server` 与 `sse-events`。
- 第九阶段资源：`hub://manifest`、`hub://health`、`hub://tools`、`hub://workflows`、`hub://subagents`、`hub://sessions`、`hub://tasks`；参数化模板 `hub://sessions/{session_id}`、`hub://tasks/{task_id}`、`hub://tasks/{task_id}/events`、`hub://traces/{task_id}`。`resources/read` 返回 `application/json` 文本内容，未知资源返回 JSON-RPC `-32002`。
- 第九阶段提示模板：`hub_subagent_task`（`prompt` 必填，`agent` 可选）、`hub_workflow_run`（`workflow` 必填，`input` 可选）、`hub_tool_use`（`tool` 必填，`arguments_json` 可选）；`prompts/get` 校验参数与目标智能体/工作流/工具是否存在，错误返回 `-32602`。

第八阶段多轮会话配置与接口说明：

- 会话文件默认落在 `.pasagent/sessions/<session_id>.json`，可通过 `orchestration.sessions_dir` 覆盖；每个会话保存标题、智能体、轮次、模型、配置档案、元数据与消息历史，图片在落盘时替换为占位文本。
- 会话任务通过 `Orchestrator.submit_chat(session_id, message, agent=..., wait=...)` 执行，任务类型为 `chat`，沿用任务存储、审计、评测追踪与 `--resume-task` 恢复能力；同一会话并发请求按会话锁串行，失败轮次不写入历史。
- HTTP 接口：`GET /api/sessions` 列出会话摘要；`POST /api/sessions` 创建会话（需要 `operator`）；`GET /api/sessions/<id>` 读取详情；`PATCH /api/sessions/<id>` 重命名；`DELETE /api/sessions/<id>` 删除；`POST /api/sessions/<id>/clear` 清空历史；`POST /api/sessions/<id>/messages` 发送消息；`POST /api/chat` 可携带 `session_id` 复用会话。读取接口允许 `viewer`，创建、发送与修改需要 `operator`。
- 能力清单的 `chat_sessions` 段声明 `enabled`、`persistent`、`api_prefix`（`/api/sessions`）、`storage`（`json`）、`streaming`（`sse`）与 `events_path`（`/api/tasks/{task_id}/events`）；`health` 输出当前会话数量与目录。

第九阶段实时流式配置与接口说明：

- `TaskEventBus` 位于 `Orchestrator.events`，每个任务最多保留 2000 条事件、最多缓存 128 个任务；事件序号 `seq` 从 1 递增，旧事件超出上限时自动裁剪，任务结束后标记为关闭；任务恢复时新事件会重新打开该任务的流。
- `GET /api/tasks/<task_id>/events` 返回 `text/event-stream`，需要 `viewer` 及以上角色；查询参数 `after=<seq>` 可跳过已见事件做断点重放。事件序列通常为 `open`、`task_started`、`stage`、`content`（可多次）、`tool_call`/`tool_result`、`turn_end`、`task_finished`、`stream_end`；15 秒无新事件时发送 `: keep-alive` 注释行。
- 事件字段：`content` 带 `text`，`stage` 带 `step`/`max_steps`/`provider`/`model`，`tool_call` 带 `name`/`arguments`，`tool_result` 带 `name`/`ok`/`preview`，`task_finished` 带 `status`/`steps`/`error`/`answer`，聊天事件另带 `session_id`。事件仅用于实时展示，权威状态仍以任务记录与会话文件为准。
- Web 控制台对话页在勾选“实时等待回答”时以 `wait: false` 提交会话消息，再通过 fetch 携带 Bearer 令牌读取 SSE；增量拼接 `content` 文本并显示阶段与工具进度，完成后刷新会话历史；取消勾选则只提交后台任务并提示任务 ID。

权限模式说明：

- `readonly`：只允许只读工具，写入和执行一律拒绝。
- `standard`：允许已注册工具，但硬性拦截高危命令与白名单外命令；带 `requires_approval` 的工具默认拒绝，除非配置了审批回调或显式 `allow` 规则。
- `ask`：除只读工具外全部进入审批回调，无回调时拒绝。
- `trusted`：完全信任，仅建议在隔离环境和明确受控任务中使用；高危命令、命令白名单与工作区外写入二次确认仍然生效。

第三阶段安全配置说明：

- `security.allow_outside_workspace` 默认为 `false`。设为 `true` 后，每次工作区外写入仍必须通过审批回调二次确认；没有回调时拒绝。`write_text_file` 只有在 Runtime 同时启用该开关时才会放开路径边界。
- `security.command_mode` 在 Hub 配置中默认为 `allowlist`，`command_allowlist` 为空时拒绝所有 Shell 命令；`denylist` 仅保留高危模式拦截，适合兼容旧配置。白名单模式下会拒绝管道、重定向、命令串联等 Shell 元字符。
- `security.execution.isolation` 默认为 `true`，子进程使用净化环境变量、无 Shell 的显式 argv 启动、工作区工作目录和超时限制；这是进程级隔离，不是容器或虚拟化沙箱。`security.execution.env` 中的值支持 `env:`/`file:` 密钥引用，并在净化后显式注入子进程。
- `security.checkpoints` 默认开启。`write_text_file` 调用前保存目标文件快照，成功后记录 `checkpoint_id`，失败自动恢复；可用 `--checkpoints` 查看，用 `--rollback` 回滚。检查点只覆盖内置文本文件写入，不覆盖 MCP、LingoFuse 或 Shell/Python 对文件系统的任意副作用。
- `agent.api_key`、MCP HTTP `headers` 与 stdio `env` 支持 `env:NAME` 或 `file:path` 引用；能力清单只展示 `api_key_ref` 引用标签，不输出解析后的密钥明文。
- `security.approval_rules` 按顺序匹配 `tool`、`risk`、`path_prefix`、`path_glob`、`command_prefix`、`command_glob`，动作可选 `allow`、`ask`、`deny`。硬性高危命令拦截、命令白名单与工作区外写入二次确认不能被 `allow` 规则绕过。

## 七、后续扩展验收标准

新增一种编程语言连接器时，应同时满足：

- 能力清单能列出该连接器的 `language`、`transport`、`risk` 和已启用状态。
- 工具调用经过同一套权限策略与审计，不得绕过 `ToolRegistry`。
- 只读模式能阻断该连接器的写工具和执行工具。
- 连接器启动失败不会拖垮中枢，其他连接器和内置工具仍可用。
- 有对应的单元测试和至少一条真实或模拟调用证据。

新增模型提供商时，应满足：

- 在 `providers.py` 中声明能力与预设，不修改 Agent 主循环。
- 结构化输出、多模态拦截和工具调用走统一适配层。
- 中转站与本地智能体使用同一套 Provider 预设。
- 经由中转站调用时，自动获得超时重试、fallback、限流与令牌统计能力，无需在 provider 适配中重复实现。

新增界面时，应满足：

- 只调用中枢运行时、能力清单和会话接口，不直接拼接模型请求。
- Delphi 与 Lazarus 界面必须使用官方设计器，提交窗体设计文件与源码，不得在代码里直接创建全部控件拼布局。
- 界面不得暴露密钥、审计以外的私有路径或内部标识。

## 八、当前边界与下一步

当前不包含跨机分布式任务队列、容器级沙箱、自动摘要模型和桌面外壳；隔离执行目前是进程级净化与无 Shell 启动。编排任务、工作流和触发器状态均为本地文件存储，后台任务运行在当前 Python 进程的守护线程中，进程退出后运行中的任务不会自动续跑，需要恢复时可在新进程用 `--resume-task` 恢复失败或取消记录。子智能体共享 Hub 的模型网关端点与凭据，只能覆盖模型名与参数，不能为单个子智能体切换不同 provider 凭据。触发器调度器需通过 `--watch-triggers` 或 `auto_start_triggers` 显式启动，事件触发通过 `--emit-event` 或智能体工具 `emit_hub_event` 投递；MCP、LingoFuse 与 Shell/Python 的任意文件副作用不在检查点覆盖范围内。多租户通过独立配置文件和独立运行时目录隔离，不是数据库级行列权限系统；Web 控制台与 HTTP API 面向本机或受控内网，直接暴露公网时应在前方放置 TLS 反向代理。评测基准、成本与门禁为本地 JSON 报告与文件存储，不内置外部时序数据库或计费对账系统；结构化追踪采用可导出的 JSONL span 语义，后续可在不改任务存储契约的前提下增加外部观测导出。MCP 服务端当前覆盖 tools、resources（含资源模板）与 prompts 能力及 stdio/HTTP 两种传输，暂不提供 sampling、elicitation、资源订阅推送或 WebSocket 传输；HTTP 模式为无状态单请求处理，不签发会话 ID。SSE 事件总线为进程内内存缓冲，不跨进程共享，服务重启后无法重放历史流；多轮会话仍为单机 JSON 文件存储，未提供跨进程写锁或数据库会话索引。这些都在后续阶段按契约扩展，不在主循环里堆条件分支。

第九阶段已完成实时流式与 MCP 资源/提示能力：chat/agent 任务执行时通过 `TaskEventBus` 发布增量内容、阶段与工具事件，`GET /api/tasks/<id>/events` 以 SSE 提供实时订阅与 `after=<seq>` 重放，Web 控制台可边生成边展示；MCP 服务端补齐 resources、resources/templates 与 prompts，外部智能体可以直接读取中枢状态并获取任务/工作流/工具提示模板。后续扩展仍遵守 `ConnectorDescriptor`、`CapabilityManifest`、`ToolSpec` 与 `HubConfig` 契约：新增语言连接器、模型提供商或界面（包括未来按“官方 UI 设计器 + 成对设计文件与源码”红线单独交付的 Delphi/Lazarus 桌面外壳）都不应修改智能体主循环。