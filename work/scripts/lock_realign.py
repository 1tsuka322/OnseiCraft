#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""句级锁按日文锚点重对齐到新 ASR（换模型后的一次性迁移）。

## 背景（2026-11-08 起）

换 large-v3 后 RJ80000013 的 22 条锁只落地 16 条。逐条查清：
**4 条的中文在成品里完全不存在**（不是错位，是真丢）。
锚点日文在新 ASR 里仍有（2-gram 覆盖 ≥50%），但 v3 把长句切碎了 ——
锁的完整日文横跨 2~4 个 cue，单 cue 的 `lcs_ratio` 掉到 0.42，被 `MIN_SIM=0.55` 拦掉。

## 为什么不在运行时改 `assign_cues` 做跨 cue 拼接

那会把整段中文盖到**第一个** cue 上，而那个 cue 可能只有 2 秒 ——
**错位比丢失更坏**（丢失会被覆盖率门禁报出来，错位看起来一切正常）。

所以改成一次性迁移：把锁的 `ts` 和 `ja` 更新到新 ASR 的对应位置，之后正常匹配。

## v2（2026-11-13）：修掉三处会伤到人工成果的缺陷

1. **目标键覆盖**（最严重）。旧实现 `d.pop(旧键); d[新键] = v` 完全不看 `新键` 是否已有
   另一条人工锁 —— 全库 141 条候选里 53 条的目标键已被占用，一跑 `--apply` 就是
   53 条人工锁被静默顶掉。现在**先算整份计划，再验证目标键**：
   目标已有锁 / 多条候选争同一目标 → **保留原记录**，冲突双方都写进计划。
   `旧键 == 新键` 是合法的原位重锚（只更新 `ja`），不算冲突。
2. **跨轨同文挡住迁移**。旧实现在**整部作品合并文本**里查「锁文是否已落地」，
   同一句短话在别的轨道出现就把当前轨道的迁移判成「已落地」而跳过。
   现在改用**当前轨道**的 LRC，并复用 `lock_coverage.py` 的三态口径。
3. **写盘不原子、备份会互相覆盖、重跑会二次移动**。现在每个锁文件先独立备份
   （已存在的备份绝不覆盖），再 `os.replace` 原子替换；重复执行复算同一结果。

## v3（2026-11-13 补修，验收发现）：计划会覆盖「计划之后」的人工作业1. **计划绑定锁文件版本**。`build_plan()` 记下读到的**字节指纹**（sha256 + size）；
   `apply_plan()` 在**互斥锁内**重新读文件、重算指纹，不一致就整部作品拒绝写盘
   （保留当前字节），并在 JSON 里报 `stale_plan` + 逐条差异
   （旧键被删 / 锚点更新 / 译文更新 / 变成退役或待审 / 目标键被占用）。
   并发调用不可能同时通过校验：校验与替换在同一把互斥锁内，先写的一方改了指纹，
   后写的一方必然判过期。备份文件用 `O_EXCL` 独占创建，两个进程不会写到同一个备份名。
2. **先按时间窗筛选，再排序消歧**。`find_candidates()` 现在返回 `(窗内, 窗外)` 两份；
   `plan_one()` 只用窗内候选排序，窗外候选不参与 `TIE` 判歧义，也不再有
   「窗外第一名挡掉窗内合格候选」的路径。窗内为空时把**窗外最近的候选**写进拒绝原因。
3. **成功与未完成可区分**。`plan["status"]` ∈ `ok/warning/error`，
   `plan["exit_code"]` ∈ `0/1`，`plan["problems"]` 逐条带 `level/kind/rj/detail`。
   退出码 `0` = 计划正常（冲突/争用/待审/放弃都是正常结果）；`1` = 有作业级失败
   （指定 run 不存在、锁文件读不了、计划过期、写盘失败）；`2` = 参数用法错误。
   结果计数一律由 `_recount()` 从 `items` 重算，写盘期降级的条目不会漏进统计。

## v4（2026-11-13 三轮补修，写盘验收发现）

1. **写盘失败必须零提交**。`apply_plan()` 原来在 `_atomic_write_json()` **之前**就
   `items[].applied=True`、`changes += 1`、`stats.applied += 1`；原子替换抛异常时
   文件字节没变、`files=0`，却报告「改动 3 条」，调用方会误判成功。
   现在**先落盘、成功之后才记账**，失败的锁文件零提交，已成功的作品照常计数。
2. **`Guard` 改用操作系统文件锁**。原来是「`O_EXCL` 建锁 + 锁文件年龄超过 300s 就抢」：
   把 mtime 调旧就能在持有者还活着时抢锁；退出时无条件 `unlink` 还会删掉新持有者的锁，
   而且 `unlink` 换 inode 会让两个进程各自"持有"同一把锁。现在 POSIX 走 `fcntl.flock`、
   Windows 走 `msvcrt.locking`，锁挂在句柄上、进程退出即释放，**没有年龄判断**，
   锁文件**永不 unlink**。

## v5（2026-11-14 三轮验收，轨名口径对齐）

`_resolve_conflicts()` 原来比的是**原始字符串键**。但 `polish.load_locks()` 会先
`if fn.lower().endswith(".lrc"): fn = fn[:-4]`，再按 `(轨道名, 时间戳)` 建索引 ——
`x.mp3|[t]` 和 `x.mp3.lrc|[t]` 是两个 JSON 键，却是**同一个运行时锁位**，
后读入的把前一条的译文和锚点顶掉。

后果：v4 把 RJ80000013 `[00:44.08]`、RJ80000071 `[07:19.56]` 判成 `reanchor`，
而这两个位置上各躺着一条有效的 `.lrc` 别名锁（中文不同、加载顺序靠后）——
写进去等于往一个已经被顶掉的记录上补锚点，运行时完全无效。

现在所有目标比较都走 `norm_key()`（复用 `asr_stem()` 的去后缀规则）：
- 目标锁位上有**别的有效**记录 → `conflict`，`conflict_with` 同时给
  `key`（原始目标键）/ `occupant_key`（占用方原键）/ `occupant_keys` / `norm_key` / `alias`
- 两个候选指向同一**规范化**锁位 → `contest`（原始键不同也能抓到）
- 同一锁位只有自己一条 → 原位重锚照常跑
- `retired` / `review_required` 的别名在 `load_locks` 里被跳过，**不算占用**（只提示 `retired_aliases`）
- 写盘前复核、计划过期的差异判定都用同一套规则

原始 JSON 键与写盘内容一律不动，不批量改写历史键。

## v6（2026-11-14 候选可审性）：双向覆盖，短片段不再自动迁移

真实副本 176 条候选里有 **22 条 `sim=1.0` 而新旧锚长度比不足一半**（`あー` 对 12 字、
`耳、` 对 7 字）。根因：`lcs_ratio` 的分母是**较短一侧**，一两个字只要在旧锚里出现过
就能拿满分；`over` 只惩罚「跨度比旧锚长」的方向，管不到「跨度比旧锚短」。

`--rule bidir`（默认）把单向的 `over` 换成**双向覆盖**：
`sim = max(子序列相似, jaccard) * min(cov_new, cov_old)`，
`cov_new = 公共子序列/len(跨度)`、`cov_old = 公共子序列/len(旧锚)`。
覆盖率用**子序列**（不是连续子串）：`おまんご気持ちいいの?` vs `おまんこ気持ちいいの?`
只差 1 个字，连续子串只有 6/10，子序列有 9/10 —— errata/错字是常态，用连续子串会把
大量正确迁移判成覆盖不足。

- 碎片（`cov_old < 0.30`）→ `skip`；`0.30~0.50` 或「覆盖够但文本差」→ `review`
- 覆盖度进分数后，排序会**自动优先跨 2~3 段的拼接**（碎片 cov_old 只有 0.2~0.5，
  拼接段 0.8~1.0），所以「长句被切碎」反而更容易被恢复 —— 旧规则里碎片 1.0 打败拼接段 0.85
- 每个可迁移/待审条目都带 `cov_new` / `cov_old` / `lcs_len` / `text_sim` / `alt`（次佳候选）
- `--rule old` 保留 v5 口径，用于同一快照上的 A/B

## v7（2026-11-16）：显示行抢占

`polish.apply_lock` 一条锁只落**一个显示行**，落完即 `recs.pop()` 消费。所以
「同一 cue 里两条活跃锁 + 只切出一个显示行」时，先到的拿走、另一条永远没人消费 →
06 判 missing。实测 RJ80000010：`.mp3` 与 `.mp3.lrc` 同锁位，只有后读入的 `.lrc` 生效
（`.mp3` 本来就 missing）；迁移把 `.mp3` 挪到 `[19:30.12]`（目标键空闲），于是这个 cue
出现两条活跃锁，迁入的那条拿到行，**原本落地的 `.lrc` 变成 missing**，而汇总 77/12/7
一个数都没动。

计划阶段判据（`ROW_RISK=3.0`）：本条**当前被同锁位的活跃别名顶掉**（自己不生效）
**且**目标时间落在那个别名的 ±3s 内 → `review`，`shadowed_by` 列出顶掉它的键。
全库 168 条 move 里只有 1 条命中（就是这条，零误伤）。

⚠️ 这类问题**不能**只靠计划阶段：正常 move（没被顶掉）落到一条已有锁旁边同样会抢行，
全库有 58 条这样的 move，拦掉会误伤正常的「两条锁两个显示行」。所以真正的兜底是
`scripts/lock_landing_check.py` —— 副本验收里按**锁键**逐条比迁移前后的落地状态。

## 判据（沿用旧值，别随手调）

- 搜索**只在当前轨道内**，且**先筛时间窗**（`MAX_MOVE=120s`）再排序
- `MIN_SIM=0.60` 作用于**加过距离惩罚的分数**（与旧实现一致）
- 距离惩罚：`min(|Δt|/1000, 0.15)`，同分时取离原位最近的
- 重复句近似并列 → **待审**，不自动写（三条同时满足才算，见 `plan_one`）
- 覆盖判定的时间容差 `LAND_TOL=3.0s`（`lock_coverage.TOL` 同值）

用法：
  python scripts/lock_realign.py --rj RJ80000013              # 干跑，人读摘要
  python scripts/lock_realign.py --rj RJ80000013 --json      # 干跑，JSON 打到 stdout
  python scripts/lock_realign.py --all --json plan.json     # 全库干跑，落 JSON
  python scripts/lock_realign.py --rj RJ80000013 --apply     # 写盘（先备份）
  python scripts/lock_realign.py --run runs/<run_id> --locks <锁目录副本> --json
"""
import argparse
import glob
import hashlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
import time

try:                      # POSIX
    import fcntl
except ImportError:       # pragma: no cover
    fcntl = None
try:                      # Windows
    import msvcrt
except ImportError:       # pragma: no cover
    msvcrt = None

if hasattr(sys, "stdout") and hasattr(sys, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

SCRIPTS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPTS)
from lock_match import norm_ja, sim_ratio, jaccard  # noqa: E402
# 覆盖判定口径**只从 lock_coverage 取**，别在这里另写一份 squash —— 两份不一致
# 就会重演「同一句话两个工具判不同结果」。
from lock_coverage import squash, track_lines  # noqa: E402
import rootloc  # noqa: E402

ROOT = rootloc.ROOT
LOCKS = os.path.join(rootloc.DATA, "locks")
RUNS = os.path.join(ROOT, "runs")
PROD = rootloc.PROD

TS_RE = re.compile(r"^\[?(\d+):(\d+(?:\.\d+)?)\]?$")
RUN_RJ = re.compile(r"_(RJ\d+)_")

MAX_MOVE = 120.0     # 新 ts 与旧 ts 最大允许距离（秒）
MIN_SIM = 0.60       # 新位置最低相似度（作用在加过惩罚的分数上）
TIE = 0.06           # 重复句「近似并列」的分数差阈值（与 lock_match.TIE 同值）
TIE_SIM = 0.02       # 判「文本上同样好」的相似度差（重复句才可能这么近）
DIST_TIE = 5.0       # 两候选到原位的距离差小于这个秒数 = 时间先验也分不清
LAND_TOL = 3.0       # 锁文允许的时间漂移（秒），与 lock_coverage.TOL 同值
# 「锁文所在显示行」与「日文锚点所在 cue 起点」是**两套时钟**：前者是 cue 切分后
# 落到显示行的时间，后者是 ASR 段的 start，正常就差 1~4 秒。所以判「同轨错位」时
# 不能用 LAND_TOL（3.0）—— 实测 78 条 review 里大半是 3.2~6 秒的正常偏差。
# 用 lock_match.WINDOW（8.0）：两条证据落在同一个 cue 窗口内就算一致。
ANCHOR_TOL = 8.0
TIE_GAP = 3.0        # 两候选起点相距超过这个秒数才算「两个不同的落点」
MAX_SPAN = 3         # 允许 1~3 段拼接（v3 把长句切碎）
# 打分口径。`bidir` = 双向覆盖（默认）；`old` = v5 及以前的单向 `over`，用来 A/B。
DEFAULT_RULE = "bidir"
SCORE_RULES = ("bidir", "old")
MIN_COV_OLD = 0.50   # 新锚至少要覆盖旧锚的一半，才够资格自动迁移
LOW_COV_HARD = 0.30  # 低于这个 = 碎片（明显不是同一句）→ 放弃；中间地带 → 待审
ROW_RISK = 3.0       # 目标时间与同轨别的锁相距小于这个秒数 = 大概率抢同一个显示行
RETIRED = ("retired", "review_required")
TOOL_VERSION = 7

# 结果计数一律由 items 重算（`_recount`），别在流程里手工 ±1 —— 写盘期降级的条目
# 曾经就是这样漏进统计的。`landed` 不算：默认它不进 items，只走 stats。
RECOUNT_KEYS = ("move", "reanchor", "unchanged", "conflict", "contest",
                "review", "skip", "no_anchor", "unreadable")
# 这些错误无论 --all 还是单部都算作业级失败
HARD_ERRORS = ("locks_unreadable", "lrc_missing", "stale_plan", "write_failed",
               "run_not_found")
# 这些只在「明确指定了某部作品/某个 run」时才算失败；--all 扫到的算 warning
SOFT_ERRORS = ("locks_missing", "run_missing")
GUARD_TIMEOUT = 30.0


# ---------------------------------------------------------------- 基础工具

def sec(ts):
    m = TS_RE.match((ts or "").strip())
    return int(m.group(1)) * 60 + float(m.group(2)) if m else None


def fmt(t):
    t = max(0.0, float(t))
    return "[%02d:%05.2f]" % (int(t) // 60, t - 60 * (int(t) // 60))


def split_key(key):
    """`轨道|时间戳` → (轨道, 时间戳)。没有分隔符返回 (key, "")。"""
    if "|" in key:
        return key.split("|", 1)
    return key, ""


def lrc_name(fn):
    """锁键里的轨道名 → LRC 文件名（`.lrc` 结尾）。"""
    return fn if fn.lower().endswith(".lrc") else fn + ".lrc"


def asr_stem(fn):
    """锁键里的轨道名 → `02_asr_fix/asr_fix/` 下的 json 文件名（去 `.lrc`）。"""
    return fn[:-4] if fn.lower().endswith(".lrc") else fn


def fingerprint_bytes(b):
    """锁文件版本指纹：内容哈希 + 字节数。mtime 不可靠（`promote` 也会保留 mtime）。"""
    return {"sha256": hashlib.sha256(b).hexdigest(), "size": len(b)}


def read_locks(path):
    """读锁文件 → (dict, 指纹)。读失败抛异常。指纹算的就是这份字节。"""
    with io.open(path, "rb") as f:
        b = f.read()
    d = json.loads(b.decode("utf-8-sig"))     # 容 BOM：有些人工编辑过的文件会带
    if not isinstance(d, dict):
        raise ValueError("顶层不是对象")
    return d, fingerprint_bytes(b)


def latest_run(runs_root, rj):
    cands = sorted(glob.glob(os.path.join(runs_root, "*_%s_production" % rj)))
    return cands[-1] if cands else None


def rj_of_run(run_dir):
    base = os.path.basename(run_dir.rstrip("/\\"))
    m = RUN_RJ.search(base)
    if m:
        return m.group(1)
    mp = os.path.join(run_dir, "manifest.json")
    try:
        d = json.load(io.open(mp, encoding="utf-8"))
        m = RUN_RJ.search(str(d.get("run_id") or ""))
        if m:
            return m.group(1)
        src = str(d.get("source") or "")
        m = re.search(r"(RJ\d+)", src)
        if m:
            return m.group(1)
    except Exception:
        pass
    return ""


def load_segs(run_dir, rj, fn):
    """该轨新 ASR 段。返回 (segs, err)：segs=None 表示读不到，err 说明原因。"""
    stem = asr_stem(fn)
    base = os.path.join(run_dir, "02_asr_fix", rj, "asr_fix")
    tried = []
    for name in (stem + ".json", stem + ".mp3.json"):
        p = os.path.join(base, name)
        tried.append(name)
        if not os.path.exists(p):
            continue
        try:
            d = json.load(io.open(p, encoding="utf-8")) or {}
        except Exception as e:
            return None, "ASR 段读不了（%s：%s）" % (name, e)
        segs = d.get("segments")
        if not isinstance(segs, list):
            return None, "ASR 段缺 segments 字段（%s）" % name
        return segs, ""
    return None, "ASR 段不存在（找过 %s）" % " / ".join(tried)


def _lcs_len(a, b):
    """最长公共**子串**的长度（连续）。`lcs_ratio` 只给比值，双向覆盖需要长度本身。"""
    if not a or not b:
        return 0
    la, lb = len(a), len(b)
    if la > lb:
        a, b, la, lb = b, a, lb, la
    prev = [0] * (lb + 1)
    best = 0
    for i in range(1, la + 1):
        cur = [0] * (lb + 1)
        ai = a[i - 1]
        for j in range(1, lb + 1):
            if ai == b[j - 1]:
                v = prev[j - 1] + 1
                cur[j] = v
                if v > best:
                    best = v
        prev = cur
    return best


def _lcs_subseq(a, b):
    """最长公共**子序列**的长度（允许中间断开）。

    ⚠️ 覆盖度必须用它，不能用连续子串。`lcs_ratio` 是连续子串，一个错字就把一句话
    劈成两半：`おまんご気持ちいいの?` vs `おまんこ気持ちいいの?` 只差 1 个字，
    连续子串只有 6/10=0.60，子序列有 9/10=0.90。errata / ASR 错字在语料里是常态，
    用连续子串算覆盖度会把大量**正确**的迁移判成「覆盖不足」。
    """
    if not a or not b:
        return 0
    la, lb = len(a), len(b)
    prev = [0] * (lb + 1)
    for i in range(1, la + 1):
        cur = [0] * (lb + 1)
        ai = a[i - 1]
        for j in range(1, lb + 1):
            if ai == b[j - 1]:
                cur[j] = prev[j - 1] + 1
            else:
                cur[j] = prev[j] if prev[j] >= cur[j - 1] else cur[j - 1]
        prev = cur
    return prev[lb]


def score_span(lock_ja, acc_n, rule=None):
    """给「旧锚 vs 新跨度」打分，返回 `(sim, 明细dict)`。

    明细含 `lcs / cov_new / cov_old / base / gate`，全部进计划，供人工复查。

    - `rule="old"`（v5 及以前）：`sim = max(lcs_ratio, jaccard) * over`，
      `over = min(1, len(旧锚)/len(跨度))`。**只惩罚跨度比旧锚长**。
    - `rule="bidir"`（本轮提议）：`sim = max(subseq_ratio, jaccard) * min(cov_new, cov_old)`：
      `cov_new = 子序列长/len(跨度)`（跨度里有多少被旧锚解释）、
      `cov_old = 子序列长/len(旧锚)`（旧锚有多少被跨度覆盖）。

    ⚠️⚠️ 为什么必须双向。`lcs_ratio` 的分母是**较短一侧**，所以「一两个字是旧锚子串」
    也能拿 1.0 —— 实测真实副本 176 条候选里有 22 条 `sim=1.0` 而新旧长度比不足一半
    （`あー` 对 12 字、`耳、` 对 7 字）。这类一旦自动迁移，就是把整句中文挂到一个
    1 字 cue 上。双向覆盖把它们压到 0.08~0.48，自然出局。

    ⚠️ 同时必须**保留跨 2~3 段拼接恢复长句**的能力：ASR 把长句切碎时，拼接段
    `len(跨度) > len(旧锚)` 但公共部分 == len(旧锚)，此时 `cov_old=1.0`、`cov_new` 略小于 1，
    双向覆盖约 0.8~0.95，**仍然高于单段碎片**（碎片 `cov_old` 只有 0.2~0.5），
    所以排序会正确地选拼接段。旧规则恰好相反：碎片 1.0 打败拼接段 0.85。
    """
    rule = rule or DEFAULT_RULE
    if not lock_ja or not acc_n:
        return 0.0, {"lcs": 0, "cov_new": 0.0, "cov_old": 0.0,
                     "base": 0.0, "gate": 0.0}
    lo, ln = len(lock_ja), len(acc_n)
    if rule == "old":
        L = _lcs_len(lock_ja, acc_n)                 # 连续子串，与 sim_ratio 一致
        lr = L / float(min(lo, ln))
        base = max(lr, jaccard(lock_ja, acc_n))
        cov_new = L / float(ln)
        cov_old = L / float(lo)
        gate = min(1.0, lo / float(ln))
    else:
        L = _lcs_subseq(lock_ja, acc_n)              # 子序列，容忍错字
        lr = L / float(min(lo, ln))
        base = max(lr, jaccard(lock_ja, acc_n))
        cov_new = L / float(ln)
        cov_old = L / float(lo)
        gate = min(cov_new, cov_old)
    return base * gate, {"lcs": L, "cov_new": cov_new, "cov_old": cov_old,
                         "base": base, "gate": gate}


def find_candidates(lock_ja, segs, old_t, window=MAX_MOVE, rule=None):
    """在新 ASR 段里找锁 ja 的候选落点。允许 1~3 段拼接。

    **返回 `(窗内候选, 窗外候选)`**，两边都按分数降序（每个起点只留最高分那条），
    元素：`{"start","score","sim","ja","ja_norm","lcs","cov_new","cov_old","base"}`。

    ⚠️ 2026-11-13（v3）：**先按时间窗筛，再排序**。原来是全轨算完直接取 `cands[0]`、
    再判 `MAX_MOVE` —— 窗外那个高分候选会把窗内的合格候选挡掉（整条锁被放弃），
    而且窗外候选还能混进「重复句近似并列」的判断，凭空造出待审。
    现在窗外的一律进 `outside`，只用于**说明拒绝原因**，不参与排序和消歧。

    ⚠️ 2026-11-08：加了**距离惩罚**。第一版只取 `sim_ratio` 最高的位置，
    结果 18 条丢失锁里有 10 条被匹配到 400~900 秒之外 —— 全是同一个高频片段
    （比如 `見たことのないもの` 在别处也出现）。同分时应该取**离原位置最近**的。
    惩罚上限 0.15，不会把真正的高分匹配挤掉（sim 1.00 vs 0.85 的差距仍保留）。

    ⚠️⚠️ 2026-11-14（v6）：打分口径可切（`rule`）。`bidir` 用双向覆盖替代单向的
    `over`，见 `score_span()` 的说明。旧口径 `old` 保留，用来在同一份快照上 A/B。
    """
    best_by_start = {}
    n = len(segs)
    for i in range(n):
        raw = segs[i].get("text") or ""
        acc_n, acc_r = norm_ja(raw), raw
        for k in range(0, MAX_SPAN):
            if k > 0:
                if i + k >= n:
                    break
                r = segs[i + k].get("text") or ""
                acc_n += norm_ja(r)
                acc_r += r
            if len(acc_n) > len(lock_ja) * 2.5:
                break
            s, d = score_span(lock_ja, acc_n, rule)
            st = float(segs[i].get("start") or 0)
            adj = s - min(abs(st - old_t) / 1000.0, 0.15) if old_t is not None else s
            cur = best_by_start.get(round(st, 2))
            if cur is None or adj > cur["score"]:
                best_by_start[round(st, 2)] = {
                    "start": st, "score": adj, "sim": s,
                    "ja": acc_r, "ja_norm": acc_n,
                    "lcs": d["lcs"], "cov_new": d["cov_new"],
                    "cov_old": d["cov_old"], "base": d["base"]}

    inside, outside = [], []
    for c in best_by_start.values():
        if window is None or old_t is None or abs(c["start"] - old_t) <= window:
            inside.append(c)
        else:
            outside.append(c)
    inside.sort(key=lambda c: (-c["score"], c["start"]))
    outside.sort(key=lambda c: (-c["score"], c["start"]))
    return inside, outside


def classify(zh, lines, lock_t):
    """复用 `lock_coverage` 的口径判落地状态。

    返回 `(state, hit_ts)`，state ∈ landed / misplaced / missing。
    """
    z = squash(zh)
    hit = [t for t, line in lines if z and z in line]
    if not hit:
        return "missing", []
    if lock_t is None or any(abs(t - lock_t) <= LAND_TOL for t in hit):
        return "landed", hit
    return "misplaced", hit


def resolve_lrc_dir(run_dir, rj, lrc_root):
    """成品 LRC 目录 + 来源标记。"""
    if lrc_root:
        d = os.path.join(lrc_root, rj)
        return d, "cli"
    d = os.path.join(run_dir, "05_term_lock", rj)
    if os.path.isdir(d):
        return d, "run"
    d2 = os.path.join(PROD, rj)
    if os.path.isdir(d2):
        return d2, "production"
    return d, "missing"


# ---------------------------------------------------------------- 计划

def new_work(rj, run_dir, locks_path):
    """一部作品的计划骨架（error 字段先留空，后面按情况填）。"""
    return {"rj": rj, "run_id": os.path.basename(run_dir) if run_dir else "",
            "run_dir": run_dir or "", "locks_file": locks_path,
            "lrc_dir": "", "lrc_source": "", "error": "", "error_kind": "",
            "locks_fingerprint": None, "stale": False, "stale_changes": [],
            "backup": "", "items": [],
            "stats": dict(locks=0, retired=0, landed=0, misplaced=0, missing=0,
                          no_anchor=0, unreadable=0, move=0, reanchor=0,
                          unchanged=0, conflict=0, contest=0, review=0, skip=0,
                          applied=0)}


def _item(rj, run_id, track, key, state, result, reason="", **kw):
    it = {"rj": rj, "run_id": run_id, "track": track, "old_key": key,
          "state": state, "result": result, "reason": reason,
          "new_key": None, "sim": None, "score": None, "drift_sec": None,
          "old_t": None, "new_t": None, "zh": "", "ja_old": "", "ja_new": "",
          "found_t": []}
    it.update(kw)
    return it


def plan_one(rj, run_dir, locks_path, lrc_root=None, include_landed=False,
             rule=None):
    """算一部作品的完整计划（不写盘）。"""
    rule = rule or DEFAULT_RULE
    work = new_work(rj, run_dir, locks_path)
    stats = work["stats"]

    if not os.path.exists(locks_path):
        work["error"] = "锁文件不存在（%s）" % locks_path
        work["error_kind"] = "locks_missing"
        return work
    try:
        d, fp = read_locks(locks_path)
    except Exception as e:
        work["error"] = "锁文件读不了：%s" % e
        work["error_kind"] = "locks_unreadable"
        return work
    work["locks_fingerprint"] = fp
    stats["locks"] = len(d)

    if not run_dir or not os.path.isdir(run_dir):
        work["error"] = "找不到 run（新 ASR 无处可比）"
        work["error_kind"] = "run_missing"
        return work

    lrc_dir, lrc_src = resolve_lrc_dir(run_dir, rj, lrc_root)
    work["lrc_dir"], work["lrc_source"] = lrc_dir, lrc_src
    if lrc_src == "missing":
        work["error"] = "成品 LRC 目录不存在（run 内 05_term_lock 与生产目录都没有）"
        work["error_kind"] = "lrc_missing"

    idx = _pos_index(d)
    segs_cache, lines_cache, items = {}, {}, []
    for key, v in d.items():
        if not isinstance(v, dict):
            continue
        track, ts = split_key(key)
        zh = (v.get("zh") or "").strip()
        ja_raw = v.get("ja") or ""
        ja = norm_ja(ja_raw)
        if (v.get("status") or "") in RETIRED:
            stats["retired"] += 1
            continue
        if not zh:
            stats["unreadable"] += 1
            items.append(_item(rj, work["run_id"], track, key, "unreadable",
                               "unreadable", "锁文为空", zh=zh, ja_old=ja_raw))
            continue
        if track not in lines_cache:
            lines_cache[track] = track_lines(lrc_dir, track)
        lines = lines_cache[track]
        if lines is None:
            stats["unreadable"] += 1
            items.append(_item(rj, work["run_id"], track, key, "unreadable",
                               "unreadable", "成品里没有这一轨（%s）" % lrc_name(track),
                               zh=zh, ja_old=ja_raw))
            continue

        old_t = sec(ts)
        state, hit = classify(zh, lines, old_t)
        if state == "landed":
            stats["landed"] += 1
            if include_landed:
                items.append(_item(rj, work["run_id"], track, key, state, "landed",
                                   "锁文已在当前轨道落地（±%.0fs 内）" % LAND_TOL,
                                   zh=zh, ja_old=ja_raw, old_t=old_t, found_t=hit[:4]))
            continue
        if not ja:
            # 与 missing / misplaced 互斥：无锚点就没有证据，一律交人工，不参与迁移统计
            stats["no_anchor"] += 1
            items.append(_item(rj, work["run_id"], track, key, state, "no_anchor",
                               "无日文锚点（%s），匹配器没有证据可用"
                               "（lock_migrate.py 或人工）"
                               % ("同轨错位但无锚" if state == "misplaced" else "未落地"),
                               zh=zh, ja_old=ja_raw, old_t=old_t, found_t=hit[:4]))
            continue
        stats[state] += 1
        if len(ja) < 6:
            items.append(_item(rj, work["run_id"], track, key, state, "skip",
                               "日文锚点过短（%d 字 < 6）" % len(ja),
                               zh=zh, ja_old=ja_raw, old_t=old_t, found_t=hit[:4]))
            continue
        if old_t is None:
            items.append(_item(rj, work["run_id"], track, key, state, "skip",
                               "时间戳无法解析（%r）" % ts,
                               zh=zh, ja_old=ja_raw, found_t=hit[:4]))
            continue

        if track not in segs_cache:
            segs_cache[track] = load_segs(run_dir, rj, track)
        segs, err = segs_cache[track]
        if segs is None:
            stats["unreadable"] += 1
            items.append(_item(rj, work["run_id"], track, key, state, "unreadable",
                               err, zh=zh, ja_old=ja_raw, old_t=old_t, found_t=hit[:4]))
            continue

        # ⚠️ 时间窗在**排序之前**筛掉（v3 补修）。窗外的只用来解释拒绝原因。
        cands, outside = find_candidates(ja, segs, old_t, rule=rule)
        if not cands:
            if outside:
                c = outside[0]
                why = ("窗内无候选；窗外最近 %.2fs（%+.0fs，超出 ±%.0fs 窗口，"
                       "score %.2f）" % (c["start"], c["start"] - old_t, MAX_MOVE,
                                         c["score"]))
                near = {"t": round(c["start"], 2), "drift_sec": round(c["start"] - old_t, 2),
                        "sim": round(c["sim"], 4), "score": round(c["score"], 4)}
            else:
                why = "新 ASR 里没有任何候选段"
                near = None
            items.append(_item(rj, work["run_id"], track, key, state, "skip", why,
                               zh=zh, ja_old=ja_raw, old_t=old_t, found_t=hit[:4],
                               nearest_outside=near))
            continue
        best = cands[0]
        drift = best["start"] - old_t
        # 次佳候选（不同落点）—— 给人工复查用，不参与判定
        alt = None
        for c in cands[1:]:
            if abs(c["start"] - best["start"]) > TIE_GAP:
                alt = {"t": round(c["start"], 2), "sim": round(c["sim"], 4),
                       "score": round(c["score"], 4),
                       "cov_old": round(c["cov_old"], 4),
                       "ja": (c["ja"] or "")[:60]}
                break
        cov_fields = dict(cov_new=round(best["cov_new"], 4),
                          cov_old=round(best["cov_old"], 4),
                          lcs_len=best["lcs"], text_sim=round(best["base"], 4),
                          alt=alt)
        if best["score"] < MIN_SIM:
            # 分三档：碎片（放弃）/ 覆盖不足（待审）/ 文本差异大（待审）。
            # 「待审」是刻意的——这类候选往往**是对的**（ASR 把长句切碎或写错字），
            # 只是证据不够自动迁移；直接 skip 会让人看不到它们。
            if best["cov_old"] < LOW_COV_HARD:
                res = "skip"
                why = ("短片段：新锚只覆盖旧锚的 %.0f%%（%d/%d 字），"
                       "文本相似 %.2f 是包含关系造成的虚高，不够自动迁移资格"
                       % (best["cov_old"] * 100, best["lcs"], len(ja), best["base"]))
            elif best["cov_old"] < MIN_COV_OLD:
                res = "review"
                why = ("覆盖不足：新锚只覆盖旧锚的 %.0f%%（%d/%d 字），"
                       "可能是长句被切碎，待人工"
                       % (best["cov_old"] * 100, best["lcs"], len(ja)))
            else:
                res = "review"
                why = ("文本差异大：覆盖 %.0f%% 但相似度只有 %.2f"
                       "（score %.2f < %.2f），待人工"
                       % (best["cov_old"] * 100, best["base"], best["score"], MIN_SIM))
            items.append(_item(rj, work["run_id"], track, key, state, res, why,
                               zh=zh, ja_old=ja_raw, old_t=old_t, found_t=hit[:4],
                               sim=round(best["sim"], 4), score=round(best["score"], 4),
                               new_t=best["start"], drift_sec=round(drift, 2),
                               **cov_fields))
            continue

        # 重复句近似并列 → 待审（错位比丢失更坏，不猜）
        #
        # ⚠️ 2026-11-13：第一版只比分数（`Δscore < TIE`），结果 303 条里 304 条被
        # 判成待审 —— ASMR 的复读句到处都是，隔 4 秒的**同一句下一次重复**也算「并列」。
        # 但那种情况**时间先验已经决定得了**（原位就在 A 附近，B 在 7 秒外）。
        # 真正需要人工的是「时间也分不清」：两处到原位的距离几乎相等，分数也几乎相等
        # （典型：原位落在两次重复的正中间）。所以三个条件都要满足才判待审。
        # 只跟**窗内**候选比（v3）：窗外候选时间上早就不可能，不该造出待审。
        d_best = abs(drift)
        rival = None
        for c in cands[1:]:
            if abs(c["start"] - best["start"]) <= TIE_GAP:
                continue
            if c["score"] < best["score"] - TIE or c["sim"] < best["sim"] - TIE_SIM:
                continue
            if abs(abs(c["start"] - old_t) - d_best) > DIST_TIE:
                continue
            rival = c
            break
        if rival is not None:
            items.append(_item(rj, work["run_id"], track, key, state, "review",
                               "重复句近似并列且时间分不清：%.2fs(sim %.2f, 距原位 %.1fs) "
                               "vs %.2fs(sim %.2f, 距原位 %.1fs)"
                               % (best["start"], best["sim"], d_best,
                                  rival["start"], rival["sim"],
                                  abs(rival["start"] - old_t)),
                               zh=zh, ja_old=ja_raw, old_t=old_t, found_t=hit[:4],
                               sim=round(best["sim"], 4), score=round(best["score"], 4),
                               new_t=best["start"], drift_sec=round(drift, 2),
                               rival_t=round(rival["start"], 2),
                               rival_score=round(rival["score"], 4),
                               new_key="%s|%s" % (track, fmt(best["start"])),
                               **cov_fields))
            continue

        # 同轨错位：锁文在 X 秒，日文锚点却指向 Y 秒 → 两处证据互相矛盾，交人工
        if state == "misplaced" and not any(
                abs(t - best["start"]) <= ANCHOR_TOL for t in hit):
            items.append(_item(rj, work["run_id"], track, key, state, "review",
                               "同轨错位：锁文出现在 %.2fs，日文锚点指向 %.2fs，待人工裁定"
                               % (hit[0], best["start"]),
                               zh=zh, ja_old=ja_raw, old_t=old_t, found_t=hit[:4],
                               sim=round(best["sim"], 4), score=round(best["score"], 4),
                               new_t=best["start"], drift_sec=round(drift, 2),
                               new_key="%s|%s" % (track, fmt(best["start"])),
                               **cov_fields))
            continue

        new_key = "%s|%s" % (track, fmt(best["start"]))
        same = (new_key == key)
        action = "unchanged" if (same and best["ja"] == ja_raw) else \
                 ("reanchor" if same else "move")

        # ⚠️⚠️ 2026-11-16：**显示行抢占**。`polish.apply_lock` 一条锁只落一个显示行，
        # 落完即 `recs.pop()`。所以「同一 cue 里两条活跃锁 + 只有一个显示行」时，
        # 先到的那条拿走、另一条永远没人消费 → 06 判 missing。
        #
        # 实测事故（RJ80000010 `[19:30.28]`）：`.mp3` 与 `.mp3.lrc` 是同一锁位的两条登记，
        # 只有后读入的 `.lrc` 生效（`.mp3` 本来就是 missing）。迁移把 `.mp3` 挪到
        # `[19:30.12]`（目标键空闲），于是这个 cue 里出现两条活跃锁，而它只切出一个显示行 ——
        # 迁入的那条拿到行，**原本落地的 `.lrc` 变成 missing**。汇总 77/12/7 一个数都没动。
        #
        # 计划阶段能看见的判据：本条**当前被同锁位的活跃别名顶掉**（自己不生效），
        # 而目标时间又落在那个别名的 `ROW_RISK` 秒内 → 有抢同一个显示行的风险。
        # 全库实测：168 条 move 里只有 1 条同时满足，就是这一条（零误伤）；
        # 单看「目标 ±3s 内有别的锁」有 58 条，那是正常的「两条锁两个显示行」，不能拦。
        if action == "move":
            aliases = [k for k, active in idx.get(norm_key(key), [])
                       if active and ((d[k].get("zh") or "") if isinstance(d[k], dict)
                                      else str(d[k])).strip()]
            if aliases and aliases[-1] != key and abs(old_t - best["start"]) <= ROW_RISK:
                items.append(_item(rj, work["run_id"], track, key, state, "review",
                                   "显示行抢占：本条被同锁位的活跃别名顶掉（自己不生效），"
                                   "迁到 %.2fs 后可能与 %.2fs 的别名争用显示行"
                                   % (best["start"], old_t),
                                   zh=zh, ja_old=ja_raw, old_t=old_t, found_t=hit[:4],
                                   sim=round(best["sim"], 4), score=round(best["score"], 4),
                                   new_t=best["start"], drift_sec=round(drift, 2),
                                   new_key=new_key, ja_new=best["ja"],
                                   shadowed_by=[aliases[-1]],
                                   **cov_fields))
                continue

        items.append(_item(rj, work["run_id"], track, key, state, action, "",
                           zh=zh, ja_old=ja_raw, old_t=old_t, found_t=hit[:4],
                           sim=round(best["sim"], 4), score=round(best["score"], 4),
                           new_t=best["start"], drift_sec=round(drift, 2),
                           new_key=new_key, ja_new=best["ja"], **cov_fields))

    work["items"] = items
    _resolve_conflicts(work, d, idx)
    _recount(work)
    return work


def norm_key(key):
    """锁键 → **运行时锁位**（与 `polish.load_locks` 同口径）：剥掉文件名末尾的 `.lrc`（大小写无关）。

    ⚠️⚠️ 2026-11-14：`x.mp3|[t]` 和 `x.mp3.lrc|[t]` 是两个不同的 JSON 键，但
    `polish.load_locks()` 会先 `if fn.lower().endswith(".lrc"): fn = fn[:-4]`，再用
    `(轨道名, 时间戳)` 建 `LOCK_RAW` —— 也就是说它们在 04 眼里是**同一个锁位**，
    **后读入的会覆盖前一条的译文与锚点**。所以目标键的比较必须用这个规范化位置，
    比原始字符串会漏掉整整一类冲突（v4 就把 RJ80000013 `[00:44.08]` 和
    RJ80000071 `[07:19.56]` 判成了 `reanchor`，而这两个位置上都躺着一条有效的 `.lrc` 别名锁）。
    """
    fn, ts = split_key(key)
    return "%s|%s" % (asr_stem(fn), ts)


def _pos_index(d):
    """{规范化锁位: [(原键, 是否有效)]}。

    `retired` / `review_required` 在 `load_locks` 里被整条跳过，**不占运行时位置**，
    所以它们不算占用方（只作为 `retired_aliases` 提示）。
    """
    idx = {}
    for k, v in d.items():
        act = not (isinstance(v, dict) and (v.get("status") or "") in RETIRED)
        idx.setdefault(norm_key(k), []).append((k, act))
    return idx


def _target_occupants(it, idx):
    """列出会挡住运行时锁位或被同名 JSON 键覆盖的记录。"""
    target = it["new_key"]
    return [k for k, active in idx.get(norm_key(target), [])
            if k != it["old_key"] and (active or k == target)]


def _mark_conflict(it, d, idx, why):
    """目标锁位被占用 → 改判 `conflict`，并把**原始目标键 + 占用方原键**一起写进明细。"""
    live = _target_occupants(it, idx)
    if not live:
        # 同一锁位上只有退役/待审的别名：`load_locks` 会跳过它们，不算占用，只记一笔提示
        pos = norm_key(it["new_key"])
        dead = [k for k, act in idx.get(pos, []) if not act and k != it["old_key"]]
        if dead:
            it["retired_aliases"] = dead
        return False
    pos = norm_key(it["new_key"])
    occ = live[0]
    v = d.get(occ)
    it["result"] = "conflict"
    it["reason"] = why
    it["conflict_with"] = {
        "key": it["new_key"],              # 原始目标键（可能是 `.mp3` 也可能是 `.mp3.lrc` 形态）
        "norm_key": pos,                   # 规范化锁位（04 实际用的那个）
        "occupant_key": occ,               # 占用方原键
        "occupant_keys": live,
        # 占用方与本条记录**同一个锁位** → 是「同一位置的另一种写法」（别名锁）
        "alias": pos == norm_key(it["old_key"]),
        "zh": (v.get("zh") if isinstance(v, dict) else str(v)) or "",
        "ja": (v.get("ja") if isinstance(v, dict) else "") or "",
    }
    # 同句重复：两条锁的日文锚点一致（或互相包含）→ 大概率是「同一句被人工改过两次」，
    # 人工只需要挑一条留下，不用逐条听音频。
    a, b = norm_ja(it["ja_old"]), norm_ja(it["conflict_with"]["ja"])
    if a and b and (a in b or b in a):
        it["conflict_with"]["same_sentence"] = True
        it["reason"] = why + "（同一句的另一条登记）"
    return True


def _resolve_conflicts(work, d, idx=None):
    """目标键验证：已占用 / 多条候选争同一目标 → 保留原记录，双方写进计划。

    **一律按 `norm_key()` 规范化后的锁位比较**（`.mp3` 与 `.mp3.lrc` 是同一个位置）。

    必须先做「争同一目标」，再做「目标已占用」：两条候选同时指向 K，
    不管 K 原本空不空，两条都不能自动写。
    """
    idx = idx if idx is not None else _pos_index(d)
    props = [it for it in work["items"] if it["result"] in ("move", "reanchor", "unchanged")]

    by_target = {}
    for it in props:
        by_target.setdefault(norm_key(it["new_key"]), []).append(it)

    for pos, group in by_target.items():
        # 原位重锚（old==new）本身不算「争」：它是这条记录自己的位置
        movers = [it for it in group if norm_key(it["old_key"]) != pos]
        if len(movers) > 1:
            keys = [it["old_key"] for it in movers]
            for it in movers:
                it["result"] = "contest"
                it["reason"] = "%d 条候选争同一目标锁位 %s" % (len(movers), pos)
                it["contest_with"] = [k for k in keys if k != it["old_key"]]

    for it in props:
        if it["result"] not in ("move", "reanchor"):
            continue
        _mark_conflict(it, d, idx, "目标锁位或原始键已被占用，保留原记录（未覆盖）")

    # `unchanged` 本来就不写盘，不改判；但同一锁位上有别名锁要让人看见
    for it in props:
        if it["result"] != "unchanged":
            continue
        live = _target_occupants(it, idx)
        if live:
            it["alias_keys"] = live


def _recount(work):
    """结果计数一律从 items 重算 → 汇总永远与逐条结果一致。

    `landed` 不在此列：默认它不进 items（只统计），`include_landed` 时才列。
    """
    st = work["stats"]
    c = dict((k, 0) for k in RECOUNT_KEYS)
    for it in work["items"]:
        if it["result"] in c:
            c[it["result"]] += 1
    st.update(c)
    return st


def build_plan(locks_dir=LOCKS, runs_root=RUNS, rj=None, all_=False,
               run_dir=None, lrc_root=None, include_landed=False, rule=None):
    """整份计划。返回 plan dict（含 works / summary / problems / status / exit_code）。"""
    rule = rule or DEFAULT_RULE
    if rule not in SCORE_RULES:
        sys.stderr.write("--rule 只支持 %s\n" % " / ".join(SCORE_RULES))
        raise SystemExit(2)
    plan = {"tool": "lock_realign", "version": TOOL_VERSION, "rule": rule,
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "locks_dir": os.path.abspath(locks_dir),
            "runs_dir": os.path.abspath(runs_root),
            "lrc_root": os.path.abspath(lrc_root) if lrc_root else "",
            "thresholds": {"MAX_MOVE": MAX_MOVE, "MIN_SIM": MIN_SIM,
                           "TIE": TIE, "TIE_SIM": TIE_SIM, "DIST_TIE": DIST_TIE,
                           "LAND_TOL": LAND_TOL, "ANCHOR_TOL": ANCHOR_TOL,
                           "TIE_GAP": TIE_GAP, "MIN_COV_OLD": MIN_COV_OLD,
                           "LOW_COV_HARD": LOW_COV_HARD},
            "applied": False, "problems": [], "scope": "", "works": []}

    if run_dir and not os.path.isdir(run_dir):
        # 指定了不存在的 run：照样出计划，让调用方能从 JSON 里读到原因
        plan["scope"] = "single"
        w = new_work(rj or "", run_dir, os.path.join(locks_dir, (rj or "UNKNOWN") + ".json"))
        w["error"] = "指定的 run 目录不存在：%s" % run_dir
        w["error_kind"] = "run_not_found"
        plan["works"].append(w)
        _summarize(plan)
        _finalize(plan)
        return plan

    if run_dir:
        rj_run = rj_of_run(run_dir)
        if rj and rj != rj_run:
            sys.stderr.write("--run 是 %s，与 --rj %s 不一致\n" % (rj_run, rj))
            raise SystemExit(2)
        if not rj_run:
            sys.stderr.write("--run 里认不出 RJ 号：%s\n" % run_dir)
            raise SystemExit(2)
        works_rj = [rj_run]
        plan["scope"] = "single"
    elif rj:
        works_rj = [rj]
        plan["scope"] = "single"
    elif all_:
        works_rj = sorted(os.path.basename(p)[:-5]
                          for p in glob.glob(os.path.join(locks_dir, "RJ*.json"))
                          if re.match(r"^RJ\d+$", os.path.basename(p)[:-5]))
        plan["scope"] = "all"
    else:
        sys.stderr.write("要 --rj / --all / --run 之一\n")
        raise SystemExit(2)

    for r in works_rj:
        rdir = run_dir if run_dir else latest_run(runs_root, r)
        lp = os.path.join(locks_dir, r + ".json")
        plan["works"].append(plan_one(r, rdir, lp, lrc_root=lrc_root,
                                      include_landed=include_landed, rule=rule))
    _summarize(plan)
    _finalize(plan)
    return plan


# ---------------------------------------------------------------- 互斥与写盘

class GuardTimeout(RuntimeError):
    """等锁超时。"""


def _try_lock(fd):
    """非阻塞抢独占锁。抢到返回 True，被别人持有返回 False。"""
    if fcntl is not None:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False
    if msvcrt is not None:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    raise RuntimeError("没有可用的文件锁实现（既没有 fcntl 也没有 msvcrt）")


def _unlock(fd):
    if fcntl is not None:
        fcntl.flock(fd, fcntl.LOCK_UN)
    elif msvcrt is not None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)


class Guard(object):
    """跨进程互斥（`locks_dir/_locks/<rj>.lock`），用**操作系统文件锁**。

    「重算指纹 → 校验 → 备份 → 替换」必须整段在锁内，否则两个并发调用会各自
    通过自己那份旧版本的校验，然后互相覆盖。

    ⚠️⚠️ 2026-11-13 二次补修。第一版是「`O_CREAT|O_EXCL` 建锁文件 + 锁文件年龄超过
    300 秒就抢过来」，两个致命缺陷：

    1. **活锁能被抢**。只要把锁文件的 mtime 调旧（`os.utime` 甚至一次备份还原），
       第二个进程就判定「陈旧」直接 `unlink` 抢锁 —— 持有者还活着、还在写盘。
    2. **旧持有者能删掉新持有者的锁**。退出时无条件 `unlink`，于是
       A 退出 → B 抢到 → A 又执行一次 `__exit__`（或 A 的 finally 晚到）就把 B 的锁删了；
       更糟的是 `unlink` 会让下一个进程拿到**新 inode**，双方各自"持有"同一把锁。

    现在改成 OS 文件锁：锁的生命周期挂在**文件句柄**上，句柄关闭或进程退出（含 `os._exit`、
    崩溃）由内核自动释放，所以**没有任何年龄判断**，也就不可能抢活锁。锁文件**永不 unlink**
    （unlink 会换 inode，那是上面第 2 条的根因），只当固定的"闸门"用。
    POSIX 走 `fcntl.flock`，Windows 走 `msvcrt.locking`（字节区间锁）。
    """

    def __init__(self, locks_dir, name, timeout=GUARD_TIMEOUT):
        self.dir = os.path.join(locks_dir, "_locks")
        self.path = os.path.join(self.dir, name + ".lock")
        self.timeout = timeout
        self.fd = None

    def __enter__(self):
        os.makedirs(self.dir, exist_ok=True)
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o644)
        try:
            if os.fstat(fd).st_size == 0:
                # Windows 的字节区间锁要求文件里真有那 1 个字节
                os.write(fd, b"0")
                os.lseek(fd, 0, os.SEEK_SET)
            t0 = time.time()
            while True:
                if _try_lock(fd):
                    break
                if time.time() - t0 > self.timeout:
                    raise GuardTimeout("等锁超时（%s）" % self.path)
                time.sleep(0.05)
            # 只写诊断信息（谁持有），不影响锁本身：锁在第 0 字节，token 写在第 1 字节起
            try:
                os.lseek(fd, 1, os.SEEK_SET)
                os.write(fd, ("%d@%.3f" % (os.getpid(), time.time())).encode("ascii"))
                os.fsync(fd)
            except OSError:
                pass
            os.lseek(fd, 0, os.SEEK_SET)
        except BaseException:
            os.close(fd)
            raise
        self.fd = fd
        return self

    def __exit__(self, *exc):
        if self.fd is not None:
            fd, self.fd = self.fd, None
            try:
                _unlock(fd)
            except OSError:
                pass
            try:
                os.close(fd)          # 关句柄即释放；**不 unlink**
            except OSError:
                pass
        return False


def _backup(locks_dir, path):
    """独立备份，**独占创建**：已存在的备份绝不覆盖，两个进程也写不到同一个名字。"""
    bak_dir = os.path.join(locks_dir, "_backup_%s" % time.strftime("%Y%m%d"))
    os.makedirs(bak_dir, exist_ok=True)
    base = os.path.basename(path)
    stem, ext = os.path.splitext(base)
    cands = [base, "%s.%s%s" % (stem, time.strftime("%H%M%S"), ext)]
    cands += ["%s.%s_%d%s" % (stem, time.strftime("%H%M%S"), n, ext) for n in range(1, 1000)]
    for name in cands:
        dst = os.path.join(bak_dir, name)
        try:
            fd = os.open(dst, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            continue
        try:
            with io.open(fd, "wb") as out, io.open(path, "rb") as src:
                shutil.copyfileobj(src, out)
                out.flush()
                os.fsync(out.fileno())
        except BaseException:
            try:
                os.unlink(dst)
            except OSError:
                pass
            raise
        return dst
    raise RuntimeError("备份名用尽：%s" % path)


def _atomic_write_json(path, obj):
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".lockrealign_", suffix=".json", dir=d)
    try:
        with io.open(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _stale_changes(work, d_now):
    """计划之后被改动的条目（只在指纹不一致时调用，用来解释「为什么过期」）。"""
    idx = _pos_index(d_now)
    out = []
    for it in work["items"]:
        if it["result"] not in ("move", "reanchor"):
            continue
        k = it["old_key"]
        v = d_now.get(k)
        if v is None:
            out.append({"key": k, "kind": "old_key_removed"})
            continue
        if not isinstance(v, dict):
            out.append({"key": k, "kind": "record_shape_changed"})
            continue
        if (v.get("status") or "") in RETIRED:
            out.append({"key": k, "kind": "status_retired",
                        "status": v.get("status")})
            continue
        if (v.get("ja") or "") != it["ja_old"]:
            out.append({"key": k, "kind": "anchor_updated",
                        "ja_now": v.get("ja") or ""})
            continue
        if (v.get("zh") or "").strip() != it["zh"]:
            out.append({"key": k, "kind": "zh_updated", "zh_now": v.get("zh") or ""})
            continue
        tgt = it["new_key"]
        if norm_key(tgt) != norm_key(k):
            live = _target_occupants(it, idx)
            if live:
                out.append({"key": k, "kind": "target_taken",
                            "target": tgt, "occupant_keys": live})
        elif _target_occupants(it, idx):
            # 原位重锚，但同一锁位上冒出了别名锁
            out.append({"key": k, "kind": "alias_appeared",
                        "target": tgt, "occupant_keys": _target_occupants(it, idx)})
    return out


def apply_plan(plan, locks_dir=None):
    """按计划写盘。

    每部作品在互斥锁内「重读 → 校验版本 → 备份 → 原子替换」。
    返回 `{"files","backups","changes","problems"}`；`problems` 里
    `stale_plan` / `write_failed` / `locks_missing` 都是作业级失败。
    """
    locks_dir = locks_dir or plan["locks_dir"]
    out = {"files": 0, "backups": [], "changes": 0, "problems": []}
    for w in plan["works"]:
        if w.get("error"):
            continue                     # 计划阶段已经报过，别重复报
        todo = [it for it in w["items"] if it["result"] in ("move", "reanchor")]
        if not todo:
            continue
        path = w["locks_file"]
        rj = w["rj"]

        try:
            guard = Guard(locks_dir, rj or os.path.basename(path))
            guard.__enter__()
        except Exception as e:
            out["problems"].append({"level": "error", "kind": "write_failed", "rj": rj,
                                    "detail": "拿不到写盘互斥锁：%s" % e})
            continue
        try:
            if not os.path.exists(path):
                out["problems"].append({"level": "error", "kind": "locks_missing",
                                        "rj": rj, "detail": "写盘时锁文件不见了"})
                continue
            try:
                d, fp = read_locks(path)
            except Exception as e:
                out["problems"].append({"level": "error", "kind": "locks_unreadable",
                                        "rj": rj, "detail": "写盘时锁文件读不了：%s" % e})
                continue

            want = w.get("locks_fingerprint") or {}
            if not want or want.get("sha256") != fp["sha256"]:
                # ⚠️ 计划之后有人改过锁文件（可能是人工改的 status/ja/zh，也可能是
                # 另一个并发调用已经写过）。**整部作品拒绝写盘，保留当前字节**。
                ch = _stale_changes(w, d)
                w["stale"] = True
                w["stale_changes"] = ch
                out["problems"].append({
                    "level": "error", "kind": "stale_plan", "rj": rj,
                    "detail": "锁文件在生成计划后被改动，已保留当前文件未写盘（%d 条差异）"
                              % len(ch),
                    "changes": ch[:50]})
                continue

            # 逐条复查目标锁位（指纹一致时理论上是多余的，留作双保险）。
            # ⚠️ 用 `norm_key()` 同一套口径：`.mp3` 与 `.mp3.lrc` 在 04 眼里是同一个位置。
            idx = _pos_index(d)
            for it in todo:
                _mark_conflict(it, d, idx,
                               "写盘前复查：目标锁位已被占用，保留原记录")
            todo = [it for it in todo if it["result"] in ("move", "reanchor")]
            if not todo:
                _recount(w)
                continue

            bak = _backup(locks_dir, path)

            stamp = time.strftime("%Y%m%d")
            by_old = dict((it["old_key"], it) for it in todo)
            newd, pending = {}, []
            for k, v in d.items():
                it = by_old.get(k)
                if it is None or it["result"] not in ("move", "reanchor"):
                    newd[k] = v
                    continue
                v = dict(v) if isinstance(v, dict) else {"zh": str(v)}
                v["ja"] = it["ja_new"]
                v["ja_norm"] = norm_ja(it["ja_new"])
                v["ja_src"] = "lock_realign:v3"
                v.setdefault("ts_orig", it["old_key"].split("|")[-1])
                v["realign_run"] = it["run_id"]
                v["realign_sim"] = it["sim"]
                v["realign_at"] = stamp
                newd[it["new_key"]] = v
                pending.append(it)

            # ⚠️⚠️ 2026-11-13 二次补修：**先落盘，成功之后才记账**。
            # 原来在 `_atomic_write_json()` 之前就 `it["applied"]=True`、`changes += 1`、
            # `stats["applied"] += 1`，一旦原子替换抛异常（磁盘满、权限、被占用），
            # 文件字节没变、`files=0`，却报告「改动了 3 条」—— 调用方会以为写成功了。
            # 现在 `_atomic_write_json` 抛异常就一路跳到 except，`pending` 一条都不记账。
            _atomic_write_json(path, newd)
            out["files"] += 1
            out["backups"].append(bak)
            out["changes"] += len(pending)
            w["backup"] = bak
            for it in pending:
                it["applied"] = True
            w["stats"]["applied"] = w["stats"].get("applied", 0) + len(pending)
            _recount(w)
        except Exception as e:
            out["problems"].append({"level": "error", "kind": "write_failed", "rj": rj,
                                    "detail": "写盘失败：%s" % e})
        finally:
            guard.__exit__()

    plan["applied"] = bool(out["files"])
    _summarize(plan)
    return out


def _summarize(plan):
    """把各作品的 stats 汇总到 plan["summary"]（写盘后要重算，否则 applied 停在 0）。"""
    total = {}
    for w in plan["works"]:
        for k, n in w["stats"].items():
            total[k] = total.get(k, 0) + n
    plan["summary"] = total
    return total


def _finalize(plan, extra=None):
    """算 problems / status / exit_code。

    退出码语义（调用方可据此判断成功与否）：
      0 = 计划正常（`conflict`/`contest`/`review`/`skip` 都是正常结果）
      1 = 有作业级失败：指定 run 不存在、锁文件读不了、计划过期、写盘失败
      2 = 参数用法错误（argparse 与 build_plan 自己抛）
    """
    problems = list(plan.get("problems") or [])
    single = plan.get("scope") == "single"
    for w in plan["works"]:
        kind = w.get("error_kind")
        if not kind:
            continue
        soft = kind in SOFT_ERRORS and not single
        problems.append({"level": "warning" if soft else "error", "kind": kind,
                         "rj": w["rj"], "detail": w.get("error") or ""})
    for p in (extra or []):
        problems.append(p)
    plan["problems"] = problems
    hard = [p for p in problems if p["level"] == "error"]
    plan["status"] = "error" if hard else ("warning" if problems else "ok")
    plan["exit_code"] = 1 if hard else 0
    return plan["exit_code"]


# ---------------------------------------------------------------- 输出

def print_human(plan, out=None):
    out = out or sys.stdout          # 别把默认值绑成 import 时的 sys.stdout（重定向会失效）
    s = plan["summary"]
    out.write("%-11s %-34s %5s %5s %5s %5s %5s | %4s %4s %4s %4s %4s %4s %4s\n"
              % ("作品", "run", "锁", "落地", "错位", "丢失", "无锚",
                 "迁移", "重锚", "冲突", "争用", "待审", "放弃", "无变"))
    for w in plan["works"]:
        if w["error"]:
            out.write("%-11s ⚠️ %s\n" % (w["rj"], w["error"]))
        st = w["stats"]
        out.write("%-11s %-34s %5d %5d %5d %5d %5d | %4d %4d %4d %4d %4d %4d %4d\n"
                  % (w["rj"], (w["run_id"] or "-")[:34], st.get("locks", 0),
                     st.get("landed", 0), st.get("misplaced", 0), st.get("missing", 0),
                     st.get("no_anchor", 0), st.get("move", 0), st.get("reanchor", 0),
                     st.get("conflict", 0), st.get("contest", 0), st.get("review", 0),
                     st.get("skip", 0), st.get("unchanged", 0)))
        if w.get("stale"):
            out.write("   ⚠️ 计划已过期（锁文件被改动，未写盘）\n")
        for it in w["items"]:
            if it["result"] not in ("move", "reanchor", "conflict", "contest", "review"):
                continue
            out.write("   %-8s %s → %s  sim %.2f  %+.1fs  %s\n"
                      % (it["result"], it["old_key"].split("|")[-1],
                         (it["new_key"] or "-").split("|")[-1],
                         it["sim"] if it["sim"] is not None else float("nan"),
                         it["drift_sec"] if it["drift_sec"] is not None else 0.0,
                         it["zh"][:30]))
            if it["reason"]:
                out.write("            %s\n" % it["reason"])
    out.write("\n合计：锁 %d / 落地 %d / 同轨错位 %d / 真丢失 %d / 无锚点 %d / 不可读 %d\n"
              % (s.get("locks", 0), s.get("landed", 0), s.get("misplaced", 0),
                 s.get("missing", 0), s.get("no_anchor", 0), s.get("unreadable", 0)))
    out.write("可执行：迁移 %d / 原位重锚 %d / 无变化 %d；"
              "需人工：冲突 %d / 争用 %d / 待审 %d；放弃 %d；退役 %d\n"
              % (s.get("move", 0), s.get("reanchor", 0), s.get("unchanged", 0),
                 s.get("conflict", 0), s.get("contest", 0), s.get("review", 0),
                 s.get("skip", 0), s.get("retired", 0)))
    for p in plan.get("problems") or []:
        out.write("   %s %-16s %-10s %s\n"
                  % ("❌" if p["level"] == "error" else "⚠️",
                     p["kind"], p.get("rj") or "-", p.get("detail") or ""))
    out.write("状态：%s（退出码 %d）· 打分口径 %s · %s\n"
              % (plan.get("status", "ok"), plan.get("exit_code", 0),
                 plan.get("rule", DEFAULT_RULE),
                 "已写盘" if plan["applied"] else "干跑，加 --apply 写盘"))


def main(argv=None):
    ap = argparse.ArgumentParser(description="句级锁按日文锚点重对齐（先计划、后写盘）")
    ap.add_argument("--rj", default="")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--run", default="", help="指定 run 目录（默认取该作品最新 production）")
    ap.add_argument("--runs", default=RUNS, help="runs 根目录")
    ap.add_argument("--locks", default=LOCKS, help="锁目录（试跑请指向副本）")
    ap.add_argument("--lrc", default="", help="成品 LRC 根目录（默认用 run 内 05_term_lock）")
    ap.add_argument("--apply", action="store_true", help="按计划写盘（先独立备份 + 原子替换）")
    ap.add_argument("--json", nargs="?", const="-", default=None,
                    metavar="PATH", help="输出机器可读计划；省略 PATH 打到 stdout")
    ap.add_argument("--include-landed", action="store_true", help="计划里也列出已落地的锁")
    ap.add_argument("--rule", default=DEFAULT_RULE, choices=SCORE_RULES,
                    help="打分口径：bidir=双向覆盖（默认）/ old=v5 及以前的单向 over")
    a = ap.parse_args(argv)

    plan = build_plan(locks_dir=a.locks, runs_root=a.runs, rj=a.rj, all_=a.all,
                      run_dir=a.run, lrc_root=a.lrc, include_landed=a.include_landed,
                      rule=a.rule)

    res = None
    if a.apply:
        res = apply_plan(plan, locks_dir=a.locks)
        _finalize(plan, extra=res["problems"])

    if a.json is not None:
        txt = json.dumps(plan, ensure_ascii=False, indent=1)
        if a.json == "-":
            sys.stdout.write(txt + "\n")
            sys.stdout.flush()
            sink = sys.stderr          # 别污染 stdout 的 JSON
        else:
            with io.open(a.json, "w", encoding="utf-8") as f:
                f.write(txt)
            print_human(plan)
            print("\n计划已写入 %s" % a.json)
            sink = sys.stdout
    else:
        print_human(plan)
        sink = sys.stdout

    if res:
        if res["files"]:
            sink.write("\n→ 已写盘 %d 个锁文件，改动 %d 条；备份：\n   %s\n"
                       % (res["files"], res["changes"], "\n   ".join(res["backups"])))
        else:
            sink.write("\n→ 无可写盘改动（未动任何文件）\n")
        for p in res["problems"]:
            sink.write("   ⚠️ %s %s：%s\n" % (p["kind"], p.get("rj") or "-",
                                              p.get("detail") or ""))
    return plan.get("exit_code", 0)


if __name__ == "__main__":
    raise SystemExit(main())
