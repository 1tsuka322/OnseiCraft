# OnseiCraft

把**日语音频**做成**中文 LRC 字幕**的桌面软件 + 确定性流水线。

OnseiCraft 默认在本地处理音频和字幕。它也可作为通用 Kikoeru 协议前端，外部音声库由用户在「设置 → 扩展 · 外部音声库」自行配置。本项目不内置、不提供第三方站点地址或音频资源。

不是「调个模型翻译一遍」——是六阶段流水线 + 可追溯指纹 + 硬门禁：
每一步的产物都能回溯到「用了哪份参数、哪份知识表、哪版代码」，改一行译文也必须留痕。

> **版本库包含源码、文档、公开知识包、合成样例和回归样品元数据。**
> 音频、成品字幕、平行语料、术语表、句级锁都不进版本库。

---

## 下载安装（Windows）

双击取得的 `OnseiCraft-x.y.z-Setup.exe` 安装，或按 [构建说明](work/app/BUILD.md) 从源码构建。

- **可自选安装目录**，不需要管理员权限，装完桌面有快捷方式
- 首次启动在「设置」选择本地 Whisper、翻译模型和推理引擎。可选的下载和更新功能使用用户填写的地址。
- 之后就是：**拖入音频或整个文件夹** → 选台本（可选）→ 等它跑完 → 字幕在输出目录
- 卸载不会删模型和已生成的字幕

安装包**不含模型**（塞进去要 8.5GB 以上），也不含音频/成品/语料。

### 系统要求

| | |
|---|---|
| 系统 | **Windows 10 / 11，64 位**（安装包只有 Windows 版；源码可跨平台跑） |
| 显卡 | **建议 NVIDIA 独显**，8GB 显存。没有显卡也能跑，但识别会慢一个数量级 |
| 磁盘 | 约 **10 GB**：程序 1.6GB + 模型 8GB + 字幕输出 |
| 内存 | 建议 16GB（加载模型时占 6–8GB） |

CPU 推理也能用（不装 CUDA 版 llama.cpp 即可），只是 1 小时音频可能要跑一两个小时。

## 它长什么样

首页的音频工作台可拖入素材，也可分别选择文件或文件夹，进入三步向导（音频 → 有无台本 → 生成）。工作台下方提供反馈日志与 ASR 暂存管理。
生成时逐条显示六个阶段的状态、总进度和预计剩余时间。

- **反馈日志**：勾出不满意的轨道，导出「你的意见 + ASR 识别原文 + 修后原文 + 当前字幕」，
  直接发给开发者就能定位是识别、翻译还是润色的锅。
- **ASR 暂存管理**：识别中间产物留着还是删掉，由你决定。

---

## 目录

```
OnseiCraft/
├── README.md             ← 本文件：仓库说明
├── LICENSE               ← MIT 许可证
├── audio/                原始音频（不进库）
│   └── RJxxxxxxx/…
├── output/               交付成品 LRC（不进库）
│   └── RJxxxxxxx/…
├── models/               本机模型（按配置使用，不进库）
├── onseicraft/           本机安装目录（可选，不进库）
└── work/
    ├── app/              桌面应用与 Windows 打包入口
    ├── pipeline/         管线入口、配置、执行器和 run 看板
    ├── scripts/          阶段脚本、质量检查和维护工具
    ├── presets/          公开知识包
    ├── docs/             架构、用法、模型和质量文档
    ├── examples/         可直接运行检查器的合成样例
    ├── samples/          标准回归样品的说明与元数据，媒体留在本地
    ├── feedback/         问题台账，原始反馈留在本地
    ├── data/ · runs/     运行时数据与各次执行记录（不进库）
    ├── backups/          本机安装和用户数据备份（不进库）
    └── tmp/builds/       每次构建的便携版、安装包与构建中间文件（不进库）
```

**接手先看 [`work/README.md`](work/README.md)**。本地维护进度和待办记录在 `work/internal/docs/WORKBENCH.md`，完整目录与常用命令见工作目录说明。
许可见 [`LICENSE`](LICENSE)（MIT），参与方式见 [`work/CONTRIBUTING.md`](work/CONTRIBUTING.md)。

## 它解决什么问题

把 ASR（语音识别）→ 翻译 → 润色 串起来谁都会。难的是**让它可交付**：

| 问题 | 本项目的做法 |
| --- | --- |
| 模型这次跑和上次跑结果不一样，怎么比？ | 每阶段进**指纹**（参数 + 输入哈希 + 知识表哈希 + **代码哈希** + **实际加载的模型**），任一变化就重跑，不会「脚本悄悄改了、产物看起来没变」 |
| 人工改过的句子，重跑一次就被冲掉了 | **句级锁**：重跑时覆写回去，人工修正永不丢 |
| 改了术语表，怎么知道影响了哪些作品？ | 知识表**版本化 + 提案审批**（`propose → validate → approve`），审批后自动快照，失败回滚 |
| 成品「看起来没问题」，其实某句是空的 | **空字幕门禁**：拿 ASR 确定性重建「应有的行」，逐行对成品 |
| 翻译模型把具体物「委婉化」成公文腔，信息悄悄没了 | **语义覆盖门禁**：源语短语驱动的表，原文出现的东西必须在中文里出现（`おしっこ` 不许译成「排泄行为」） |
| 某句为什么被改成这样？ | `pipeline.py explain` 按时间点回溯每个阶段的输入输出 |

## 六阶段

```
01_asr       音频 → 日文分段（faster-whisper，词级时间戳）
02_asr_fix   确定性改错（错字表 / 表记白名单 / 垃圾前缀清理），不调模型
03_translate 初译（Sakura-GalTransl-7B-v3.7 IQ4_XS，专为日中翻译微调；HY-MT / Qwen 是可回退的旧路线）
04_polish    确定性后处理（默认 cleanup-only：标点/格式归一 + E1 人工锁，**不过 LLM**）
05_term_lock 术语一致性锁定（确定性覆写，允许集校验）
06_checks    质量门禁（见 pipeline.json 和管线的默认 profile）
```

`work/runs/<run_id>/` 是**沙盒**，永不直接进生产；只有 `promote` 一条路能进成品目录，且自动备份。

## 快速开始

> **本仓库不含模型权重。** 跑之前先按 [`work/docs/MODELS.md`](work/docs/MODELS.md)
> 把 whisper / Sakura / llama.cpp 下好，并在 `work/pipeline/pipeline.local.json` 里指过去
> （该文件已在 .gitignore，不会上传）。不配也能跑完三个不调模型的阶段和全部门禁。

```bash
git clone <this-repo> && cd kikoeru
python -m pip install -r work/requirements.txt

# 自检：不需要任何数据，19 项全过就说明环境没问题
python work/pipeline/pipeline.py selftest

# 空字幕门禁的自检（4 个用例）
python work/scripts/empty_check.py --selftest

# 语义覆盖门禁的自检（9 个用例）：原文出现的东西，中文里不许丢
python work/scripts/semantic_coverage.py --selftest

# 错字表自检：有完整语料时 44/44；语料不全时自动降级为「结构断言」并 SKIP 数值断言
python work/scripts/errata_audit.py --test

# 本机有音频、成品和 run 时，验收交付记录、阶段指纹及质量门禁
python work/scripts/acceptance.py
```

跑一部作品（需要你自己准备音频，放进 `audio/<RJ号>/`）：

```bash
P="python work/pipeline/pipeline.py"

$P run     --project RJ0000001 --source audio/RJ0000001   # 串六阶段
$P status                                                     # 所有 run 一览（先看有哪些 run_id）
$P check   --run <run_id>                                     # 只跑门禁
$P promote --run <run_id>                                     # 进生产（门禁不过拒绝）
```

> `check --run` 需要**本机真实存在**的 run；刚 clone 下来 `work/runs/` 是空的。
> 想先有东西可查：`$P adopt --project <你的作品>` 建一个基线 run，再 `check` 它。

没有 GPU 也能跑 `02_asr_fix` / `05_term_lock` / `06_checks` 三个阶段和全部门禁——它们不调模型。

## 知识表（安装包已内置）

术语怎么统一、ASR 错字怎么改、什么算表记差异、译文该是什么风格——这些**不在代码里，
在知识表里**。安装包已经把公开的那部分（规则、词典、统计量）打进 `work/presets/`，
装完就能用，**不需要自己准备**。

想改？把自己的表放 `work/data/style/`（优先级高于 `presets/`）：
查找顺序是 `KIKOERU_STYLE` → `work/data/style` → `work/presets`，
所以「有私有语料」和「刚 clone」跑的是同一份代码。

详见 [`work/presets/README.md`](work/presets/README.md)。

## 数据与合规

本仓库**不分发**音频、台本、成品字幕或语料。使用者需要自己准备：

- 音频（`.mp3` / `.flac` / `.wav`），放在 `audio/<RJ号>/`
- 可选：官方台本（PDF/txt），有台本时 ASR 只当时间锚点，精度显著更高
- 可选：自己的风格库（不提供就用仓库里的 `work/presets/`）

**请只处理你有权处理的内容。** 生成的成品字幕是否分发、分发到哪里，由你自行判断并承担相应责任。

## 文档

| 想了解 | 看 |
| --- | --- |
| **目录结构与每层职责** | [`work/README.md`](work/README.md) |
| **桌面软件（安装 / 使用 / 打包 / 排错）** | [`work/app/README.md`](work/app/README.md) |
| **Windows 构建与发版** | [`work/app/BUILD.md`](work/app/BUILD.md) |
| **模型下载 / 放哪 / 怎么配（本地跑必读）** | [`work/docs/MODELS.md`](work/docs/MODELS.md) |
| 整体架构与设计取舍 | [`work/docs/ARCHITECTURE.md`](work/docs/ARCHITECTURE.md) |
| 管线用法、指纹、断点续跑、GPU 串行 | [`work/docs/PIPELINE.md`](work/docs/PIPELINE.md) |
| 知识表（错字/术语/允许集/覆盖表）格式与审批 | [`work/docs/KNOWLEDGE.md`](work/docs/KNOWLEDGE.md) |
| **怎么知道字幕是好的：门禁、缺陷发现、被证伪的判据** | [`work/docs/QUALITY.md`](work/docs/QUALITY.md) |
| 怎么参与 | [`work/CONTRIBUTING.md`](work/CONTRIBUTING.md) |

## 许可

[MIT](LICENSE)
