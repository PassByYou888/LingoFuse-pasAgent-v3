# ASR 听写润色客户端（asr_polish.py）

`src/asr_polish.py` 是 `LingoFuse-pasAgent-v3` 自带的“中文听写润色”小客户端：把一段 ASR/听写原始文本通过 LingoFuse 交给正在运行的 pasAgent v3 LLM 服务（`llm_service` / `llm_proxy` / `llm_proxy_tool`），只返回润色后的正文。

它同时是独立开源项目 **zASR-zh-context**（中文听写后处理工作台）第四阶段“可选 LLM 润色”的默认连接器。两个项目各自独立发布，只通过 LingoFuse 端点与 JSON 结果契约连接，不做代码拷贝。

## 适合谁

- 已有 `LingoFuse-pasAgent-v3` 的 LLM 服务，想把它当成“中文听写润色器”单独使用的开发者；
- 使用 `zASR-zh-context` 做中文转写后处理，希望额外开启 LLM 书面化润色的用户；
- 想把“一段口语文本重新整理成通顺书面文本”接入自己程序的 Python / Pascal 开发者。

## 依赖与前提

- 本仓库的 `lingofuse` 包与 LingoFuse 运行时（`LingoFuse64.dll` 等，按本仓库快速上手配置）；
- 已启动一个 pasAgent v3 LLM 服务，默认端点 `ipc:llm_service`、应用名 `LLM_Service`：
  - 本地离线：`python -X utf8 src/llm_service.py --model-path <模型.gguf> --endpoint ipc:llm_service --app-name LLM_Service`
  - 转发 LM Studio 等：`python -X utf8 src/llm_proxy.py --backend-url http://127.0.0.1:1234/v1`
  - 服务端工具桥：`src/llm_proxy_tool.py`

> 三个 LLM 服务端默认共用 `ipc:llm_service`，同一时刻只运行一个；要共存需分别指定不同的 `--endpoint` 与 `--app-name`。

## 命令行用法

```powershell
# 最简：直接传入一段听写文本
python -X utf8 src/asr_polish.py --text "嗯，那个，预算五万元，周三下午三点半开会"

# 会议记录风格 + 参考上下文
python -X utf8 src/asr_polish.py `
  --text "我们下周要接入智谱清言和通义听悟，预算50000元，周三下午3点半开会。" `
  --context "项目：智谱清言接入与通义听悟对比，飞书妙记整理会议。" `
  --style meeting

# 从文件读取，并把纯 JSON 结果写到文件（推荐给程序集成）
python -X utf8 src/asr_polish.py --file 识别结果.txt --style dictation --result-file result.json

# 指定其他端点/应用名
python -X utf8 src/asr_polish.py --text "..." --endpoint ipc:llm_service --server-app LLM_Service
```

参数：

- `--text / --file / stdin`：待润色文本，三选一。
- `--context`：参考上下文（专名、话题、会议背景），最多取前 2000 字；只用于统一专名与理解话题，禁止据此编造。
- `--style`：`dictation`（忠实听写整理，默认）、`meeting`（会议记录）、`note`（精简笔记）。
- `--endpoint`（默认 `ipc:llm_service`）、`--server-app`（默认 `LLM_Service`）、`--notify-api`（默认 `llm_stream`）。
- `--timeout`：超时毫秒，默认 180000。
- `--thinking`：请求模型开启思考模式（默认关闭；即使开启，`think` 段也不会进入润色正文）。
- `--json`：把结果 JSON 输出到 stdout；注意 LingoFuse 原生运行库可能先打印连接日志，程序集成推荐用 `--result-file`。
- `--result-file <路径>`：把纯 JSON 结果写入文件，stdout 只保留普通文本或由调用方重定向。

JSON 结果字段：`ok`、`error`、`text`（润色正文）、`raw_text`、`provider`、`endpoint`、`server_app`、`finish_reason`、`elapsed_ms`。

## 提示词约束

`asr_polish.py` 内置了保守的中文听写润色系统提示词：

- 只做去赘词、顺句、补标点与局部通顺化，不改人称、语气和核心意思；
- 禁止添加原文没有的事实、人名、地名、机构名、数字、日期、单位、评价或结论；
- 保留所有专有名词、英文缩写、数字、金额、时间和单位，保留已有阿拉伯数字写法；
- 不合并、拆分或跨分句搬移信息，不改变原句逻辑关系与主语归属；
- 只输出正文，不输出解释、标题、Markdown 代码块或思维过程。

## 与 zASR-zh-context 的连接方式

zASR-zh-context 的 `zasr_zh/llm_polish.py` 在开启 LLM 润色时，会用子进程调用本脚本并传入 `--file / --context / --style / --endpoint / --server-app / --timeout / --result-file`，读取 JSON 结果后再做二次防编造护栏；护栏不通过或调用失败时自动保留 zASR 的确定性润色结果。

zASR 侧开启示例：

```powershell
python -X utf8 -m zasr_zh `
  --text "嗯，那个，预算五万元，周三下午三点半开会" `
  --llm-polish --llm-provider pasagent --pasagent-root <本仓库根目录> --llm-style dictation
```

详细对接、护栏规则与真实联调证据见 zASR-zh-context 仓库的 `docs/LLM润色与PascalAgentV3对接.md`。

## 已知边界

- 本地 GGUF 在 CPU 上运行 4B 模型单次约十余秒；更大模型更慢，建议使用 GPU 版 `llama-cpp-python` 或 `llm_proxy` 转发到已加速后端。
- 4B 级小模型仍可能改变分句逻辑关系（把后一句话题并入前一句）；需要更高能力模型与人工复核。
- 本工具只做文本润色，不做语音识别，也不包含 ASR 模型权重。

## 相关项目

- LingoFuse-pasAgent-v3：https://github.com/PassByYou888/LingoFuse-pasAgent-v3
- zASR-zh-context（GitHub）：https://github.com/PassByYou888/zASR-zh-context
- zASR-zh-context（Gitee）：https://gitee.com/passbyyou888/zASR-zh-context