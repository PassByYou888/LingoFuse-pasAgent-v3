# pasAgent v3

> **开发理念：以人类为中心，借助 AI 的力量。** 老张的所有项目都坚持这一原则：离开 AI 之后，人类仍然可以胜任并接手现有的开发。例如，你现在使用一个仓库的代码继续开发，可以完全脱离 AI，依靠源码、文档和常规工程流程独立完成；AI 只是加速开发的力量，不是接手项目的门槛。

**工业级 Pascal 智能体技术体系 —— 让 AI 学会用你的 Pascal 代码**

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

---

> ## 📦 获取 v3
>
> 👉 **[下载预编译包（Pre-built Package）](https://github.com/PassByYou888/LingoFuse-pasAgent-v3/releases/tag/pre_build)**
>
> 解压后按 **[Pascal_Integration_Guide.md](Pascal_Integration_Guide.md)** 操作。

---

## 🆕 为什么会有 v3 新仓库？

v3 与 v2 的根本区别在于 **多模态（Multimodal）架构**。

> **多模态是一个衍生型机制**——它不是单个程序的升级，而是需要**周边程序协同支持**才能完整运转的架构级变革。

具体来说，引入多模态后：

- **`llm_service`** 需要同时驱动多个模型（文本模型 + 视觉模型），并把不同模态的输入路由到对应模型
- **`llm_proxy` / `llm_proxy_tool`** 需要支持多模态请求的转发、多模态能力矩阵的声明
- **`llm_client`** 需要支持多模态内容构建（文本 + 图片附件的组合）
- **客户端**需要理解“同一服务端、不同模态能力”的语义

这些改动**跨越多个独立组件**，彼此耦合紧密。为了避免 v2 主仓库的稳定性被破坏，**v3 独立开仓**，让多模态机制可以自由演进，同时不影响 v2 用户的既有部署。

> **v3 与 v2 的关系**：v3 是 v2 的**平行分支**，不是替代。v2 仍然可用、仍然维护；v3 面向**需要多模态协作**的场景。

---

## 🎯 一句话定位

> **让你用 Pascal 写的函数，被 AI 像内置功能一样直接调用。**

不需要懂 MCP 协议，不需要写 JSON Schema，不需要搭 HTTP 服务。

## 📌 v3 当前状态

**当前版本：`0.11.0` · 八阶段路线图全部完成 + 第九阶段实时流式与 MCP 资源/提示 · 108/108 单元测试通过**

pasAgent v3 已从单点协议桥接工具演进为 Python 驱动的应用中枢：统一接入本地模型、DeepSeek、OpenAI 与自定义端点，覆盖智能体循环、多模态输入、结构化输出、持久化多轮会话、实时 SSE 流式输出、任务编排、多端交互、MCP 服务端与评测运营。

| 能力域 | 当前能力 | 状态 |
| --- | --- | --- |
| 本地智能体 | 多步工具、多模态图片、结构化输出、会话持久化 | 已完成 |
| 模型中转站 | OpenAI 兼容，多 provider 路由与工具透传 | 已完成 |
| 应用中枢 | 配置、权限审计、检查点、记忆、计划与语言连接器 | 已完成 |
| 任务编排 | 子智能体、工作流 DAG、后台任务、取消恢复与触发器 | 已完成 |
| 多端交互 | CLI、HTTP API、Web 控制台与 TUI | 已完成 |
| 多轮会话 | 持久化会话、上下文延续、会话 CRUD 与 Web 会话管理 | 已完成 |
| 实时流式 | 事件总线、SSE 增量输出、断点重放与 Web 渲染 | 已完成 |
| MCP 服务端 | stdio/HTTP 暴露 tools、resources、prompts | 已完成 |
| 部署与安全 | Bearer 鉴权、角色权限与按令牌隔离租户 | 已完成 |
| 评测与运营 | 结构化追踪、轨迹回放、基准门禁、指标与兼容矩阵 | 已完成 |

当前边界：MCP 服务端已支持 tools、resources、resources/templates 与 prompts，但暂不提供 sampling、elicitation、资源订阅推送或 WebSocket 传输；SSE 事件总线为进程内内存缓冲，服务重启后不能重放历史流；多轮会话仍为单机 JSON 存储，未提供跨进程写锁或数据库会话索引；Delphi/Lazarus 桌面外壳、跨机分布式任务队列与容器级沙箱尚未纳入；离线冒烟基准覆盖工具链路，真实模型用例可继续补充。

---

## 🆚 为什么选 pasAgent v3？—— 与 Pascal 生态其他方案的对比

Pascal 生态中已有多个 AI 智能体方案，它们在定位和适用场景上各有侧重。pasAgent v3 的独特价值在于：**它是唯一一个既能自动生成工具、又能服务端代管工具执行、还能跨语言通信、且原生支持多模态协作的完整闭环方案**。

### 方案能力矩阵

| 能力 | pasAgent v3 | PasClaw | MCP server Delphi | MakerAI Suite | Tina4 Pascal MCP | Daofy |
| --- | --- | --- | --- | --- | --- | --- |
| 从声明自动生成工具 | ✅ | ❌ | ❌ | ❌ | ❌ | ❌ |
| 无限语言 MCP-API 生成 | ✅（v3 新增） | ❌ | ❌ | ❌ | ❌ | ❌ |
| 服务端代管工具执行 | ✅ | ❌ | ❌ | ✅ | ❌ | ❌ |
| 客户端零改动 | ✅ | ❌ | ❌ | ❌ | ❌ | ❌ |
| 跨语言通信层 | ✅ | ❌ | ❌ | ❌ | ❌ | ❌ |
| 多轮工具循环 | ✅ | ✅ | ✅ | ✅ | ❌ | ❌ |
| 会话持久化 | ✅ | ✅ | ❌ | ✅ | ❌ | ❌ |
| 多模态 | ✅（v3 新增） | ❌ | ❌ | ❌ | ❌ | ❌ |
| 250+ 后端兼容 | ✅ | ❌ | 有限 | ✅ | ❌ | ❌ |
| 预编译包 | ✅ | ❌ | ❌ | ❌ | ✅ | ✅ |
| 许可证 | MIT | 开源 | Apache 2.0 | 开源 | 开源 | 开源 |

### 一句话对比

**pasAgent v3**：一句话：给你的**存量 Pascal 系统**装配 AI 神经中枢，**支持多模态协作**，客户端零改动。

**PasClaw**：一句话：构建一个**全新的 Pascal 智能体**，从零开始。

**MCP server Delphi**：一句话：给 Delphi 项目提供**全栈 MCP 工具包**。

**MakerAI Suite**：一句话：Delphi 的**企业级 AI 应用开发生态**。

**Tina4 Pascal MCP**：一句话：让 AI **编译、运行、测试** Pascal 程序。

**Daofy**：一句话：让 AI **编译 Delphi 项目并查询知识库**。

### v3 的两大独特优势

```mermaid
flowchart TB
    V3["🎯 pasAgent v3<br/>两大独特优势"]

    V3 --> A1["🌐 多模态协作<br/>文字问答 + 图片问答"]
    V3 --> A2["⭐ 无限语言 MCP-API 生成<br/>一份声明 → 几十种目标语言"]

    A1 --> D1["同一服务端<br/>同一会话<br/>多种模态"]
    A2 --> D2["零样板代码<br/>零 IDL<br/>覆盖整个语言生态"]

    style V3 fill:#0D2F52,stroke:#000000,stroke-width:5px,color:#FFFFFF
    style A1 fill:#1E8449,stroke:#0E4D2A,stroke-width:4px,color:#FFFFFF
    style A2 fill:#922B21,stroke:#5A1A14,stroke-width:4px,color:#FFFFFF
    style D1 fill:#D5F5E3,stroke:#1E8449,stroke-width:3px,color:#0E4D2A
    style D2 fill:#FADBD8,stroke:#922B21,stroke-width:3px,color:#5A1A14
```

#### 优势 1：🌐 多模态协作 —— 文字问答 + 图片问答

**其他方案**：纯文本接口，无法理解图片。

**pasAgent v3**：
- **同一服务端、同一会话**：文字问答和图片问答可以混合进行
- **多模态内容构建**：客户端请求可携带文字 + 图片的**混合内容**
- **能力按模态声明**：客户端可查询服务端支持哪些模态
- **多模型底座**：文本模型 + 视觉模型协作完成多模态理解

```jsonc
// generate 请求中的多模态内容（示意）
{
  "session_id": "...",
  "content": "分析这张图",
  "attachments": [
    { "kind": "image", "name": "chart.png",
      "mime": "image/png", "data_b64": "..." }
  ]
}
```

#### 优势 2：⭐ 无限语言 MCP-API 生成 —— 一份声明，几十种目标语言

**其他方案**：需要手写回调、JSON 读写、工具注册，或只支持单一语言。

**pasAgent v3**：
- **一份声明，几十种输出**：Pascal / C 声明 → **任意目标语言**的 MCP-API 工具提供者
- **覆盖整个语言生态**：Pascal、Python、C、C++、Rust、Go、Java、C#、TypeScript、JavaScript、Ruby、PHP、Kotlin、Swift、Lua、Dart…… 语言越接越多
- **零样板代码**：`cdecl` 回调、JSON 序列化、工具注册全部自动生成
- **5 层透明模型**：每层 JSON 可看、可改、可回退
- **确定性**：主链路不依赖 LLM，可复现、可审计

### 结论

> 如果你需要**将 AI 能力快速、低成本、低侵入地注入到现有 Pascal 生产系统**，并且需要**多模态理解**或**无限语言 MCP-API 生成**能力，**pasAgent v3 是目前最具工程化价值的选择**。

---

## 🧩 四大核心应用组件 + 一个辅助工具

pasAgent v3 采用 **“四大核心应用组件 + 一个辅助工具”** 的架构叙事：

### 🌟 第一梯队：应用层组件（4 个）

**1**：组件：**[`mcp_api_tool`](src/mcp_api_tool.py)**；**MCP 协议网关**（路径 A）；适用场景：客户端**原生支持 MCP**（LM Studio / Claude Desktop / Continue.dev）。

**2**：组件：**[`llm_proxy_tool`](src/llm_proxy_tool.py)**（LTB）；**LLM 工具桥**（路径 B）；适用场景：客户端**不支持 MCP**，服务端**代管工具执行**，客户端零改动。

**3**：组件：**[`llm_proxy`](src/llm_proxy.py)**；**纯文本转发代理**；适用场景：只需对话，**不需要工具**。

**4**：组件：**[`llm_client_v3`](src/llm_client_v3.pas)**；**Pascal 客户端 SDK**（含 GUI 演示 `llm_tool_v3.exe`）；适用场景：自研 Pascal 客户端，直接控制协议。

### 🛠️ 第二梯队：辅助验证工具（1 个）

**5**：组件：**[`llm_service`](src/llm_service.py)**；**本地推理服务**；适用场景：断网环境 / 验证模型 / **封装成自己的 LLM 小工具**。

> 💡 `llm_service` 虽然排在第 5 位，但它有一个独特价值：**可以脱离整套 pasAgent 生态，单独作为一个“本地 LLM 小工具”嵌入到你自己的 Pascal 项目里使用**。详见“目的 5”。

### 🎨 开发工具（跨组件的关键基础设施）

**[MCP-API 生成器](https://github.com/PassByYou888/LingoFuse-Tools)**：**无限语言代码生成器**；⭐ **一份声明，生成几十种目标语言的 API 接口**（独立仓库，详见 LingoFuse-Tools）。

**[`pascal_agent_service`](src/pascal_agent_service.lpr)**：信标（工具注册中心）；所有工具/网关的公共基础设施。

**[`pascal_agent_api`](src/pascal_agent_api.lpr)**：工具提供者示例；你的项目原型。

**[`mcp_api_proxy`](src/mcp_api_proxy.py)**：MCP stdio 调试代理；排查 MCP 握手。

**[`bridge`](src/lingofuse/bridge.py)**：HTTP 桥接网关；让浏览器 / Node / PHP 访问。

**[`llm_test`](src/llm_test.py)**：命令行 REPL 测试客户端；调试 LLM 服务。

**[`asr_polish`](src/asr_polish.py)**：中文听写润色客户端；把 ASR 识别文本经 LingoFuse 交给 LLM 服务整理成书面文本（zASR-zh-context 第四阶段默认连接器）。

**[`llm_tool_v3`](src/llm_tool_v3.lpr)**：**Pascal GUI 演示客户端**；演示 `llm_client_v3.pas` 完整用法：多会话 / 流式输出 / 多模态。

**[`HealthCheck`](src/CreateHealthCheck/HealthCheck.lpr)**：环境健康检查；首次部署验证。

---

## ⭐ MCP-API 生成器：无限语言，一份声明

> **这是 pasAgent v3 最容易被低估、却最重要的一件工具。**
>
> ⚠️ **MCP-API 代码生成工具已独立到专用仓库，请一律访问：**
>
> ### 👉 [https://github.com/PassByYou888/LingoFuse-Tools](https://github.com/PassByYou888/LingoFuse-Tools)
>
> 包括生成器、声明规范、使用手册、生成器源码与预编译包等，**一律以该仓库为准**。

### 一份声明，几十种目标语言

MCP-API 生成器接受 **Pascal 声明** 或 **C 头文件原型**，自动生成 **几十种目标语言** 的 API 接口。

**这不再是“双语言”时代的定位** —— 早期版本只支持 Pascal + Python 双输出；**当前版本已成熟**，能覆盖主流语言生态：

```mermaid
flowchart LR
    A["📄 一份 Pascal / C 声明"] --> B["💎 MCP-API 生成器"]
    B --> C1["🅿️ Pascal"]
    B --> C2["🐍 Python"]
    B --> C3["🦀 Rust"]
    B --> C4["🐹 Go"]
    B --> C5["☕ Java"]
    B --> C6["🔷 C#"]
    B --> C7["📘 TypeScript"]
    B --> C8["… 几十种目标语言"]

    style A fill:#4A90E2,stroke:#1E3A8A,stroke-width:4px,color:#FFFFFF
    style B fill:#9B59B6,stroke:#6C3483,stroke-width:5px,color:#FFFFFF
    style C1 fill:#F39C12,stroke:#B7791F,stroke-width:4px,color:#FFFFFF
    style C2 fill:#27AE60,stroke:#145A32,stroke-width:4px,color:#FFFFFF
    style C3 fill:#C0392B,stroke:#641E16,stroke-width:4px,color:#FFFFFF
    style C4 fill:#1ABC9C,stroke:#0E6655,stroke-width:4px,color:#FFFFFF
    style C5 fill:#8E44AD,stroke:#5B2C6F,stroke-width:4px,color:#FFFFFF
    style C6 fill:#2E86C1,stroke:#1A5276,stroke-width:4px,color:#FFFFFF
    style C7 fill:#3498DB,stroke:#1F618D,stroke-width:4px,color:#FFFFFF
    style C8 fill:#5D6D7E,stroke:#2C3E50,stroke-width:4px,color:#FFFFFF
```

### 为什么重要？

**零样板代码**：不需要手写 `cdecl` 回调、JSON 读写、工具注册——全部自动生成。

**零 IDL**：直接从 Pascal / C 声明生成，不需要单独写接口定义文件。

**无限语言输出**：同一份声明，**几十种目标语言**的工具提供者同时输出，语义完全一致。

**跨语言互操作**：算法在 Pascal 里、集成在 Go / Rust / Python 里？生成多份，各取所需。

**确定性**：主链路**不依赖 LLM**，可复现、可审计、可版本控制。

**5 层透明模型**：每层 JSON 可看、可改、可回退，出错时能精确定位。

### 获取方式

```
1. 打开 LingoFuse-Tools 仓库（下方链接）
2. 获取生成器（源码 / 预编译包）
3. 粘贴 Pascal / C 声明
4. 选择目标语言
5. 走完 5 层转换
6. 在「Final source」Tab 中复制生成的目标语言源码
```

> 📖 完整说明、声明规范与最新版本：**[https://github.com/PassByYou888/LingoFuse-Tools](https://github.com/PassByYou888/LingoFuse-Tools)**

---

## 🎯 你想干什么？（按目的选择）

### 目的 1：客户端原生支持 MCP（LM Studio / Claude Desktop）

**用 [`mcp_api_tool`](src/mcp_api_tool.py)** —— 把 Pascal 工具翻译成 MCP 协议，暴露给自带 MCP 支持的客户端。

```mermaid
flowchart LR
    A["🤖 LM Studio / Claude Desktop<br/>（自己会调工具）"] -->|"MCP 协议"| B["🌉 mcp_api_tool"]
    B -->|"LF_Call"| C["📡 信标"]
    C --> D["🎯 你的 Pascal 工具"]

    style A fill:#922B21,stroke:#5A1A14,stroke-width:3px,color:#FFFFFF
    style B fill:#1E8449,stroke:#0E4D2A,stroke-width:4px,color:#FFFFFF
    style C fill:#5B2C6F,stroke:#321640,stroke-width:3px,color:#FFFFFF
    style D fill:#B7791F,stroke:#7E5109,stroke-width:3px,color:#FFFFFF
```

**关键特征**：
- AI 客户端**自己决定**调哪个工具
- 工具执行由**客户端发起**
- 你只需要提供工具（信标 + 工具提供者）

**文档** → **[src/LingoFuse_LLM_Ecosystem_User_Guide.md](src/LingoFuse_LLM_Ecosystem_User_Guide.md)**

---

### 目的 2：客户端不支持 MCP，但想用工具（推荐 ⭐）

**用 [`llm_proxy_tool`](src/llm_proxy_tool.py)（LTB）** —— **服务端代管整个工具调用循环**。客户端只发 `generate`，完全不知道工具存在。

```mermaid
flowchart LR
    A["🖥️ 你的程序<br/>（不感知工具）"] -->|"只发 generate"| B["🔴 llm_proxy_tool<br/>LTB"]
    B <-->|"HTTP SSE<br/>携带 tools"| C["🔌 LM Studio / DeepSeek / ..."]
    B -->|"内部多轮循环"| D["📡 信标"]
    D --> E["🎯 你的 Pascal 工具"]
    B -.->|"chunk / think / finish"| A

    style A fill:#1A5490,stroke:#0D2F52,stroke-width:3px,color:#FFFFFF
    style B fill:#922B21,stroke:#5A1A14,stroke-width:4px,color:#FFFFFF
    style C fill:#1E8449,stroke:#0E4D2A,stroke-width:3px,color:#FFFFFF
    style D fill:#5B2C6F,stroke:#321640,stroke-width:3px,color:#FFFFFF
    style E fill:#B7791F,stroke:#7E5109,stroke-width:3px,color:#FFFFFF
```

**关键特征**：
- 客户端**零改动**——只知道 `generate` / `create_session` 等基础 API
- **工具调用、结果回填、多轮循环**全在 LTB 内部
- 后端必须是 **OpenAI 兼容**且支持 `tool_calls` 的 API
- 与 `mcp_api_tool` **可以共存**（不同 `reg_agent` 名）
- **四重上限**保护：轮次 / 总调用数 / 单结果长度 / 总结果长度

**文档** → **[src/LingoFuse_LLM_Proxy_Tool_CLI_Guide.md](src/LingoFuse_LLM_Proxy_Tool_CLI_Guide.md)**
**兼容性** → **[src/LingoFuse_LLM_Proxy_Compatibility_Guide.md](src/LingoFuse_LLM_Proxy_Compatibility_Guide.md)**

---

### 目的 3：只和 AI 对话（不需要工具）

**用 [`llm_proxy`](src/llm_proxy.py)** —— 纯文本转发到 LM Studio / Ollama / 云 API。

```mermaid
flowchart LR
    A["🖥️ 你的程序"] -->|"LingoFuse RPC"| B["🟣 llm_proxy"]
    B -->|"HTTP SSE"| C["🔌 LM Studio / Ollama / DeepSeek / ..."]

    style A fill:#1A5490,stroke:#0D2F52,stroke-width:3px,color:#FFFFFF
    style B fill:#8E44AD,stroke:#5B2C6F,stroke-width:4px,color:#FFFFFF
    style C fill:#1E8449,stroke:#0E4D2A,stroke-width:3px,color:#FFFFFF
```

**关键特征**：
- 无状态转发，`set_system_message` **明确拒绝**
- 支持 **250+ OpenAI 兼容后端**（LM Studio / Ollama / vLLM / DeepSeek / OpenRouter / Groq / 智谱 / Moonshot / …）
- 客户端代码一行不改，切换后端只改 `--backend-url`

**文档** → **[src/LingoFuse_LLM_Proxy_CLI_Guide.md](src/LingoFuse_LLM_Proxy_CLI_Guide.md)**
**兼容性** → **[src/LingoFuse_LLM_Proxy_Compatibility_Guide.md](src/LingoFuse_LLM_Proxy_Compatibility_Guide.md)**

---

### 目的 4：自研 Pascal 客户端 / 开发 SDK

**用 [`llm_client_v3`](src/llm_client_v3.pas)（Pascal 版）** —— Pascal 客户端 SDK，直接与 LingoFuse LLM 服务对话。GUI 演示见 [`llm_tool_v3`](src/llm_tool_v3.lpr)。

```mermaid
flowchart LR
    subgraph CLIENT["🅿️ Pascal 客户端"]
        C1["llm_client_v3.pas<br/>（本仓库 src/ 目录）"]
    end

    subgraph SERVERS["🎯 三种 LLM 服务端（选一）"]
        S1["🟣 llm_proxy"]
        S2["🔴 llm_proxy_tool"]
        S3["🟢 llm_service"]
    end

    C1 -->|"LF Call + Notify"| S1
    C1 -->|"LF Call + Notify"| S2
    C1 -->|"LF Call + Notify"| S3

    style CLIENT fill:#1A5490,stroke:#0D2F52,stroke-width:3px,color:#FFFFFF
    style SERVERS fill:#5B2C6F,stroke:#321640,stroke-width:3px,color:#FFFFFF
```

> **为什么只有 Pascal 版本？**
>
> Python **天生就能接入智能体生态**——LangChain、LlamaIndex、OpenAI SDK、Anthropic SDK 等都是 Python 原生，直接用即可，**不需要绕道 LingoFuse**。
>
> 而 **Pascal 生态缺乏这样的基础设施**，所以 pasAgent 为 Pascal 提供了 `llm_client_v3.pas` 作为标准客户端 SDK。

**关键特征**：
- **同时兼容 Delphi 7+ 和 FPC 3.0+**
- **能力发现**：`get_api_capabilities` 让客户端在运行时知道服务端支持什么
- **流式回调**：`OnChunk` / `OnThink` / `OnFinish` / `OnError` / `OnClosed`
- **会话过滤**：`FActiveSessionId` 防止多会话串台

**文档** → **[Pascal_Integration_Guide.md](Pascal_Integration_Guide.md)**
**SDK 文档** → **[src/llm_client_v3.md](src/llm_client_v3.md)**
**Structured Output 学习指南** → **[src/llm_client_v3_Structured_Output_Learning_Guide.md](src/llm_client_v3_Structured_Output_Learning_Guide.md)**

---

### 目的 5：把本地 LLM 封装成自己的小工具

**用 [`llm_service`](src/llm_service.py)** —— 本地加载 GGUF 模型，**可以脱离 pasAgent 生态单独使用**。

```mermaid
flowchart LR
    A["🖥️ 你的 Pascal / Python 程序"] -->|"LingoFuse RPC"| B["🟢 llm_service"]
    B -->|"加载"| C["📦 本地 GGUF 模型"]

    style A fill:#1A5490,stroke:#0D2F52,stroke-width:3px,color:#FFFFFF
    style B fill:#1E8449,stroke:#0E4D2A,stroke-width:4px,color:#FFFFFF
    style C fill:#B7791F,stroke:#7E5109,stroke-width:3px,color:#FFFFFF
```

**关键特征**：
- **完全离线**——不需要联网、不需要外部 API、不需要 LM Studio
- **可嵌入**——你可以在自己的 Pascal 项目里只加载 `llm_service` + `llm_client_v3`，就得到一个“本地 LLM 小工具”
- **兼容 P2P 通信**——通过 LingoFuse 服务网格，天然支持跨进程、跨机器

**典型用途**：

**离线环境**：内网、无外网访问的工业现场。

**隐私敏感**：数据不能出本地，必须全程离线。

**快速验证**：检验某个 GGUF 模型是否适合你的任务。

**嵌入自研项目**：只引入 `llm_service` + `llm_client_v3`，作为你的“AI 助手”模块。

> 💡 **`llm_service` 是辅助验证工具，不是应用层核心**。生产环境更推荐用 `llm_proxy` / `llm_proxy_tool` 转发到 LM Studio 等成熟后端；但如果你需要**完全离线**或**深度嵌入**，`llm_service` 是最佳选择。

**文档** → **[src/LingoFuse_LLM_Service_CLI_guide.md](src/LingoFuse_LLM_Service_CLI_guide.md)**
**模型部署** → **[src/NVIDIA-Nemotron-3-Nano-Omni-30B-A3B-Reasoning-UD-IQ4_XS.md](src/NVIDIA-Nemotron-3-Nano-Omni-30B-A3B-Reasoning-UD-IQ4_XS.md)**
**听写润色示例（与 zASR-zh-context 联动）** → **[ASR_Polish_Guide.md](ASR_Polish_Guide.md)**

---

## 🗺️ 一图看懂组网

```mermaid
flowchart TB
    subgraph Users["👤 你的目的"]
        U1["客户端支持 MCP"]
        U2["客户端不支持 MCP"]
        U3["纯对话"]
        U4["自研 Pascal 客户端"]
        U5["本地 LLM 小工具"]
    end

    subgraph Entrances["🚪 四大核心应用组件 + 一个辅助工具"]
        E1["🌉 mcp_api_tool<br/>路径 A"]
        E2["🔴 llm_proxy_tool<br/>路径 B"]
        E3["🟣 llm_proxy"]
        E4["📦 llm_client_v3<br/>（Pascal SDK）"]
        E5["🟢 llm_service<br/>（本地推理·辅助工具）"]
    end

    subgraph Beacon["📡 公共基础设施"]
        B["pascal_agent_service<br/>信标 ipc:agent"]
    end

    subgraph Tools["🎯 你的 Pascal 工具"]
        T["pascal_agent_api<br/>或你自己的工具提供者"]
    end

    subgraph Backends["🔌 后端"]
        R1["LM Studio / Ollama / 云 API"]
        R2["📦 本地 GGUF 模型"]
    end

    U1 --> E1
    U2 --> E2
    U3 --> E3
    U4 --> E4
    U5 --> E5

    E1 --> B
    E2 --> B
    E2 -.-> R1
    E3 -.-> R1
    E4 --> E1
    E4 --> E2
    E4 --> E3
    E4 --> E5
    E5 -.-> R2

    B --> T

    style Users fill:#1A5490,stroke:#0D2F52,stroke-width:3px,color:#FFFFFF
    style Entrances fill:#5B2C6F,stroke:#321640,stroke-width:3px,color:#FFFFFF
    style Beacon fill:#1E8449,stroke:#0E4D2A,stroke-width:3px,color:#FFFFFF
    style Tools fill:#B7791F,stroke:#7E5109,stroke-width:3px,color:#FFFFFF
    style Backends fill:#922B21,stroke:#5A1A14,stroke-width:3px,color:#FFFFFF
```

**共存规则**：

- `mcp_api_tool` 与 `llm_proxy_tool` **可以同时运行**（注册到信标的 `reg_agent` 名不同）
- `llm_proxy` / `llm_proxy_tool` / `llm_service` 默认**共用同一端点** `ipc:llm_service`，**同一时刻只能运行一个**
- 要共存必须为每个指定不同的 `--endpoint` + `--app-name`

---

## 🚀 快速上手

### 场景 A：客户端支持 MCP（路径 A）

```powershell
# 终端 1：信标
.\pascal_agent_service.exe

# 终端 2：工具提供者
.\pascal_agent_api.exe

# 终端 3：MCP 网关
.\mcp_api_tool.exe
```

然后配置 LM Studio / Claude Desktop 的 MCP 设置即可。

> **LM Studio 本地连接**：`llm_proxy` / `llm_proxy_tool` 的默认后端已统一为 `http://127.0.0.1:1234/v1`；配置生成器支持 `--install-lmstudio`，会把 `lingofuse-backend` 合并进 `~/.lmstudio/mcp.json`（保留其他 MCP 服务并备份）。完整步骤、各组件连接方式与实测说明见 [`src/LMStudio_Connection_Guide.md`](src/LMStudio_Connection_Guide.md)。
>
> **Python 本地智能体核心**：`src/local_agent.py` + `src/agent_tools.py` 直接使用 Python 驱动本地 OpenAI 兼容后端，并由 `src/providers.py` 统一接入 `local`、`deepseek`、`openai` 与自定义端点；支持多步智能体循环、内置工具、多模态图片输入、结构化输出、多轮会话持久化与 MCP/Pascal 工具桥。使用说明与实测记录见 [`src/Agent_Core_Guide.md`](src/Agent_Core_Guide.md)。
>
> **pasAgent HTTP 中转站**：`src/relay_server.py` 对客户端保持与本地模型服务一致的 OpenAI 兼容协议，上游可同时接本地模型、DeepSeek、OpenAI 与自定义端点，支持结构化输出、多模态图片、客户端 tools 透传、服务端 MCP 工具循环，以及超时重试、多模型 fallback、按 provider 限流与令牌统计（`/v1/stats`）；可通过 `--hub-config` 接入应用中枢的完整连接器、权限策略与能力清单；说明见 [`src/Relay_Server_Guide.md`](src/Relay_Server_Guide.md)。

> **pasAgent 应用中枢**：`src/pasagent_hub.py` + `src/hub_runtime.py` 把模型、工具、权限审计、项目规则、长期记忆、计划清单、LingoFuse 语言桥和通用 MCP 连接器（stdio 与 Streamable HTTP，支持 JSON/SSE 响应）组装为可配置的应用中枢。已具备第三阶段安全与可靠执行能力：工作区外写入默认拒绝与二次确认、Shell 命令白名单、进程级隔离执行、文件写入检查点与回滚（`--checkpoints` / `--rollback`）、`env:`/`file:` 密钥引用与清单脱敏、细粒度 `allow`/`ask`/`deny` 审批规则；第四阶段新增任务编排与多智能体：持久化任务记录与审计（`.pasagent/tasks`、`.pasagent/orchestration.jsonl`）、后台任务与取消/恢复、命名子智能体与工具子集、工作流 DAG（并行就绪节点、模板变量、失败恢复跳过已成功节点）、本地智能体并行只读工具调用，以及 interval/once/event 触发器与可启停调度器（`--workflows`、`--run-workflow`、`--spawn-agent`、`--list-tasks`、`--cancel-task`、`--resume-task`、`--triggers`、`--emit-event`、`--watch-triggers`）；同时提供 `--health` 连接器健康检查与 `/reload` 配置热重载。第五阶段新增多端交互与部署：进程内终端控制台 `src/hub_tui.py`（总览、对话、任务、工作流、触发器、检查点与热重载），仅依赖 Python 标准库的 HTTP API 与 Web 控制台 `src/hub_server.py` 及 `src/console_assets/`，以及 `deployment` 配置段的监听地址、Bearer 令牌鉴权（`viewer` / `operator` / `admin` 角色）和按令牌隔离的租户运行时；`--no-auth` 仅允许回环地址，非回环部署必须启用鉴权。第六阶段新增评测与运营：`src/hub_eval.py` 提供结构化追踪、任务轨迹回放与一致性校验、JSON 基准套件与回归门禁（`--benchmark` / `--benchmark-baseline` / `--no-gate`）、按智能体/工作流/模型/日期聚合的成功率、耗时、令牌与定价成本报表（`--metrics`）、连接器兼容矩阵（`--compat-matrix`）以及 `--trace-task`、`--replay-task` 入口，并新增 HTTP API `/api/metrics`、`/api/compat-matrix`、`/api/tasks/<id>/replay`、`/api/traces/<id>` 与 TUI `metrics`、`compat`、`trace`、`replay` 命令；`AgentResult` 与工作流结果保留模型用量并计入成本，仓内 `benchmarks/hub_smoke.json` 可在无模型环境直接跑通离线冒烟门禁。第七阶段新增 MCP 服务端：`src/hub_mcp_server.py` 与 `hub_server.py` 的 `POST /mcp` 支持 stdio 与 HTTP 两种传输，向外部 MCP 客户端暴露中枢已注册的内置、LingoFuse、MCP 与编排工具，调用统一经过权限策略、审批、审计与租户隔离；标准输入输出入口为 `--mcp-server` 或 `src/hub_mcp_server.py`，能力清单新增 `mcp_server` 摘要段并升到 `0.9.0`。第八阶段新增持久化多轮会话：`src/hub_sessions.py` 把每个会话保存为工作区 `.pasagent/sessions/<session_id>.json`，保留 OpenAI 风格消息历史、标题、子智能体、轮次与更新时间，图片内容落盘前自动剥离；`Orchestrator.submit_chat` 将每轮消息纳入任务记录与审计，支持失败恢复；`hub_server.py` 提供 `/api/sessions` 列表/创建、`/api/sessions/<id>` 读取/重命名/删除、`/api/sessions/<id>/clear` 与 `/api/sessions/<id>/messages`，`/api/chat` 也可携带 `session_id` 复用会话；Web 控制台对话页可新建、切换、清空、删除会话并加载历史。能力清单升到 `0.10.0`，新增 `chat_sessions` 摘要段。第九阶段补齐实时流式与 MCP 资源/提示：新增 `src/hub_events.py` 的任务事件总线，`Orchestrator` 将任务开始、模型增量、工具调用/结果与任务结束事件发布到有界重放缓冲；`GET /api/tasks/<id>/events` 以 Server-Sent Events 输出 `open`、`content`、`tool_call`、`task_finished`、`stream_end` 等事件，支持 `after=<seq>` 断点重放，沿用 Bearer 鉴权与租户隔离；Web 控制台对话页改用 fetch 流式读取并实时显示回答与工具进度；MCP 服务端新增 `resources/list`、`resources/templates/list`、`resources/read`（manifest、health、tools、workflows、subagents、sessions、tasks、traces 与参数化会话/任务模板）和 `prompts/list`、`prompts/get`（子智能体任务、工作流运行、工具调用提示模板）；能力清单升到 `0.11.0`，新增 `sse-events` 接口与 `chat_sessions.streaming`/`events_path`、`mcp_server.resources`/`prompts` 声明。通过 `ConnectorDescriptor` 与 `CapabilityManifest` 支持未来扩展几十种编程语言而不改主循环。架构规划与扩展契约见 [`src/Hub_Architecture_Guide.md`](src/Hub_Architecture_Guide.md)，示例配置见 [`pasagent.hub.example.json`](pasagent.hub.example.json)。

---

### 场景 B：客户端不支持 MCP（路径 B · 推荐）

```powershell
# 终端 1：信标
.\pascal_agent_service.exe

# 终端 2：工具提供者
.\pascal_agent_api.exe

# 终端 3：LTB（服务端代管工具）
.\llm_proxy_tool.exe `
  --backend-url http://127.0.0.1:1234/v1 `
  --mcp-reg-agent-app llm_proxy_agent `
  --mcp-tool-provider-app agent_main_app
```

**客户端只需**（SDK 见 [`src/llm_client_v3.pas`](src/llm_client_v3.pas)）：

```pascal
// Pascal 客户端（llm_client_v3.pas）
LLM := TLLMClient.Create('LLM_Service', 'ipc:llm_service', 10000);
LLM.OnChunk := Do_LLM_Chunk;
if not LLM.Connect(err) then Exit;
if not LLM.Generate('5 加 7 等于几？', '', sid, err) then Exit;
// 无需知道工具、MCP、tool_calls 的存在
```

---

### 场景 C：纯对话

```powershell
.\llm_proxy.exe --backend-url http://127.0.0.1:1234/v1
```

---

### 场景 D：本地验证模型

```powershell
.\llm_service.exe --model-path .\NVIDIA-Nemotron-3-Nano-Omni-30B-A3B-Reasoning-UD-IQ4_XS.gguf
```

---

## 📦 组件清单

### 应用层组件

**[`mcp_api_tool`](src/mcp_api_tool.py)**：🌉 **MCP 协议网关**（路径 A）；用 MCP 客户端的你。

**[`llm_proxy_tool`](src/llm_proxy_tool.py)**：🔴 **LLM 工具桥**（路径 B，服务端代管工具）；客户端不支持 MCP 的你。

**[`llm_proxy`](src/llm_proxy.py)**：🟣 **纯文本转发代理**；只用对话的你。

**[`llm_client_v3`](src/llm_client_v3.pas)**：📦 **Pascal 客户端 SDK**（含 GUI 演示 `llm_tool_v3`）；自研 Pascal 客户端的你。

**[`llm_service`](src/llm_service.py)**：🟢 **本地推理服务**（可封装成小工具）；断网 / 验证模型 / 深度嵌入的你。

**[`local_agent`](src/local_agent.py)**：🧠 **Python 本地智能体核心**（统一 provider、多步工具循环、多模态图片、结构化输出、会话持久化、MCP 工具桥）；把本地大模型当作中枢智能体应用核心的你（使用说明见 [`src/Agent_Core_Guide.md`](src/Agent_Core_Guide.md)）。

**[`relay_server`](src/relay_server.py)**：🔀 **pasAgent HTTP 中转站**（对客户端统一协议，可接本地模型、DeepSeek、OpenAI，支持结构化输出、多模态、MCP 工具循环，以及超时重试、fallback、限流与令牌统计）；需要统一模型中转与多 provider 路由的你（使用说明见 [`src/Relay_Server_Guide.md`](src/Relay_Server_Guide.md)）。

**[`pasagent_hub`](src/pasagent_hub.py)**：🧭 **pasAgent 应用中枢**（统一配置、模型/工具/MCP 与 LingoFuse 连接器、权限审计、检查点、持久化多轮会话、记忆与计划、任务编排、工作流、触发器、多端接口、MCP 服务端与评测运营）；把 pasAgent 作为长期应用中枢运行与扩展的你（架构契约见 [`src/Hub_Architecture_Guide.md`](src/Hub_Architecture_Guide.md)）。

### 开发工具

**[MCP-API 生成器](https://github.com/PassByYou888/LingoFuse-Tools)**：⭐ **无限语言代码生成器**（独立仓库）；要生成工具提供者的你。

**[`pascal_agent_service`](src/pascal_agent_service.lpr)**：📡 **信标**（工具注册中心）；部署服务的你。

**[`pascal_agent_api`](src/pascal_agent_api.lpr)**：🎯 **工具提供者示例**；写 Pascal 的你。

**[`mcp_api_proxy`](src/mcp_api_proxy.py)**：🕵️ **MCP stdio 调试代理**；排查 MCP 握手的你。

**[`bridge`](src/lingofuse/bridge.py)**：🌐 **HTTP 桥接网关**；Web 生态的你。

**[`llm_test`](src/llm_test.py)**：🧪 **命令行 REPL**；调试 LLM 的你。

**[`asr_polish`](src/asr_polish.py)**：📝 **中文听写润色客户端**；把一段 ASR 文本交给 LLM 服务做保守书面化整理的你（使用说明见 [`ASR_Polish_Guide.md`](ASR_Polish_Guide.md)）。

**[`llm_tool_v3`](src/llm_tool_v3.lpr)**：🖼️ **Pascal GUI 演示客户端**；学习 SDK 用法的你。

**[`HealthCheck`](src/CreateHealthCheck/HealthCheck.lpr)**：✅ **环境健康检查**；首次部署的你。

---

## 📁 项目结构

```mermaid
flowchart TB
    subgraph Root["LingoFuse-pasAgent-v3/"]
        R1["📘 文档<br/>readme / Pascal_Integration_Guide<br/>Build_Guide / NVIDIA-Nemotron-..."]
        R2["📐 规范<br/>MCP-API 生成器相关规范见 LingoFuse-Tools"]
        R3["📝 元信息<br/>llms.txt / LICENSE"]
    end

    subgraph Src["src/"]
        S1["🅿️ Pascal<br/>pascal_agent_service / pascal_agent_api<br/>lingofuse_helper / lingofuse_import<br/>llm_client_v3 / llm_tool_v3"]
        S2["🌉 MCP 网关<br/>mcp_api_tool.py / mcp_api_proxy.py"]
        S3["🔧 中间件<br/>language_middleware.py / generate_agent_json.py"]
        S4["🧠 LLM<br/>llm_service.py / llm_proxy.py<br/>llm_proxy_tool.py / llm_test.py"]
        S5["🔨 构建<br/>build_*.ps1 / build_pascal_agent.bat"]
        S6["📚 LLM 文档<br/>LingoFuse_LLM_*.md"]
        S7["🐍 绑定<br/>lingofuse/（Python 包）"]
        S8["🧪 示例<br/>CreateHealthCheck/ / pascal_agent_api_ref_json.md"]
    end

    subgraph ZCore["zCore/（git 子模块）"]
        Z1["📚 Z 框架源码<br/>Z.Core / Z.Json / Z.Status<br/>Z.PascalStrings / Z.UnicodeMixedLib 等"]
    end

    style Root fill:#1A5490,stroke:#0D2F52,stroke-width:3px,color:#FFFFFF
    style Src fill:#1E8449,stroke:#0E4D2A,stroke-width:3px,color:#FFFFFF
    style ZCore fill:#5B2C6F,stroke:#321640,stroke-width:3px,color:#FFFFFF
```

**你最需要关心的文件**：

- **[src/pascal_agent_api.lpr](src/pascal_agent_api.lpr)** —— 算术工具示例，你的项目原型
- **[src/pascal_agent_service.lpr](src/pascal_agent_service.lpr)** —— 信标源码
- **[src/lingofuse_helper.pas](src/lingofuse_helper.pas)** —— 写工具时的辅助函数
- **[src/llm_client_v3.pas](src/llm_client_v3.pas)** —— Pascal 客户端 SDK
- **[src/llm_tool_v3.lpr](src/llm_tool_v3.lpr)** —— SDK 的 GUI 演示程序
- **[src/lingofuse/](src/lingofuse/)** —— LingoFuse Python 绑定包
- **[zCore/src/Z.Core.pas](zCore/src/)** 等 —— 编译依赖的 Z 框架

---

## 📚 文档地图

### 根目录文档

**[readme.md](readme.md)**：**本文档**——项目总览与四大核心应用组件。

**[Pascal_Integration_Guide.md](Pascal_Integration_Guide.md)**：**Pascal 开发者切入指南**——推荐起点。

**[Build_Guide.md](Build_Guide.md)**：编译指南（Pascal + Python 组件）。

**[llms.txt](llms.txt)**：面向 AI 助手的项目速览。

**[LICENSE](LICENSE)**：MIT 许可证。

### MCP-API 生成器文档

> ⚠️ **MCP-API 代码生成工具已独立到专用仓库，请一律访问：**
>
> ### 👉 [https://github.com/PassByYou888/LingoFuse-Tools](https://github.com/PassByYou888/LingoFuse-Tools)
>
> 包括生成器、声明规范、使用手册、生成器源码与预编译包等。

### `src/` 子目录文档（LLM 生态）

**[src/LingoFuse_LLM_Ecosystem_User_Guide.md](src/LingoFuse_LLM_Ecosystem_User_Guide.md)**：**生态总览**——四大核心应用组件、两条路径、能力发现机制。

**[src/LingoFuse_LLM_Proxy_Tool_CLI_Guide.md](src/LingoFuse_LLM_Proxy_Tool_CLI_Guide.md)**：🔴 **LTB 命令行手册**（路径 B 核心）。

**[src/LingoFuse_LLM_Proxy_CLI_Guide.md](src/LingoFuse_LLM_Proxy_CLI_Guide.md)**：🟣 **纯转发代理命令行手册**。

**[src/LingoFuse_LLM_Proxy_Compatibility_Guide.md](src/LingoFuse_LLM_Proxy_Compatibility_Guide.md)**：**250+ 后端兼容清单**（LTB 亦适用）。

**[src/LingoFuse_LLM_Service_CLI_guide.md](src/LingoFuse_LLM_Service_CLI_guide.md)**：🟢 **本地推理服务命令行手册**。

**[src/llm_client_v3.md](src/llm_client_v3.md)**：**Pascal 客户端 SDK 文档**。

**[src/llm_client_v3_Structured_Output_Learning_Guide.md](src/llm_client_v3_Structured_Output_Learning_Guide.md)**：**Structured Output 完整学习指南**。

**[src/QUICK_START_LLM_STACK.md](src/QUICK_START_LLM_STACK.md)**：**LLM 栈快速上手**。

**[src/Agent_Core_Guide.md](src/Agent_Core_Guide.md)**：🧠 **Python 本地智能体核心指南**（统一 provider、DeepSeek/OpenAI 接入、多步工具调用、多模态图片输入、结构化输出、会话持久化与 MCP 工具桥）。

**[src/Relay_Server_Guide.md](src/Relay_Server_Guide.md)**：🔀 **pasAgent HTTP 中转站指南**（统一协议、多 provider 路由、能力查询、结构化输出兼容、多模态、客户端 tools、服务端 MCP 工具循环、重试/fallback/限流/令牌统计）。

**[src/Hub_Architecture_Guide.md](src/Hub_Architecture_Guide.md)**：🧭 **pasAgent 应用中枢架构与扩展契约**（权限审计、上下文记忆、计划工具、通用 MCP 客户端与服务端、LingoFuse 多语言连接器与分期路线图）。

**[src/pascal_agent_api_ref_json.md](src/pascal_agent_api_ref_json.md)**：`agent_main` / `register_agent` JSON 结构详解。

**[src/lingofuse/Bridge_User_Guide.md](src/lingofuse/Bridge_User_Guide.md)**：HTTP 桥接网关使用指南。

**[src/LingoFuse_Pascal_Complete_Guide.md](src/LingoFuse_Pascal_Complete_Guide.md)**：Pascal 核心层完整指南（含踩坑知识库）。

**[src/NVIDIA-Nemotron-3-Nano-Omni-30B-A3B-Reasoning-UD-IQ4_XS.md](src/NVIDIA-Nemotron-3-Nano-Omni-30B-A3B-Reasoning-UD-IQ4_XS.md)**：推荐模型下载与部署。

---

## 🛡️ 稳定性：为长时间运行而设计

pasAgent 的所有组件都针对**长时运行、高频调用**做了专门加固：

- **单 worker 串行推理**：llama.cpp 上下文不是线程安全的，所有推理通过 FIFO 队列串行化到单 worker 线程
- **双条件会话回收**：空闲超时 **AND** 客户端离线才回收（仅 `llm_service`），避免客户端临时断开导致对话历史丢失
- **异常隔离**：后台循环的任何异常都被捕获，不会杀死工作线程
- **句柄自动回收**：显式释放 + 超时回收，防止资源泄漏
- **能力矩阵自描述**：客户端可查询服务端支持哪些 API、哪些模态能力
- **LTB 四重上限**：轮次 / 总调用数 / 单结果长度 / 总结果长度，杜绝失控模型

**实测表现**：可稳定处理**数万条**连续的交互命令或 function call，长时间运行不掉线、不漏句柄、不串会话。

---

## 🔧 运行前准备

pasAgent 所有组件都依赖 **LingoFuse 动态库**（`LingoFuse64.dll` / `liblingofuse.so`）。

```bash
git clone --recursive https://github.com/PassByYou888/LingoFuse.git
# 然后将 LingoFuse/Binary 目录加入系统 PATH
```

> **提示**：预编译包已内置所需动态库，**无需单独安装**。预编译包内包含：
>
> - **LingoFuse 核心**：`LingoFuse32.dll` / `LingoFuse64.dll`
> - **IPC 依赖**：`z_ipc_32.dll` / `z_ipc_64.dll`（及调试版 `z_ipc_32d.dll` / `z_ipc_64d.dll`）
> - **内存分配器**：`mimalloc32.dll` / `mimalloc64.dll` / `mimalloc-redirect.dll` / `mimalloc-redirect32.dll`
> - **应用 EXE**：`mcp_api_tool.exe` / `llm_proxy_tool.exe` / `llm_proxy.exe` / `llm_client_v3`（GUI 为 `llm_tool_v3.exe`） / `llm_service.exe` / `llm_test.exe` / `pascal_agent_service.exe` / `pascal_agent_api.exe` / `mcp_api_proxy.exe` / `bridge.exe` / `HealthCheck.exe`
>
> **MCP-API 生成器请从 [LingoFuse-Tools](https://github.com/PassByYou888/LingoFuse-Tools) 仓库获取。**

### ⚠️ 首次运行缺少 DLL？

如果提示找不到 `LingoFuse64.dll` / `z_ipc_64.dll`，**不想自己编译 LingoFuse**：

👉 **直接去预编译包发布页找现成的**：[releases/tag/pre_build](https://github.com/PassByYou888/LingoFuse-pasAgent-v3/releases/tag/pre_build)

**运行环境依赖**：预编译 DLL 使用 **Visual Studio 2022** 编译，运行时需要安装 **VS2022 可再发行组件（VC++ Redistributable）**：

- [VC++ Redistributable for Visual Studio 2022 (x86/x64)](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist?view=msvc-170)

---

## 🌟 关于开放性

**[pasAgent v3](https://github.com/PassByYou888/LingoFuse-pasAgent-v3) 是 [LingoFuse](https://github.com/PassByYou888/LingoFuse) 的分支项目**，两者均为完全开放、非商业性的开源项目。

- ✅ **永久免费**：MIT 许可证
- ✅ **无商业捆绑**：无收费功能、无付费订阅
- ✅ **社区驱动**：决策来自社区贡献者
- ✅ **透明开发**：源码全公开，构建可复现

---

## ❓ 常见问题

**需要懂 MCP 协议吗？**：**不需要**，写 Pascal 就行。

**只支持豆包吗？**：**支持所有 MCP 客户端**：LM Studio / Claude / Continue.dev / Jan / DeepSeek。

**只能做加减乘除吗？**：**任何 Pascal 函数**：数据库、文件、硬件、GUI……。

**v3 和 v2 什么关系？**：v3 是 v2 的**平行分支**——v2 仍维护，v3 面向多模态协作场景。

**为什么 v3 要独立开仓？**：多模态是衍生型机制，需要周边程序协同支持，独立开仓不影响 v2 稳定性。

**什么是多模态？**：让 AI 能同时处理**文字**和**图片**等多种输入形式，而不是只处理纯文本。

**我的客户端不支持 MCP，怎么办？**：**用 [`llm_proxy_tool`](src/llm_proxy_tool.py)（路径 B）**，服务端代管工具调用。

**我的客户端支持 MCP，怎么用？**：**用 [`mcp_api_tool`](src/mcp_api_tool.py)（路径 A）**。

**我只要对话，不要工具**：**用 [`llm_proxy`](src/llm_proxy.py)**。

**我想自己写 Pascal 客户端**：**用 [`llm_client_v3`](src/llm_client_v3.pas) SDK**。

**我想把 LLM 塞进自己的项目**：**用 [`llm_service`](src/llm_service.py) + `llm_client_v3`**，就是一个本地 LLM 小工具。

**有 Python 智能体客户端吗？**：**有**——[`src/local_agent.py`](src/local_agent.py) 是独立 Python 本地智能体核心，直接驱动 LM Studio 等 OpenAI 兼容后端，支持多步工具调用、图片输入、会话持久化与可选 MCP 桥；详见 [`src/Agent_Core_Guide.md`](src/Agent_Core_Guide.md)。

**MCP-API 生成器支持哪些语言？**：**几十种目标语言**——不再局限于双语言，详见 **[LingoFuse-Tools](https://github.com/PassByYou888/LingoFuse-Tools)**。

**需要联网吗？**：**不需要**（`llm_service` 完全离线）。用 `llm_proxy` / `llm_proxy_tool` 转发云端 API 时需联网。

**三种 LLM 服务端能同时跑吗？**：**默认不能**（共享同一端点）。要共存须改 `--endpoint` + `--app-name`。

**缺 DLL 又不想编译？**：**去[预编译包发布页](https://github.com/PassByYou888/LingoFuse-pasAgent-v3/releases/tag/pre_build)下载，解压即用**。

**LLM 体系文档在哪里？**：全部在 **[`src/`](src/)** 目录下。

**能长时间跑吗？**：**能**。专门做过加固：单 worker 串行、双条件回收、句柄自动回收、异常隔离、LTB 四重上限。

---

## 📄 版权与授权协议

本仓库的 Pascal 智能体源码、示例与文档由老张（PassByYou888）编写，按根目录 [`LICENSE`](LICENSE) 的 **MIT License** 发布；再分发时保留版权声明与许可声明。

本仓库不随仓打包第三方源码、二进制库或模型权重。运行所需的 LingoFuse 原生库（MIT）、zIPC（MIT）、LingoFuse-Tools 等属于独立项目，分别适用各自许可；文档提到的第三方 LLM 服务与模型权重按对应发布方许可另行获取。

---

## 项目依赖关系

- 构建与运行所需的工具链、第三方组件与模型等依赖见上文对应章节。
- 相关仓库与项目：[LingoFuse-Tools](https://github.com/PassByYou888/LingoFuse-Tools)、[LingoFuse](https://github.com/PassByYou888/LingoFuse)。

---

## 技术体系构成

按项目源码文件归类：

- 跨语言 RPC 与分布式体系（S07）
- 基础库体系（S01）
- 对象数据与存储体系（S02）
- 脚本引擎与 Pascal VM 体系（S08）

---

## 代码量统计

- 代码行（非空、非注释）：196,699 行
- 物理行：250,963 行
- 代码文件：222 个
- 语言构成：Pascal 167,494 行（85.2%）；Python 28,345 行（14.4%）；Shell/Bat/PS 445 行（0.2%）；ASM 415 行（0.2%）
- 统计口径：代码行为非空且非注释行，不统计二进制、窗体与工程描述文件。

---

## AI 重生成成本假设估算

> 说明：本仓库代码不一定是全部由 AI 生成，很多可能由人工编写；以下仅为“如果本项目全部代码由 AI 从零重新生成”的假设性估算，不代表实际发生费用。价格按 2026 年 12 月 API 标价（1 美元 ≈ 7.1 元人民币）；假设白天工作（不使用 DeepSeek 夜间空闲折扣），按统计学估算，平均每个项目会失败 3 次以上；这里按 3 次失败保守计算（1 次成功 + 3 次失败重试，共 4 次尝试），每轮尝试按源码 token 的输入 5 倍、输出 2 倍计算，不含缓存与 Batch 折扣。
>
> 所有项目都不是凭空造出来的，而是在反反复复的失败、跌倒与重试中不断尝试做出来的，这也是 AI 智能体开发项目的常态。在智能体与 AI 时代普及之前，作者经常推翻自己的设计与架构；每一次推翻都是一次进步，每一次推翻也都是从头再来。大家可以从 ZServer4D，以及从 ZNet 到 ZNetV2 等项目的演进中看到这种蛛丝马迹。

- 源码规模：约 2,496,187 tokens（按 3.34 字符/token 抽样换算）
- 假设 token 消耗：输入约 49,923,740 tokens、输出约 19,969,496 tokens
- DeepSeek（deepseek-v4-pro 白天价）：约 ¥988（$139）
- Claude（Claude Sonnet 5.5/5.6）：约 ¥2,127（$300）
- GPT（GPT-6.2 Sol）：约 ¥2,127（$300）

---

## 👤 关于作者

**老张（QQ: 600585）**

看不惯跨语言调用得写一箩筐胶水代码，干脆撸了 LingoFuse；又看不惯 Pascal 老代码接不进 AI 时代，顺手撸了 pasAgent；还看不惯 AI 只能理解文字，于是 v3 走上了多模态之路。

欢迎反馈、建议、PR。
