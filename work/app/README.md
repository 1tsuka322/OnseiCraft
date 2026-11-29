# OnseiCraft —— 字幕管线的桌面外壳

> 名字取自日语「音声（おんせい）」+ Craft：把音声做成字幕的手艺。

把「拖入音频 → 生成中文字幕」这件事包成一个人能用的软件，**不改变管线本身的任何行为**：
它仍然走 `pipeline_lib` 的六阶段、仍然只通过 `promote` 进成品目录、仍然受十一项门禁约束。
字幕工房收集输入、展示进度，并保留 ASR 原文供反馈使用。外部音声库由用户自行配置。

```
双击 OnseiCraft.bat
```

---

## 1. 界面与流程

```
首页 ─┬─ 音频文件 ──→ ① 选择音频 → ② 有台本吗 → ③ 生成 → 完成
      ├─ 反馈日志      （拖入/点选）   （拖入 txt/pdf 或跳过）
      ├─ ASR 暂存管理
      └─ 设置（输出目录 + 模型路径）
```

- **① 选择音频**：拖入文件或文件夹，支持 mp3 / wav / flac / m4a / ogg / opus / aac / wma。
  作品号从目录名里的 `RJxxxxxxx` 自动提取，提不到就按时间生成一个，**可以手改**。
- **② 台本**：txt 或 pdf。pdf 用 pypdf 提文本（失败回退 pdfplumber），自动去页眉页脚。
  没有就点「跳过」——不影响生成，只是识别少了时间锚点。
- **③ 生成**：六阶段逐条显示状态，顶部是总进度与剩余时间，下面是实时日志。
  可以「停止」（当前阶段跑完才停，已完成的阶段会保留）。
- **完成**：给出字幕目录并可一键打开；同时问「保留 ASR 原文 / 不保留并删除」。

### 每日推荐

顶部可切换「仅保护 R18」「全部保护」「关闭保护」，默认同时隐藏受保护作品的标题、题材标签和具体偏好标签。悬停在卡片任意位置约 180 毫秒后即可预览，移出即恢复保护。设置保存在本机，模糊图由后台生成并缓存。

主站和 API 地址默认为空，顶部只显示本地字幕工房。到「设置 → 扩展 · 外部音声库」保存有效地址后，顶部会出现「每日推荐」。清空两个地址并保存即可恢复离线界面。推荐使用所配置的 HTTP API、本地权重和缓存，模型接口调用量为零。

- 主站使用 `https://your-site.example` 这样的 HTTPS 地址。API 地址选填，每行一个，例如 `https://api.example.com`。只填主站时先尝试主站，再去掉主机名开头的 `www.` 或 `api.`，生成 `api.` 子域名。填了 API 列表时按列表顺序容错切换。只填 API 也可浏览推荐和复制作品号，设置主站后可打开作品页。
- 「导入源配置」接受包含 `web_base` 和 `api_bases` 的 JSON 或 Base64 配置串，回填后点保存。「导出源配置」仅将这两个地址字段编码并复制到剪贴板。
- 「清空源配置」会立即保存空地址、清除本地登录信息并隐藏推荐入口。没有确认标记的旧版地址与凭据不会回填。可选 JWT 或账号登录，密码仅用于当次请求。未登录时可浏览 5 部来自当前源的高评分作品。
- 同步会分页读取收藏、标记、自建歌单和收藏歌单。推荐按天缓存，「换一批」会记录已推荐作品。
- 「筛选设置」可选择全年龄、R15 和 R18，并分别管理题材 Tag 与标题关键词。默认对站内发现生效，可启用库内过滤。
- 题材 Tag 可手动输入、从站内标签联想中点选，或右键卡片标签选择「屏蔽此 Tag」。标题关键词支持回车或逗号添加。
- 筛选变更后会保留符合条件的卡片、补齐空位并更新当日缓存。标签联想缓存自站内目录，未登录时可从公开作品获取标签。
- 点击作品号复制到剪贴板。点击卡片其他区域，在系统浏览器打开作品。
- 推荐设置、JWT、收藏索引和封面保存在本机的 `work/data/daily_picks/`。

在 `work/app` 目录运行 `python -m unittest discover -s tests` 可验证推荐和同步的本地逻辑。

## 2. 数据流（路径别搞混）

```
用户拖入 ──┬─ 是文件夹 → 直接当 source（只读，不动用户文件）
           └─ 是零散文件 → 归集到 work/data/import/<RJ>/（同盘硬链接，跨盘才复制）
                              ↓
                    work/runs/<run_id>/        沙盒：01_asr … 06_checks
                              ↓ promote（自动备份 + 门禁检查）
                    输出目录/<RJ>/*.lrc        默认 <repo>/output
                              ↓ 用户选「保留」
              work/data/asr_cache/<RJ>/<run_id>/    asr / fix / lrc 三份
                              ↓
                  work/data/feedback/*.txt         发给开发者
```

⚠️ 输出目录在 `work/app/app.json` 里，启动时注入 `KIKOERU_PROD` **然后才** import
`pipeline_lib`——`paths.PROD` 是 import 时求值的常量，顺序错了就会「设置里改了、成品还进老地方」。

## 3. 反馈日志

选作品 → 勾轨道 → 写意见（可选填时间点，`00:12.3` 或 `12.3`）→ 导出 txt。文件里每条轨道带：

1. 用户的意见
2. **ASR 识别原文**（模型听到了什么）
3. **修后原文**（errata 之后，管线实际拿去翻译的版本）
4. 当前成品字幕

三份放一起才能判断「错在识别、错在翻译、还是错在润色」。

## 4. 配置

| 文件 | 内容 | 进版本库 |
|---|---|---|
| `work/app/app.json` | 输出目录、暂存目录、实测倍率（ETA 用） | 否 |
| `work/pipeline/pipeline.json` | 公共管线配置（引擎/槽数/门禁清单） | 是 |
| `work/pipeline/pipeline.local.json` | **本机**模型路径（OnseiCraft 设置页写这个） | 否 |

设置页改模型路径只动 `pipeline.local.json`，不会污染公共配置。

## 5. 它不做什么

- **不绕过 promote**：门禁不过就拒绝进生产目录（此时 OnseiCraft 会把字幕直接复制到输出目录并明确告警「未经门禁保护」）。
- **不改成品**：想改某一行仍走 `scripts/fixline.py` / `pipeline.py repair`。
- **不动知识表**：术语/错字表仍走 `knowledge propose → validate → approve`。
- **不并发**：GPU 单卡，管线自带 `gpu.lock`；同时开两个 OnseiCraft 会排队，不会并行。

## 6. 依赖

- PySide6（界面）
- pypdf / pdfplumber（台本 PDF）
- 管线本身的依赖见 `work/requirements.txt`
- 模型（whisper / Sakura gguf / llama-server）在设置页指路径，缺了首页会提示

## 7. 排错

| 现象 | 原因 |
|---|---|
| 进度一直 0% | 已修：改成按阶段时间估算（`stages._tee` 写日志不 flush，读文件读不到） |
| 02_asr_fix 报 `no attribute 'reconfigure'` | 已修：接管 stdout 的 `_Stream` 补了 `reconfigure()` |
| 启动即崩、退出码 127 | 已修：`_Stream` 只捕获跑管线那条线程的写入，否则主线程 print 会递归 |
| 字幕没进输出目录 | 门禁没过。看日志里的「未进生产目录」那行，或 `python work/scripts/acceptance.py` |
| 台本打轴失败 | 台本只有「章」没有「トラックN」时无法自动对应，需要逐轨台本 |

---

## 8. 打包成安装包

```powershell
.\work\app\build.ps1
```

脚本会生成便携版和安装包，路径都在 `work/tmp/builds/<构建编号>/`。参数、产物和发版步骤见 [BUILD.md](BUILD.md)。

**装到哪**：默认 `%LOCALAPPDATA%\Programs\OnseiCraft`（不需要管理员）。不建议装进
`Program Files`——程序要在自己目录下写 `work\runs`、`work\data`，那里不可写。
向导里可以改成 `D:\OnseiCraft` 这类位置。

### 包里有什么、没有什么

| | 内容 |
|---|---|
| **有** | Python 运行时、PySide6、ctranslate2 + cuBLAS/cuDNN（GPU 推理必需）、faster-whisper、onnxruntime、`work/{scripts,pipeline,presets}` |
| **没有** | **模型**（约 8GB）、音频、成品字幕、语料 |

首次运行需下载约 8GB 的模型与推理组件（Whisper large-v3、Sakura-7B 和 llama.cpp CUDA）。
首页会提示缺少哪些模型，可在设置中浏览并选择本地文件。填入用户自己的模型下载地址或推理引擎发布接口后，也可点「下载」安装到 `models/`。下载支持断点续传。

### 三个只有打包后才会暴露的坑

1. **`sys.stdout` 会变成 None**：纯 GUI 程序（`console=False`）没有控制台，而管线是
   `OnseiCraft.exe asr.py ...` + PIPE 抓日志的。解法不是改回 `console=True`
   （那样双击会闪一个黑框、任务栏还留个控制台，看起来就像「启动了个脚本」），
   而是在 `main.py` 里用 `os.fdopen(1)` 把父进程给的管道句柄拿回来，
   拿不到才退到 devnull。
2. **子进程要能执行 .py**：打包后没有 python 了，`paths.python_exe()` 返回的是 exe 本身，
   所以 `main.py` 里要把「第一个参数是 xxx.py」转成 `runpy.run_path(work/scripts/xxx.py)`。
   少了这段，01_asr 会「启动一个 GUI」然后卡住。
3. **`KIKOERU_ROOT` 必须在最早期注入**：`paths.py` / `rootloc.py` 都靠它定位 `work/`，
   读不到就按脚本位置反推——在 `_internal` 布局里会算到安装目录外面去。

---

## 9. 更新（软件内一键，不用重新配置）

设置页 → 关于 → **检查更新**。有新版会直接弹出更新日志，点「下载并安装」后自动：
下载 → 关闭本程序 → 静默安装 → 装完自动打开新版。装完第一次启动还会再弹一次
「本次更新内容」（记在 `work/data/update_pending.json`，读过即删）。

**为什么不用重新配置**：安装包只覆盖这三处 ——

```
{app}/_internal/            程序本体
{app}/work/scripts/         阶段脚本
{app}/work/pipeline/        管线代码 + 公共配置
{app}/work/presets/         默认知识表（术语/错字/允许集）
```

而下面这些**都不在安装包里**，覆盖安装碰不到：

```
{app}/models/                       模型（约 8GB）
{app}/work/pipeline/pipeline.local.json   你的模型路径（iss 里 Excludes 掉了）
{app}/work/data/                    ASR 暂存、锁、反馈日志、运行记录
{app}/work/runs/                    每次执行的沙盒
{app}/output/              已生成的字幕
```

⚠️ 一个例外：如果你手改过 `work/presets/` 里的知识表，**更新会被覆盖**。
要保留自己的术语表，请放 `work/data/style/`（优先级高于 `presets/`），那里不会被碰。

---

## 10. 依赖必须显式白名单（血泪教训）

管线脚本不是被 import 的，是**子进程 `OnseiCraft.exe xxx.py` 用 runpy 执行**的。
PyInstaller 静态分析完全看不到它们的 import —— 所以 `OnseiCraft.spec` 里那份
`collect_all(...)` 列表就是**全部真相**，漏一个的后果是：

> GUI 一切正常，跑到 02 阶段才 `ModuleNotFoundError: No module named 'janome'`。

2026-10-31 就这么漏了 7 个（janome / fugashi / unidic_lite / jieba / rapidfuzz /
pypinyin / joblib / zhconv），包从 548MB 涨到 630MB 才补全。其中两个是大头：

| 包 | 用途 | 体积 |
|---|---|---|
| `unidic_lite` | fugashi 的词典（06 词性判断） | 249 MB |
| `janome` | 02 纠错 / scan_violations / term_mine | 202 MB |
| `jieba` | 中文分词 | 42 MB |

**所以发版前必须跑一次自检**（在装好的软件里，不是开发环境）：

```bash
OnseiCraft.exe work/scripts/deps_selftest.py
# 可选：顺带测 PDF 台本提取
OnseiCraft.exe work/scripts/deps_selftest.py D:\某台本.pdf
```

30 项检查：逐个 import + **真实调用**（janome/fugashi 分词、jieba、pypinyin、zhconv、
rapidfuzz 匹配、pdfplumber 提取真实 PDF）+ presets 知识表存在性。全过才发版。

想加新依赖时：先 `pip install`，再把它加进 spec 的 `collect_all` 列表，
重新打包，跑 `deps_selftest.py` 确认，最后才发布。

---

## 11. 出错时导出诊断包

运行失败后，**右下角**会出现一个深色浮动条：`运行失败 · 可以导出日志给开发者` →
点「导出日志」，会在**桌面**生成 `OnseiCraft-报错日志-<时间>.txt`。

这个文件是给开发者看的，里面按顺序有：

| 段 | 内容 |
|---|---|
| 头部 | 版本、时间、Windows 版本、架构、是否打包版、**实际检测到的设备**（cuda/cpu） |
| 路径与模型 | 程序目录、数据目录、输出/导入/暂存/反馈目录、**每个模型路径与是否就绪** |
| 错误 | 界面上显示的那条错误原文 |
| 这次的任务 | 作品号、音频来源、轨数、时长、输出目录 |
| 运行记录 | 该 run 的 `manifest.json` 摘要（每阶段状态/耗时/错误）+ **各阶段日志尾部**（每份 400 行）+ promote 的详细记录 |
| 界面日志 | 完整日志最近 1500 行 |

实测一份约 **500KB**（含 6 阶段日志）。用户直接发这个文件，不用再问「你什么系统、模型放哪了」。

设计取舍：
- **非模态**（`Toast` 而不是 `QMessageBox`）：报错时用户往往还想看看界面、再试一次，
  弹窗挡着反而烦；而且关掉弹窗后就没入口了，常驻条可以留到他主动关。
- 成功运行时自动隐藏，不会一直挂着。
