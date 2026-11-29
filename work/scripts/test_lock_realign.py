# -*- coding: utf-8 -*-
"""`lock_realign.py` 的合成回归。**只在临时目录里跑，不碰生产 `data/locks` / `runs`。**

覆盖：

1. 已有目标键 → 保留原记录，双方写进计划（旧版会静默顶掉另一条人工锁）
2. 多条候选争同一目标 → 全部保留，标 `contest`
3. 原位重锚（`旧键 == 新键`）→ 合法，只更新 `ja`
4. 跨轨同文 → 别的轨道有同一句中文**不能**挡住本轨道的迁移
5. 同轨错位 → 锁文在本轨另一处，与日文锚点矛盾时判 `review`
6. 重复应用 → 第二次 `--apply` 零改动，先前备份保留
7. **v3** 时间窗先筛后排 → 窗外高分候选不能挡掉窗内合格候选；窗内为空时给窗外最近原因
8. **v3** 计划绑定锁文件版本 → 计划之后被改动就整部拒绝写盘（5 种差异 + 并发互相覆盖）
9. **v3** 退出码与汇总一致性 → 冲突/待审属正常（0），作业级失败（1），汇总 == 逐条结果

用法：python test_lock_realign.py
"""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import time

sys.stdout.reconfigure(encoding="utf-8")

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import lock_realign as LR  # noqa: E402

RJ = "RJ9000091"
RUN_ID = "20261113-000000_%s_production" % RJ

ok = []


def ck(name, cond, detail=""):
    ok.append(bool(cond))
    print("  %s %-46s %s" % ("✅" if cond else "❌", name, detail))


def write_json(p, obj):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with io.open(p, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def write_text(p, s):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with io.open(p, "w", encoding="utf-8") as f:
        f.write(s)


def read_bytes(p):
    with io.open(p, "rb") as f:
        return f.read()


# ---------------------------------------------------------------- 造数据
TMP = tempfile.mkdtemp(prefix="lockrealign_")
RUNS = os.path.join(TMP, "runs")
LOCKS = os.path.join(TMP, "locks")
RUN = os.path.join(RUNS, RUN_ID)
ASR = os.path.join(RUN, "02_asr_fix", RJ, "asr_fix")
LRC = os.path.join(RUN, "05_term_lock", RJ)

SEGS = {
    # ① 冲突：本轨 30s 已有一条锁，10s 那条要搬到 30s
    "a.mp3": [{"start": 10.0, "end": 13.0, "text": "おはようございます"},
              {"start": 30.0, "end": 33.0, "text": "こんばんは、いい夜ですね"}],
    # ② 争用：两条锁都只能落在 40s 那一句
    "b.mp3": [{"start": 40.0, "end": 44.0, "text": "もういいかげんにして"},
              {"start": 45.0, "end": 48.0, "text": "ぜんぜんちがう"}],
    # ③ 原位重锚：位置没动，ja 要补成新 ASR 原文
    "c.mp3": [{"start": 20.0, "end": 23.0, "text": "おつかれさまでした"}],
    # ④ 跨轨同文：丁丁丁 只出现在 e.mp3 的成品里
    "d.mp3": [{"start": 14.0, "end": 17.0, "text": "ありがとうございます"}],
    "e.mp3": [{"start": 5.0, "end": 8.0, "text": "それはよかったです"}],
    # ⑤ 同轨错位：锁文在 60s，锚点指向 10s → 矛盾，待审
    "f.mp3": [{"start": 10.0, "end": 13.0, "text": "なんでもないです"}],
    # ⑥ 同轨错位且锚点就在锁文处 → 可以搬
    "g.mp3": [{"start": 10.0, "end": 13.0, "text": "ぜんぜんだめです"},
              {"start": 58.0, "end": 61.0, "text": "まったくもう"}],
    # ⑦ 已落地 → 不进计划
    "h.mp3": [{"start": 10.0, "end": 13.0, "text": "おはようございます"}],
    # ⑧ 无锚点 / ⑨ 时间戳无效 / ⑩ 缺轨
    "i.mp3": [{"start": 10.0, "end": 13.0, "text": "なんでもないです"}],
    "j.mp3": [{"start": 10.0, "end": 13.0, "text": "ありがとうございます"}],
    # ⑪ 时间窗：窗外 300s 有完美匹配，窗内 10s 只有 0.73 的匹配
    "l.mp3": [{"start": 10.0, "end": 13.0, "text": "こんばんはいい夜でした"},
              {"start": 300.0, "end": 303.0, "text": "こんばんは、いい夜ですね"}],
    # ⑫ 时间窗：只有窗外有匹配 → 窗内无候选
    "m.mp3": [{"start": 300.0, "end": 303.0, "text": "ありがとうございます"}],
    # ⑬ 别名原位重锚：同一锁位两种写法（.mp3 / .mp3.lrc），中文不同
    "n.mp3": [{"start": 20.0, "end": 23.0, "text": "おつかれさまでした"}],
    # ⑭ 别名争用：两条候选搬到同一锁位，但原始键写法不同
    "o.mp3": [{"start": 40.0, "end": 44.0, "text": "もういいかげんにして"}],
    # ⑮ 同位置只有「退役」别名 → 不算占用，原位重锚照常
    "p.mp3": [{"start": 20.0, "end": 23.0, "text": "おつかれさまでした"}],
}

LRC_TEXT = {
    "a.mp3": "[00:30.00]乙乙乙\n",
    "b.mp3": "[00:45.00]别的句子\n",
    "c.mp3": "[00:20.00]别的句子\n",               # 丙丙丙 不在这里 → 未落地
    "d.mp3": "[00:14.00]无关的一句话\n",          # 丁丁丁 不在这里
    "e.mp3": "[00:05.00]丁丁丁\n",                 # 跨轨同文就靠这一行
    "f.mp3": "[01:00.00]戊戊戊\n",
    "g.mp3": "[00:58.00]己己己\n",
    "h.mp3": "[00:10.00]庚庚庚\n",
    "i.mp3": "[00:10.00]别的句子\n",
    "j.mp3": "[00:10.00]别的句子\n",
    "l.mp3": "[00:10.00]别的句子\n",
    "m.mp3": "[00:10.00]别的句子\n",
    "n.mp3": "[00:20.00]别的句子\n",
    "o.mp3": "[00:45.00]别的句子\n",
    "p.mp3": "[00:20.00]别的句子\n",
    # k.mp3 故意不建 LRC → 缺轨
}

for track, segs in SEGS.items():
    write_json(os.path.join(ASR, track + ".json"), {"segments": segs})
for track, txt in LRC_TEXT.items():
    write_text(os.path.join(LRC, track + ".lrc"), txt)
write_json(os.path.join(RUN, "manifest.json"),
           {"run_id": RUN_ID, "source": "D:/fake/audio/%s/mp3" % RJ})

LOCKS_OBJ = {
    # ① 冲突
    "a.mp3.lrc|[00:10.00]": {"zh": "甲甲甲", "ja": "こんばんは、いい夜ですね"},
    "a.mp3.lrc|[00:30.00]": {"zh": "乙乙乙", "ja": "こんばんは、いい夜ですね"},
    # ② 争用
    "b.mp3.lrc|[00:05.00]": {"zh": "乙乙乙乙", "ja": "もういいかげんにして"},
    "b.mp3.lrc|[00:07.00]": {"zh": "乙乙乙乙乙", "ja": "もういいかげんにして"},
    # ③ 原位重锚
    "c.mp3.lrc|[00:20.00]": {"zh": "丙丙丙", "ja": "おつかれさまでした。"},
    # ④ 跨轨同文
    "d.mp3.lrc|[00:10.00]": {"zh": "丁丁丁", "ja": "ありがとうございます"},
    # ⑤ 同轨错位 → 待审
    "f.mp3.lrc|[00:10.00]": {"zh": "戊戊戊", "ja": "なんでもないです"},
    # ⑥ 同轨错位 → 可搬
    "g.mp3.lrc|[00:10.00]": {"zh": "己己己", "ja": "まったくもう"},
    # ⑦ 已落地
    "h.mp3.lrc|[00:10.00]": {"zh": "庚庚庚", "ja": "おはようございます"},
    # ⑧ 无锚点
    "i.mp3.lrc|[00:10.00]": {"zh": "辛辛辛"},
    # ⑨ 时间戳无效
    "j.mp3.lrc|[xx:yy]": {"zh": "壬壬壬", "ja": "ありがとうございます"},
    # ⑩ 缺轨
    "k.mp3.lrc|[00:10.00]": {"zh": "癸癸癸", "ja": "ありがとうございます"},
    # ⑪ 窗外高分不挡窗内
    "l.mp3.lrc|[00:09.00]": {"zh": "子子子", "ja": "こんばんは、いい夜ですね"},
    # ⑫ 窗内无候选
    "m.mp3.lrc|[00:10.00]": {"zh": "丑丑丑", "ja": "ありがとうございます"},
    # ⑬ 别名原位重锚：同一锁位、两种写法、中文不同
    "n.mp3|[00:20.00]": {"zh": "寅寅寅", "ja": "おつかれさまでした。"},
    "n.mp3.lrc|[00:20.00]": {"zh": "卯卯卯", "ja": "おつかれさまでした。"},
    # ⑭ 别名争用：两条候选搬到同一锁位，原始键写法不同
    "o.mp3|[00:05.00]": {"zh": "辰辰辰", "ja": "もういいかげんにして"},
    "o.mp3.lrc|[00:07.00]": {"zh": "巳巳巳", "ja": "もういいかげんにして"},
    # ⑮ 同位置只有退役别名 → 不算占用
    "p.mp3|[00:20.00]": {"zh": "午午午", "ja": "おつかれさまでした。"},
    "p.mp3.lrc|[00:20.00]": {"zh": "未未未", "ja": "おつかれさまでした。",
                             "status": "retired"},
    # ⑯ 退役 → 完全不参与
    "c.mp3.lrc|[00:21.00]": {"zh": "退役句", "ja": "おつかれさまでした",
                             "status": "retired"},
}
write_json(os.path.join(LOCKS, RJ + ".json"), LOCKS_OBJ)
LOCKS_FILE = os.path.join(LOCKS, RJ + ".json")


def by_old(plan, key):
    for w in plan["works"]:
        for it in w["items"]:
            if it["old_key"] == key:
                return it
    return None


def kinds_of(plan):
    return set(c["kind"] for w in plan["works"] for c in (w.get("stale_changes") or []))


print("\n[1] 计划（干跑）")
plan = LR.build_plan(locks_dir=LOCKS, runs_root=RUNS, rj=RJ)
w = plan["works"][0]
ck("认出 run", w["run_id"] == RUN_ID, w["run_id"])
ck("run 错误为空", not w["error"], w["error"])
ck("成品来源 = run 内 05_term_lock", w["lrc_source"] == "run", w["lrc_source"])
ck("计划绑定了锁文件指纹", bool((w.get("locks_fingerprint") or {}).get("sha256")),
   (w.get("locks_fingerprint") or {}).get("size"))
st = w["stats"]
ck("退役条目不计入", st["retired"] == 2, "retired=%d" % st["retired"])
ck("已落地不进计划", by_old(plan, "h.mp3.lrc|[00:10.00]") is None)
ck("正常计划退出码 0（冲突/待审不算失败）",
   plan["exit_code"] == 0 and plan["status"] == "ok",
   "%s/%s" % (plan["status"], plan["exit_code"]))

# ① 冲突
it = by_old(plan, "a.mp3.lrc|[00:10.00]")
ck("① 目标键已占用 → conflict", it and it["result"] == "conflict",
   it["result"] if it else "缺失")
ck("① 冲突里点名占用的键",
   it and (it.get("conflict_with") or {}).get("key") == "a.mp3.lrc|[00:30.00]",
   (it or {}).get("conflict_with"))
ck("① 冲突带候选键与位移", it and it["new_key"] == "a.mp3.lrc|[00:30.00]"
   and it["drift_sec"] == 20.0, "%s %s" % (it and it["new_key"], it and it["drift_sec"]))

# ② 争用
b1 = by_old(plan, "b.mp3.lrc|[00:05.00]")
b2 = by_old(plan, "b.mp3.lrc|[00:07.00]")
ck("② 两条候选争同一目标 → contest",
   b1 and b2 and b1["result"] == "contest" and b2["result"] == "contest",
   "%s/%s" % (b1 and b1["result"], b2 and b2["result"]))
ck("② 争用双方互相点名",
   b1 and b1.get("contest_with") == ["b.mp3.lrc|[00:07.00]"], b1 and b1.get("contest_with"))

# ③ 原位重锚
it = by_old(plan, "c.mp3.lrc|[00:20.00]")
ck("③ 原位重锚 → reanchor", it and it["result"] == "reanchor", it and it["result"])
ck("③ 新键 == 原键", it and it["new_key"] == it["old_key"], it and it["new_key"])
ck("③ ja 补成新 ASR 原文（去句号）", it and it["ja_new"] == "おつかれさまでした",
   it and it["ja_new"])

# ④ 跨轨同文
it = by_old(plan, "d.mp3.lrc|[00:10.00]")
ck("④ 跨轨同文不判「已落地」", it and it["state"] == "missing", it and it["state"])
ck("④ 跨轨同文照常迁移", it and it["result"] == "move"
   and it["new_key"] == "d.mp3.lrc|[00:14.00]", it and it["result"])

# ⑤ 同轨错位 → 待审
it = by_old(plan, "f.mp3.lrc|[00:10.00]")
ck("⑤ 同轨错位识别为 misplaced", it and it["state"] == "misplaced", it and it["state"])
ck("⑤ 锁文与锚点矛盾 → review", it and it["result"] == "review", it and it["result"])
ck("⑤ review 里给出两处时间", it and it.get("found_t") == [60.0]
   and it["new_t"] == 10.0, "%s / %s" % (it and it.get("found_t"), it and it["new_t"]))

# ⑥ 同轨错位 → 可搬
it = by_old(plan, "g.mp3.lrc|[00:10.00]")
ck("⑥ 错位但锚点一致 → move", it and it["result"] == "move"
   and it["new_key"] == "g.mp3.lrc|[00:58.00]", it and it["new_key"])

# ⑦ 可见性
it = by_old(plan, "i.mp3.lrc|[00:10.00]")
ck("⑦ 无锚点可见", it and it["result"] == "no_anchor", it and it["result"])
it = by_old(plan, "j.mp3.lrc|[xx:yy]")
ck("⑦ 时间戳无效可见", it and it["result"] == "skip" and "时间戳" in it["reason"],
   it and it["reason"])
it = by_old(plan, "k.mp3.lrc|[00:10.00]")
ck("⑦ 缺轨可见", it and it["result"] == "unreadable" and "没有这一轨" in it["reason"],
   it and it["reason"])
ck("⑦ 退役条目不出现", by_old(plan, "c.mp3.lrc|[00:21.00]") is None)

# ⑧ JSON 字段完整性
need = {"rj", "run_id", "old_key", "new_key", "sim", "drift_sec", "result", "reason"}
allit = [it for ww in plan["works"] for it in ww["items"]]
ck("⑧ 每条都带齐 8 个必填字段", all(need <= set(it) for it in allit),
   "items=%d" % len(allit))
ck("⑧ 每条都能追到 run", all(it["run_id"] == RUN_ID for it in allit))

# ⑨ 时间窗：先筛后排
it = by_old(plan, "l.mp3.lrc|[00:09.00]")
ck("⑨ 窗外高分候选不挡窗内候选", it and it["result"] == "move"
   and it["new_key"] == "l.mp3.lrc|[00:10.00]", it and it["result"])
ck("⑨ 选中窗内那条（sim 0.67 < 窗外 1.00）",
   it and 0.60 <= it["sim"] <= 0.72 and abs(it["drift_sec"] - 1.0) < 0.01,
   "%s / %s" % (it and it["sim"], it and it["drift_sec"]))
it = by_old(plan, "m.mp3.lrc|[00:10.00]")
ck("⑨ 窗内无候选 → skip 且给出窗外最近",
   it and it["result"] == "skip" and "窗外最近" in it["reason"]
   and (it.get("nearest_outside") or {}).get("t") == 300.0,
   it and it["reason"][:44])


# ⑩ 汇总 == 逐条结果
def recount_mismatch(p):
    bad = []
    for ww in p["works"]:
        for k in LR.RECOUNT_KEYS:
            n = sum(1 for it in ww["items"] if it["result"] == k)
            if ww["stats"].get(k, 0) != n:
                bad.append((ww["rj"], k, ww["stats"].get(k), n))
    return bad


ck("⑩ 每部作品的结果计数 == 逐条结果", not recount_mismatch(plan),
   recount_mismatch(plan)[:3])
ck("⑩ summary == 各作品 stats 之和",
   plan["summary"]["move"] == sum(w["stats"]["move"] for w in plan["works"]),
   plan["summary"]["move"])

# ⑬ 别名原位重锚 → 冲突（不能往被顶掉的记录上补锚点）
n1 = by_old(plan, "n.mp3|[00:20.00]")
n2 = by_old(plan, "n.mp3.lrc|[00:20.00]")
ck("⑬ 同一锁位两种写法 → 两条都 conflict",
   n1 and n2 and n1["result"] == "conflict" and n2["result"] == "conflict",
   "%s/%s" % (n1 and n1["result"], n2 and n2["result"]))
ck("⑬ 冲突明细标 alias 并给出占用方原键",
   n1 and (n1["conflict_with"] or {}).get("alias") is True
   and (n1["conflict_with"] or {}).get("occupant_key") == "n.mp3.lrc|[00:20.00]",
   n1 and n1.get("conflict_with"))
ck("⑬ 同时给原始目标键与规范化锁位",
   n1 and n1["conflict_with"]["key"] == "n.mp3|[00:20.00]"
   and n1["conflict_with"]["norm_key"] == "n.mp3|[00:20.00]",
   n1 and (n1["conflict_with"]["key"], n1["conflict_with"]["norm_key"]))
ck("⑬ 两条中文不同、锚点相同 → 标同句重复登记",
   n1 and n2 and n1["zh"] != n2["zh"]
   and (n1["conflict_with"] or {}).get("same_sentence") is True
   and "同一句" in n1["reason"],
   "%s / %s" % (n1 and n1["zh"], n2 and n2["zh"]))

# ⑭ 别名争用：原始键不同，但规范化锁位相同
o1 = by_old(plan, "o.mp3|[00:05.00]")
o2 = by_old(plan, "o.mp3.lrc|[00:07.00]")
ck("⑭ 原始键不同、锁位相同 → 两条都 contest",
   o1 and o2 and o1["result"] == "contest" and o2["result"] == "contest",
   "%s/%s" % (o1 and o1["result"], o2 and o2["result"]))
ck("⑭ 原始目标键确实不同（旧口径抓不到）",
   o1 and o2 and o1["new_key"] != o2["new_key"]
   and LR.norm_key(o1["new_key"]) == LR.norm_key(o2["new_key"]),
   "%s vs %s" % (o1 and o1["new_key"], o2 and o2["new_key"]))

# ⑮ 同位置只有退役别名 → 不算占用，原位重锚照常
p1 = by_old(plan, "p.mp3|[00:20.00]")
ck("⑮ 退役别名不算占用，仍可 reanchor",
   p1 and p1["result"] == "reanchor", p1 and p1["result"])
ck("⑮ 退役别名只作提示", p1 and p1.get("retired_aliases") == ["p.mp3.lrc|[00:20.00]"],
   p1 and p1.get("retired_aliases"))

# ⑯ 退役记录可以共用规范化锁位，原始 JSON 键仍需要保留。
for status in ("retired", "review_required"):
    source, target = "q.mp3|[00:05.00]", "q.mp3|[00:20.00]"
    records = {source: {"ja": "おつかれさまでした", "zh": "人工译文"},
               target: {"status": status, "zh": "历史译文"}}
    item = {"old_key": source, "new_key": target, "result": "move",
            "ja_old": records[source]["ja"]}
    LR._resolve_conflicts({"items": [item]}, records)
    ck("⑯ 同名历史 JSON 键阻止迁移（%s）" % status,
       item["result"] == "conflict" and item["conflict_with"]["occupant_key"] == target)

print("\n[2] 写盘")
res = LR.apply_plan(plan, locks_dir=LOCKS)
ck("只写 1 个锁文件", res["files"] == 1, res["files"])
ck("改动 = move 3 + reanchor 2", res["changes"] == 5, res["changes"])
ck("有独立备份", len(res["backups"]) == 1 and os.path.exists(res["backups"][0]),
   res["backups"])
ck("写盘没有作业级失败", not res["problems"], res["problems"])
d2 = json.load(io.open(LOCKS_FILE, encoding="utf-8"))

ck("① 目标键那条没被顶掉", d2.get("a.mp3.lrc|[00:30.00]", {}).get("zh") == "乙乙乙")
ck("① 冲突那条留在原位", d2.get("a.mp3.lrc|[00:10.00]", {}).get("zh") == "甲甲甲")
ck("② 争用两条都没动", d2.get("b.mp3.lrc|[00:05.00]", {}).get("zh") == "乙乙乙乙"
   and d2.get("b.mp3.lrc|[00:07.00]", {}).get("zh") == "乙乙乙乙乙")
ck("③ 原位重锚补了 ja_norm",
   d2.get("c.mp3.lrc|[00:20.00]", {}).get("ja_norm") == "おつかれさまでした",
   d2.get("c.mp3.lrc|[00:20.00]", {}).get("ja_norm"))
ck("③ 原位重锚记了来源",
   d2.get("c.mp3.lrc|[00:20.00]", {}).get("ja_src") == "lock_realign:v3")
ck("④ 新键写入、旧键消失",
   "d.mp3.lrc|[00:14.00]" in d2 and "d.mp3.lrc|[00:10.00]" not in d2)
ck("④ 记了 ts_orig / realign_run",
   d2.get("d.mp3.lrc|[00:14.00]", {}).get("ts_orig") == "[00:10.00]"
   and d2.get("d.mp3.lrc|[00:14.00]", {}).get("realign_run") == RUN_ID)
ck("⑤ 待审那条没动", d2.get("f.mp3.lrc|[00:10.00]", {}).get("zh") == "戊戊戊")
ck("⑥ 错位那条搬到 58s", d2.get("g.mp3.lrc|[00:58.00]", {}).get("zh") == "己己己")
ck("⑨ 窗外那条搬到 10s", d2.get("l.mp3.lrc|[00:10.00]", {}).get("zh") == "子子子")
ck("⑬ 退役条目原样保留",
   d2.get("c.mp3.lrc|[00:21.00]", {}).get("status") == "retired")
ck("⑬ 别名两条都没被改（中文与 ja 原样）",
   d2.get("n.mp3|[00:20.00]", {}).get("zh") == "寅寅寅"
   and d2.get("n.mp3|[00:20.00]", {}).get("ja") == "おつかれさまでした。"
   and d2.get("n.mp3.lrc|[00:20.00]", {}).get("zh") == "卯卯卯")
ck("⑭ 争用两条都没被改",
   d2.get("o.mp3|[00:05.00]", {}).get("zh") == "辰辰辰"
   and d2.get("o.mp3.lrc|[00:07.00]", {}).get("zh") == "巳巳巳"
   and "o.mp3|[00:40.00]" not in d2 and "o.mp3.lrc|[00:40.00]" not in d2)
ck("⑮ 退役别名那条没动",
   d2.get("p.mp3.lrc|[00:20.00]", {}).get("status") == "retired")
ck("⑮ 原位重锚那条补了 ja_norm",
   d2.get("p.mp3|[00:20.00]", {}).get("ja_norm") == "おつかれさまでした")
ck("锁条数守恒", len(d2) == len(LOCKS_OBJ), "%d vs %d" % (len(d2), len(LOCKS_OBJ)))
ck("⑩ 写盘后结果计数仍 == 逐条结果", not recount_mismatch(plan),
   recount_mismatch(plan)[:3])
ck("⑩ applied 计数 == 逐条 applied", plan["summary"]["applied"] == 5,
   plan["summary"]["applied"])

print("\n[3] 重复应用（幂等）")
after1 = io.open(LOCKS_FILE, encoding="utf-8").read()
plan2 = LR.build_plan(locks_dir=LOCKS, runs_root=RUNS, rj=RJ)
res2 = LR.apply_plan(plan2, locks_dir=LOCKS)
after2 = io.open(LOCKS_FILE, encoding="utf-8").read()
ck("第二次不写任何文件", res2["files"] == 0, res2["files"])
ck("文件字节不变", after1 == after2)
ck("先前的备份还在", os.path.exists(res["backups"][0]))
it = by_old(plan2, "d.mp3.lrc|[00:14.00]")
ck("已迁移的那条判为 unchanged", it and it["result"] == "unchanged", it and it["result"])

print("\n[4] 入口参数")
plan3 = LR.build_plan(locks_dir=LOCKS, runs_root=os.path.join(TMP, "nope"), rj=RJ)
ck("找不到 run → 作品级错误可见", plan3["works"][0]["error"] != "",
   plan3["works"][0]["error"])
ck("找不到 run → 退出码 1", plan3["exit_code"] == 1
   and plan3["works"][0]["error_kind"] == "run_missing", plan3["exit_code"])

lrc2 = os.path.join(TMP, "prod_lrc")
shutil.copytree(LRC, os.path.join(lrc2, RJ))
plan4 = LR.build_plan(locks_dir=LOCKS, runs_root=RUNS, rj=RJ, lrc_root=lrc2)
ck("--lrc 覆盖成品来源", plan4["works"][0]["lrc_source"] == "cli",
   plan4["works"][0]["lrc_source"])

plan5 = LR.build_plan(locks_dir=LOCKS, runs_root=RUNS, run_dir=RUN)
ck("--run 指定 run 目录", plan5["works"][0]["rj"] == RJ, plan5["works"][0]["rj"])

plan6 = LR.build_plan(locks_dir=LOCKS, runs_root=RUNS,
                      run_dir=os.path.join(TMP, "no_such_run"))
ck("指定的 run 不存在 → run_not_found 且退出码 1",
   plan6["works"][0]["error_kind"] == "run_not_found" and plan6["exit_code"] == 1,
   "%s/%s" % (plan6["works"][0]["error_kind"], plan6["exit_code"]))

bad_locks = os.path.join(TMP, "locks_bad")
os.makedirs(bad_locks, exist_ok=True)
write_text(os.path.join(bad_locks, "RJ9000092.json"), "{这不是 json")
plan7 = LR.build_plan(locks_dir=bad_locks, runs_root=RUNS, rj="RJ9000092")
ck("锁文件读不了 → locks_unreadable 且退出码 1",
   plan7["works"][0]["error_kind"] == "locks_unreadable" and plan7["exit_code"] == 1,
   "%s/%s" % (plan7["works"][0]["error_kind"], plan7["exit_code"]))

ck("生产锁目录未被触碰",
   not os.path.abspath(LOCKS_FILE).startswith(os.path.abspath(LR.LOCKS)),
   "%s vs %s" % (LOCKS_FILE, LR.LOCKS))

print("\n[5] 计划过期（v3）：计划之后的人工改动不能被覆盖")
K = "d.mp3.lrc|[00:10.00]"


def stale_round(tag, mutate, want_kind):
    """造一份只有一个 move 项的锁文件 → 出计划 → 改文件 → 应用，必须整部拒绝。"""
    d = os.path.join(TMP, "stale_" + tag)
    p = os.path.join(d, RJ + ".json")
    write_json(p, {K: {"zh": "丁丁丁", "ja": "ありがとうございます"}})
    pl = LR.build_plan(locks_dir=d, runs_root=RUNS, rj=RJ)
    it0 = by_old(pl, K)
    assert it0 and it0["result"] == "move", (tag, it0 and it0["result"])
    cur = json.load(io.open(p, encoding="utf-8"))
    mutate(cur)
    write_json(p, cur)
    snapshot = read_bytes(p)
    r = LR.apply_plan(pl, locks_dir=d)
    LR._finalize(pl, extra=r["problems"])
    ck("%s → 拒绝写盘" % tag, r["files"] == 0 and r["changes"] == 0,
       "files=%s changes=%s" % (r["files"], r["changes"]))
    ck("%s → 当前字节保留" % tag, read_bytes(p) == snapshot)
    ck("%s → 报 stale_plan" % tag,
       pl["works"][0].get("stale") is True
       and any(x["kind"] == "stale_plan" for x in pl["problems"]),
       [x["kind"] for x in pl["problems"]])
    ck("%s → 差异类型 %s" % (tag, want_kind), kinds_of(pl) == {want_kind},
       kinds_of(pl))
    ck("%s → 退出码 1" % tag, pl["exit_code"] == 1, pl["exit_code"])
    return pl


def m_status(cur):
    cur[K]["status"] = "review_required"
    cur[K]["ja"] = "ありがとうございます。"


def m_anchor(cur):
    cur[K]["ja"] = "ありがとうございます。"


def m_zh(cur):
    cur[K]["zh"] = "人工改过的译文"


def m_removed(cur):
    del cur[K]


def m_target(cur):
    cur["d.mp3.lrc|[00:14.00]"] = {"zh": "人工新加的锁", "ja": "ありがとうございます"}


stale_round("退役待审", m_status, "status_retired")
stale_round("锚点更新", m_anchor, "anchor_updated")
stale_round("译文更新", m_zh, "zh_updated")
stale_round("旧键被删", m_removed, "old_key_removed")
stale_round("目标键被占", m_target, "target_taken")

print("\n[6] 并发：同一份旧计划不能互相覆盖")
d = os.path.join(TMP, "conc")
p = os.path.join(d, RJ + ".json")
write_json(p, {K: {"zh": "丁丁丁", "ja": "ありがとうございます"}})
p1 = LR.build_plan(locks_dir=d, runs_root=RUNS, rj=RJ)
p2 = LR.build_plan(locks_dir=d, runs_root=RUNS, rj=RJ)
ck("两份计划指纹相同",
   p1["works"][0]["locks_fingerprint"] == p2["works"][0]["locks_fingerprint"])
r1 = LR.apply_plan(p1, locks_dir=d)
mid = read_bytes(p)
r2 = LR.apply_plan(p2, locks_dir=d)
LR._finalize(p2, extra=r2["problems"])
ck("第一份写成功", r1["files"] == 1 and r1["changes"] == 1, r1["changes"])
ck("第二份被判过期、零写入", r2["files"] == 0 and r2["changes"] == 0, r2["changes"])
ck("第二份没覆盖第一份的结果", read_bytes(p) == mid)
ck("第二份报 stale_plan", any(x["kind"] == "stale_plan" for x in p2["problems"]),
   [x["kind"] for x in p2["problems"]])

print("\n[7] 备份独占创建")
bk1 = LR._backup(d, p)
bk2 = LR._backup(d, p)
ck("两次备份名不同", bk1 != bk2, "%s / %s" % (os.path.basename(bk1), os.path.basename(bk2)))
ck("两份备份都在且内容一致",
   os.path.exists(bk1) and os.path.exists(bk2) and read_bytes(bk1) == read_bytes(bk2))

print("\n[8] 退出码端到端")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    code_ok = LR.main(["--rj", RJ, "--locks", LOCKS, "--runs", RUNS,
                       "--json", os.path.join(TMP, "e2e_ok.json")])
ck("main() 返回 0（正常计划，含冲突/争用/待审）", code_ok == 0, code_ok)

with contextlib.redirect_stdout(buf):
    code_run = LR.main(["--run", os.path.join(TMP, "no_such_run"),
                        "--locks", LOCKS, "--runs", RUNS,
                        "--json", os.path.join(TMP, "e2e_run.json")])
ck("main() 返回 1（指定 run 不存在）", code_run == 1, code_run)

bad2 = os.path.join(TMP, "locks_bad2")
os.makedirs(bad2, exist_ok=True)
write_text(os.path.join(bad2, RJ + ".json"), "{还是不是 json")
with contextlib.redirect_stdout(buf):
    code_lk = LR.main(["--rj", RJ, "--locks", bad2, "--runs", RUNS,
                       "--json", os.path.join(TMP, "e2e_lk.json")])
ck("main() 返回 1（锁文件读不了）", code_lk == 1, code_lk)

# 写盘成功也应是 0：用一份全新的单锁副本真跑一次
cp = os.path.join(TMP, "locks_apply")
write_json(os.path.join(cp, RJ + ".json"),
           {K: {"zh": "丁丁丁", "ja": "ありがとうございます"}})
with contextlib.redirect_stdout(buf):
    code_ap = LR.main(["--rj", RJ, "--locks", cp, "--runs", RUNS, "--apply",
                       "--json", os.path.join(TMP, "e2e_ap.json")])
ck("main() 返回 0（--apply 成功写盘）", code_ap == 0, code_ap)
e2e = json.load(io.open(os.path.join(TMP, "e2e_ap.json"), encoding="utf-8"))
ck("--apply 后 JSON 里 applied=True 且计数一致",
   e2e["applied"] is True and e2e["exit_code"] == 0
   and e2e["summary"]["applied"] == e2e["summary"]["move"] + e2e["summary"]["reanchor"]
   == 1, "%s / %s / %s" % (e2e["applied"], e2e["summary"]["applied"],
                           e2e["summary"]["move"] + e2e["summary"]["reanchor"]))

print("\n[9] Guard：活锁不能被抢 / 旧持有者不能删新锁 / 进程退出可恢复")
import subprocess  # noqa: E402

GD = os.path.join(TMP, "guard")
os.makedirs(GD, exist_ok=True)


def try_guard(name, timeout):
    g = LR.Guard(GD, name, timeout=timeout)
    try:
        g.__enter__()
        return g
    except Exception:
        return None


g1 = LR.Guard(GD, "RJX", timeout=2.0)
g1.__enter__()
old = time.time() - 100000
os.utime(g1.path, (old, old))
g2 = try_guard("RJX", 0.4)
ck("① 把锁文件 mtime 调旧也抢不走活锁", g2 is None, "抢到了" if g2 else "")
if g2:
    g2.__exit__()

g1.__exit__()
g3 = try_guard("RJX", 2.0)
ck("② 释放后可以再获取", g3 is not None)
g3.__exit__()

gB = try_guard("RJX", 2.0)
ck("③ 新持有者拿到锁", gB is not None)
g3.__exit__()          # 旧持有者再退一次（模拟 finally 晚到）
gC = try_guard("RJX", 0.3)
ck("④ 旧持有者退出不影响新持有者", gC is None, "被删掉了" if gC else "")
if gC:
    gC.__exit__()
ck("⑤ 锁文件没有被 unlink", os.path.exists(gB.path))
gB.__exit__()

CHILD = (
    "import sys, os\n"
    "sys.path.insert(0, %r)\n"
    "import lock_realign as LR\n"
    "g = LR.Guard(%r, 'RJ_CHILD', timeout=10)\n"
    "g.__enter__()\n"
    "sys.stdout.write('locked\\n'); sys.stdout.flush()\n"
    "os._exit(0)\n" % (HERE, GD)
)
p = subprocess.Popen([sys.executable, "-c", CHILD],
                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
line = p.stdout.readline()
p.wait()
ck("⑥ 子进程确实拿到了锁", line.strip() == b"locked", line.strip())
t0 = time.time()
g6 = LR.Guard(GD, "RJ_CHILD", timeout=5.0)
got6 = False
try:
    g6.__enter__()
    got6 = True
except Exception:
    pass
dt = time.time() - t0
ck("⑦ 进程退出后锁自动恢复", got6 and dt < 1.0, "%.2fs" % dt)
if got6:
    g6.__exit__()

print("\n[10] 写盘失败 = 零提交（先落盘，成功才记账）")
# 造第二部作品，才能验「前面成功的照常计数、后面失败的零提交」
RJ2 = "RJ9000092"
RUN2 = os.path.join(RUNS, "20261113-000000_%s_production" % RJ2)
ASR2 = os.path.join(RUN2, "02_asr_fix", RJ2, "asr_fix")
LRC2 = os.path.join(RUN2, "05_term_lock", RJ2)
write_json(os.path.join(ASR2, "d.mp3.json"), {"segments": SEGS["d.mp3"]})
write_text(os.path.join(LRC2, "d.mp3.lrc"), LRC_TEXT["d.mp3"])
write_json(os.path.join(RUN2, "manifest.json"), {"run_id": "20261113-000000_%s_production" % RJ2})

d = os.path.join(TMP, "fail")
for r in (RJ, RJ2):
    write_json(os.path.join(d, r + ".json"),
               {K: {"zh": "丁丁丁", "ja": "ありがとうございます"}})
pl = LR.build_plan(locks_dir=d, runs_root=RUNS, all_=True)
ck("两部作品的计划都含 1 条 move",
   [len([i for i in w["items"] if i["result"] == "move"]) for w in pl["works"]] == [1, 1],
   [(w["rj"], w["stats"]["move"]) for w in pl["works"]])

snap2 = read_bytes(os.path.join(d, RJ2 + ".json"))
real = LR._atomic_write_json
calls = {"n": 0}


def boom(path, obj):
    calls["n"] += 1
    if calls["n"] == 2:
        raise PermissionError("注入的写盘失败")
    return real(path, obj)


LR._atomic_write_json = boom
try:
    res = LR.apply_plan(pl, locks_dir=d)
finally:
    LR._atomic_write_json = real
LR._finalize(pl, extra=res["problems"])

ck("失败时 files 只算成功的那个", res["files"] == 1, res["files"])
ck("失败时 changes 只算成功的那个", res["changes"] == 1, res["changes"])
ck("失败的作品零提交（字节未变）", read_bytes(os.path.join(d, RJ2 + ".json")) == snap2)
w1, w2 = pl["works"][0], pl["works"][1]
ck("成功的作品记账准确",
   w1["stats"]["applied"] == 1 and sum(1 for i in w1["items"] if i.get("applied")) == 1,
   "%s/%s" % (w1["stats"]["applied"],
              sum(1 for i in w1["items"] if i.get("applied"))))
ck("失败的作品没有 applied 标记",
   w2["stats"]["applied"] == 0 and sum(1 for i in w2["items"] if i.get("applied")) == 0,
   "%s/%s" % (w2["stats"]["applied"],
              sum(1 for i in w2["items"] if i.get("applied"))))
ck("summary.applied 只算成功的", pl["summary"]["applied"] == 1, pl["summary"]["applied"])
ck("报 write_failed",
   any(x["kind"] == "write_failed" for x in pl["problems"]),
   [x["kind"] for x in pl["problems"]])
ck("退出码 1", pl["exit_code"] == 1, pl["exit_code"])

# CLI 端到端：同一注入下 main() 必须返回 1
d2 = os.path.join(TMP, "fail_cli")
for r in (RJ, RJ2):
    write_json(os.path.join(d2, r + ".json"),
               {K: {"zh": "丁丁丁", "ja": "ありがとうございます"}})
calls["n"] = 0
LR._atomic_write_json = boom
try:
    with contextlib.redirect_stdout(io.StringIO()):
        code_fail = LR.main(["--all", "--locks", d2, "--runs", RUNS, "--apply",
                             "--json", os.path.join(TMP, "e2e_fail.json")])
finally:
    LR._atomic_write_json = real
ck("CLI 返回 1（写盘失败）", code_fail == 1, code_fail)
ef = json.load(io.open(os.path.join(TMP, "e2e_fail.json"), encoding="utf-8"))
ck("CLI JSON 里 files/applied 与逐条一致",
   ef["summary"]["applied"] == sum(1 for w in ef["works"] for i in w["items"]
                                   if i.get("applied")) == 1,
   ef["summary"]["applied"])

print("\n[11] 打分口径：old（单向 over）vs bidir（双向覆盖）")
RJ3 = "RJ9000093"
RUN3 = os.path.join(RUNS, "20261114-000000_%s_production" % RJ3)
ASR3 = os.path.join(RUN3, "02_asr_fix", RJ3, "asr_fix")
LRC3 = os.path.join(RUN3, "05_term_lock", RJ3)
SEG3 = {
    # (a) 旧长句与单字相交：1 字是旧锚子串，旧规则拿满分
    "q.mp3": [{"start": 10.0, "end": 11.0, "text": "あー"}],
    # (b) 跨段拼接才覆盖完整旧句
    "r.mp3": [{"start": 20.0, "end": 21.0, "text": "むけた"},
              {"start": 22.0, "end": 23.5, "text": "くりがわむけました"}],
    # (c) 重复短句：两处同句，原位在正中间
    "s.mp3": [{"start": 30.0, "end": 33.0, "text": "もういいかげんにしてね"},
              {"start": 40.0, "end": 43.0, "text": "もういいかげんにしてね"}],
    # (d) 相邻对白：拼接会把下一句吞进来
    "t.mp3": [{"start": 50.0, "end": 53.0, "text": "おはようございます"},
              {"start": 52.0, "end": 55.0, "text": "いい天気ですね"}],
    # (e) 目标原始键正好是另一条退役记录 → 会把它整个盖掉
    "u.mp3": [{"start": 20.0, "end": 23.0, "text": "おつかれさまでした"}],
    # (f) 显示行抢占：本条被同锁位的活跃别名顶掉，迁到别名 ±3s 内
    "v.mp3": [{"start": 40.0, "end": 43.0, "text": "おつかれさまでした"}],
}
LOCK3 = {
    "q.mp3.lrc|[00:10.00]": {"zh": "啊啊、原来是这样问的啊", "ja": "あ、あ、あ〜〜…、そう聞きましたかぁ"},
    "r.mp3.lrc|[00:20.00]": {"zh": "皮、皮翻开了", "ja": "む、むけた、くりがわむけました"},
    "s.mp3.lrc|[00:35.00]": {"zh": "差不多该适可而止了吧", "ja": "もういいかげんにしてね"},
    "t.mp3.lrc|[00:50.00]": {"zh": "早上好", "ja": "おはようございます"},
    # (e) 要搬到 [00:20.00]，而那个原始键上躺着一条退役记录
    "u.mp3.lrc|[00:10.00]": {"zh": "辛苦了", "ja": "おつかれさまでした。"},
    "u.mp3.lrc|[00:20.00]": {"zh": "已退役的旧译文", "ja": "おつかれさまでした",
                             "status": "retired"},
    # (f) .mp3 被 .mp3.lrc 顶掉（同锁位、后者加载在后），迁到 40.00 与别名 40.28 只差 0.28s
    "v.mp3|[00:40.28]": {"zh": "戌戌戌", "ja": "おつかれさまでした"},
    "v.mp3.lrc|[00:40.28]": {"zh": "酉酉酉", "ja": "まったく関係のない別の話です"},
}
for tr, sg in SEG3.items():
    write_json(os.path.join(ASR3, tr + ".json"), {"segments": sg})
    write_text(os.path.join(LRC3, tr + ".lrc"), "[00:01.00]别的句子\n")
write_json(os.path.join(RUN3, "manifest.json"),
           {"run_id": "20261114-000000_%s_production" % RJ3})
L3 = os.path.join(TMP, "locks_rule")
write_json(os.path.join(L3, RJ3 + ".json"), LOCK3)

p_old = LR.build_plan(locks_dir=L3, runs_root=RUNS, rj=RJ3, rule="old")
p_new = LR.build_plan(locks_dir=L3, runs_root=RUNS, rj=RJ3, rule="bidir")
ck("计划里记了打分口径", p_old["rule"] == "old" and p_new["rule"] == "bidir",
   "%s / %s" % (p_old["rule"], p_new["rule"]))


def res_of(p, key):
    it = by_old(p, key)
    return (it["result"], it.get("ja_new") or "") if it else ("-", "")


# (a) 单字相交
o = res_of(p_old, "q.mp3.lrc|[00:10.00]")
n = res_of(p_new, "q.mp3.lrc|[00:10.00]")
ck("(a) 旧规则把单字当满分（会迁移）", o[0] in ("move", "reanchor"), o[0])
ck("(a) 新规则拒绝单字片段", n[0] == "skip", n[0])
it = by_old(p_new, "q.mp3.lrc|[00:10.00]")
ck("(a) 拒绝原因写明覆盖率",
   it and "短片段" in it["reason"] and it["cov_old"] < LR.LOW_COV_HARD,
   "%s / cov_old=%s" % (it and it["reason"][:26], it and it["cov_old"]))

# (b) 跨段拼接
o = res_of(p_old, "r.mp3.lrc|[00:20.00]")
n = res_of(p_new, "r.mp3.lrc|[00:20.00]")
ck("(b) 旧规则选单段碎片", o[0] in ("move", "reanchor") and "くりがわ" not in o[1],
   "%s / %s" % (o[0], o[1]))
ck("(b) 新规则选跨段拼接、覆盖完整旧句",
   n[0] in ("move", "reanchor") and "くりがわ" in n[1], "%s / %s" % (n[0], n[1]))
it = by_old(p_new, "r.mp3.lrc|[00:20.00]")
ck("(b) 拼接后覆盖率高", it and it["cov_old"] >= 0.9, it and it["cov_old"])

# (c) 重复短句
n = res_of(p_new, "s.mp3.lrc|[00:35.00]")
ck("(c) 重复短句两侧同分 → 待审（不猜）", n[0] == "review", n[0])
it = by_old(p_new, "s.mp3.lrc|[00:35.00]")
ck("(c) 待审里给出次佳候选", it and it.get("alt") and it["alt"].get("t"),
   it and it.get("alt"))

# (d) 相邻对白
n = res_of(p_new, "t.mp3.lrc|[00:50.00]")
ck("(d) 相邻对白不被拼接吞掉",
   n[0] in ("move", "reanchor", "unchanged") and "いい天気" not in n[1],
   "%s / %s" % (n[0], n[1]))
it = by_old(p_new, "t.mp3.lrc|[00:50.00]")
ck("(d) 双向覆盖都接近 1", it and it["cov_old"] >= 0.9 and it["cov_new"] >= 0.9,
   "%s / %s" % (it and it["cov_old"], it and it["cov_new"]))

# (e) 目标原始键与退役记录同名
it = by_old(p_new, "u.mp3.lrc|[00:10.00]")
ck("(e) 目标原始键被退役记录占用 → conflict",
   it and it["result"] == "conflict", it and it["result"])
ck("(e) 冲突明细给出占用方原键",
   it and (it["conflict_with"] or {}).get("occupant_key") == "u.mp3.lrc|[00:20.00]",
   it and it.get("conflict_with"))
p_apply = LR.build_plan(locks_dir=L3, runs_root=RUNS, rj=RJ3, rule="bidir")
LR.apply_plan(p_apply, locks_dir=L3)
d3 = json.load(io.open(os.path.join(L3, RJ3 + ".json"), encoding="utf-8"))
ck("(e) 退役记录没被覆盖",
   d3.get("u.mp3.lrc|[00:20.00]", {}).get("zh") == "已退役的旧译文"
   and d3.get("u.mp3.lrc|[00:20.00]", {}).get("status") == "retired",
   d3.get("u.mp3.lrc|[00:20.00]", {}).get("zh"))

# (f) 显示行抢占：计划阶段就该拦下
it = by_old(p_new, "v.mp3|[00:40.28]")
ck("(f) 被别名顶掉 + 目标贴着别名 → review",
   it and it["result"] == "review", it and it["result"])
ck("(f) 原因点名显示行抢占与两个时间",
   it and "显示行抢占" in it["reason"] and "40.00" in it["reason"],
   it and it["reason"][:56])
ck("(f) 明细列出顶掉它的别名",
   it and it.get("shadowed_by") == ["v.mp3.lrc|[00:40.28]"], it and it.get("shadowed_by"))
_saved = LR.ROW_RISK
LR.ROW_RISK = -1.0
p_off = LR.build_plan(locks_dir=L3, runs_root=RUNS, rj=RJ3, rule="bidir")
LR.ROW_RISK = _saved
it2 = by_old(p_off, "v.mp3|[00:40.28]")
ck("(f) 关掉闸门就退回 move（证明是这道闸门在起作用）",
   it2 and it2["result"] == "move", it2 and it2["result"])

write_json(os.path.join(L3, RJ3 + ".json"), dict(reversed(list(LOCK3.items()))))
p_reversed = LR.build_plan(locks_dir=L3, runs_root=RUNS, rj=RJ3, rule="bidir")
winner = by_old(p_reversed, "v.mp3|[00:40.28]")
ck("(f) 交换加载顺序后，已生效的条目不标成被别名遮挡",
   winner and winner["result"] == "move" and not winner.get("shadowed_by"),
   winner and winner["result"])

ck("⑩ 新规则的结果计数仍 == 逐条结果", not recount_mismatch(p_new),
   recount_mismatch(p_new)[:3])

print("\n结果：%d/%d" % (sum(ok), len(ok)))
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(0 if all(ok) else 1)
