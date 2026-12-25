# pasAgent v3 — Pascal Client for Z-AgentHub

> **Z 系开源项目导航**：本项目属于 Z 系开源生态。项目入口 [github.com/PassByYou888/Z-AgentHub](https://github.com/PassByYou888/Z-AgentHub) · 能力与下载总览 [zpascal.net](https://zpascal.net/) · 桌面工作台 [Z-Studio](https://zpascal.net/zstudio.html) · 开源主页 [GitHub @PassByYou888](https://github.com/PassByYou888) · 问题反馈 [Issues](https://github.com/PassByYou888/LingoFuse-pasAgent-v3/issues)

简体中文 | [English](readme_en.md)

> **开发理念：以人类为中心，借助 AI 的力量。** 离开 AI 之后，人类仍然可以依靠源码、文档和常规工程流程接手并继续开发。

**LingoFuse-pasAgent-v3 是 Z-AgentHub 的 Pascal 官方客户端与工具提供者示例，不再内置 Python LLM/Agent 服务。**

所有智能体能力——本地/远程模型、多模态输入、结构化输出、会话、任务编排、MCP 与鉴权——统一由 [Z-AgentHub](https://github.com/PassByYou888/Z-AgentHub) 提供。Pascal 侧只负责 LingoFuse 客户端调用、桌面交互和原生工具暴露，因此不需要复制 Python 服务运行时，也不依赖 Python 解释器。

---

<!-- z-agenthub-language-fit-start -->

## Pascal v3：桌面外壳与同一个 Agent 运行时共存

基于本客户端的 Lazarus 桌面工具应该保持原生、响应及时，而不是在按钮后面塞一份复制来的 Python 服务。Pascal v3 把窗口、用户交互和原生工具暴露留在 Object Pascal 里，Agent 循环交给 Z-AgentHub。

### 桌面交互如何不阻塞 UI 线程

```mermaid
flowchart LR
    UI["Lazarus 桌面外壳"] --> Client["TZAgentHubClient"]
    Client -->|"ipc:z_agenthub"| Hub["Z-AgentHub"]
    Hub --> Task["任务队列与工具"]
    Task --> Event["任务事件与结果"]
    Event --> Client
    Client --> Refresh["刷新界面或交人复核"]
    Hub --> Session["与其他客户端共享会话"]
```

### 桌面与 Agent 代码搅在一起会出什么问题

- 把 LLM 运行时塞进应用，会多出一个进程、一套安装程序和一整套要维护的凭据。
- 长任务和界面共用主线程会卡死窗口；窗口一关，会话状态也没了。
- 只服务桌面的集成会把有用的工具与 Web、后端和其他语言客户端隔开。

### v3 客户端让哪些事情变干净

- LCL/VCL 外壳保持响应，长任务交给 Z-AgentHub；通过类型化客户端轮询或等待任务事件，而不是阻塞界面。
- 使用 TZAgentHubClient 和仓库自带的 Pascal 示例，不需要本地 Python 解释器。
- 与其他客户端共享会话和原生工具，桌面操作员和 Web 看板基于同一份 Agent 状态工作。

### 桌面场景：旧习惯与 v3 模式

| 桌面场景 | 旧习惯 | v3 模式 |
| --- | --- | --- |
| 启动长任务 | 界面卡住等待 | 提交任务并处理事件 |
| 读取结果 | 从日志里拷文本 | 在会话里读类型化响应 |
| 暴露按钮能力 | 只做桌面脚本 | 原生 LingoFuse 工具 |

模型、会话和编排由 Z-AgentHub 提供；本仓库提供 Pascal 客户端、Pascal 示例和工具提供者。Pascal 守住用户体验，Hub 守住 Agent 循环。

---

## 架构

```mermaid
flowchart LR
    subgraph CLIENT["Pascal 侧（本仓库）"]
        UI["Pascal 应用 / 业务代码"]
        SDK["TZAgentHubClient<br/>pasagent_hub_client.pas"]
        TOOL["原生工具提供者<br/>pascal_agent_api / pascal_agent_service / CreateHealthCheck"]
    end
    subgraph LF["LingoFuse"]
        EP["ipc:z_agenthub"]
        APP["ZAgentHub"]
    end
    subgraph HUB["Z-AgentHub 服务端"]
        RT["HubRuntime"]
        LLM["模型网关 / 本地模型 / DeepSeek / OpenAI"]
        MCP["MCP / 编排 / 会话 / 评测"]
    end
    UI --> SDK --> EP --> APP --> RT
    TOOL --> EP
    RT --> LLM
    RT --> MCP
```

| 层 | 职责 |
| --- | --- |
| Z-AgentHub | 智能体主循环、模型网关、会话/任务、MCP、鉴权 |
| LingoFuse | 跨语言 IPC 传输、JSON Call 与统一错误信封 |
| 本仓库 | Pascal 客户端库、互通探针、原生工具提供者和桌面示例 |

---

## 统一协议

- 默认端点：`ipc:z_agenthub`
- 目标应用：`ZAgentHub`
- 传输：LingoFuse JSON Call
- 成功信封：`{"ok":true,"status":200,"data":{...}}`
- 失败信封：`{"ok":false,"status":<code>,"error":"...","data":{...}}`
- 鉴权：请求 JSON 增加 `token` 字段；服务端启用鉴权时需要
- 默认能力：22 个 JSON API，覆盖发现、会话、任务与编排

`service_info` 是唯一直接返回服务信息的接口，其余业务接口返回统一信封。客户端启动时先调用 `service_info`、`health`、`manifest`，确认服务端版本与 API 契约后再进入会话或任务流程。

### 客户端 API

`src/pasagent_hub_client.pas` 提供 `TZAgentHubClient`：

```pascal
uses SysUtils, Z.Json, pasagent_hub_client;

var
  Client: TZAgentHubClient;
  Req, Resp: TZ_JsonObject;
  Err: string;
begin
  Client := TZAgentHubClient.Create('ipc:z_agenthub', 'ZAgentHub', 10000, '');
  try
    if not Client.Connect(Err) then
      raise Exception.Create(Err);

    Req := BuildRequest('');
    try
      if not Client.CallRaw('service_info', Req, Resp, Err) then
        raise Exception.Create(Err);
      try
        WriteLn(Resp.S['name'], ' ', Resp.S['version']);
      finally
        Resp.Free;
      end;
    finally
      Req.Free;
    end;
  finally
    Client.Free;
  end;
end;
```

`CallRaw` 返回完整的响应根对象，由调用方释放；通过 `EnvelopeOk` 与 `EnvelopeData` 检查信封并取得 `data` 子对象。`CallRaw` 支持 22 个统一 API，包含：

| 场景 | API |
| --- | --- |
| 发现与健康 | `service_info`、`health`、`manifest`、`tools` |
| 会话 | 会话创建/列出/读取/删除与消息（5 个 API） |
| 对话与任务 | 对话、任务提交/查询/等待/取消/恢复与事件 |
| 编排与其他 | `run_workflow`、`call`、`metrics`、`reload` |

---

## 快速开始

### 1. 启动 Z-AgentHub LingoFuse 服务端

先按 [Z-AgentHub 文档](https://github.com/PassByYou888/Z-AgentHub/blob/main/docs/LINGOFUSE_SERVER.md) 启动服务端，默认监听 `ipc:z_agenthub`。客户端不需要、也不应再启动仓库内的 Python 服务。

### 2. 准备 Pascal 环境

- Lazarus / Free Pascal（使用 `lazbuild` 或 Lazarus IDE）
- 已随系统安装或位于 `PATH` 的 `LingoFuse64.dll` / `liblingofuse.so` / `liblingofuse.dylib`
- 本仓库 `src` 与 `zCore` 子模块已检出

### 3. 编译并运行互通探针

```powershell
lazbuild src\pasagent_hub_probe.lpi
.\src\pasagent_hub_probe.exe
```

探针会依次验证：

1. 连接 `ipc:z_agenthub` 与 `ZAgentHub`
2. `service_info`、`health`、`manifest`、`tools`
3. `create_session` → `get_session` → `list_sessions`
4. 清理临时会话并输出单行 JSON 结果

可选参数：

| 参数 | 说明 |
| --- | --- |
| `--endpoint ADDR` | 覆盖默认端点，也可使用环境变量 `Z_AGENTHUB_ENDPOINT` |
| `--app APP` | 覆盖目标应用，也可使用 `Z_AGENTHUB_APP` |
| `--token TOKEN` | 设置鉴权令牌，也可使用 `Z_AGENTHUB_TOKEN` |
| `--session ID` | 复用已有会话；也可使用 `Z_AGENTHUB_SESSION` |
| `--title TEXT` | 新建会话标题 |
| `--keep-session` | 探针结束后保留会话 |
| `--chat MESSAGE` | 额外调用 `chat` 并输出任务与回答摘要 |
| `--timeout MS` | 单次调用超时，默认 `10000` |

成功输出类似：

```json
{"language":"pascal","client":"LingoFuse-pasAgent","service":"Z-AgentHub","version":"1.0.0","apis_count":22,"health_ok":true,"tools_count":21,"session_ok":true,"list_contains_session":true,"roundtrip":true,"session_deleted":true}
```

---

## 仓库结构

| 路径 | 说明 |
| --- | --- |
| `src/pasagent_hub_client.pas` | Z-AgentHub Pascal 客户端 |
| `src/pasagent_hub_probe.lpr/.lpi` | 统一协议互通探针 |
| `src/pascal_agent_api.lpr/.lpi` | Pascal 原生工具提供者示例（加减乘除） |
| `src/pascal_agent_service.lpr/.lpi` | Pascal 工具服务信标示例 |
| `src/CreateHealthCheck/` | 原生 LCL 工具提供者示例 |
| `src/lingofuse_*.pas` | LingoFuse Pascal 绑定辅助单元 |
| `zCore/` | 公共 Pascal 基础库子模块 |

---

## 跨语言互通

Pascal、C++、C#、TypeScript 客户端使用相同的端点、应用名与 JSON 契约：

- [LingoFuse-pasAgent](https://github.com/PassByYou888/LingoFuse-pasAgent)（Pascal v1 客户端）
- [LingoFuse-pasAgent-v3](https://github.com/PassByYou888/LingoFuse-pasAgent-v3)（Pascal v3 客户端）
- [LingoFuse-cppAgent](https://github.com/PassByYou888/LingoFuse-cppAgent)（C++ 客户端）
- [LingoFuse-csharpAgent](https://github.com/PassByYou888/LingoFuse-csharpAgent)（C# 客户端）
- [LingoFuse-tsAgent](https://github.com/PassByYou888/LingoFuse-tsAgent)（TypeScript 客户端）

任何客户端创建的会话与任务都保存在同一个 Z-AgentHub 实例中，可被其他语言客户端继续读取或操作；原生工具提供者暴露的 LingoFuse API 也可被任意客户端调用。

---

## 边界

- 本仓库不包含模型推理、Agent 主循环、Provider 网关、会话存储、任务编排或 MCP 服务端实现；这些统一由 Z-AgentHub 负责。
- `pascal_agent_api`、`pascal_agent_service` 与 `CreateHealthCheck` 仅演示原生工具注册与 LingoFuse API 暴露，不是 LLM 服务。
- 当前不提供 Delphi/Lazarus 桌面聊天外壳；LCL 示例仅用于工具提供者与协议演示。
- 本仓库随 Z-AgentHub 1.0.0 协议发布；服务端能力以 `manifest` 返回的实时契约为准。

## 许可证

MIT，见 [LICENSE](LICENSE)。

## 授权与法律风险自评清单

> 本清单为工程自评，不构成法律意见，也不构成权利无瑕疵担保；使用或分发前请阅读根 `LICENSE`、`THIRD_PARTY_NOTICES.md` 与 `LICENSES/`。

- **根许可**：MIT（见根目录 `LICENSE`）；第三方组件（如有）保留其原许可。
- **源码再分发**：保留根 `LICENSE`、版权声明、源文件头归属与第三方许可提示；修改第三方文件须保留原声明并注明修改。
- **二进制与模型分发**：随包附带本仓库的许可与第三方声明；若 Release 附件包含第三方库/模型，按上游要求附带其许可全文与归属。
- **商业/闭源分发**：可保留版权与许可声明后使用原创部分；如包含 GPL/LGPL/专有第三方文件，须先逐项核对其义务并替换或取得授权。
- **专利与标准**：如涉及编解码、算法、模型或行业标准，仓库许可不授予专利许可，商业分发前自行做 FTO/专利评估。
- **无担保**：软件按“现状”提供，不附带适销性、特定用途适用性或不侵权担保，使用风险自担。
- **结论**：如不能接受上述任一残余风险，请先替换相关组件、取得授权或停止使用/分发。

<!-- ZMODELS:START -->
## 可用大模型（ModelScope PassByYou888）

本项目的本地大模型由 [PassByYou888](https://www.modelscope.cn/organization/PassByYou888) 托管在 ModelScope，共 18 个适用模型；每个模型在本项目中的作用、原始发源地（上游）、许可与下载命令见 [MODELS.md](MODELS.md)，网站存档见 [zpascal.net/models.html](https://zpascal.net/models.html)。

适用模型：`qwen3-4b-instruct-2507-gguf`、`nomic-embed-text-v1.5-gguf`、`bge-m3-gguf`、`qwen3-embedding-0.6b-gguf`、`qwen3-8b-gguf`、`qwen3-0.6b-gguf`、`qwen2.5-coder-7b-instruct-gguf`、`dolphin-cn-dialect-base`、`dolphin-small`、`tele-speech-asr1.0-base`、`seaco-paraformer-large`、`belle-whisper-large-v3-turbo-zh-ct2`、`m2m100-418m-ct2-int8`、`m2m100-1.2b-ct2-int8`、`opus-mt-ja-zh-ct2-int8`、`opus-mt-zh-ja-ct2`、`opus-mt-zh-de-ct2`、`opus-mt-de-zh-ct2`
<!-- ZMODELS:END -->
