# pasAgent v3 — Pascal Client for Z-AgentHub

[简体中文](readme.md) | English

> **Development philosophy: human-centered, AI-assisted.** You can take this repository and continue development without AI, using the source code, documentation and standard engineering workflows.

**LingoFuse-pasAgent-v3 is the official Pascal client and tool-provider example for Z-AgentHub. It no longer embeds a Python LLM/agent service.**

All agent capabilities — local or remote models, multimodal input, structured output, sessions, task orchestration, MCP and authentication — are provided by [Z-AgentHub](https://github.com/PassByYou888/Z-AgentHub). The Pascal side only handles LingoFuse client calls, desktop interaction and native tool exposure, so there is no need to copy a Python service runtime and no dependency on a Python interpreter.

---

<!-- z-agenthub-language-fit-start -->

## Pascal v3: a desktop shell that shares one Agent runtime

A Lazarus desktop tool built on this client should feel native and stay responsive, not hide a copied Python service behind a button. Pascal v3 keeps the window, the user interaction and the native tool exposure in Object Pascal, while Z-AgentHub runs the Agent loop.

### Desktop interaction with the Agent loop kept outside the UI thread

```mermaid
flowchart LR
    UI["Lazarus desktop shell"] --> Client["TZAgentHubClient"]
    Client -->|"ipc:z_agenthub"| Hub["Z-AgentHub"]
    Hub --> Task["Task queue and tools"]
    Task --> Event["Task events and result"]
    Event --> Client
    Client --> Refresh["UI refresh or user review"]
    Hub --> Session["Shared session with other clients"]
```

### What goes wrong when desktop and Agent code are tangled

- Embedding an LLM runtime into the app adds a second process, a second installer and a second set of credentials to support.
- Long-running Agent tasks freeze the UI when they share the main thread, and session state disappears when the window closes.
- A desktop-only integration isolates useful tools from web, backend and other language clients.

### What the v3 client makes clean

- Keep the LCL/VCL shell responsive and hand long tasks to Z-AgentHub; poll or wait for task events from a typed client instead of blocking the UI.
- Use TZAgentHubClient and the included Pascal examples without requiring a local Python interpreter.
- Share sessions and native tools with other clients, so a desktop operator and a web dashboard work from the same Agent state.

### Desktop moment: old habit vs. v3 pattern

| Desktop moment | Old habit | v3 pattern |
| --- | --- | --- |
| Start a long task | Freeze UI and wait | Submit task and handle events |
| Read a result | Copy text from logs | Typed response in session |
| Expose a button | Desktop-only script | Native LingoFuse tool |

Z-AgentHub provides models, sessions and orchestration; this repository provides the Pascal client, Pascal tool examples and tool providers. Pascal keeps the user experience; the Hub keeps the Agent loop.

---

## Architecture

```mermaid
flowchart LR
    subgraph CLIENT["Pascal side (this repository)"]
        UI["Pascal application / business code"]
        SDK["TZAgentHubClient<br/>pasagent_hub_client.pas"]
        TOOL["Native tool providers<br/>pascal_agent_api / pascal_agent_service / CreateHealthCheck"]
    end
    subgraph LF["LingoFuse"]
        EP["ipc:z_agenthub"]
        APP["ZAgentHub"]
    end
    subgraph HUB["Z-AgentHub server"]
        RT["HubRuntime"]
        LLM["Model gateway / local models / DeepSeek / OpenAI"]
        MCP["MCP / orchestration / sessions / evaluation"]
    end
    UI --> SDK --> EP --> APP --> RT
    TOOL --> EP
    RT --> LLM
    RT --> MCP
```

| Layer | Responsibility |
| --- | --- |
| Z-AgentHub | Agent loop, model gateway, MCP, auth |
| LingoFuse | IPC transport, JSON Call, error envelope |
| This repository | Pascal client, probe, native tools |

---

## Unified protocol

- Default endpoint: `ipc:z_agenthub`
- Target application: `ZAgentHub`
- Transport: LingoFuse JSON Call
- Success envelope: `{"ok":true,"status":200,"data":{...}}`
- Error envelope: `{"ok":false,"status":<code>,"error":"...","data":{...}}`
- Authentication: add a `token` field to the request JSON when the server enables auth
- Default capabilities: 22 JSON APIs covering discovery, sessions, tasks and orchestration

`service_info` is the only API that returns service information directly; business APIs return the unified envelope. The client calls `service_info`, `health` and `manifest` first to confirm the server version and API contract before entering a session or task flow.

### Client API

`src/pasagent_hub_client.pas` provides `TZAgentHubClient`:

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

`CallRaw` returns the complete response root object owned by the caller; `EnvelopeOk` and `EnvelopeData` check the envelope and obtain the `data` sub-object. `CallRaw` supports 22 unified APIs, including:

| Scenario | APIs |
| --- | --- |
| Discovery and health | `service_info`, `health`, `manifest`, `tools` |
| Sessions | create/list/get/delete session + messages |
| Chat and tasks | chat and task submit/query/wait/cancel/resume |
| Orchestration and others | `run_workflow`, `call`, `metrics`, `reload` |

---

## Quick start

### 1. Start the Z-AgentHub LingoFuse server

Follow the [Z-AgentHub documentation](https://github.com/PassByYou888/Z-AgentHub/blob/main/docs/LINGOFUSE_SERVER.md) to start the server. It listens on `ipc:z_agenthub` by default. The client does not need and should not start the Python service inside this repository.

### 2. Prepare the Pascal environment

- Lazarus / Free Pascal (use `lazbuild` or the Lazarus IDE)
- `LingoFuse64.dll` / `liblingofuse.so` / `liblingofuse.dylib` installed or on `PATH`
- The repository's `src` and `zCore` submodule checked out

### 3. Build and run the interoperability probe

```powershell
lazbuild src\pasagent_hub_probe.lpi
.\src\pasagent_hub_probe.exe
```

The probe verifies in order:

1. Connect to `ipc:z_agenthub` and `ZAgentHub`
2. `service_info`, `health`, `manifest`, `tools`
3. `create_session` → `get_session` → `list_sessions`
4. Delete the temporary session and print a single line of JSON

Optional options:

| Option | Description |
| --- | --- |
| `--endpoint ADDR` | Override endpoint; env Z_AGENTHUB_ENDPOINT |
| `--app APP` | Override app; env Z_AGENTHUB_APP |
| `--token TOKEN` | Set token; env Z_AGENTHUB_TOKEN |
| `--session ID` | Reuse session; env Z_AGENTHUB_SESSION |
| `--title TEXT` | Title for a new session |
| `--keep-session` | Keep the session after the probe ends |
| `--chat MESSAGE` | Call chat and print summary |
| `--timeout MS` | Per-call timeout, default `10000` |

A successful run prints JSON similar to:

```json
{"language":"pascal","client":"LingoFuse-pasAgent","service":"Z-AgentHub","version":"1.0.0","apis_count":22,"health_ok":true,"tools_count":21,"session_ok":true,"list_contains_session":true,"roundtrip":true,"session_deleted":true}
```

---

## Repository layout

| Path | Purpose |
| --- | --- |
| `src/pasagent_hub_client.pas` | Z-AgentHub Pascal client |
| `src/pasagent_hub_probe.lpr/.lpi` | Unified-protocol interoperability probe |
| `src/pascal_agent_api.lpr/.lpi` | Pascal tool-provider example |
| `src/pascal_agent_service.lpr/.lpi` | Tool-service beacon example |
| `src/CreateHealthCheck/` | Native LCL tool-provider example |
| `src/lingofuse_*.pas` | LingoFuse Pascal binding helper units |
| `zCore/` | Shared Pascal foundation library submodule |

---

## Cross-language interoperability

Pascal, C++, C#, TypeScript and the other official clients use the same endpoint, application name and JSON contract:

- [LingoFuse-pasAgent](https://github.com/PassByYou888/LingoFuse-pasAgent) (Pascal v1 client)
- [LingoFuse-pasAgent-v3](https://github.com/PassByYou888/LingoFuse-pasAgent-v3) (Pascal v3 client)
- [LingoFuse-cppAgent](https://github.com/PassByYou888/LingoFuse-cppAgent) (C++ client)
- [LingoFuse-csharpAgent](https://github.com/PassByYou888/LingoFuse-csharpAgent) (C# client)
- [LingoFuse-tsAgent](https://github.com/PassByYou888/LingoFuse-tsAgent) (TypeScript client)

Sessions and tasks created by any client live in the same Z-AgentHub instance and can be read or continued by other language clients; LingoFuse APIs exposed by native tool providers can also be called by any client.

---

## Boundaries

- This repository contains no model inference, Agent loop, provider gateway, session storage, task orchestration or MCP server implementation; Z-AgentHub owns those.
- `pascal_agent_api`, `pascal_agent_service` and `CreateHealthCheck` only demonstrate native tool registration and LingoFuse API exposure; they are not LLM services.
- This repository does not currently ship a Delphi/Lazarus desktop chat shell; the LCL examples are for tool providers and protocol demonstration only.
- This repository is released with the Z-AgentHub 1.0.0 protocol; live server capabilities are governed by the contract returned by `manifest`.

## License

MIT, see [LICENSE](LICENSE).

<!-- ZMODELS:START -->
## Available Models (ModelScope PassByYou888)

The local models used by this project are hosted by [PassByYou888](https://www.modelscope.cn/organization/PassByYou888) on ModelScope (18 applicable models). See [MODELS.md](MODELS.md) for each model's role in this project, upstream origin, license and download command. Web archive: [zpascal.net/models.html](https://zpascal.net/models.html).

Applicable models: `qwen3-4b-instruct-2507-gguf`, `nomic-embed-text-v1.5-gguf`, `bge-m3-gguf`, `qwen3-embedding-0.6b-gguf`, `qwen3-8b-gguf`, `qwen3-0.6b-gguf`, `qwen2.5-coder-7b-instruct-gguf`, `dolphin-cn-dialect-base`, `dolphin-small`, `tele-speech-asr1.0-base`, `seaco-paraformer-large`, `belle-whisper-large-v3-turbo-zh-ct2`, `m2m100-418m-ct2-int8`, `m2m100-1.2b-ct2-int8`, `opus-mt-ja-zh-ct2-int8`, `opus-mt-zh-ja-ct2`, `opus-mt-zh-de-ct2`, `opus-mt-de-zh-ct2`
<!-- ZMODELS:END -->
