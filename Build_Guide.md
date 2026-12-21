# LingoFuse-pasAgent 组件编译指南（Windows）

> **文档版本**：V5.1（脚本优先 · PATH 前置版）
> **最后更新**：2026-09-24
> **适用平台**：Windows 10/11（64 位）
> **相关文档**（同目录）：
> - 项目总览：`readme.md`
> - Pascal 开发者切入：`Pascal_Integration_Guide.md`
> - 推荐模型：`src/NVIDIA-Nemotron-3-Nano-Omni-30B-A3B-Reasoning-UD-IQ4_XS.md`
> - 生态总览：`src/LingoFuse_LLM_Ecosystem_User_Guide.md`

---

## 阅读引导

本文档介绍如何将 LingoFuse-pasAgent-v3 中的 Python 脚本和 Pascal 源代码编译为可执行文件（EXE）。

**核心原则**：

1. **所有编译操作都有现成的脚本**——`src\` 目录下已提供 `build_*.ps1`（Python）和 `build_pascal_agent.bat`（Pascal），**不需要手敲 PyInstaller / lazbuild 命令**。
2. **Pascal 编译必须先把 Lazarus 加入系统 PATH**——`lazbuild.exe` 找不到，脚本就会失败。
3. **代码生成器不在本仓库**——所有 MCP-API 生成工具已独立到专用仓库。

**按需阅读**：

1. **只想快速编译** → 第二章「快速开始」
2. **想了解前置软件** → 第一章「前置准备」
3. **想编译 Python 组件** → 第三章
4. **想编译 Pascal 组件** → 第四章
5. **想了解动态库部署** → 第五章
6. **遇到问题** → 第六章「常见问题」

如果你只是想**运行**预编译包而不想自己编译，请直接下载预编译包并按 `readme.md` 操作。

> ⚠️ **代码生成器说明**：pasAgent v3 仓库**不再包含**任何代码生成器（MCP-API 生成器）源码。
> 所有代码生成工具已独立到专用仓库，请一律访问：
> ### 👉 [https://github.com/PassByYou888/LingoFuse-Tools](https://github.com/PassByYou888/LingoFuse-Tools)

---

## 一、前置准备

### 1.1 操作系统

- Windows 10/11（64 位推荐）

### 1.2 必需软件

| 软件 | 用途 | 获取方式 |
|------|------|----------|
| **Python 3.10+**（64 位） | 运行 PyInstaller 及 Python 脚本 | [python.org](https://python.org) |
| **PyInstaller** | 将 Python 脚本打包为 EXE | `pip install pyinstaller` |
| **Lazarus**（含 Free Pascal 3.2+） | 编译 Pascal 项目 | [Lazarus IDE](https://lazarus-ide.org) |
| **LingoFuse 动态库** | 所有 EXE 的运行时依赖 | 由 LingoFuse 核心项目提供（不在本仓库），或使用预编译包内置的 DLL |

### 1.3 ⚠️ 关键前置：把 Lazarus 加入系统 PATH

> **如果你要用命令行（或 `build_pascal_agent.bat` 脚本）编译 Pascal 项目，`lazbuild.exe` 必须在系统 PATH 中。否则脚本会报“找不到 lazbuild.exe”。**

**如何确认 `lazbuild.exe` 是否已在 PATH 中**：

打开 PowerShell，执行：

```powershell
lazbuild --version
```

- ✅ 输出版本号（例如 `2.2.6`）→ 已在 PATH 中，**可以跳过本节**。
- ❌ 报 `The term 'lazbuild' is not recognized...` → 需要按下方步骤加入 PATH。

**如何把 Lazarus 加入系统 PATH**：

1. 找到 Lazarus 的安装目录（默认通常是 `C:\Lazarus`，也可能是 `D:\Lazarus` 或其他自定义位置）。
2. 确认 `lazbuild.exe` 的完整路径。典型位置：
   - `C:\Lazarus\lazbuild.exe`
   - `D:\Lazarus\lazbuild.exe`
3. **方式 A：永久加入系统 PATH（推荐）**
   - 按 `Win + R` → 输入 `sysdm.cpl` → 回车
   - 「高级」标签页 → 「环境变量」按钮
   - 在「系统变量」或「用户变量」中找到 `Path` → 双击 → 「新建」→ 粘贴 Lazarus 的安装目录（例如 `C:\Lazarus`）→ 确定
   - **关闭所有已打开的命令行窗口**，重新开一个 PowerShell，再执行 `lazbuild --version` 验证
4. **方式 B：临时加入当前会话（仅本窗口有效）**

   ```powershell
   $env:PATH = "C:\Lazarus;$env:PATH"
   lazbuild --version
   ```

   > 只对当前 PowerShell 窗口有效，关闭后失效。**每次新开窗口都要重新设置**，不推荐用于日常开发。

**如果不想用命令行编译**：也可以直接用 Lazarus IDE 打开 `.lpi` 文件，按 `Ctrl+F9` 编译——这种方式**不依赖 PATH**。

### 1.4 图 1：编译工具链全景

```mermaid
flowchart LR
    A["📄 Python 源码<br/>.py"] --> B["⚙️ build_*.ps1"]
    B --> C["🎯 Python EXE"]

    D["📄 Pascal 源码<br/>.lpr + .lpi"] --> E["⚙️ build_pascal_agent.bat<br/>（需 lazbuild 在 PATH）"]
    E --> F["🎯 Pascal EXE"]

    C --> G["🔗 依赖动态库<br/>LingoFuse64.dll"]
    F --> G
    G --> H["✅ 可运行"]

    style A fill:#1A5490,stroke:#0D2F52,stroke-width:3px,color:#FFFFFF
    style B fill:#B7791F,stroke:#7E5109,stroke-width:3px,color:#FFFFFF
    style C fill:#1E8449,stroke:#0E4D2A,stroke-width:3px,color:#FFFFFF
    style D fill:#5B2C6F,stroke:#321640,stroke-width:3px,color:#FFFFFF
    style E fill:#B7791F,stroke:#7E5109,stroke-width:3px,color:#FFFFFF
    style F fill:#1E8449,stroke:#0E4D2A,stroke-width:3px,color:#FFFFFF
    style G fill:#922B21,stroke:#5A1A14,stroke-width:3px,color:#FFFFFF
    style H fill:#1E8449,stroke:#0E4D2A,stroke-width:3px,color:#FFFFFF
```

### 1.5 源代码目录结构

本项目根目录（假设为 `D:\LingoFuse-pasAgent-v3`）的实际布局如下：

- `LingoFuse-pasAgent-v3/` — 仓库根目录
- `LingoFuse-pasAgent-v3/readme.md`
- `LingoFuse-pasAgent-v3/Build_Guide.md` — 本文档
- `LingoFuse-pasAgent-v3/Pascal_Integration_Guide.md`
- `LingoFuse-pasAgent-v3/llms.txt`
- `LingoFuse-pasAgent-v3/LICENSE`
- `LingoFuse-pasAgent-v3/src\` — 所有源码与编译脚本
- `LingoFuse-pasAgent-v3/src\/build_bridge.ps1` — 编译 bridge.exe
- `LingoFuse-pasAgent-v3/src\/build_llm_service.ps1` — 编译 4 个 LLM EXE
- `LingoFuse-pasAgent-v3/src\/build_mcp_api_tool.ps1` — 编译 mcp_api_tool.exe + mcp_api_proxy.exe
- `LingoFuse-pasAgent-v3/src\/build_pascal_agent.bat` — Lazarus 一键编译 Pascal 项目
- `LingoFuse-pasAgent-v3/src\/init_env.ps1` — PowerShell 环境初始化
- `LingoFuse-pasAgent-v3/src\/clear_.bat` — 清理编译中间产物
- `LingoFuse-pasAgent-v3/src\/chat_template.jinja` — Jinja2 聊天模板示例
- `LingoFuse-pasAgent-v3/src\/generate_agent_json.py` — MCP 配置生成器
- `LingoFuse-pasAgent-v3/src\/language_middleware.py` — MCP 中间件
- `LingoFuse-pasAgent-v3/src\/mcp_api_tool.py` — MCP 网关源码
- `LingoFuse-pasAgent-v3/src\/mcp_api_proxy.py` — MCP stdio 调试代理
- `LingoFuse-pasAgent-v3/src\/llm_service.py` — 本地 LLM 推理服务（文本）
- `LingoFuse-pasAgent-v3/src\/llm_proxy.py` — 纯文本代理（多模态转发到后端）
- `LingoFuse-pasAgent-v3/src\/llm_proxy_tool.py` — LTB：服务端工具执行 + 多模态转发
- `LingoFuse-pasAgent-v3/src\/llm_test.py` — 交互式测试客户端
- `LingoFuse-pasAgent-v3/src\/llm_client_v3.pas` — Pascal 客户端 SDK
- `LingoFuse-pasAgent-v3/src\/llm_client_v3.md` — Pascal SDK 文档
- `LingoFuse-pasAgent-v3/src\/llm_client_v3_Structured_Output_Learning_Guide.md` — Structured Output 学习指南
- `LingoFuse-pasAgent-v3/src\/llm_tool_v3.lpr` — GUI 演示客户端（主程序）
- `LingoFuse-pasAgent-v3/src\/llm_tool_v3.lpi` — GUI 演示客户端（Lazarus 项目）
- `LingoFuse-pasAgent-v3/src\/llm_tool_v3.res` — GUI 资源文件
- `LingoFuse-pasAgent-v3/src\/llm_tool_v3_frm.pas` — GUI 主窗体单元
- `LingoFuse-pasAgent-v3/src\/llm_tool_v3_frm.lfm` — GUI 主窗体设计文件
- `LingoFuse-pasAgent-v3/src\/lf_http_bridge_client.pas` — HTTP 桥接客户端单元
- `LingoFuse-pasAgent-v3/src\/pascal_agent_service.lpr` — 信标（主程序）
- `LingoFuse-pasAgent-v3/src\/pascal_agent_service.lpi` — 信标（Lazarus 项目）
- `LingoFuse-pasAgent-v3/src/pascal_agent_service_unit.pas` — 信标单元
- `LingoFuse-pasAgent-v3/src\/pascal_agent_api.lpr` — 工具提供者示例（主程序）
- `LingoFuse-pasAgent-v3/src\/pascal_agent_api.lpi` — 工具提供者示例（Lazarus 项目）
- `LingoFuse-pasAgent-v3/src/pascal_agent_api_ref_json.md` — agent_main / register_agent JSON 结构详解
- `LingoFuse-pasAgent-v3/src\/lingofuse_helper.pas` — 写工具时的辅助单元
- `LingoFuse-pasAgent-v3/src\/lingofuse_import.pas` — 导入单元
- `LingoFuse-pasAgent-v3/src\/requirements.txt` — Python 依赖清单
- `LingoFuse-pasAgent-v3/src\/NVIDIA-Nemotron-3-Nano-Omni-30B-A3B-Reasoning-UD-IQ4_XS.gguf` — 推荐模型（可选）
- `LingoFuse-pasAgent-v3/src\/NVIDIA-Nemotron-3-Nano-Omni-30B-A3B-Reasoning-UD-IQ4_XS.md` — 推荐模型说明
- `LingoFuse-pasAgent-v3/src\/QUICK_START_LLM_STACK.md` — LLM 栈快速上手
- `LingoFuse-pasAgent-v3/src\/CreateHealthCheck\` — 环境健康检查 Pascal 项目
- `LingoFuse-pasAgent-v3/src\/CreateHealthCheck\/HealthCheck.lpi / .lpr / .res`
- `LingoFuse-pasAgent-v3/src\/CreateHealthCheck\/frmMain.pas / .lfm`
- `LingoFuse-pasAgent-v3/src\/CreateHealthCheck\/frmNewRecord.pas / .lfm`
- `LingoFuse-pasAgent-v3/src\/CreateHealthCheck\/frmnewrecord_tool_provider_unit.pas`
- `LingoFuse-pasAgent-v3/src\/lingofuse\` — LingoFuse Python 绑定包
- `LingoFuse-pasAgent-v3/src\/lingofuse\/__init__.py`
- `LingoFuse-pasAgent-v3/src\/lingofuse\/core.py / client.py / server.py / bridge.py / errors.py`
- `LingoFuse-pasAgent-v3/src\/lingofuse\/_lf_native.py / serializers.py`
- `LingoFuse-pasAgent-v3/src\/lingofuse\/json_repair_preprocess.py / lf_io.py / network_events.py`
- `LingoFuse-pasAgent-v3/src\/lingofuse\/test_lingofuse.py / test_bridge.py`
- `LingoFuse-pasAgent-v3/src\/lingofuse\/Bridge_User_Guide.md`
- `LingoFuse-pasAgent-v3/src\/lingofuse\/json_repair\` — JSON 修复子系统
- `LingoFuse-pasAgent-v3/src\/lingofuse\/json_repair\/json_parser.py / json_repair.py / parser_schema.py`
- `LingoFuse-pasAgent-v3/src\/lingofuse\/json_repair\/parse_array.py / parse_object.py / parse_string.py`
- `LingoFuse-pasAgent-v3/src\/lingofuse\/json_repair\/schema_repair.py / parser_parenthesized.py / parse_comment.py`
- `LingoFuse-pasAgent-v3/src\/lingofuse\/json_repair\/parse_number.py`
- `LingoFuse-pasAgent-v3/src\/lingofuse\/json_repair\/parse_string_helpers\`
- `LingoFuse-pasAgent-v3/src\/lingofuse\/json_repair\/utils\`
- `LingoFuse-pasAgent-v3/src\/llm_common\` — LLM 共享模块（被 PyInstaller 打包）
- `LingoFuse-pasAgent-v3/src\/llm_common\/__init__.py`
- `LingoFuse-pasAgent-v3/src\/llm_common\/attachments.py / banner.py / capabilities.py`
- `LingoFuse-pasAgent-v3/src\/llm_common\/headers.py / logging_setup.py / option_sanitizer.py`
- `LingoFuse-pasAgent-v3/src\/llm_common\/runtime.py`
- `LingoFuse-pasAgent-v3/src\/llm_common\/session_base.py / session_multimodal.py`
- `LingoFuse-pasAgent-v3/src\/llm_common\/sse_client.py`
- `LingoFuse-pasAgent-v3/src/LingoFuse_LLM_*.md` — LLM 生态文档：

**关键说明**：

- **所有编译动作都有现成脚本**——Python 侧是 `build_*.ps1`，Pascal 侧是 `build_pascal_agent.bat`。**不需要手敲 PyInstaller / lazbuild 命令**。
- **`llm_common\` 和 `lingofuse\` 是本仓库自带的 Python 包**，被 `llm_service.py` / `llm_proxy.py` / `llm_proxy_tool.py` 共享。打包脚本已自动收集。
- **本仓库不再包含任何代码生成器源码**——所有 MCP-API 生成工具已独立到 [LingoFuse-Tools](https://github.com/PassByYou888/LingoFuse-Tools) 仓库。
- **LingoFuse 核心库文件**（如 `Z.LingoFuse_Core.pas`、`Z.LingoFuse_Export.pas` 等）**不在本仓库**，需从 [LingoFuse 仓库](https://github.com/PassByYou888/LingoFuse) 获取。

---

## 二、快速开始

如果你已经安装好所有前置软件，**并且已经按 1.3 节把 Lazarus 加入 PATH**，执行以下步骤即可：

### 图 2：快速编译流程

```mermaid
flowchart TB
    S0["0️⃣ 把 Lazarus 加入 PATH<br/>（1.3 节）"] --> S1["1️⃣ 安装 Python 依赖"]
    S1 --> S2["2️⃣ 运行 build_*.ps1<br/>编译 Python 组件"]
    S2 --> S3["3️⃣ 运行 build_pascal_agent.bat<br/>编译 Pascal 组件"]
    S3 --> S4["4️⃣ 部署动态库"]
    S4 --> S5["✅ 完成"]

    style S0 fill:#922B21,stroke:#5A1A14,stroke-width:4px,color:#FFFFFF
    style S1 fill:#1A5490,stroke:#0D2F52,stroke-width:3px,color:#FFFFFF
    style S2 fill:#B7791F,stroke:#7E5109,stroke-width:3px,color:#FFFFFF
    style S3 fill:#5B2C6F,stroke:#321640,stroke-width:3px,color:#FFFFFF
    style S4 fill:#922B21,stroke:#5A1A14,stroke-width:3px,color:#FFFFFF
    style S5 fill:#1E8449,stroke:#0E4D2A,stroke-width:3px,color:#FFFFFF
```

**在 `src` 目录打开 PowerShell，依次执行**：

```powershell
cd D:\LingoFuse-pasAgent-v3\src

# 0. 确认 lazbuild 在 PATH 中（Pascal 编译前置）
lazbuild --version
# 如果报"not recognized"，先按 1.3 节把 Lazarus 加入 PATH，再回来

# 1. 安装 Python 依赖
pip install -r requirements.txt
pip install pyinstaller

# 2. 编译 Python 组件（按需选择，脚本会自动调用 PyInstaller）
.\build_mcp_api_tool.ps1          # → mcp_api_tool.exe + mcp_api_proxy.exe
.\build_llm_service.ps1           # → llm_service.exe + llm_proxy.exe + llm_proxy_tool.exe + llm_test.exe
.\build_bridge.ps1                # → bridge.exe（可选）

# 3. 编译 Pascal 组件（脚本内部逐个调用 lazbuild）
.\build_pascal_agent.bat
#   → pascal_agent_service.exe
#   → pascal_agent_api.exe
#   → CreateHealthCheck\HealthCheck.exe
```

编译产物在 `src\dist\` 目录下。

> 💡 **提示**：**不需要手敲 `pyinstaller` 或 `lazbuild` 命令**——所有参数（依赖收集、hidden-import、资源文件等）都已在脚本里配置好。

---

## 三、Python 组件编译

所有 Python 脚本均通过 **`src\` 目录下现成的 `build_*.ps1` 脚本**打包为独立 EXE。脚本内部已配置好必要的 PyInstaller 参数（依赖收集、数据文件、hidden-import 等），**你只需要运行脚本**。

### 3.1 环境准备

打开 PowerShell，进入 `src` 目录：

```powershell
cd D:\LingoFuse-pasAgent-v3\src
pip install -r requirements.txt
pip install pyinstaller
```

`requirements.txt` 按组件分场景组织，典型内容如下（具体版本以实际文件为准）：

| 依赖 | 用途 |
|------|------|
| `fastmcp` | `mcp_api_tool.py` 的 MCP 服务框架 |
| `pydantic` | FastMCP 依赖的数据模型 |
| `tzdata` | 时区数据（Windows 下 PyInstaller 需要显式收集） |
| `flask` | `bridge.py` 的 HTTP 框架 |
| `jinja2` | Flask 依赖，模板引擎 |
| `llama-cpp-python` | `llm_service.py` 的本地推理后端（按 CPU / CUDA 选择不同 wheel） |

> **注意**：`llm_proxy.py` / `llm_proxy_tool.py` **不再依赖 `requests`**——SSE 客户端已改用标准库 `http.client`。

### 3.2 编译 mcp_api_tool.exe（含 mcp_api_proxy.exe）

**运行脚本**：

```powershell
.\build_mcp_api_tool.ps1
```

编译完成后，在 `dist\` 目录下将生成：

- `mcp_api_tool.exe`
- `mcp_api_proxy.exe`

**脚本内部做了什么**（仅供了解，不需要你手动执行）：

- `--collect-submodules lingofuse`：收集本仓库的 `lingofuse` Python 包（含 `_lf_native.py` 等 ctypes 绑定）。
- `--collect-submodules llm_common`：收集本仓库的共享模块。
- `--collect-all fastmcp / pydantic / tzdata`：这些第三方包在运行时依赖数据文件，`--collect-all` 确保完整打包。
- `--hidden-import language_middleware`：`mcp_api_tool.py` 通过 `try/except ImportError` 保护导入该模块，PyInstaller 静态分析无法看到，必须显式声明。
- `--hidden-import generate_agent_json`：同理，`--generate-configs` 功能依赖该模块。

### 3.3 编译 4 个 LLM EXE

**运行脚本**：

```powershell
.\build_llm_service.ps1
```

该脚本一次性编译 **4 个** EXE：

| 源文件 | 输出 | 运行/打包依赖 |
|--------|------|--------------|
| `llm_service.py` | `llm_service.exe` | `llama_cpp`、`jinja2`（**打包时需已安装 `llama-cpp-python`**） |
| `llm_proxy.py` | `llm_proxy.exe` | 标准库 `http.client` / `ssl`（无第三方依赖） |
| **`llm_proxy_tool.py`** | **`llm_proxy_tool.exe`** | 标准库 + **`language_middleware`**（本仓库模块） |
| `llm_test.py` | `llm_test.exe` | 仅 `lingofuse`（本仓库模块） |

编译完成后，在 `dist\` 目录下将生成：

- `llm_service.exe`
- `llm_proxy.exe`
- `llm_proxy_tool.exe`
- `llm_test.exe`

**脚本内部做了什么**（仅供了解）：

- 每个目标都使用 `--onefile --noconfirm --clean --paths .`
- 每个目标都收集 `lingofuse` 和 `llm_common` 子模块
- `llm_proxy_tool.py` 额外声明 `--hidden-import language_middleware`（源码里是 `try/except` 导入）
- **不再需要** `--hidden-import requests`：`sse_client.py` 已改写为纯标准库 `http.client`

> 如需支持 CUDA 或 Vulkan，请先安装对应的 `llama-cpp-python` GPU 版本，再运行脚本。

### 3.4 编译 bridge.exe

**运行脚本**：

```powershell
.\build_bridge.ps1
```

生成 `bridge.exe`，位于 `dist\` 目录下。

**脚本内部做了什么**（仅供了解）：

- 使用 `src\lingofuse\bridge.py` 作为源文件（注意不是 `src\` 根目录）
- 收集 `lingofuse` 子模块、`flask`、`jinja2`
- 保留 `--hidden-import requests`：`bridge.py` 的 `--debug` 分支可能探测后端 `/v1/models`

---

## 四、Pascal 组件编译

Pascal 项目通过 **`src\build_pascal_agent.bat`** 一键编译。

> ⚠️ **前置条件**：`lazbuild.exe` 必须在系统 PATH 中。
>
> **如果还没配 PATH**：
> - 要么按 1.3 节把 Lazarus 加入 PATH；
> - 要么直接用 Lazarus IDE 打开 `.lpi` 文件，按 `Ctrl+F9` 编译（此方式不依赖 PATH）。

### 4.1 使用 build_pascal_agent.bat 一键编译

**在 `src` 目录双击或命令行执行**：

```bat
build_pascal_agent.bat
```

脚本内容大致如下（仅供了解，不需要你手动执行）：

```bat
lazbuild.exe -B ./pascal_agent_service.lpi
lazbuild.exe -B ./pascal_agent_api.lpi
lazbuild.exe -B ./CreateHealthCheck/HealthCheck.lpi
echo 所有项目编译完成。
timeout /t 5 /nobreak >nul
```

执行后，将编译并生成：

- `pascal_agent_service.exe`（信标）
- `pascal_agent_api.exe`（工具提供者示例）
- `HealthCheck.exe`（在 `CreateHealthCheck\` 目录下）

### 4.2 单独编译某个 Pascal 项目

如果只想编译某一个项目，**有两条路径**：

**路径 A：命令行（需要 `lazbuild` 在 PATH 中）**

```cmd
lazbuild.exe -B .\pascal_agent_service.lpi
```

**路径 B：使用 Lazarus IDE（不依赖 PATH）**

1. 打开 Lazarus IDE
2. `文件` → `打开` → 选择 `.lpi` 文件
3. 按 `Ctrl+F9`（或菜单 `运行` → `构建`）

### 4.3 编译 `llm_client_v3`（Pascal SDK）

`llm_client_v3.pas` 是 **SDK 单元**，本身**不能单独编译为 EXE**——它需要被你的 Pascal 项目引用。有两种使用方式：

**方式 A：把 SDK 作为单元引入你的项目**

在项目 `.lpr` / 单元的 `uses` 段加上：

```pascal
uses
  ..., llm_client_v3, lingofuse_import;
```

并在项目搜索路径中加入 `src\`（`llm_client_v3.pas` 和 `lingofuse_import.pas` 所在目录）。

**方式 B：编译 `llm_tool_v3`（GUI 演示客户端）**

`llm_tool_v3.lpi` 是一个完整的 Lazarus 项目。

- **命令行（需要 `lazbuild` 在 PATH 中）**：

  ```cmd
  cd D:\LingoFuse-pasAgent-v3\src
  lazbuild.exe -B .\llm_tool_v3.lpi
  ```

- **Lazarus IDE**：打开 `llm_tool_v3.lpi`，按 `Ctrl+F9`。

生成 `llm_tool_v3.exe`（GUI 演示程序），演示内容：

- 连接 `llm_service` / `llm_proxy` / `llm_proxy_tool`
- 多会话管理
- 流式输出（`chunk` / `think`）
- 多模态附件发送（图片 / 文本）
- 能力矩阵查询

`llm_tool_v3.lpi` 的编译依赖：

| 依赖项 | 来源 |
|--------|------|
| `llm_client_v3.pas` | 本仓库 `src\` |
| `lingofuse_import.pas` | 本仓库 `src\` |
| `lingofuse_helper.pas` | 本仓库 `src\` |
| `zCore\`（Z 框架） | git 子模块，需 `git submodule update --init --recursive` |
| SynEdit 组件（Lazarus 内置） | Lazarus IDE 自带 |

### 图 3：Pascal 编译流程

```mermaid
flowchart LR
    A["📄 .lpr / .pas 源码"] --> B["📋 .lpi 项目文件"]
    B --> C{"lazbuild 在 PATH？"}
    C -->|"是"| D["⚙️ build_pascal_agent.bat<br/>（或手动 lazbuild）"]
    C -->|"否"| E["🖥️ Lazarus IDE<br/>打开 .lpi → Ctrl+F9"]
    D --> F["🎯 编译产物 EXE / 单元"]
    E --> F

    style A fill:#5B2C6F,stroke:#321640,stroke-width:3px,color:#FFFFFF
    style B fill:#5B2C6F,stroke:#321640,stroke-width:3px,color:#FFFFFF
    style C fill:#B7791F,stroke:#7E5109,stroke-width:4px,color:#FFFFFF
    style D fill:#1E8449,stroke:#0E4D2A,stroke-width:3px,color:#FFFFFF
    style E fill:#1A5490,stroke:#0D2F52,stroke-width:3px,color:#FFFFFF
    style F fill:#1E8449,stroke:#0E4D2A,stroke-width:3px,color:#FFFFFF
```

---

## 五、LingoFuse 动态库部署

所有编译出的 EXE 运行时都需要 `LingoFuse64.dll`（Windows）或 `liblingofuse.so`（Linux）。该库由 LingoFuse 核心项目提供，不包含在本仓库中。

### 图 4：动态库部署两种方式

```mermaid
flowchart TB
    subgraph A["方式一：加入系统 PATH（推荐）"]
        A1["克隆 LingoFuse 仓库"] --> A2["将 Binary 目录加入 PATH"]
        A2 --> A3["所有 EXE 自动找到动态库"]
    end

    subgraph B["方式二：复制到 EXE 同目录"]
        B1["找到 LingoFuse64.dll"] --> B2["复制到 dist 目录"]
        B2 --> B3["所有 EXE 在该目录运行"]
    end

    style A fill:#D5F5E3,stroke:#1E8449,stroke-width:3px,color:#0E4D2A
    style B fill:#D6EAF8,stroke:#1F618D,stroke-width:3px,color:#0D2F52
```

### 5.1 推荐部署方法：加入系统 PATH

1. 克隆 LingoFuse 仓库（需 `--recursive` 拉取子模块）：

```bash
git clone --recursive https://github.com/PassByYou888/LingoFuse.git
```

2. 将 LingoFuse 的 `Binary` 目录（或包含 `LingoFuse64.dll` 的目录）加入系统 `PATH`：

   - **Windows（永久）**：系统属性 → 环境变量 → 编辑 `Path`，添加该目录。
   - **Windows（临时）**：
     ```powershell
     $env:PATH = "D:\LingoFuse\Binary;$env:PATH"
     ```
   - **Linux/macOS**：
     ```bash
     export PATH=/path/to/LingoFuse/Binary:$PATH
     ```

### 5.2 备选方案：复制到每个 EXE 目录

如果不想修改 PATH，可以将动态库复制到每个 EXE 所在目录（例如 `src\dist\`）。

### 5.3 ⚠️ 运行环境依赖

预编译 DLL 使用 **Visual Studio 2022** 编译，运行时需要安装 **VS2022 可再发行组件（VC++ Redistributable）**。

请从微软官方下载并安装对应架构的版本：

- [VC++ Redistributable for Visual Studio 2022 (x86/x64)](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist?view=msvc-170)

### 5.4 预编译包中的 DLL 清单

使用预编译包（`releases/tag/pre_build`）时，以下 DLL 已随包提供：

| 类别 | 文件 |
|------|------|
| LingoFuse 核心 | `LingoFuse32.dll` / `LingoFuse64.dll` |
| IPC 依赖 | `z_ipc_32.dll` / `z_ipc_64.dll`（及调试版 `z_ipc_32d.dll` / `z_ipc_64d.dll`） |
| 内存分配器 | `mimalloc32.dll` / `mimalloc64.dll` / `mimalloc-redirect.dll` / `mimalloc-redirect32.dll` |

---

## 六、常见问题

### Q1：运行 EXE 时提示 `Failed to load LingoFuse64.dll`

**原因**：动态库不在 PATH 或 EXE 同目录。

**解决**：

- 确保 `LingoFuse64.dll` 与 EXE 在同一目录，或已在系统 `PATH` 中。
- 检查动态库位数是否与 EXE 一致（64 位 vs 32 位）。
- 检查是否安装了 VC++ Redistributable。

### Q2：执行 `build_pascal_agent.bat` 时提示 `'lazbuild.exe' 不是内部或外部命令`

**原因**：Lazarus 没有加入系统 PATH。

**解决**：

- 按 1.3 节把 Lazarus 安装目录加入系统 PATH，然后**重新打开一个 PowerShell 窗口**。
- 或者：直接用 Lazarus IDE 打开 `.lpi` 文件，按 `Ctrl+F9` 编译。

**验证是否已修复**：

```powershell
lazbuild --version
```

能输出版本号即正常。

### Q3：PyInstaller 打包后运行报 `ModuleNotFoundError`

**原因**：某些模块未被打包。

**解决**：

- 检查项目的 `build_*.ps1` 脚本，它们已配置好所需参数。
- `llm_proxy_tool.exe` 需要 `--hidden-import language_middleware`（源码里是 `try/except` 导入，静态分析不可见）。
- `mcp_api_tool.exe` 需要 `--hidden-import language_middleware --hidden-import generate_agent_json`（`--generate-configs` 功能依赖后者）。
- **`llm_proxy` / `llm_proxy_tool` 不再需要 `--hidden-import requests`**——SSE 客户端已改为纯标准库 `http.client`。如你的构建脚本里仍保留该 flag，可以安全移除。
- `llm_common` 包用 `--collect-submodules llm_common` 收集，避免遗漏子模块。
- `lingofuse` 包（含 `json_repair\` 子模块）用 `--collect-submodules lingofuse` 收集。

### Q4：Pascal 编译报 `Can't find unit Z.Core`

**原因**：单元搜索路径未配置，或 git 子模块未初始化。

**解决**：

- 先执行 `git submodule update --init --recursive` 拉取 `zCore\`。
- 确保使用 `lazbuild`（或 Lazarus IDE）编译，因为 `.lpi` 中已配置单元搜索路径。
- 若手动调用 `fpc`，需手动指定 `-Fu` 路径，极易出错，请改用 `lazbuild`。

### Q5：编译的 EXE 体积过大

**解决**：

- Python 侧：可在 `build_*.ps1` 中使用 `--upx-dir` 参数启用 UPX 压缩（需先下载 UPX）。但 `--onefile` 模式本身会增大启动解压开销，若体积敏感，可改用 `--onedir` 模式。
- Pascal 侧：在 Lazarus 项目选项中开启「编译时优化」或使用 UPX 压缩。

### Q6：使用 `--generate-configs` 时找不到 `generate_agent_json` 模块

**解决**：

- 确保 `generate_agent_json.py` 在 `src\` 目录（与 `mcp_api_tool.py` 同目录）。
- 打包脚本 `build_mcp_api_tool.ps1` 已包含 `--hidden-import generate_agent_json`。

### Q7：`build_llm_service.ps1` 编译时找不到 `llama_cpp` 模块

**原因**：未安装 `llama-cpp-python`。

**解决**：

```powershell
# CPU 版本
pip install llama-cpp-python --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cpu

# 或 CUDA 版本（根据你的 CUDA 版本选择）
pip install llama-cpp-python --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cu124
```

> **注意**：`llama-cpp-python` 是 `llm_service.py` 的运行时依赖。打包 `llm_service.exe` **前** 必须在当前 Python 环境安装它。

### Q8：编译完成后，如何知道每个 EXE 的用途？

| EXE | 用途 |
|-----|------|
| `pascal_agent_service.exe` | 信标，管理所有工具注册 |
| `pascal_agent_api.exe` | 工具提供者示例 |
| `mcp_api_tool.exe` | MCP 网关（路径 A） |
| `mcp_api_proxy.exe` | stdio 调试代理 |
| `llm_service.exe` | 本地 LLM 推理服务（文本） |
| `llm_proxy.exe` | 纯文本代理，转发到外部 OpenAI 兼容后端（多模态转发） |
| **`llm_proxy_tool.exe`** | **转发 + 服务端侧工具执行（LTB，路径 B）** |
| `llm_test.exe` | 命令行 LLM 测试客户端 |
| `llm_tool_v3.exe` | Pascal GUI 演示客户端（演示 `llm_client_v3` 用法） |
| `bridge.exe` | HTTP 网关（可选） |
| `HealthCheck.exe` | 环境健康检查工具 |

**路径 A vs 路径 B 选哪个**：

- 客户端支持 MCP 工具（LM Studio、Claude Desktop 等） → 用 `mcp_api_tool.exe`
- 客户端只发 `generate`（部分 Pascal GUI、自研前端） → 用 `llm_proxy_tool.exe`

### Q9：如何编译 `llm_client_v3` / `llm_tool_v3`？

**A**：

- `llm_client_v3.pas` 是 **SDK 单元**，不需要单独编译——把它加入你的 Pascal 项目搜索路径，在 `uses` 段引用即可（详见 4.3 节）。
- `llm_tool_v3.lpi` 是一个完整的 Lazarus GUI 项目。
  - **有 PATH**：`lazbuild.exe -B .\llm_tool_v3.lpi`
  - **无 PATH**：用 Lazarus IDE 打开 `llm_tool_v3.lpi`，按 `Ctrl+F9`
- 编译前确保 git 子模块 `zCore\` 已初始化。

### Q10：代码生成器在哪里？如何编译？

**A**：pasAgent v3 仓库**不再包含**任何代码生成器（MCP-API 生成器）源码。

所有代码生成工具已独立到专用仓库，请一律访问：

### 👉 [https://github.com/PassByYou888/LingoFuse-Tools](https://github.com/PassByYou888/LingoFuse-Tools)

该仓库包含生成器源码、声明规范、使用手册与预编译包。

---

## 七、编译产物目录

最终编译后，建议将所有 EXE 和依赖动态库放在同一目录，以便分发：

- `src\dist/LingoFuse32.dll` — 从 LingoFuse 仓库复制或通过 PATH 提供
- `src\dist/LingoFuse64.dll`
- `src\dist/z_ipc_32.dll / z_ipc_64.dll` — IPC 依赖
- `src\dist/z_ipc_32d.dll / z_ipc_64d.dll` — 调试版（可选）
- `src\dist/mimalloc32.dll / mimalloc64.dll` — 内存分配器
- `src\dist/mimalloc-redirect.dll / mimalloc-redirect32.dll`
- `src\dist/pascal_agent_service.exe` — 信标
- `src\dist/pascal_agent_api.exe` — 工具提供者示例
- `src\dist/mcp_api_tool.exe` — MCP 网关（路径 A）
- `src\dist/mcp_api_proxy.exe` — MCP stdio 调试代理
- `src\dist/llm_service.exe` — 本地推理（文本）
- `src\dist/llm_proxy.exe` — 纯文本代理
- `src\dist/llm_proxy_tool.exe` — LTB（路径 B）
- `src\dist/llm_test.exe` — CLI 测试客户端
- `src\dist/llm_tool_v3.exe` — Pascal GUI 演示客户端（可选）
- `src\dist/bridge.exe` — HTTP 桥接（可选）
- `src\dist/HealthCheck.exe` — 环境健康检查
- `src\dist/NVIDIA-Nemotron-3-Nano-Omni-30B-A3B-Reasoning-UD-IQ4_XS.gguf` — 可选，用于 llm_service
- `src\dist/mmproj-F16.gguf` — 可选，VLM 视觉编码器（后端加载）
- `src\dist/(配置文件、文档等)`

> **提示**：
> - `mcp_api_proxy.exe` 在 stdio 调试模式下作为独立的代理进程使用，需要与 `mcp_api_tool.exe` 位于同一目录；它与 `mcp_api_tool.exe` 会一起被 `build_mcp_api_tool.ps1` 打包。
> - `llm_tool_v3.exe` 是 **Pascal GUI 程序**，与 Python 打包脚本无关，需通过 `lazbuild` 或 Lazarus IDE 单独编译。
> - **MCP-API 生成器**（如 `code_decl_to_mcp.exe`）**不在本仓库**，请从 [LingoFuse-Tools](https://github.com/PassByYou888/LingoFuse-Tools) 仓库获取。

---

## 八、相关文档

### 根目录文档

| 文档 | 说明 |
|------|------|
| `readme.md` | 项目总览与四大核心应用组件 |
| `Pascal_Integration_Guide.md` | Pascal 开发者切入指南 |
| `llms.txt` | 面向 AI 助手的项目速览 |
| `LICENSE` | MIT 许可证 |

### `src` 目录文档

| 文档 | 说明 |
|------|------|
| `src/LingoFuse_LLM_Ecosystem_User_Guide.md` | 生态总览（四大应用组件 + 两条路径） |
| `src/LingoFuse_LLM_Service_CLI_guide.md` | `llm_service.exe` 命令行手册 |
| `src/LingoFuse_LLM_Proxy_CLI_Guide.md` | `llm_proxy.exe` 命令行手册 |
| `src/LingoFuse_LLM_Proxy_Tool_CLI_Guide.md` | `llm_proxy_tool.exe`（LTB）命令行手册 |
| `src/LingoFuse_LLM_Proxy_Compatibility_Guide.md` | 250+ 后端兼容清单 |
| `src/LingoFuse_Pascal_Complete_Guide.md` | Pascal 核心层完整指南（含踩坑知识库） |
| `src/llm_client_v3.md` | Pascal 客户端 SDK 文档 |
| `src/llm_client_v3_Structured_Output_Learning_Guide.md` | Structured Output 完整学习指南 |
| `src/QUICK_START_LLM_STACK.md` | LLM 栈快速上手 |
| `src/NVIDIA-Nemotron-3-Nano-Omni-30B-A3B-Reasoning-UD-IQ4_XS.md` | 推荐模型下载与部署 |
| `src/pascal_agent_api_ref_json.md` | `agent_main` / `register_agent` JSON 结构详解 |
| `src/lingofuse/Bridge_User_Guide.md` | HTTP 桥接网关使用指南 |

### MCP-API 生成器文档

> ⚠️ **MCP-API 代码生成工具已独立到专用仓库，请一律访问：**
>
> ### 👉 [https://github.com/PassByYou888/LingoFuse-Tools](https://github.com/PassByYou888/LingoFuse-Tools)

---

**文档版本**：V5.1（脚本优先 · PATH 前置版——全文改为“运行脚本，不手敲命令”；新增 1.3 节强调 Lazarus 加入 PATH 的前置条件；Pascal 编译章节新增“有 PATH / 无 PATH”两条路径；移除代码生成器源码章节）
**维护者**：LingoFuse-pasAgent 团队
**反馈**：问题提 Issue，急事加 Q（600585）
