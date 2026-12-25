# zCore

> **Development philosophy: human-centered, AI-assisted.** All of Lao Zhang's projects follow this principle: without AI, people can still competently take over and continue the existing development. For example, you can take a repository's code and carry on development completely independently of AI, relying on the source code, documentation and standard engineering workflows; AI is a force that accelerates development, not a barrier to taking over a project.

zCore is the Z-family foundational unit collection for Object Pascal application builds. This repository keeps only the core foundation units and does not include networking, imaging or AI modules. Source code lives under `src/`.

---

## Copyright and license

The source in this repository was written or assembled by Lao Zhang (PassByYou888) and is released under the **MIT License** in [`LICENSE`](LICENSE) (Copyright (c) 2026 Lao Zhang). Keep the copyright and license notices when redistributing.

The repository includes or adapts the following third-party components, whose original copyrights and licenses remain with their respective owners and are not replaced by the root MIT notice:
- JsonDataObjects (`src/Z.Delphi.JsonDataObjects.pas`): MIT, Copyright (c) 2015-2016 Andreas Hausladen.
- MD5 assembly (`src/Z.MD5.pas`, `Z.MD5_32.asm`, `Z.MD5_64.asm`, etc.): public work of Peter Sawatzki / Maxim Masiutin, MPL-2.0 or LGPL-3.0-or-later dual license.
- Blowfish (`src/Z.Cipher.imp_TBlowfish.inc`): mbed TLS port, Apache-2.0, Copyright (c) ARM Limited.
- Serpent (`src/Z.Cipher.imp_TSerpent.inc`): Serpent reference implementation port; no explicit upstream license text is attached, listed as a residual risk.
- AES and Int128 (`src/Z.AES.pas`, `src/Z.Int128.pas`): retain historical attribution notes to EldoS / Alexander Ionov and eStreamSoftware/delphi-int128 respectively; verify their attribution and license status.
- Snappy (`src/Z.Snappy_Pas.pas`): pure-Pascal implementation of the Google Snappy algorithm; the reference algorithm is BSD-3-Clause.

Verify the specific license terms before use or redistribution; evaluate or replace components lacking explicit license texts. This project is provided "as is", without patent or title warranties; this section is not legal advice.

---

## Dependencies

- This repository is a standalone project and declares no mandatory dependency on other repositories in the family; toolchains, third-party components, models and other build/runtime requirements are described in the corresponding sections above.

---

## Technology Systems

Classified by source files:

- Core Library (S01)
- Script Engine & Pascal VM (S08)

---

## Code Statistics

- Code lines (non-empty, non-comment): 169,482
- Physical lines: 213,132
- Code files: 133
- Language breakdown: Pascal 169,067 (99.8%); ASM 415 (0.2%)
- Counting rules: code lines are non-empty, non-comment lines; binaries and form/project descriptor files are excluded.

---

## Hypothetical AI Regeneration Cost Estimate

> Note: This repository was not necessarily written entirely by AI; much of the code may be human-written. The figures below are only a hypothetical budget for regenerating the entire codebase with AI from scratch, not actual expenses. Based on December 2026 API list prices (1 USD ≈ 7.1 CNY), assuming daytime work (no DeepSeek off-peak discount) and, based on statistical estimates, an average of 3 or more failed attempts per project; here we conservatively assume 3 failures (1 success + 3 failed retries = 4 attempts in total), with 5x source tokens for input and 2x for output per attempt, excluding caching and Batch discounts.
>
> No project is conjured out of thin air: every project is built through repeated failures, setbacks, and retries, which is the normal way an AI agent develops software. Before agents and the AI era became mainstream, the author also frequently overturned his own designs and architectures; each overturn was a step forward, and each overturn meant starting over from scratch. Traces of this evolution can be seen in projects such as ZServer4D and in the path from ZNet to ZNetV2.

- Source size: about 2,056,380 tokens (estimated at 3.34 characters/token)
- Estimated token consumption: about 41,127,600 input tokens, about 16,451,040 output tokens
- DeepSeek (deepseek-v4-pro daytime): about ¥814 ($115)
- Claude (Claude Sonnet 5.5/5.6): about ¥1,752 ($247)
- GPT (GPT-6.2 Sol): about ¥1,752 ($247)

---

## About the author

**Lao Zhang (QQ: 600585)** — independent developer (PassByYou888), maintaining the Z-family open-source projects. Projects and feedback: <https://github.com/PassByYou888>.
