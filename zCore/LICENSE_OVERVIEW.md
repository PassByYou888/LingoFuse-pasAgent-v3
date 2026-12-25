# zCore 许可协议统一说明

> 适用项目：`zCore`（GitHub：`PassByYou888/zCore`）
> 规范版本：Z 系 GitHub 开源项目《许可协议统一规范》v1.0（2026-12-21）
> 整理基线：`main` 分支提交 `4bfa85c`（整理前 HEAD）；本文件只汇总许可事实，不替代根 `LICENSE` 与第三方许可原文，也不构成法律意见。

## 1. 结论速览

- 项目定位：Object Pascal 基础核心库集合（仅基础核心单元，不含网络、图像与 AI 模块）
- 根许可：**MIT**
- SPDX 标识：`MIT`
- 版权归属：Copyright (c) 2026 老张（PassByYou888）；第三方组件版权归各权利人
- 根许可全文：`LICENSE`（MIT）
- 第三方材料登记：无 `THIRD_PARTY_NOTICES.md` 或 `LICENSES/`；第三方组件在 README「版权与授权协议」段列明
- 许可结构：MIT 主许可 + 随仓第三方/历史来源组件原许可
- 商业分发关注度：**中**。MIT 主许可，但核心闭包内含多个未附独立全文的第三方组件，且 AES/Int128/Serpent 许可状态未清。

## 2. 原创部分与许可范围

仓库源码由老张编写整理，按根目录 MIT 发布；再分发时保留版权声明与许可声明。

## 3. 第三方组件与派生来源

- JsonDataObjects（`src/Z.Delphi.JsonDataObjects.pas`）：MIT，Copyright (c) 2015-2016 Andreas Hausladen。
- MD5 汇编（`src/Z.MD5.pas`、`Z.MD5_32.asm`、`Z.MD5_64.asm` 等）：Peter Sawatzki / Maxim Masiutin 的公开工作，MPL-2.0 或 LGPL-3.0-or-later 双许可。
- Blowfish（`src/Z.Cipher.imp_TBlowfish.inc`）：mbed TLS 实现移植，Apache-2.0，Copyright (c) ARM Limited。
- Serpent（`src/Z.Cipher.imp_TSerpent.inc`）：Serpent 官方参考实现移植，上游未附明确许可文本，列为残余风险。
- AES 与 Int128（`src/Z.AES.pas`、`src/Z.Int128.pas`）：保留 EldoS / Alexander Ionov 与 eStreamSoftware/delphi-int128 的历史来源注释，归属与许可状态需继续复核。
- Snappy（`src/Z.Snappy_Pas.pas`）：Google Snappy 算法的纯 Pascal 实现，算法参考实现为 BSD-3-Clause。

## 4. 非代码资产、预编译产物与外部依赖

- 仅 `src/` 源码与 `fp_compiler_test/` 自检工程；无随仓字体、模型或预编译二进制。

## 5. 专利、标准与名称

- 无额外专利声明；密码、压缩算法涉及的专利与出口合规由使用者自行评估。

## 6. 分发义务与使用前自评

- 分发源码或二进制前：保留 `LICENSE`、版权声明与源文件头归属；本仓库目前没有独立 `THIRD_PARTY_NOTICES.md` 或 `LICENSES/`，正式分发前须按第 7 节补齐第三方声明与全文。如项目为 GPL 许可，须按 GPLv3 提供对应源码并沿用同一许可。
- 修改第三方文件时：保留原版权头与许可声明，并注明修改内容与日期。
- 商业分发、闭源集成、应用商店或硬件内置前：逐项核对第 3、4、5 节的第三方条款与专利状态；GPL 项目不得把衍生作品改为闭源专有许可。
- 不接受任一残余风险时：先替换相关组件或取得授权，否则不要使用或分发。

## 7. 残余风险与待办

- `Z.AES.pas`、`Z.Int128.pas` 来源与许可状态未闭合；Serpent 无明确许可文本。
- 第三方组件只在 README 声明，未附独立清单与许可全文目录。
- README 未声明目标平台、已验证编译器版本或验证矩阵；仓库仅提供 `fp_compiler_test/test_.lpi` 自检工程。

## 8. 维护规则

- 根 `LICENSE` 是根许可的唯一权威文本；本文件只做汇总，冲突时以根许可与第三方原文为准。
- 新增或升级第三方代码、资源、预编译产物时，同步更新 `THIRD_PARTY_NOTICES.md`、`LICENSES/`、源文件头与本文件。
- 第三方许可不得被根许可覆盖或重写；不得删除上游版权头与许可文本。
- 修改本文件须更新整理日期与基线提交。

## 9. 声明

本文件不构成法律意见，不提供专利 FTO 分析，也不构成权利无瑕疵担保。采用前请按自身使用场景核对全部许可原文；有商业或合规疑问时咨询专业律师。
