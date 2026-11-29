# -*- coding: utf-8 -*-
"""六个阶段的确定性执行器：01_asr → 02_asr_fix → 03_translate → 04_polish
→ 05_term_lock → 06_checks。

原则：
- 每阶段只做一件事，产物落在 `runs/<id>/NN_xxx/`，**从不写生产目录**；
  进生产只有一条路：`pipeline promote`。
- 每阶段的输入/输出/参数/知识表/代码都进指纹；指纹不变就跳过（断点续跑）。
- 失败**不吞**：退出码非 0 即停，manifest 记 `failed`，`run` 再跑只重试该阶段。
- GPU 阶段持串行锁；`KIKOERU_GPU_LOCK_HELD=1` 表示外层（队列）已持锁，避免自锁。
"""
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time

from . import fingerprint as FP
from . import manifest, paths, queue


# ---------------------------------------------------------------- 上下文
class Ctx(object):
    def __init__(self, run, cfg, dry=False, force=False):
        self.run = run
        self.cfg = cfg
        self.dry = dry
        # force 要能传进子脚本：asr.py 有「json 已存在就跳过」的断点续跑，
        # 只绕过阶段级指纹缓存是不够的（2026-11-06：--force 跑出 7 秒假绿，
        # manifest 记 v2、产物还是 10-28 的旧 json）。
        self.force = force
        self.py = paths.python_exe(cfg)
        self.project = run.data["project"]
        self.source = run.data.get("source")
        self.script_dir = run.data.get("script_dir")
        self.env = dict(os.environ)
        self.env.setdefault("PYTHONIOENCODING", "utf-8")
        self.env["KIKOERU_ROOT"] = paths.ROOT
        # 「谁调谁传」的两个开关必须由管线显式给，否则子进程吃自己的默认值：
        #   translate.py 的 ENGINE 默认是 qwen（不是 hymt！），不传就会静默换引擎；
        #   cues.py 在 import 时读 KIKOERU_CUE_PIPELINE（默认 0=显示行）。
        # 2026-10-26 实测踩到：params 里记 hymt、实际跑 qwen —— 正是 manifest 要防的事。
        if cfg.get("engine"):
            self.env["KIKOERU_ENGINE"] = str(cfg["engine"])
        self.env["KIKOERU_CUE_PIPELINE"] = str(int(cfg.get("cue_pipeline", 1)))
        # 切分旋钮同样「谁调谁传」：cfg → env → scripts/knobs.py。
        # 不传的话脚本会吃 knobs.py 里的默认值，cfg 改了等于没改（R156 的教训）。
        self.env["KIKOERU_SEG_FLUSH_CHARS"] = str(int(cfg.get("seg_flush_chars", 10)))
        self.env["KIKOERU_CHUNK"] = str(int(cfg.get("chunk", 3)))
        if cfg.get("spk_prefix"):
            self.env["KIKOERU_SPK_PREFIX"] = "1"
        if cfg.get("track_memory"):
            self.env["KIKOERU_TRACK_MEMORY"] = "1"
        asr_m = cfg.get("asr_model") or (cfg.get("models") or {}).get("asr_model")
        if asr_m:
            self.env["FW_MODEL"] = str(asr_m)
            self.env["KIKOERU_ASR_MODEL"] = str(asr_m)

    def dir(self, stage, sub=""):
        d = os.path.join(self.run.stage_dir(stage), self.project, sub) if sub \
            else os.path.join(self.run.stage_dir(stage), self.project)
        os.makedirs(d, exist_ok=True)
        return d

    def log(self, stage, name):
        return os.path.join(self.run.stage_dir(stage), name)

    # 常用目录
    def asr_dir(self):
        return self.dir("01_asr", "asr")

    def asr_raw_dir(self):
        return self.dir("01_asr", "asr_raw")

    def fix_dir(self):
        return self.dir("02_asr_fix", "asr_fix")

    def draft_dir(self):
        return self.dir("03_translate", "draft")

    def out_dir(self):
        return self.dir("04_polish")

    def lock_dir(self):
        return self.dir("05_term_lock")


def final_dir(ctx):
    """最终产物目录：05_term_lock 存在就用它，否则退回 04_polish。

    05 必须是**独立目录**（GPT 评审 P0）：原地改 04 会让 04 记录的输出哈希失效，
    再也回答不了「润色模型原本输出什么」「term_lock 改了什么」。
    """
    d = ctx.lock_dir()
    if os.path.isdir(d) and glob.glob(os.path.join(d, "*.lrc")):
        return d
    return ctx.out_dir()


def effective_asr(ctx):
    """翻译/润色的源：有 asr_fix 用修正版，**但必须确认它真的是 ASR**。

    2026-10-26 踩坑：`asr_fix/` 里也可能放的是**候选清单**
    （`[{rule,t,base,other,diff}]`，asr_fix_scan 的扫描结果），
    只判「目录里有 json」会把候选清单当 ASR 喂给翻译 → 直接崩/静默错。
    判定标准：至少一个 json 是 `{"segments": [...]}` 形态。
    """
    fx = ctx.fix_dir()
    if os.path.isdir(fx):
        for p in sorted(glob.glob(os.path.join(fx, "*.json"))):
            try:
                d = json.load(open(p, encoding="utf-8"))
            except Exception:
                continue
            if isinstance(d, dict) and d.get("segments"):
                return fx
            break          # 第一个不是 ASR → 这目录不是修正版
    return ctx.asr_dir()


# ---------------------------------------------------------------- 工具
# 控制台回显守卫：`| head` 之类的截断会让 sys.stdout.write 抛 OSError(22)，
# 以前这会被当成「阶段失败」写进 manifest —— 假失败比没日志更糟。
_ECHO = [True]


def _echo(s):
    if not _ECHO[0]:
        return
    try:
        sys.stdout.write(s)
        sys.stdout.flush()
    except (BrokenPipeError, OSError):
        _ECHO[0] = False


def _tee(cmd, log_path, cwd=None, env=None):
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    t0 = time.time()
    _echo("\n$ %s\n" % " ".join('"%s"' % c if " " in c else c for c in cmd))
    with open(log_path, "a", encoding="utf-8") as lf:
        lf.write("\n$ %s\n" % " ".join(cmd))
        p = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True,
                             encoding="utf-8", errors="replace", bufsize=1)
        tail = []
        for line in p.stdout:
            _echo(line)
            lf.write(line)
            tail.append(line)
            if len(tail) > 300:
                tail.pop(0)
        p.wait()
    return p.returncode, "".join(tail), round(time.time() - t0, 1)


def _script(name):
    return os.path.join(paths.SCRIPTS, name)


def code_rec(scripts):
    return {s: manifest.sha256_file(_script(s)) for s in scripts}


def _src_rec(ctx):
    """音频源指纹：用 name+size+mtime（内容哈希对几百 MB 音频太贵，且音频不改）。"""
    src = ctx.source
    if not src or not os.path.isdir(src):
        return {"path": src, "method": "missing", "n_files": 0, "agg_sha256": None}
    files = sorted(glob.glob(os.path.join(src, "**", "*"), recursive=True))
    files = [f for f in files if os.path.isfile(f)]
    parts = []
    for f in files:
        st = os.stat(f)
        parts.append("%s|%d|%d" % (os.path.basename(f), st.st_size, int(st.st_mtime)))
    return {"path": src.replace("\\", "/"), "method": "stat",
            "n_files": len(files), "agg_sha256": manifest.sha256_text("\n".join(parts))}


def _locks_rec(ctx):
    p = os.path.join(paths.LOCKS, ctx.project + ".json")
    return manifest.file_rec(p) if os.path.exists(p) else {"path": p, "sha256": None, "bytes": None}


def _overlay_rec(ctx):
    p = os.path.join(paths.OVERLAY, ctx.project + ".json")
    return manifest.file_rec(p) if os.path.exists(p) else {"path": p, "sha256": None, "bytes": None}


def _ensure_server(ctx, model=None, stage="03_translate"):
    """启动 llama-server（幂等），并**按引擎校验模型**。KIKOERU_SLOTS 进环境，影响确定性，记进参数。

    model: 要哪个模型（serve.py 的 key）。默认取 cfg["engine"]（03 初译用）。
    04 润色必须显式传 polish_engine（q5）——润色是「指令 + 20 条规则 + 编号协议」，
    纯翻译模型 HY-MT 做不了；反过来初译也不该用 Qwen（它就是英文残留的源头）。

    2026-10-28 事故（R153）：原来调 `serve.py start` 不带模型 → 按显存自动选 q5（Qwen2.5），
    而 translate.py 因 KIKOERU_ENGINE=hymt 用 HY-MT 的裸指令 → 英文/拒答/日文残留混进初译。
    改调 `serve.py ensure --<engine>`：端口上模型对不上就重启，起完再校验一次。

    stage: 日志落在哪个阶段目录。04 也调本函数，日志不能再写进 03（R154 实测两段
    输出混在 `03_translate/serve.log` 里，`tail` 只能看到最后一次，排障时误导）。
    """
    slots = ctx.cfg.get("slots")
    if slots:
        ctx.env["KIKOERU_SLOTS"] = str(int(slots))
    key = str(model or ctx.cfg.get("engine") or "").strip()
    cmd = [ctx.py, _script("serve.py"), "ensure"]
    if key:
        cmd.append("--" + key)
    if ctx.dry:
        print("[dry] " + " ".join(cmd))
        return
    code, tail, _ = _tee(cmd, ctx.log(stage, "serve.log"), env=ctx.env)
    if code != 0:
        raise RuntimeError("推理服务启动失败（引擎 %s）" % (key or "auto"))
    m = re.search(r"模型校验通过：(.+)", tail or "")
    if key and not m:
        raise RuntimeError("推理服务未通过模型校验（期望引擎 %s）" % key)
    ctx.extra_server_model = m.group(1).strip() if m else None
    print("[%s] 实际加载模型：%s（声明引擎 %s）"
          % (stage, ctx.extra_server_model or "未知", key or "auto"), flush=True)


# ---------------------------------------------------------------- 各阶段
def _asr_model_label(ctx):
    """manifest 里记的 ASR 模型名：取实际解析到的那个（目录名 / 规格名）。

    与 scripts/asr.py 的解析顺序一致（--model 即 cfg.asr_model，优先）。
    """
    p = ctx.cfg.get("asr_model") or (ctx.cfg.get("models") or {}).get("asr_model") or ""
    p = str(p).strip()
    if not p:
        for k in ("FW_MODEL", "KIKOERU_ASR_MODEL"):
            p = (os.environ.get(k) or "").strip()
            if p:
                break
    if not p:
        # 兜底标签也要跟默认模型走；以前这里写死 "large-v3"，换模型后
        # 没配 asr_model 的机器 manifest 会继续声称 v3（params.model 是**声明**）。
        return FP.WHISPER_NAME
    return os.path.basename(os.path.normpath(p)) or p


def _fill_missing_from_raw(ctx, raw, asr):
    """台本没覆盖到的轨，用 raw ASR 补上——**台本是增强，不是前置条件**。

    ⚠️ 2026-11-01 用户报错（OnseiCraft 0.1.3，RJ911012206）：
    音频叫 `含效果音.mp3`（无轨号），台本只有 1 轨 → script_align 全跳过 →
    `01_asr/asr/` 里 0 个 json → 门禁 `{"ok": false, "tracks": 0}` → **整部作品一个字不输出**。
    用户的感受是「ASR 对不上台本就不输出」，实际是「可选增强失败 → 全灭」。

    同一类坑还有更坏的一半：**部分**跳过是**静默**的——被跳过那几轨不进 asr/，
    03 起就没人再提，成品直接少几轨，而 01 门禁只看「tracks > 0」，照样过。
    所以这里逐轨核对：对齐结果缺失（或 segments 为空）就用 raw 顶上，并写进日志。
    只补不删：已对齐的轨保留台本版（时间轴比 ASR 准）。
    """
    srcs = sorted(glob.glob(os.path.join(raw, "*.json")))
    if not srcs:
        return []
    # ⚠️ 比对**必须按 `source`（音频名），不能按文件名**：
    #    asr.py 写 `含效果音.mp3.json`，script_align 写 `含效果音.json`
    #    （它把 `.mp3` 当扩展名剥掉了）。按文件名比 → 永远「没覆盖」→ 每条轨复制两份
    #    → 03 把同一轨翻两遍 → 成品里出现重复字幕。实测踩到过（2026-11-01）。
    covered = set()
    for p in sorted(glob.glob(os.path.join(asr, "*.json"))):
        try:
            d = json.load(open(p, encoding="utf-8"))
        except Exception:
            continue
        if isinstance(d, dict) and d.get("segments"):
            covered.add(d.get("source") or os.path.basename(p))
    filled = []
    for p in srcs:
        try:
            rawd = json.load(open(p, encoding="utf-8"))
        except Exception:
            continue
        src_name = (rawd.get("source") if isinstance(rawd, dict) else None) \
            or os.path.basename(p)
        if src_name in covered or os.path.basename(p) in covered:
            continue
        shutil.copy2(p, os.path.join(asr, os.path.basename(p)))
        filled.append(os.path.basename(p))
    if filled:
        head = "、".join(f[:24] for f in filled[:4]) + ("…" if len(filled) > 4 else "")
        print("[01_asr] ⚠️ 台本未覆盖 %d/%d 轨 → 回退 ASR 原版（不丢轨）：%s"
              % (len(filled), len(srcs), head), flush=True)
    return filled


def stage_asr(ctx):
    asr = ctx.asr_dir()
    raw = ctx.asr_raw_dir()
    ext = ctx.cfg.get("ext", "auto")
    target = raw if ctx.script_dir else asr
    cmd = [ctx.py, _script("asr.py"), ctx.source, target, ext,
           "--device", ctx.cfg.get("device", "cuda"),
           "--compute", ctx.cfg.get("compute", "float16")]
    # 模型路径**显式写在命令行上**（同时也进了 env，两条都留）：
    # 日志里那行 `$ ... asr.py ...` 是排障第一现场，2026-11-01 用户报错时
    # 从这行完全看不出实际用哪个模型 —— 只看到 `ValueError: Invalid model size '<model-directory>'`。
    asr_model = ctx.cfg.get("asr_model") or (ctx.cfg.get("models") or {}).get("asr_model")
    if asr_model:
        cmd += ["--model", str(asr_model)]
    if ctx.cfg.get("recursive"):
        cmd.append("--recursive")
    # --redo 不能只在 force 时给：能进入本阶段执行，说明**阶段级指纹已经判定**
    # 「上次产物不是当前配置（模型/参数/输入/知识表）产生的」。此时 asr.py 若仍按
    # 「json 存在」跳过，这次执行就是空转 —— 2026-11-06 的假绿正是这么来的
    # （换模型后 17/17 部 01 全部跳过，manifest 却写成了新模型）。
    # 01 的 json 里没有记录产出它的模型/参数，无法逐轨判断能否复用 → 一律重跑。
    # 只有「跑一半崩了要续跑」才需要保留跳过，显式设 KIKOERU_ASR_RESUME=1。
    if not (ctx.env.get("KIKOERU_ASR_RESUME", "0") in ("1", "true", "True")):
        cmd.append("--redo")
    if ctx.dry:
        print("[dry] " + " ".join(cmd))
        return {"outputs": [], "gate": None, "extra": {"dry_run": True}}
    with queue.GpuLock("stage:01_asr"):
        code, tail, dur = _tee(cmd, ctx.log("01_asr", "asr.log"), env=ctx.env)
    if code != 0:
        raise RuntimeError("asr.py 退出码 %d" % code)
    # ---- 产物完整性对账（2026-11-06，GPT「成功提交边界」）----
    # asr.py 单轨失败时是 `continue`，**退出码仍是 0** —— 阶段会被记成 ok。
    # 所以「成功」必须由调用方核对集合，而不是信退出码。
    _AUD = (".mp3", ".wav", ".flac", ".m4a", ".ogg", ".opus", ".aac", ".wma")
    try:
        _ins = [f for f in os.listdir(ctx.source) if f.lower().endswith(_AUD)]
    except Exception:
        _ins = []
    _outs = glob.glob(os.path.join(target, "*.json"))
    # ⚠️ 只数 json 个数是**不够的**（2026-11-07 实测）：asr.py 单轨失败时会写一个
    # `{"segments": [], "error": "..."}` 留痕文件 —— 个数对得上，内容却是空的。
    # RJ80000016 就是这样「1 个输入 / 1 个 json / 0 行字幕」一路绿到 06，
    # 最后靠 empty 门禁兜住。所以判据必须是**有效产物**：segments 非空且无 error。
    _bad = []
    for _jp in _outs:
        try:
            _d = json.load(open(_jp, encoding="utf-8"))
            if not (_d.get("segments") or []) or _d.get("error"):
                _bad.append(os.path.basename(_jp)[:40])
        except Exception:
            _bad.append(os.path.basename(_jp)[:40])
    _valid = len(_outs) - len(_bad)
    print("[01_asr] 对账：source=%r 输入音频 %d 个 / target=%r 产出 json %d 个（有效 %d）"
          % (ctx.source, len(_ins), target, len(_outs), _valid), flush=True)
    if _ins and _valid < len(_ins):
        raise RuntimeError(
            "01_asr 产出不完整：%d 个有效 json / %d 个输入音频（缺 %d 轨）—— "
            "asr.py 单轨失败时退出码仍是 0，这里必须拦下。"
            "无效轨：%s"
            % (_valid, len(_ins), len(_ins) - _valid, "、".join(_bad[:4]) or "（无 json）"))
    fallback = []
    align_failed = False
    if ctx.script_dir:
        code, tail2, _ = _tee([ctx.py, _script("script_align.py"), ctx.script_dir,
                               raw, asr], ctx.log("01_asr", "script_align.log"), env=ctx.env)
        if code != 0:
            # ⚠️ 台本是**可选增强**，对齐失败不能把整部作品拦死。
            # 2026-11-01 用户报错就是这一条：台本没有轨号 / 音轨名没有轨号 →
            # script_align 要么全跳过、要么直接 SystemExit → 01 门禁 tracks=0 → 一个字不输出。
            # 现在：喊一声 + 回退 raw ASR 照常出片，并把「这部没打轴」记进 manifest。
            align_failed = True
            print("[01_asr] ⚠️ 台本对齐失败（退出码 %d）→ 回退 ASR 原版，照常出片" % code,
                  flush=True)
            print("       原因见 %s" % ctx.log("01_asr", "script_align.log"), flush=True)
        fallback = _fill_missing_from_raw(ctx, raw, asr)
    elif ctx.cfg.get("diarize"):
        dia = os.path.join(paths.ROOT, "data", "skills", "kikoeru-style-learn",
                           "scripts", "diarize.py")
        _tee([ctx.py, dia, asr, ctx.source, "--device", "cpu",
              "--thr", str(ctx.cfg.get("diarize_thr", 0.30))],
             ctx.log("01_asr", "diarize.log"), env=ctx.env)
    # 拉丁幻觉清理（2026-10-28 R154）：Whisper 在非语音段会吐英文
    # （`はぁ… Huh, Ah, no, sorry!`、`Okay, now I'm going to over…`）。
    # 必须在这里做，不能靠人记得手动跑——否则每次重跑 ASR 都把垃圾带回来。
    # 纯确定性、不需要模型；结果算进 01 的输出哈希。
    # 开关是 `asr_latin_cleanup`（pipeline.json，默认 true），做 A/B 时置 false。
    if ctx.cfg.get("asr_latin_cleanup", True):
        code3, tail3, _ = _tee([ctx.py, _script("asr_latin_halluc.py"),
                                "--asr", os.path.dirname(os.path.dirname(asr)), "--apply"],
                               ctx.log("01_asr", "latin_halluc.log"), env=ctx.env)
        m = re.search(r"已清：整段丢弃 (\d+) / 只摘拉丁词 (\d+)", tail3 or "")
        if m:
            print("[01_asr] 拉丁幻觉清理：整段丢弃 %s / 只摘词 %s"
                  % (m.group(1), m.group(2)), flush=True)
        if code3 != 0:
            print("⚠️ asr_latin_halluc 退出码 %d（不影响主流程）" % code3, flush=True)
    n = len(glob.glob(os.path.join(asr, "*.json")))
    # 台本没覆盖的轨（已回退 raw）也记进 manifest：这是「交付口径 ≠ 台本口径」的证据，
    # 事后要能回答「这部为什么有轨没打轴」。
    extra = {"tracks": n, "duration_tool_sec": dur}
    if fallback:
        extra["script_fallback_tracks"] = fallback
    if align_failed:
        extra["script_align_failed"] = True
    return {"outputs": [manifest.dir_rec(asr, "*.json")],
            "gate": {"ok": n > 0, "tracks": n},
            "extra": extra}


def stage_asr_fix(ctx):
    sys.path.insert(0, paths.SCRIPTS)
    import asr_fix_scan as AF
    src = ctx.asr_dir()
    fix = ctx.fix_dir()
    if ctx.dry:
        print("[dry] auto_apply_errata(%s → %s)" % (src, fix))
        return {"outputs": [], "gate": None, "extra": {"dry_run": True}}
    n = AF.auto_apply_errata(os.path.join(ctx.run.stage_dir("02_asr_fix")),
                             src, fix)
    # auto_apply_errata 只写「有改动」的轨；03_translate 读的是 fix_dir，
    # 不补就会**静默丢掉没命中 errata 的轨**（R152 实测：5 轨只出了 2 轨）。
    copied = 0
    for p in glob.glob(os.path.join(src, "*.json")):
        dst = os.path.join(fix, os.path.basename(p))
        if not os.path.exists(dst):
            shutil.copy2(p, dst)
            copied += 1
    st = AF.errata_stats(reset=True)
    rec = {"applied": st["applied"], "ctx_hit": st["ctx_hit"],
           "new_ctx": len(st["new_ctx"]), "scope_skip": len(st["scope_skip"]),
           "boundary_skip": len(st["boundary_skip"]),
           "multi_skip": st.get("multi_skip", 0), "review_skip": st.get("review_skip", 0),
           "files_touched": n}
    json.dump(rec, open(ctx.log("02_asr_fix", "errata_stats.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    if st["new_ctx"]:
        json.dump(st["new_ctx"], open(ctx.log("02_asr_fix", "errata_new_ctx.json"),
                                      "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print("[02_asr_fix] ⚠️ 新语境 %d 处（未改，需 review）→ errata_new_ctx.json"
              % len(st["new_ctx"]))
    # 绿灯（可选）：需要第二版 ASR 才谈得上互证；没有就跳过并写明原因
    green = {"enabled": False, "reason": "未配置 asr_other_dir（单版本 ASR 无法互证）"}
    other = ctx.cfg.get("asr_other_dir")
    if other and os.path.isdir(other):
        dst = os.path.join(ctx.run.stage_dir("02_asr_fix"), ctx.project, "asr_other")
        if not os.path.isdir(dst):
            shutil.copytree(other, dst)
        g = AF.auto_apply_green(os.path.join(ctx.run.stage_dir("02_asr_fix")),
                                src, fix, other_ver="asr_other")
        green = {"enabled": True, "applied": g}
    else:
        print("[02_asr_fix] 绿灯跳过：%s" % green["reason"])
    rec["green"] = green
    json.dump(rec, open(ctx.log("02_asr_fix", "errata_stats.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    return {"outputs": [manifest.dir_rec(fix, "*.json")],
            "gate": {"ok": True, "errata_applied": rec["applied"],
                     "new_ctx": rec["new_ctx"]},
            "extra": {"errata": rec}}


def stage_translate(ctx):
    _ensure_server(ctx)
    asr = effective_asr(ctx)
    out = ctx.draft_dir()
    cmd = [ctx.py, _script("translate.py"), asr, out]
    if ctx.dry:
        print("[dry] " + " ".join(cmd))
        return {"outputs": [], "gate": None, "extra": {"dry_run": True}}
    with queue.GpuLock("stage:03_translate"):
        code, tail, dur = _tee(cmd, ctx.log("03_translate", "translate.log"), env=ctx.env)
    if code != 0:
        raise RuntimeError("translate.py 退出码 %d" % code)
    n = len(glob.glob(os.path.join(out, "*.lrc")))
    return {"outputs": [manifest.dir_rec(out, "*.lrc")],
            "gate": {"ok": n > 0, "tracks": n},
            "extra": {"tracks": n,
                      "server_model": getattr(ctx, "extra_server_model", None)}}


def stage_polish(ctx):
    # 润色必须用**能听指令的聊天模型**（Qwen），不能用初译的 HY-MT：
    # polish 的输入是「20 条规则 + 术语表 + 编号协议」，纯翻译模型会把它当待译文本。
    # 04 润色必须用**能听指令的聊天模型**（Qwen），不能用初译的 HY-MT：
    # polish 的输入是「20 条规则 + 术语表 + 编号协议」，纯翻译模型会把它当待译文本。
    # ⚠️ 但 cleanup-only 下**根本不过 LLM**，起服务纯属浪费 10 秒 + 5.6GB 显存，
    # 还会让 manifest 里记一个「用了 Qwen」的假象（R154 验收时实测到）。
    if ctx.cfg.get("polish_cleanup_only"):
        print("[04_polish] cleanup-only：不过 LLM，跳过推理服务")
    else:
        _ensure_server(ctx, ctx.cfg.get("polish_engine") or "q5", stage="04_polish")
    asr = effective_asr(ctx)
    draft = ctx.draft_dir()
    out = ctx.out_dir()
    cmd = [ctx.py, _script("polish.py"), asr, draft, out,
           "--style", paths.STYLE, "--system-mode",
           ctx.cfg.get("system_mode", "strong")]
    if ctx.cfg.get("polish_cleanup_only"):
        # 新路线（2026-10-28 R154）：Sakura 的输出已经是 ACGN 风格，
        # 再让 Qwen 按「为 HY-MT 写的 20 条规则」改只会改坏（实测整体错位一行）。
        # 只做确定性后处理：标点归一 / 残留清理 / A8 遮蔽 / 术语锁。
        cmd.append("--cleanup-only")
    if ctx.cfg.get("allow_loss"):
        # 丢行硬门禁的显式放行口。默认关：丢行必须是人看过之后的决定，
        # 而且会写进 params（指纹）与 gate，promote 时还会再拦一次。
        cmd.append("--allow-loss")
    # --force 也要落到 polish.py：它自己有 E2 缓存（KIKOERU_NO_CACHE），
    # cleanup_only 分支虽然已经不走缓存，但换成旧路线（polish_cleanup_only=false）时
    # 不传就会静默复用旧译文 —— 与 01 的 --redo 同一类坑。
    if getattr(ctx, "force", False):
        cmd.append("--force")
    if ctx.dry:
        print("[dry] " + " ".join(cmd))
        return {"outputs": [], "gate": None, "extra": {"dry_run": True}}
    with queue.GpuLock("stage:04_polish"):
        code, tail, dur = _tee(cmd, ctx.log("04_polish", "polish.log"), env=ctx.env)
    if code != 0:
        raise RuntimeError("polish.py 退出码 %d" % code)
    n = len(glob.glob(os.path.join(out, "*.lrc")))
    lines = 0
    for p in glob.glob(os.path.join(out, "*.lrc")):
        lines += sum(1 for l in open(p, encoding="utf-8") if re.match(r"^\[\d+:", l))
    m = re.search(r"锁定覆写\s*(\d+)", tail)
    losses = [l.strip() for l in tail.splitlines()
              if ("丢" in l or "只写出" in l) and "--allow-loss" in l]
    return {"outputs": [manifest.dir_rec(out, "*.lrc")],
            "gate": {"ok": n > 0, "tracks": n, "lines": lines,
                     "allow_loss": bool(ctx.cfg.get("allow_loss")),
                     "loss_notes": losses[:5]},
            "extra": {"tracks": n, "lines": lines,
                      "lock_overrides": int(m.group(1)) if m else None,
                      "allow_loss": bool(ctx.cfg.get("allow_loss")),
                      # R153 的事故就是「04 实际加载的模型 ≠ 声明」，必须逐 run 留证
                      "server_model": getattr(ctx, "extra_server_model", None)}}


def stage_term_lock(ctx):
    src = ctx.out_dir()
    out = ctx.lock_dir()
    if ctx.dry:
        print("[dry] 复制 %s → %s，再跑 term_lock" % (src, out))
        print("[dry] %s term_lock.py %s --apply --ja-dir %s" % (ctx.py, out, effective_asr(ctx)))
        return {"outputs": [], "gate": None, "extra": {"dry_run": True}}
    # 每次从 04 重建 05（幂等）。
    # ⚠️ 2026-10-29 改：原来「先全删再复制」，每部要删 N 个文件（N=轨数）——
    # RJ80000001 25 轨就是 25 次删除，实测撞上 safe-delete hook 的「单轮 50 次」上限，
    # 全库重跑跑到第 3 部就被拦死（`SAFE_DELETE_BULK_CONFIRM_REQUIRED`），
    # 表现为「锁删不掉、阶段起不来」，和 R155 记的那个坑同源。
    # 改成「先复制覆盖、再删这一轮没有的旧文件」：幂等性完全一致（最终状态相同），
    # 删除数从 N 降到 0~2。
    src_files = {os.path.basename(f) for f in glob.glob(os.path.join(src, "*.lrc"))}
    n_copy = 0
    for f in sorted(glob.glob(os.path.join(src, "*.lrc"))):
        shutil.copy2(f, os.path.join(out, os.path.basename(f)))
        n_copy += 1
    for f in glob.glob(os.path.join(out, "*.lrc")):
        if os.path.basename(f) not in src_files:
            os.remove(f)
    if n_copy == 0:
        raise RuntimeError("04_polish 没有 LRC，无法做术语锁：%s" % src)
    asr = effective_asr(ctx)
    cmd1 = [ctx.py, _script("term_lock.py"), out, "--apply", "--ja-dir", asr]
    cmd2 = [ctx.py, _script("term_lock.py"), out, "--check", "--ja-dir", asr,
            "--json", ctx.log("05_term_lock", "term_lock_check.json")]
    if ctx.dry:
        print("[dry] " + " ".join(cmd1))
        print("[dry] " + " ".join(cmd2))
        return {"outputs": [], "gate": None, "extra": {"dry_run": True}}
    code1, tail1, _ = _tee(cmd1, ctx.log("05_term_lock", "apply.log"), env=ctx.env)
    code2, tail2, _ = _tee(cmd2, ctx.log("05_term_lock", "check.log"), env=ctx.env)
    m = re.search(r"改写\s*(\d+)\s*处", tail1)
    changed = int(m.group(1)) if m else 0
    bad = re.search(r"(\d+)\s*处不符合", tail2) or re.search(r"不合规\s*[:：]\s*(\d+)", tail2)
    return {"outputs": [manifest.dir_rec(out, "*.lrc")],
            "gate": {"ok": code2 == 0, "rewrites": changed,
                     "violations": int(bad.group(1)) if bad else None},
            "extra": {"rewrites": changed}}


GATE_DEFS = {
    "check": {"hard": True, "cmd": lambda ctx, d: [ctx.py, _script("check.py"),
                                                   final_dir(ctx), "--style", paths.STYLE]},
    # 空字幕（R142/R143）：拿 ASR 确定性重建「应有的行」，逐行对成品。
    # check.py 抓不到这一类 —— 空文本行被当成清屏 spacer 了。
    # ⚠️ `hard` 按 run **动态**判定：adopt 的 run 是「导入的历史成品」，它的 ASR 与成品
    # 本来就不同版（cue 边界/时间戳差 0.4–2s，实测逐行漂移 5%–51%）→ 重建必然误报，
    # 只作参考项。新跑的 run 才当硬门禁（实测 0/547 假报）。
    "empty": {"hard": lambda ctx: ctx.run.data.get("profile") != "adopted",
              "cmd": lambda ctx, d: [
        ctx.py, _script("empty_check.py"),
        "--lrc", final_dir(ctx),
        # 传 effective_asr 的**父目录**：里面同时有 asr/ 与 asr_raw/，
        # empty_check 按版本优先级挑（asr_fix > asr > 其他 > asr_raw）。
        "--asr", os.path.dirname(effective_asr(ctx)),
        "--json", os.path.join(d, "empty_check.json"),
        "--max-miss", str(float(ctx.cfg.get("empty_max_miss", 0.0))),
        "--quiet"]},
    "scan": {"hard": False, "cmd": lambda ctx, d: [
        ctx.py, _script("scan_violations.py"), "--out", os.path.join(d, "scan"),
        # run 级口径（2026-10-26）：扫**这次 run 的产物 + 它自己的 ASR**，
        # 不然 16 个 run 的 scan 数字全是同一个全库值。
        "--lrc-root", os.path.dirname(final_dir(ctx)),
        "--asr-root", os.path.join(ctx.run.dir, "01_asr"),
        "--rj", ctx.project]},
    "errata_audit": {"hard": True, "cmd": lambda ctx, d: [ctx.py, _script("errata_audit.py"),
                                                          "--test"]},
    "test_regressions": {"hard": True, "cmd": lambda ctx, d: [ctx.py, _script("test_regressions.py")]},
    "overlay": {"hard": False, "cmd": lambda ctx, d: [ctx.py, _script("repair_overlay.py"),
                                                      "--check"]},
    # 两个「抽样清单」型参考项（精度 39%，只报不改）
    "trunc": {"hard": False, "cmd": lambda ctx, d: [
        ctx.py, _script("trunc_audit.py"), "--dir", final_dir(ctx),
        "--json", os.path.join(d, "trunc_audit.json"),
        "--md", os.path.join(d, "TRUNC_AUDIT.md")]},
    "slot_guard": {"hard": False, "cmd": lambda ctx, d: [
        ctx.py, _script("slot_guard.py"), effective_asr(ctx), ctx.draft_dir(),
        final_dir(ctx), "--report", os.path.join(d, "slot_guard.json")]},
    # 人称风险（2026-11-06）：原文前后 6s 内没有任何他者实体，译文却出现「她/他」。
    # 实测 RJ80000013：报 16 行、**零误报**（漏报 4 行，被「实体/引用」规则放过）。
    # 只报不改：日文常不标性别，且 `先生、優しいね` 这类既可能叫听者也可能谈第三人。
    # 背景：翻译层 5 条路（PERSON_LOCK/STYLE_RULES/prompt 冲突/块边界/事实注入）全无效，
    # 只剩 CHUNK 3→4 把 22 行降到 15 行 —— 修不掉就至少要让人知道哪几行要看。
    "person_audit": {"hard": False, "cmd": lambda ctx, d: [
        ctx.py, _script("person_audit.py"), final_dir(ctx), effective_asr(ctx),
        "--json", os.path.join(d, "person_audit.json"), "--quiet"]},
    # E1 锁覆盖度（2026-10-31 P0）：登记的锁有多少条**真的出现在成品里**。
    # 以前没有任何门禁管这件事：`polish.apply_lock` 匹配不上就返回原文，日志只写
    # 「覆写 N 行」，miss 不报错。实测 17 部 1032 条锁只有 547 条落地（53%），
    # 另一半静默丢失 —— 那是人一句一句听出来的修正。
    # ⚠️ 现在是**参考项**：存量锁里有相当一部分对应的行早已被重写（历史遗留），
    #    先把新匹配器跑完全库、把真丢的补回来，再提成硬门禁（与 trunc/semantic 同路径）。
    "locks": {"hard": False, "cmd": lambda ctx, d: [
        ctx.py, _script("lock_coverage.py"),
        "--lrc", os.path.dirname(final_dir(ctx)),
        "--rj", ctx.project,
        "--json", os.path.join(d, "lock_coverage.json"),
        "--max-miss", str(int(ctx.cfg.get("lock_max_miss", 0)))]},
    # 词汇层审计（P2，2026-10-31）：找「看起来是译文、其实是垃圾」的行。
    # check/empty/trunc/semantic 四道全放过的一类缺陷：整行只剩语气（`だーいすきー`→「哒——！」）、
    # 音译（`ハイボク`→「嗨波克」）、2 字母拉丁残留（`DS`）。
    # ✅ 2026-10-31 提成**硬门禁**：存量已清零（46090 行 / 实词脱落 0 / 音译 0 / 拉丁 0），
    #    误报全部沉进 `data/style/ono_ja.txt`（拟声）和 `translit_ok.txt`（专有名词）。
    #    它现在是永久哨兵：以后任何 03 重跑跑出新的「拉丁残留 / 音译摆烂 / 整行虚化」
    #    都会在 06 直接失败，而不是悄悄进成品。
    #    ⚠️ 触发时别急着改判据：先看报表，真的用 fix_text_exact + lock_from_plan 改；
    #    拟声/名字往两张白名单各加一行即可。
    "lexical": {"hard": True, "cmd": lambda ctx, d: [
        ctx.py, _script("lexical_audit.py"),
        # --lrc 要「含 RJ/ 的父目录」；--asr 给 run 目录（自动找 02_asr_fix，退 01_asr）
        "--lrc", os.path.dirname(final_dir(ctx)),
        "--asr", ctx.run.dir,
        "--rj", ctx.project,
        "--json", os.path.join(d, "lexical_audit.json"),
        "--md", os.path.join(d, "LEXICAL_AUDIT.md"),
        "--max-findings", "0"]},
    # 语义覆盖（P2，2026-10-28）：原文出现的具体物被中文泛化成公文腔
    # （おしっこ→排泄行为、ちんこ→那个部位）时，check/scan/trunc 三道全放过。
    # ⚠️ 现在是**参考项**：loss 档已知 8 条未修（全库 23416 行），
    #    先报不改，等 `--fix` 清完再提成硬门禁（与 trunc 同一条升级路径）。
    "semantic": {"hard": False, "cmd": lambda ctx, d: [
        ctx.py, _script("semantic_coverage.py"),
        # --lrc 要的是「含 RJ*/ 的父目录」；--asr 要的是「含 <RJ>/asr 的父目录」
        "--lrc", os.path.dirname(final_dir(ctx)),
        "--asr", os.path.join(ctx.run.dir, "01_asr"),
        "--rj", ctx.project,
        "--json", os.path.join(d, "semantic_coverage.json")]},
}


def stage_checks(ctx):
    d = os.path.join(ctx.run.stage_dir("06_checks"))   # 检查对象由 GATE_DEFS 里的 final_dir() 决定
    os.makedirs(d, exist_ok=True)
    gates = ctx.cfg.get("_gates") or ["check", "scan", "errata_audit"]
    res = {}
    all_ok = True
    deliverable_ok = True
    for g in gates:
        spec = GATE_DEFS[g]
        cmd = spec["cmd"](ctx, d)
        # `hard` 允许写成 callable(ctx)：有的门禁只在特定 profile 下才算硬门禁
        # （empty 在 adopt 的 run 上只作参考，见 GATE_DEFS 注释）。
        hard = spec["hard"](ctx) if callable(spec["hard"]) else spec["hard"]
        if ctx.dry:
            print("[dry] " + " ".join(cmd))
            continue
        code, tail, dur = _tee(cmd, os.path.join(d, g + ".log"), env=ctx.env)
        ok = (code == 0)
        summary = _summarize(g, tail, code, d)
        kind = GATE_KIND.get(g, "audit")
        res[g] = {"ok": ok, "exit": code, "hard": hard, "kind": kind,
                  "duration_sec": dur, "summary": summary}
        if hard and not ok:
            all_ok = False
            # 只有「执行契约 / 输出合法性」失败才算不可交付。
            # 审计项即便将来被设成 hard，也不该拦住交付（那是「仍需审查」）。
            if kind in ("contract", "output"):
                deliverable_ok = False
    if ctx.dry:
        return {"outputs": [], "gate": None, "extra": {"dry_run": True}}
    # ---- 报告分两块（GPT 议题 4：防止用户把「绿色」理解成「翻译无误」）----
    print("\n[06_checks] 可交付判定（执行契约 + 输出合法性）", flush=True)
    for g in gates:
        r = res.get(g)
        if not r or r["kind"] not in ("contract", "output"):
            continue
        print("  %s %-16s %s" % ("✅" if r["ok"] else "❌", g, r["summary"]), flush=True)
    audits = [(g, r) for g, r in res.items() if r["kind"] == "audit"]
    if audits:
        print("[06_checks] 仍需审查（质量审计，不影响交付）", flush=True)
        for g, r in audits:
            print("  %s %-16s %s" % ("·" if r["ok"] else "⚠️", g, r["summary"]), flush=True)
    json.dump(res, open(os.path.join(d, "gates.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    by_kind = {}
    for g, r in res.items():
        by_kind.setdefault(r["kind"], []).append(g)
    return {"outputs": [manifest.dir_rec(d, "*.json")],
            "gate": {"ok": all_ok, "deliverable_ok": deliverable_ok,
                     "by_kind": by_kind, "detail": res},
            "extra": {"gates": res}}


def _summarize(gate, tail, code, d=""):
    if gate == "check":
        m = re.search(r"结论:\s*(.+)", tail)
        return m.group(1).strip() if m else ("通过" if code == 0 else "失败")
    if gate == "scan":
        m = re.search(r"命中\s*(\d+)\s*条.*?覆盖\s*(\d+)\s*轨", tail)
        return ("%s 条 / %s 轨" % (m.group(1), m.group(2))) if m else "?"
    if gate == "empty":
        m = re.search(r"缺失\s*(\d+)\s*行（([\d.]+)%）", tail)
        return ("缺 %s 行（%s%%）" % (m.group(1), m.group(2))) if m else \
               ("通过" if code == 0 else "失败")
    if gate == "errata_audit":
        m = re.search(r"(\d+)/(\d+)\s*通过", tail) or re.search(r"通过\s*(\d+)/(\d+)", tail)
        return ("%s/%s" % (m.group(1), m.group(2))) if m else ("通过" if code == 0 else "失败")
    if gate == "test_regressions":
        bad = re.findall(r"❌[^\n]*", tail)
        return "全过" if not bad else "%d 段未过" % len(bad)
    if gate == "overlay":
        m = re.search(r"时间轴校验：([^\n（]+)", tail)
        if m:
            return m.group(1).strip()
        # 没有覆盖层文件时 repair_overlay --check 什么都不打印 —— 那是「无覆盖层」，
        # 不是「未知」。返回 "?" 会让看板上出现一个莫名其妙的问号。
        return "无覆盖层（跳过）" if code == 0 else "失败"
    if gate in ("trunc", "slot_guard"):
        # 这两个门禁把结果写成 json，直接数条数比抓 stdout 稳
        fn = os.path.join(d, "trunc_audit.json" if gate == "trunc" else "slot_guard.json")
        try:
            arr = json.load(open(fn, encoding="utf-8"))
            n = len(arr) if isinstance(arr, list) else len(arr.get("rows") or arr)
            return "%d 条（参考）" % n
        except Exception:
            return "通过" if code == 0 else "失败"
    if gate == "lexical":
        m = re.search(r"合计\s*(\d+)\s*行：实词脱落\s*(\d+)\s*/\s*纯省略\s*(\d+)\s*/\s*音译\s*(\d+)\s*/\s*拉丁2\s*(\d+)", tail)
        if m:
            return "脱落 %s / 省略 %s / 音译 %s / 拉丁2 %s（参考）" % (
                m.group(2), m.group(3), m.group(4), m.group(5))
        return "通过" if code == 0 else "失败"
    if gate == "locks":
        m = re.search(r"合计\s*(\d+)\s*条锁：落地\s*(\d+)\s*/\s*丢失\s*(\d+)", tail)
        if m:
            return "落地 %s/%s（丢 %s）" % (m.group(2), m.group(1), m.group(3))
        return "通过" if code == 0 else "失败"
    if gate == "semantic":
        m = re.search(r"违规\s*(\d+)\s*条（其中真信息丢失 loss\s*(\d+)\s*条", tail)
        if m:
            return "%s 条（loss %s）" % (m.group(1), m.group(2))
        return "通过" if code == 0 else "失败"
    return "通过" if code == 0 else "失败"


# ---------------------------------------------------------------- 注册表
# 引擎代号 → 给人看的名字（只用于日志/看板显示，不参与指纹）
ENGINE_LABELS = {"sakura": "Sakura", "hymt": "HY-MT", "q5": "Qwen2.5-7B", "q4": "Qwen2.5-7B"}


def _engine_label(name):
    key = str(name).lower()
    return ENGINE_LABELS.get(key, str(name))


STAGES = {
    "01_asr": {
        "desc": "ASR（+台本打轴/声纹）", "gpu": True,
        "knowledge": [],
        # knobs.py 由 S7 扫出来（2026-11-10）：asr.py 现在从 knobs._ASR_DEFAULT 取默认模型，
        # 不登记就会「改了 knobs 但 01 指纹不变」。
        "code": ["asr.py", "script_align.py", "asr_halluc.py", "knobs.py"],
        "run": stage_asr,
        "params": lambda ctx: {"ext": ctx.cfg.get("ext", "auto"),
                               "device": ctx.cfg.get("device"),
                               "compute": ctx.cfg.get("compute"),
                               "script": bool(ctx.script_dir),
                               "diarize": bool(ctx.cfg.get("diarize")) and not ctx.script_dir,
                               # ⚠️ 以前写死 "faster-whisper-large-v3"。换模型（moss / 微调版 /
                               # 另一个 whisper 目录）时 manifest 还在说旧名字 —— 又一次
                               # 「声明 ≠ 实际」。改成取配置里那个目录的 basename；
                               # 本机（faster-whisper-large-v3 目录）与旧值逐字相同，
                               # 所以历史 run 的 params 不变，restamp 时不会因此多一条差异。
                               "model": _asr_model_label(ctx)},
        "inputs": lambda ctx: [_src_rec(ctx)],
    },
    "02_asr_fix": {
        "desc": "确定性 ASR 改错（errata / 绿灯）", "gpu": False,
        "knowledge": ["asr_errata.json", "do_not_change.json"],
        "code": ["asr_fix_scan.py", "asr_words.py", "styleloc.py"],
        "run": stage_asr_fix,
        "params": lambda ctx: {"green": bool(ctx.cfg.get("asr_other_dir"))},
        "inputs": lambda ctx: [manifest.dir_rec(ctx.asr_dir(), "*.json")],
    },
    "03_translate": {
        "desc": lambda ctx: "初译（%s）" % _engine_label(ctx.cfg.get("engine", "hymt")), "gpu": True,
        "knowledge": ["context_terms.json", "glossary.json", "pin_sets.json", "user_rules.txt", "terms_db.json"],
        # 由 selftest S7 维护：必须是「本阶段脚本 + import 闭包」。
        # 漏登记 = 改了代码但指纹不变（R156 的 03 盲区，就是靠 S7 才扫出来的）。
        "code": ["translation_guard.py", "knobs.py", "translate.py", "serve.py", "cues.py", "asr_words.py", "polish.py",
                 "pragmatics_hints.py", "asr_halluc.py", "entity_ledger.py", "lock_match.py",
                 "mask_nonlexical.py", "rootloc.py", "scan_violations.py", "styleloc.py",
                 "term_lock.py"],
        "run": stage_translate,
        # ⚠️ `seg_flush_chars` / `chunk` 目前是脚本从 env 直读（不进 cfg），
        # 这里登记的是**实际生效值**（取自 scripts/knobs.py 这个单一真相），
        # 保证改了门槛/块大小会让 03 失效。
        # 正规做法是把它们上提到 cfg（要同时改 paths.DEFAULTS / pipeline.json /
        # 阶段 params / Ctx 的 env 注入四处），留 TODO。
        "params": lambda ctx: {"engine": ctx.cfg.get("engine", "hymt"),
                               "cue_pipeline": int(ctx.cfg.get("cue_pipeline", 1)),
                               "slots": ctx.cfg.get("slots"),
                               "seg_flush_chars": int(ctx.cfg.get("seg_flush_chars", 10)),
                               "chunk": int(ctx.cfg.get("chunk", 3))},
        "inputs": lambda ctx: [manifest.dir_rec(effective_asr(ctx), "*.json")],
    },
    "04_polish": {
        "desc": lambda ctx: ("确定性后处理（cleanup-only，不过 LLM）"
                             if ctx.cfg.get("polish_cleanup_only")
                             else "风格润色（%s + E1 锁 + A8）"
                                  % _engine_label(ctx.cfg.get("polish_engine", "q5"))),
        "gpu": True,
        "knowledge": ["context_terms.json", "glossary.json", "hard_rules.txt", "user_rules.txt",
                      "parallel.json", "pin_sets.json"],
        "code": ["translation_guard.py", "polish.py", "serve.py", "cues.py", "mask_nonlexical.py",
                 "knobs.py", "postprocess.py", "pragmatics_hints.py", "entity_ledger.py",
                 "term_repair.py", "term_lock.py",
                 # 以下由 selftest S7 扫出来的真实 import（2026-10-30 补）
                 "asr_words.py", "asr_halluc.py", "lock_match.py",
                 "scan_violations.py", "styleloc.py", "rootloc.py"],
        "run": stage_polish,
        "params": lambda ctx: {"slots": ctx.cfg.get("slots"),
                               "polish_engine": ctx.cfg.get("polish_engine", "q5"),
                               "cleanup_only": bool(ctx.cfg.get("polish_cleanup_only")),
                               "cue_pipeline": int(ctx.cfg.get("cue_pipeline", 1)),
                               "allow_loss": bool(ctx.cfg.get("allow_loss")),
                               "spk_prefix": bool(ctx.cfg.get("spk_prefix")),
                               "track_memory": bool(ctx.cfg.get("track_memory")),
                               "system_mode": ctx.cfg.get("system_mode", "strong")},
        "inputs": lambda ctx: [manifest.dir_rec(ctx.draft_dir(), "*.lrc"),
                               _locks_rec(ctx), _overlay_rec(ctx)],
    },
    "05_term_lock": {
        "desc": "术语锁落地（确定性覆写）", "gpu": False,
        "knowledge": ["pin_sets.json", "glossary.json", "do_not_change.json",
                      "terms_db.json"],
        # 由 selftest S7 维护：必须是「本阶段脚本 + import 闭包」。
        # 漏登记 = 改了代码但指纹不变（R156 的 03 盲区，就是靠 S7 才扫出来的）。
        "code": ["translation_guard.py", "knobs.py", "knobs.py", "term_lock.py", "scan_violations.py", "styleloc.py", "asr_halluc.py",
                 "asr_words.py", "cues.py", "entity_ledger.py", "lock_match.py",
                 "mask_nonlexical.py", "polish.py", "pragmatics_hints.py", "rootloc.py"],
        "run": stage_term_lock,
        "params": lambda ctx: {"only": ctx.cfg.get("term_only", "")},
        "inputs": lambda ctx: [manifest.dir_rec(ctx.out_dir(), "*.lrc")],
    },
    "06_checks": {
        "desc": "门禁（check / scan / errata / 回归 / 覆盖层 / 语义覆盖）", "gpu": False,
        # ⚠️ 2026-11-10（GPT R3 Q1）：`lexical_audit` 实际还读这两张审计白名单，
        # 以前没登记 → 改白名单只让「整包身份」变，本阶段的依赖身份不变，
        # 结果既不该失效的失效了（02），该失效的反而说不清（06）。现在补齐。
        "knowledge": ["asr_errata.json", "glossary.json", "stats.json", "coverage.json",
                      "translit_ok.txt", "ono_ja.txt"],
        # 由 selftest S7 维护：必须是「本阶段脚本 + import 闭包」。
        # 漏登记 = 改了代码但指纹不变（R156 的 03 盲区，就是靠 S7 才扫出来的）。
        "code": ["translation_guard.py", "knobs.py", "check.py", "empty_check.py", "scan_violations.py", "errata_audit.py",
                 "test_regressions.py", "repair_overlay.py", "semantic_coverage.py",
                 "lock_coverage.py", "lexical_audit.py", "person_audit.py",
                 "styleloc.py", "rootloc.py", "asr_halluc.py", "asr_words.py", "cues.py",
                 "polish.py", "pragmatics_hints.py", "translate.py", "entity_ledger.py",
                 "lock_match.py", "mask_nonlexical.py", "term_lock.py"],
        "run": stage_checks,
        "params": lambda ctx: {"gates": ctx.cfg.get("_gates")},
        "inputs": lambda ctx: [manifest.dir_rec(final_dir(ctx), "*.lrc")],
    },
}

# ---------------------------------------------------------------- 门禁分类
# 2026-11-06（GPT 议题 4）：门禁的价值被混在一起了 —— 「拦住错误」和
# 「让人知道要看哪里」是两件事，用 hard/soft 二分表达不清楚。
# 实测佐证：三次大规模重跑里被门禁拦下的都是小回归（音译误报、半角标点），
# 真正的问题（假绿、知识表降级）**一个都没抓到**。
#
# 三类（**单一真相，改分类只改这张表**）：
#   contract 执行契约：输入/知识包/产物集合/依赖来源不成立 → 阻止交付
#   output   输出合法性：格式与明确内容约束 → 按风险设硬门禁
#   audit    质量审计：给排序候选，**不判失败**（人称/截断/对齐/锁覆盖…）
GATE_KIND = {
    # —— 执行契约 ——
    "empty": "contract",            # 空字幕 = 产物集合不完整
    "errata_audit": "contract",     # 知识表自检 44/44，表坏了跑不了
    "test_regressions": "contract", # 代码回归契约
    # —— 输出合法性 ——
    "check": "output",              # 格式/标点/长度
    "lexical": "output",            # 拟声/音译白名单
    # —— 质量审计（只报不改）——
    "scan": "audit",
    "overlay": "audit",
    "trunc": "audit",
    "slot_guard": "audit",
    "locks": "audit",
    "semantic": "audit",
    "person_audit": "audit",
}

ORDER = ["01_asr", "02_asr_fix", "03_translate", "04_polish", "05_term_lock", "06_checks"]

# ---------------------------------------------------------------- 执行
def _miss_reason(prev, fp, params, inputs, know, code, models=None):
    if not prev:
        return "首次运行"
    if prev.get("status") not in ("ok", "imported"):
        return "上次状态=%s" % prev.get("status")
    why = []
    if prev.get("params") != params:
        why.append("参数变了")
    if prev.get("code") != code:
        changed = [k for k in code if (prev.get("code") or {}).get(k) != code[k]]
        why.append("代码变了(%s)" % ",".join(changed[:3]))
    if manifest.knowledge_agg(prev.get("knowledge")) != manifest.knowledge_agg(know):
        why.append("知识表变了")
    if json.dumps(prev.get("inputs"), sort_keys=True) != json.dumps(inputs, sort_keys=True):
        why.append("输入变了")
    # 模型也进指纹（R153 的教训：声明 hymt 实际跑 Qwen）。漏了这一条，
    # 换 gguf 时只会得到一句「指纹不符」，看不出到底哪里变了。
    if models is not None and json.dumps(prev.get("models"), sort_keys=True) \
            != json.dumps(models, sort_keys=True):
        why.append("模型变了")
    # 执行层（pipeline_lib/*.py）变了：默认引擎、门禁清单、_ensure_server 行为都在这里。
    # 不单列一条，改执行层只会得到一句「指纹不符」，看不出是不是真重跑过。
    if prev.get("runner") and prev.get("runner") != FP.runner_hash():
        why.append("执行层代码变了")
    return "；".join(why) or "指纹不符"


def execute(run, name, cfg, force=False, dry=False):
    spec = STAGES[name]
    ctx = Ctx(run, cfg, dry=dry, force=force)
    params = spec["params"](ctx)
    inputs = spec["inputs"](ctx)
    know = manifest.knowledge_now(spec["knowledge"])
    code = code_rec(spec["code"])
    models = FP.model_records(ctx.cfg, name)
    fp = FP.stage_fingerprint(name, params, inputs, know, code, ctx.cfg, models=models)
    prev = run.stage(name) or {}

    # desc 允许写成 callable(ctx)：阶段描述必须跟着实际配置走，不能写死模型名
    # （R155 主题：声明 ≠ 实际。03 曾一律显示「HY-MT」，04 一律显示「Qwen」，都已过期）
    desc = spec["desc"]
    if callable(desc):
        desc = desc(ctx)

    if not force and not dry and prev.get("fingerprint") == fp \
            and prev.get("status") in ("ok", "imported"):
        print("[%s] ✅ 缓存命中，跳过（%s，%s）"
              % (name, prev.get("ended_at", "?"), desc))
        return True

    reason = "强制重跑" if force else _miss_reason(prev, fp, params, inputs, know, code,
                                                 models=models)
    print("\n[%s] ▶ %s%s" % (name, desc, "" if dry else "（%s）" % reason))
    # 知识包身份（2026-11-06，GPT 议题 3）：manifest 只记 sha256/exists 时，
    # 「用 34 条 presets」和「用 138 条私有表」在验收层面**无法区分**。
    # 记下来源类型 + identity（跨机可比）+ 哪些能力因缺表而未启用；路径只作本地诊断。
    try:
        # `styleloc.py` 在 scripts/ 下，stages.py 在 pipeline/ 下 —— 不把 scripts
        # 加进 sys.path 会 import 失败，而 except 会把它吞成 {"error": ...}，
        # 结果 knowledge_package 永远记着一条 error（2026-11-07 实测踩到）。
        if paths.SCRIPTS not in sys.path:
            sys.path.insert(0, paths.SCRIPTS)
        import styleloc as _SL
        _kp = _SL.resolve()
        # 阶段依赖身份（GPT R3 Q1 方案 A）：整包 identity 只做追溯，判失效看这个。
        _kd = _SL.stage_identity(know, _kp)
        _kp_rec = {"identity": _kp["identity"], "source_type": _kp["source_type"],
                   "source_path": _kp["source_path"],
                   "n_tables": len(_kp["tables"]),
                   "missing_required": _kp["missing_required"],
                   "disabled": _kp["disabled"],
                   # ↓ 新增：本阶段实际声明的表 + 逐表哈希（acceptance 3c 按它比）
                   "stage_identity": _kd["identity"],
                   "protocol": _SL.PROTOCOL,
                   "deps": _kd["deps"]}
    except Exception as _e:
        _kp_rec = {"error": str(_e)[:120]}
    run.begin_stage(name, params, inputs, know, code, cache_miss_reason=reason,
                    fp=fp,
                    extra={"config_hash": FP.config_hash(ctx.cfg),
                           "env": FP.env_whitelist(ctx.cfg),
                           "runner": FP.runner_hash(),
                           "models": models,
                           "knowledge_package": _kp_rec})
    try:
        res = spec["run"](ctx)
    except Exception as e:
        run.finish_stage(name, status="failed", extra={"error": str(e)})
        print("[%s] ❌ 失败：%s" % (name, e))
        print("       续跑：pipeline run --run %s --from %s" % (run.run_id, name))
        return False
    if dry:
        run.finish_stage(name, status="dry_run", extra={"dry_run": True})
        return True
    gate = res.get("gate") or {}
    run.finish_stage(name, outputs=res.get("outputs"), gate=gate,
                     status="ok" if gate.get("ok", True) else "gate_failed",
                     extra=res.get("extra"))
    if not gate.get("ok", True):
        print("[%s] ⚠️ 门禁未过：%s" % (name, json.dumps(gate, ensure_ascii=False)[:300]))
        return False
    print("[%s] ✅ 完成" % name)
    return True


def run_stages(run, cfg, names=None, force=False, dry=False):
    """按顺序执行；**失败必须让 run 状态与退出码都反映出来**。

    三种失败要分开：阶段异常 → failed；硬门禁不过 → gate_failed；Ctrl-C → interrupted。
    混成一个 "failed" 会让「门禁拦下了内容缺陷」看起来像「程序崩了」，
    也会让「只跑了一半」看起来像可 promote。
    """
    names = names or ORDER
    for n in names:
        if n not in STAGES:
            raise SystemExit("未知阶段：%s（可选：%s）" % (n, ", ".join(ORDER)))
    run.set_status("running")
    cur = None
    try:
        for n in names:
            cur = n
            if not execute(run, n, cfg, force=force, dry=dry):
                st = (run.stage(n) or {}).get("status")
                run.set_status("gate_failed" if st == "gate_failed" else "failed")
                return False
    except KeyboardInterrupt:
        st = run.data["stages"].get(cur) or {}
        if st.get("status") == "running":
            st["status"] = "interrupted"
            st["ended_at"] = manifest.now()
            run.save()
        run.set_status("interrupted")
        print("\n[中断] 已停止在 %s；续跑：pipeline run --run %s --from %s"
              % (cur, run.run_id, cur))
        return False
    run.set_status("dry_run" if dry else "ok")
    return True
