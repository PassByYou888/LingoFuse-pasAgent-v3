# LingoFuse-pasAgent-v3 可用大模型（ModelScope PassByYou888）

> 仓库：https://github.com/PassByYou888/LingoFuse-pasAgent-v3 ｜ 更新：2026-12-25 ｜ 适用模型：18 个
>
> 本文件由 Z 系通用大模型库存档同一数据源（zmodels.json）生成。网站存档：https://zpascal.net/models.html ｜ ModelScope 总档案：https://www.modelscope.cn/datasets/PassByYou888/z-model-library-archive

## 怎么用这份清单

- 本项目需要的大模型全部由 PassByYou888 托管在 ModelScope；下面逐个写明「在本项目中的作用」「原始发源地（上游）」「许可」与「下载命令」。
- 每个模型仓根目录的 ARCHIVE.md 是同一份单模型存档；总档案数据集为 PassByYou888/z-model-library-archive。
- 模型是可选后端 / 候选能力，本项目代码不强制绑定某一个模型；默认与候选口径见各条作用说明。

## 模型快速索引

- `qwen3-4b-instruct-2507-gguf` — 语言大模型（6.31 GiB）
- `nomic-embed-text-v1.5-gguf` — 文本向量（401.0 MiB）
- `bge-m3-gguf` — 文本向量（1022.7 MiB）
- `qwen3-embedding-0.6b-gguf` — 文本向量（1.71 GiB）
- `qwen3-8b-gguf` — 语言大模型（4.68 GiB）
- `qwen3-0.6b-gguf` — 语言大模型（609.8 MiB）
- `qwen2.5-coder-7b-instruct-gguf` — 代码大模型（4.36 GiB）
- `dolphin-cn-dialect-base` — 语音转文字（426.7 MiB）
- `dolphin-small` — 语音转文字（1.39 GiB）
- `tele-speech-asr1.0-base` — 语音转文字（1.34 GiB）
- `seaco-paraformer-large` — 语音转文字（951.9 MiB）
- `belle-whisper-large-v3-turbo-zh-ct2` — 语音转文字（779.9 MiB）
- `m2m100-418m-ct2-int8` — 机器翻译（471.4 MiB）
- `m2m100-1.2b-ct2-int8` — 机器翻译（1.17 GiB）
- `opus-mt-ja-zh-ct2-int8` — 机器翻译（79.7 MiB）
- `opus-mt-zh-ja-ct2` — 机器翻译（404.0 MiB）
- `opus-mt-zh-de-ct2` — 机器翻译（152.4 MiB）
- `opus-mt-de-zh-ct2` — 机器翻译（149.1 MiB）

## 模型清单与在本项目中的作用

### 1. Qwen3-4B-Instruct-2507 GGUF（Z 系语言大模型）

- ModelScope 仓库：[PassByYou888/qwen3-4b-instruct-2507-gguf](https://www.modelscope.cn/models/PassByYou888/qwen3-4b-instruct-2507-gguf)
- 在本项目的作用：默认本地大模型（llm_proxy 默认后端 http://127.0.0.1:1234/v1，支持工具调用）
- 模型作用（通用）：中文优先的本地 4B 语言大模型，Q8_0 质量档 + Q4_K_M 轻量档；支持工具调用（tool_calls），是 LingoFuse pasAgent v3 与 Z-AgentHub 本地 Provider 的默认模型。
- 任务类型 / 批次：语言大模型（Language Model (LLM)） · 第 1 批 · 2 个文件 · 6.31 GiB
- 原始发源地（上游）：Qwen3-4B-Instruct-2507 — https://www.modelscope.cn/models/unsloth/Qwen3-4B-Instruct-2507-GGUF
- 许可：Apache-2.0（可商用）
- 下载：`modelscope download --model PassByYou888/qwen3-4b-instruct-2507-gguf --local_dir ./models/qwen3-4b-instruct-2507-gguf`
- 单模型存档：https://www.modelscope.cn/models/PassByYou888/qwen3-4b-instruct-2507-gguf ｜ 模型仓 ARCHIVE.md ｜ 总档案 models/qwen3-4b-instruct-2507-gguf.md

### 2. nomic-embed-text-v1.5 GGUF（Z 系文本向量模型）

- ModelScope 仓库：[PassByYou888/nomic-embed-text-v1.5-gguf](https://www.modelscope.cn/models/PassByYou888/nomic-embed-text-v1.5-gguf)
- 在本项目的作用：LM Studio 默认嵌入模型（768 维），Agent 记忆检索
- 模型作用（通用）：LM Studio 默认嵌入模型的 GGUF 版本（Q8_0 146 MB / f16 274 MB），768 维文本向量，用于本地 RAG、语义检索与 Z-AgentHub 记忆检索。
- 任务类型 / 批次：文本向量（Text Embedding） · 第 1 批 · 2 个文件 · 401.0 MiB
- 原始发源地（上游）：nomic-embed-text-v1.5 — https://www.modelscope.cn/models/nomic-ai/nomic-embed-text-v1.5-GGUF
- 许可：Apache-2.0（可商用）
- 下载：`modelscope download --model PassByYou888/nomic-embed-text-v1.5-gguf --local_dir ./models/nomic-embed-text-v1.5-gguf`
- 单模型存档：https://www.modelscope.cn/models/PassByYou888/nomic-embed-text-v1.5-gguf ｜ 模型仓 ARCHIVE.md ｜ 总档案 models/nomic-embed-text-v1.5-gguf.md

### 3. bge-m3 GGUF（Z 系中文文本向量模型）

- ModelScope 仓库：[PassByYou888/bge-m3-gguf](https://www.modelscope.cn/models/PassByYou888/bge-m3-gguf)
- 在本项目的作用：中文 Agent 记忆检索嵌入
- 模型作用（通用）：中文优先的多语言向量模型 bge-m3 的 GGUF 版，1024 维向量，支持稠密/稀疏/多向量检索，是中文 RAG 的首选本地嵌入模型。
- 任务类型 / 批次：文本向量（Text Embedding） · 第 1 批 · 2 个文件 · 1022.7 MiB
- 原始发源地（上游）：bge-m3 — https://www.modelscope.cn/models/gpustack/bge-m3-GGUF
- 许可：MIT（可商用）
- 下载：`modelscope download --model PassByYou888/bge-m3-gguf --local_dir ./models/bge-m3-gguf`
- 单模型存档：https://www.modelscope.cn/models/PassByYou888/bge-m3-gguf ｜ 模型仓 ARCHIVE.md ｜ 总档案 models/bge-m3-gguf.md

### 4. Qwen3-Embedding-0.6B GGUF（多语种文本向量）

- ModelScope 仓库：[PassByYou888/qwen3-embedding-0.6b-gguf](https://www.modelscope.cn/models/PassByYou888/qwen3-embedding-0.6b-gguf)
- 在本项目的作用：Agent 长期记忆与工具/文档检索的向量后端
- 模型作用（通用）：0.6B 多语种文本向量模型：Q8_0（610 MiB）+ f16（1142 MiB）；支持中文、英文、代码等 100+ 语种，输出 1024 维向量（可按需截断到 32~1024 维），最长 32k token。
- 任务类型 / 批次：文本向量（Text Embedding） · 第 2 批 · 2 个文件 · 1.71 GiB
- 原始发源地（上游）：Qwen/Qwen3-Embedding-0.6B（官方 GGUF：Qwen/Qwen3-Embedding-0.6B-GGUF） — https://www.modelscope.cn/models/Qwen/Qwen3-Embedding-0.6B-GGUF
- 许可：Apache-2.0（可商用）
- 下载：`modelscope download --model PassByYou888/qwen3-embedding-0.6b-gguf --local_dir ./models/qwen3-embedding-0.6b-gguf`
- 单模型存档：https://www.modelscope.cn/models/PassByYou888/qwen3-embedding-0.6b-gguf ｜ 模型仓 ARCHIVE.md ｜ 总档案 models/qwen3-embedding-0.6b-gguf.md

### 5. Qwen3-8B GGUF（Z 系语言大模型质量档）

- ModelScope 仓库：[PassByYou888/qwen3-8b-gguf](https://www.modelscope.cn/models/PassByYou888/qwen3-8b-gguf)
- 在本项目的作用：复杂工具调用与长对话后端
- 模型作用（通用）：8B 参数中文优先语言大模型（128k 上下文，支持 thinking / non-thinking 与工具调用），Q4_K_M 量化约 4.68 GiB：比 qwen3-4b-instruct-2507 更强的推理与代码能力，是 Z 系本地语言大模型质量档。
- 任务类型 / 批次：语言大模型（Language Model (LLM)） · 第 2 批 · 1 个文件 · 4.68 GiB
- 原始发源地（上游）：Qwen/Qwen3-8B（GGUF 量化：unsloth/Qwen3-8B-GGUF） — https://www.modelscope.cn/models/unsloth/Qwen3-8B-GGUF
- 许可：Apache-2.0（可商用）
- 下载：`modelscope download --model PassByYou888/qwen3-8b-gguf --local_dir ./models/qwen3-8b-gguf`
- 单模型存档：https://www.modelscope.cn/models/PassByYou888/qwen3-8b-gguf ｜ 模型仓 ARCHIVE.md ｜ 总档案 models/qwen3-8b-gguf.md

### 6. Qwen3-0.6B GGUF（Z 系超轻量语言大模型）

- ModelScope 仓库：[PassByYou888/qwen3-0.6b-gguf](https://www.modelscope.cn/models/PassByYou888/qwen3-0.6b-gguf)
- 在本项目的作用：边缘设备 / 低配机轻量 Agent 后端
- 模型作用（通用）：0.6B 参数超轻量语言大模型（32k 上下文）：Q8_0 约 610 MiB，CPU 毫秒级响应；适合意图分类、路由、槽位提取、文本改写等轻任务，不适合复杂推理。
- 任务类型 / 批次：语言大模型（Language Model (LLM)） · 第 2 批 · 1 个文件 · 609.8 MiB
- 原始发源地（上游）：Qwen/Qwen3-0.6B（GGUF 量化：unsloth/Qwen3-0.6B-GGUF） — https://www.modelscope.cn/models/unsloth/Qwen3-0.6B-GGUF
- 许可：Apache-2.0（可商用）
- 下载：`modelscope download --model PassByYou888/qwen3-0.6b-gguf --local_dir ./models/qwen3-0.6b-gguf`
- 单模型存档：https://www.modelscope.cn/models/PassByYou888/qwen3-0.6b-gguf ｜ 模型仓 ARCHIVE.md ｜ 总档案 models/qwen3-0.6b-gguf.md

### 7. Qwen2.5-Coder-7B-Instruct GGUF（Z 系代码大模型）

- ModelScope 仓库：[PassByYou888/qwen2.5-coder-7b-instruct-gguf](https://www.modelscope.cn/models/PassByYou888/qwen2.5-coder-7b-instruct-gguf)
- 在本项目的作用：写代码 / 改脚本 / 生成 Pascal·Python·C++ 的工具调用后端
- 模型作用（通用）：代码专用 7B 指令大模型（Qwen2.5-Coder-7B-Instruct，Q4_K_M 量化约 4.36 GiB，32K 上下文）：支持 92+ 编程语言（含 Pascal / C / C++ / Python / Rust / C# 等），Code 能力显著强于同尺寸通用模型；llama.cpp / LM Studio 直接加载。
- 任务类型 / 批次：代码大模型（Code LLM） · 第 3 批 · 1 个文件 · 4.36 GiB
- 原始发源地（上游）：Qwen/Qwen2.5-Coder-7B-Instruct-GGUF（qwen2.5-coder-7b-instruct-q4_k_m.gguf） — https://www.modelscope.cn/models/Qwen/Qwen2.5-Coder-7B-Instruct-GGUF
- 许可：Apache-2.0（可商用）
- 下载：`modelscope download --model PassByYou888/qwen2.5-coder-7b-instruct-gguf --local_dir ./models/qwen2.5-coder-7b-instruct-gguf`
- 单模型存档：https://www.modelscope.cn/models/PassByYou888/qwen2.5-coder-7b-instruct-gguf ｜ 模型仓 ARCHIVE.md ｜ 总档案 models/qwen2.5-coder-7b-instruct-gguf.md

### 8. Dolphin-CN-Dialect-base 中文方言语音识别

- ModelScope 仓库：[PassByYou888/dolphin-cn-dialect-base](https://www.modelscope.cn/models/PassByYou888/dolphin-cn-dialect-base)
- 在本项目的作用：方言语音输入候选
- 模型作用（通用）：Dataocean AI 与清华 2026 年发布（arXiv:2605.08961）的 Dolphin-CN-Dialect 轻量档 base（约 427 MiB）：面向中文 21 种方言与口音，支持热词定制，补 Z 系方言中文 ASR 的空白。
- 任务类型 / 批次：语音转文字（Speech-to-Text (ASR)） · 第 4 批 · 5 个文件 · 426.7 MiB
- 原始发源地（上游）：DataoceanAI/Dolphin-CN-Dialect-base — https://www.modelscope.cn/models/DataoceanAI/Dolphin-CN-Dialect-base
- 许可：Apache-2.0（可商用）
- 下载：`modelscope download --model PassByYou888/dolphin-cn-dialect-base --local_dir ./models/dolphin-cn-dialect-base`
- 单模型存档：https://www.modelscope.cn/models/PassByYou888/dolphin-cn-dialect-base ｜ 模型仓 ARCHIVE.md ｜ 总档案 models/dolphin-cn-dialect-base.md

### 9. Dolphin-small 东方多语 + 中文方言语音识别

- ModelScope 仓库：[PassByYou888/dolphin-small](https://www.modelscope.cn/models/PassByYou888/dolphin-small)
- 在本项目的作用：多语语音输入候选
- 模型作用（通用）：Dolphin 多语多任务 ASR 的 small 档（arXiv:2503.20212，约 1.42 GiB）：支持东亚 / 南亚 / 东南亚 / 中东 40 种东方语言与 22 种中文方言，带标点与语种 / 地区提示。
- 任务类型 / 批次：语音转文字（Speech-to-Text (ASR)） · 第 4 批 · 7 个文件 · 1.39 GiB
- 原始发源地（上游）：DataoceanAI/Dolphin-small — https://www.modelscope.cn/models/DataoceanAI/Dolphin-small
- 许可：Apache-2.0（上游 HF 仓 DataoceanAI/Dolphin-small 标注 apache-2.0；ModelScope 许可字段为空，按上游口径填写）（可商用）
- 许可注意：本仓许可按上游 HF 仓 DataoceanAI/Dolphin-small 的 apache-2.0 填写（ModelScope 元数据 License 字段为空）。商用前请再核对 Dataocean AI 官方仓库。
- 下载：`modelscope download --model PassByYou888/dolphin-small --local_dir ./models/dolphin-small`
- 单模型存档：https://www.modelscope.cn/models/PassByYou888/dolphin-small ｜ 模型仓 ARCHIVE.md ｜ 总档案 models/dolphin-small.md

### 10. TeleSpeech-ASR1.0-base 方言语音识别

- ModelScope 仓库：[PassByYou888/tele-speech-asr1.0-base](https://www.modelscope.cn/models/PassByYou888/tele-speech-asr1.0-base)
- 在本项目的作用：方言语音输入候选
- 模型作用（通用）：中国电信 TeleAI 星辰语音大模型 1.0 的 base 档（约 1.34 GiB）：30 万小时无标注多方言预训练，支持粤语、上海话、四川话、温州话等 30 种方言；本仓只取 base.pt 轻量档，未收 large 与 kespeech 档。
- 任务类型 / 批次：语音转文字（Speech-to-Text (ASR)） · 第 4 批 · 3 个文件 · 1.34 GiB
- 原始发源地（上游）：TeleAI/TeleSpeech-ASR1.0 — https://www.modelscope.cn/models/TeleAI/TeleSpeech-ASR1.0
- 许可：Apache-2.0（可商用）
- 下载：`modelscope download --model PassByYou888/tele-speech-asr1.0-base --local_dir ./models/tele-speech-asr1.0-base`
- 单模型存档：https://www.modelscope.cn/models/PassByYou888/tele-speech-asr1.0-base ｜ 模型仓 ARCHIVE.md ｜ 总档案 models/tele-speech-asr1.0-base.md

### 11. Seaco-Paraformer-large 中文热词语音识别

- ModelScope 仓库：[PassByYou888/seaco-paraformer-large](https://www.modelscope.cn/models/PassByYou888/seaco-paraformer-large)
- 在本项目的作用：语音输入热词偏置
- 模型作用（通用）：FunASR Seaco-Paraformer-large（约 944 MiB）：5 万小时工业级普通话数据训练，支持热词定制（人名、术语、专有名词）与上下文偏置；补 zASR 已有 Paraformer-GGUF 之外的官方 PyTorch 大档热词 ASR。
- 任务类型 / 批次：语音转文字（Speech-to-Text (ASR)） · 第 4 批 · 6 个文件 · 951.9 MiB
- 原始发源地（上游）：iic/speech_seaco_paraformer_large_asr_nat-zh-cn-16k-common-vocab8404-pytorch — https://www.modelscope.cn/models/iic/speech_seaco_paraformer_large_asr_nat-zh-cn-16k-common-vocab8404-pytorch
- 许可：Apache-2.0（可商用）
- 下载：`modelscope download --model PassByYou888/seaco-paraformer-large --local_dir ./models/seaco-paraformer-large`
- 单模型存档：https://www.modelscope.cn/models/PassByYou888/seaco-paraformer-large ｜ 模型仓 ARCHIVE.md ｜ 总档案 models/seaco-paraformer-large.md

### 12. Belle-Whisper-large-v3-turbo-zh CT2 int8 中文语音识别

- ModelScope 仓库：[PassByYou888/belle-whisper-large-v3-turbo-zh-ct2](https://www.modelscope.cn/models/PassByYou888/belle-whisper-large-v3-turbo-zh-ct2)
- 在本项目的作用：中文语音输入
- 模型作用（通用）：BELLE-2 中文增强 Whisper-large-v3-turbo（公开评测中文 CER 显著优于原始 turbo）的 faster-whisper CTranslate2 int8 版本（约 780 MiB）：CPU 即可跑，补 Z 系“专攻中文识别的 Whisper 权重”。
- 任务类型 / 批次：语音转文字（Speech-to-Text (ASR)） · 第 4 批 · 5 个文件 · 779.9 MiB
- 原始发源地（上游）：wolfofbackstreet/faster-whisper-belle-whisper-large-v3-turbo-zh-ct2-int8（基座 BELLE-2/Belle-whisper-large-v3-turbo-zh） — https://huggingface.co/wolfofbackstreet/faster-whisper-belle-whisper-large-v3-turbo-zh-ct2-int8
- 许可：Apache-2.0（基座 BELLE-whisper-large-v3-turbo-zh 为 Apache-2.0，转换仓同标注）（可商用）
- 下载：`modelscope download --model PassByYou888/belle-whisper-large-v3-turbo-zh-ct2 --local_dir ./models/belle-whisper-large-v3-turbo-zh-ct2`
- 单模型存档：https://www.modelscope.cn/models/PassByYou888/belle-whisper-large-v3-turbo-zh-ct2 ｜ 模型仓 ARCHIVE.md ｜ 总档案 models/belle-whisper-large-v3-turbo-zh-ct2.md

### 13. M2M100-418M CT2 int8 多语翻译

- ModelScope 仓库：[PassByYou888/m2m100-418m-ct2-int8](https://www.modelscope.cn/models/PassByYou888/m2m100-418m-ct2-int8)
- 在本项目的作用：离线多语文本互译
- 模型作用（通用）：Meta M2M100-418M 的 CTranslate2 int8 版本（约 471 MiB，速度优先档）：支持 100 种语言间直接翻译，补 CTranslate2-LF 现有 OPUS-MT 只有英↔中方向的空白（中↔日 / 韩 / 法 / 德 / 俄 / 西 / 阿等）。
- 任务类型 / 批次：机器翻译（Machine Translation） · 第 4 批 · 4 个文件 · 471.4 MiB
- 原始发源地（上游）：JustFrederik/m2m_100_418m_ct2_int8（基座 facebook/m2m100_418M） — https://huggingface.co/JustFrederik/m2m_100_418m_ct2_int8
- 许可：MIT（可商用）
- 下载：`modelscope download --model PassByYou888/m2m100-418m-ct2-int8 --local_dir ./models/m2m100-418m-ct2-int8`
- 单模型存档：https://www.modelscope.cn/models/PassByYou888/m2m100-418m-ct2-int8 ｜ 模型仓 ARCHIVE.md ｜ 总档案 models/m2m100-418m-ct2-int8.md

### 14. M2M100-1.2B CT2 int8 多语翻译

- ModelScope 仓库：[PassByYou888/m2m100-1.2b-ct2-int8](https://www.modelscope.cn/models/PassByYou888/m2m100-1.2b-ct2-int8)
- 在本项目的作用：离线多语文本互译
- 模型作用（通用）：Meta M2M100-1.2B 的 CTranslate2 int8 版本（约 1.17 GiB，质量优先档）：100 语种互译，与 418M 档互补。上游取 ModelScope 社区镜像 xuzhiguo/m2m100-1.2B-ct2-int8（自述与 jncraton 转换仓文件一致、未改动）。
- 任务类型 / 批次：机器翻译（Machine Translation） · 第 4 批 · 5 个文件 · 1.17 GiB
- 原始发源地（上游）：xuzhiguo/m2m100-1.2B-ct2-int8（ModelScope 社区镜像，文件同 jncraton/m2m100_1.2B-ct2-int8@e50078d；基座 facebook/m2m100_1.2B） — https://www.modelscope.cn/models/xuzhiguo/m2m100-1.2B-ct2-int8
- 许可：MIT（ModelScope 镜像 xuzhiguo 仓声明 MIT License）（可商用）
- 许可注意：上游说明：原定上游 JustFrederik/m2m_100_1.2b_ct2_int8 的 model.bin 直传 ModelScope LFS 两次在约 43 分钟被服务端断开（单连接超时），故改用 ModelScope 已有同格式镜像 xuzhiguo/m2m100-1.2B-ct2-int8（声明 MIT License；其自述文件与 HF jncraton/m2m100_1.2B-ct2-int8@e50078d 逐字节一致）。与 418M 档的差异：词表文件为 shared_vocabulary.json（非 .txt）、分词模型命名为 sentencepiece.bpe.model（内容与 418M 的 spm.128k.model 相同）。
- 下载：`modelscope download --model PassByYou888/m2m100-1.2b-ct2-int8 --local_dir ./models/m2m100-1.2b-ct2-int8`
- 单模型存档：https://www.modelscope.cn/models/PassByYou888/m2m100-1.2b-ct2-int8 ｜ 模型仓 ARCHIVE.md ｜ 总档案 models/m2m100-1.2b-ct2-int8.md

### 15. OPUS-MT ja→zh CT2 int8 日译中

- ModelScope 仓库：[PassByYou888/opus-mt-ja-zh-ct2-int8](https://www.modelscope.cn/models/PassByYou888/opus-mt-ja-zh-ct2-int8)
- 在本项目的作用：离线日文资料翻译候选
- 模型作用（通用）：OPUS-MT 日→中方向（约 80 MiB）的 CTranslate2 int8 转换，补 CTranslate2-LF 现有 en↔zh 之外的日译中方向。⚠ 转换仓声明 MIT 但上游源仓在镜像站 404，来源与许可待人工复核后再用于商用。
- 任务类型 / 批次：机器翻译（Machine Translation） · 第 4 批 · 5 个文件 · 79.7 MiB
- 原始发源地（上游）：guxiangzhuier/opus-mt-ja-zh-ct2-int8（社区转换；上游原仓 Helsinki-NLP/opus-mt-ja-zh 在镜像站已不可达） — https://huggingface.co/guxiangzhuier/opus-mt-ja-zh-ct2-int8
- 许可：MIT（转换仓声明；上游源仓不可达，许可待复核）（可商用）
- 许可注意：⚠ 来源与许可待复核：转换仓 guxiangzhuier/opus-mt-ja-zh-ct2-int8 声明 MIT，但其上游 Helsinki-NLP/opus-mt-ja-zh 在镜像站返回 404，无法独立核对基座许可。建议仅先用于非商用验证；商用请改用 M2M100（MIT）覆盖 ja→zh，或自行核对上游许可。
- 下载：`modelscope download --model PassByYou888/opus-mt-ja-zh-ct2-int8 --local_dir ./models/opus-mt-ja-zh-ct2-int8`
- 单模型存档：https://www.modelscope.cn/models/PassByYou888/opus-mt-ja-zh-ct2-int8 ｜ 模型仓 ARCHIVE.md ｜ 总档案 models/opus-mt-ja-zh-ct2-int8.md

### 16. OPUS-MT tc-big zh→ja CT2 fp16 中译日

- ModelScope 仓库：[PassByYou888/opus-mt-zh-ja-ct2](https://www.modelscope.cn/models/PassByYou888/opus-mt-zh-ja-ct2)
- 在本项目的作用：离线中译日文档翻译
- 模型作用（通用）：Helsinki-NLP OPUS-MT tc-big 中→日翻译模型的 CTranslate2 float16 版本（约 404 MiB）：多语种扩展大版，中文段落译文明显优于 tacl 小模型；CC-BY-4.0 可商用需署名。
- 任务类型 / 批次：机器翻译（Machine Translation） · 第 4 批 · 7 个文件 · 404.0 MiB
- 原始发源地（上游）：ooeoeo/opus-mt-tc-big-zh-ja-ct2-float16（基座 Helsinki-NLP/opus-mt-tc-big-zh-ja） — https://huggingface.co/ooeoeo/opus-mt-tc-big-zh-ja-ct2-float16
- 许可：CC-BY-4.0（基座 Helsinki-NLP/opus-mt-tc-big-zh-ja 为 CC-BY-4.0；转换仓标 apache-2.0，本仓以基座许可为准）（可商用）
- 许可注意：本仓按基座 Helsinki-NLP/opus-mt-tc-big-zh-ja 的 CC-BY-4.0 授权标注（转换仓 ooeoeo 自标 apache-2.0，以基座为准）。可商用，但再分发 / 对外服务须署名 Helsinki-NLP / OPUS-MT 并附许可链接。
- 下载：`modelscope download --model PassByYou888/opus-mt-zh-ja-ct2 --local_dir ./models/opus-mt-zh-ja-ct2`
- 单模型存档：https://www.modelscope.cn/models/PassByYou888/opus-mt-zh-ja-ct2 ｜ 模型仓 ARCHIVE.md ｜ 总档案 models/opus-mt-zh-ja-ct2.md

### 17. OPUS-MT zh→de CT2 fp16 中译德

- ModelScope 仓库：[PassByYou888/opus-mt-zh-de-ct2](https://www.modelscope.cn/models/PassByYou888/opus-mt-zh-de-ct2)
- 在本项目的作用：离线中德文档翻译
- 模型作用（通用）：Helsinki-NLP OPUS-MT 中→德翻译模型的 CTranslate2 float16 版本（约 152 MiB），补 CTranslate2-LF 中→德方向。
- 任务类型 / 批次：机器翻译（Machine Translation） · 第 4 批 · 7 个文件 · 152.4 MiB
- 原始发源地（上游）：ooeoeo/opus-mt-zh-de-ct2-float16（基座 Helsinki-NLP/opus-mt-zh-de） — https://huggingface.co/ooeoeo/opus-mt-zh-de-ct2-float16
- 许可：Apache-2.0（基座 Helsinki-NLP/opus-mt-zh-de 为 Apache-2.0）（可商用）
- 下载：`modelscope download --model PassByYou888/opus-mt-zh-de-ct2 --local_dir ./models/opus-mt-zh-de-ct2`
- 单模型存档：https://www.modelscope.cn/models/PassByYou888/opus-mt-zh-de-ct2 ｜ 模型仓 ARCHIVE.md ｜ 总档案 models/opus-mt-zh-de-ct2.md

### 18. OPUS-MT de→zh CT2 fp16 德译中

- ModelScope 仓库：[PassByYou888/opus-mt-de-zh-ct2](https://www.modelscope.cn/models/PassByYou888/opus-mt-de-zh-ct2)
- 在本项目的作用：离线德中资料翻译
- 模型作用（通用）：Helsinki-NLP OPUS-MT 德→中翻译模型的 CTranslate2 float16 版本（约 149 MiB），补 CTranslate2-LF 德译中方向。
- 任务类型 / 批次：机器翻译（Machine Translation） · 第 4 批 · 7 个文件 · 149.1 MiB
- 原始发源地（上游）：ooeoeo/opus-mt-de-ZH-ct2-float16（基座 Helsinki-NLP/opus-mt-de-ZH） — https://huggingface.co/ooeoeo/opus-mt-de-ZH-ct2-float16
- 许可：Apache-2.0（基座 Helsinki-NLP/opus-mt-de-ZH 为 Apache-2.0）（可商用）
- 下载：`modelscope download --model PassByYou888/opus-mt-de-zh-ct2 --local_dir ./models/opus-mt-de-zh-ct2`
- 单模型存档：https://www.modelscope.cn/models/PassByYou888/opus-mt-de-zh-ct2 ｜ 模型仓 ARCHIVE.md ｜ 总档案 models/opus-mt-de-zh-ct2.md

## 相关链接

- 网站存档（可搜索、按任务与项目筛选）：https://zpascal.net/models.html
- ModelScope 总档案（数据集）：https://www.modelscope.cn/datasets/PassByYou888/z-model-library-archive
- ModelScope 组织主页：https://www.modelscope.cn/organization/PassByYou888
