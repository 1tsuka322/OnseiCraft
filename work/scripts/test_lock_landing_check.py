# -*- coding: utf-8 -*-
"""`lock_landing_check.py` 的合成回归。**只在临时目录里跑，不碰生产。**

覆盖：

1. 别名被挤掉（真实机制）：迁移把一条本来被别名顶掉的锁挪到同一 cue 的相邻时间，
   原本落地的别名变成 missing —— 而 06 的汇总三个数一个都不动
2. 正常情况：同一 cue 里两条锁落到**两个不同显示行** → 不许误报
3. 原位重锚（键没变）后锁文消失 → 也要报
4. `verify_against`：06 报告与逐条重算不一致时要点出来（基线漂移）
5. CLI 退出码：通过 0 / 有退化或迁移未落地 1 / 基线无效 2

用法：python test_lock_landing_check.py
"""
import io
import json
import os
import shutil
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8")

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import lock_landing_check as LC  # noqa: E402

RJ = "RJ9000094"
ok = []


def ck(name, cond, detail=""):
    ok.append(bool(cond))
    print("  %s %-48s %s" % ("✅" if cond else "❌", name, detail))


def wj(p, obj):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with io.open(p, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def wt(p, s):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with io.open(p, "w", encoding="utf-8") as f:
        f.write(s)


TMP = tempfile.mkdtemp(prefix="landing_")
PROD_RUN = os.path.join(TMP, "prod_run")
COPY_RUN = os.path.join(TMP, "copy_run")
PROD_LOCKS = os.path.join(TMP, "prod_locks")
COPY_LOCKS = os.path.join(TMP, "copy_locks")

# ---- 案例 A：别名被挤掉（RJ80000010 的机制）------------------------------
# 迁移前：两条同锁位登记（.mp3 / .mp3.lrc，同锚不同译文），只有后读入的 .lrc 生效
# 迁移后：.mp3 挪到 09:59.84（目标空闲），cue 里两条活跃锁但只有一个显示行 → .lrc 被挤掉
JA = "いいですよそれでザメンを飲ませてもらえる"
PROD_A = {"x.mp3|[10:00.00]": {"zh": "甲甲甲", "ja": JA},
          "x.mp3.lrc|[10:00.00]": {"zh": "乙乙乙", "ja": JA}}
COPY_A = {"x.mp3|[09:59.84]": {"zh": "甲甲甲", "ja": JA},
          "x.mp3.lrc|[10:00.00]": {"zh": "乙乙乙", "ja": JA}}

# ---- 案例 B：同一 cue 两条锁 → 两个显示行（正常，不许误报）-----------------
PROD_B = {"y.mp3|[20:00.00]": {"zh": "丙丙丙", "ja": "よろしくおねがいします"},
          "y.mp3|[20:00.40]": {"zh": "丁丁丁", "ja": "ありがとうございました"}}
COPY_B = dict(PROD_B)

# ---- 案例 C：原位重锚（键没变）后锁文消失 -------------------------------
PROD_C = {"z.mp3|[30:00.00]": {"zh": "戊戊戊", "ja": "おつかれさまでした"}}
COPY_C = {"z.mp3|[30:00.00]": {"zh": "戊戊戊", "ja": "おつかれさまでした"}}

wj(os.path.join(PROD_LOCKS, RJ + ".json"), dict(PROD_A, **PROD_B, **PROD_C))
wj(os.path.join(COPY_LOCKS, RJ + ".json"), dict(COPY_A, **COPY_B, **COPY_C))

wt(os.path.join(PROD_RUN, "05_term_lock", RJ, "x.mp3.lrc"), "[10:00.00]乙乙乙\n")
wt(os.path.join(COPY_RUN, "05_term_lock", RJ, "x.mp3.lrc"),
   "[09:59.84]甲甲甲\n[10:00.00]别的一句话\n")
wt(os.path.join(PROD_RUN, "05_term_lock", RJ, "y.mp3.lrc"),
   "[20:00.00]丙丙丙\n[20:00.40]丁丁丁\n")
wt(os.path.join(COPY_RUN, "05_term_lock", RJ, "y.mp3.lrc"),
   "[20:00.00]丙丙丙\n[20:00.40]丁丁丁\n")
wt(os.path.join(PROD_RUN, "05_term_lock", RJ, "z.mp3.lrc"), "[30:00.00]戊戊戊\n")
wt(os.path.join(COPY_RUN, "05_term_lock", RJ, "z.mp3.lrc"), "[30:00.00]别的一句话\n")

# 04 的锁落点账本（副本）：两条锁都在 cue 7，只有迁移那条拿到行
wj(os.path.join(COPY_RUN, "04_polish", RJ, "_lock_assign.json"),
   {"records": {"x.mp3|[09:59.84]": {"how": "ts", "cue": 7, "lock_ts": 599.84,
                                     "row_ts": 599.84, "written": True},
                "x.mp3|[10:00.00]": {"how": "text", "cue": 7, "lock_ts": 600.0,
                                     "row_ts": None, "written": None},
                "y.mp3|[20:00.00]": {"cue": 7, "row_ts": 1200.0},
                "y.mp3|[20:00.40]": {"cue": 7, "row_ts": 1200.4},
                "z.mp3|[30:00.00]": {"how": "ts", "cue": 40, "lock_ts": 1800.0,
                                     "row_ts": 1800.0, "written": True}}})
wj(os.path.join(PROD_RUN, "04_polish", RJ, "_lock_assign.json"), {"records": {}})

# 06 报告（与逐条重算一致）
def cov(landed, misplaced, missing, no_anchor, total):
    return {"lrc_root": "", "max_miss": 0, "total": total, "missing": missing,
            "no_anchor": no_anchor,
            "rows": [dict(rj=RJ, total=total, landed=landed, misplaced=misplaced,
                          missing=missing, no_anchor=no_anchor, unreadable=0,
                          miss_detail=[], misplaced_detail=[], no_anchor_detail=[],
                          unreadable_detail=[])]}


# 生产：.mp3 missing、.lrc landed、y 两条 landed、z landed → landed 4 / missing 1 / no_anchor 0
wj(os.path.join(PROD_RUN, "06_checks", "lock_coverage.json"), cov(4, 0, 1, 0, 5))
# 副本：.mp3 landed、.lrc missing、y 两条 landed、z missing → landed 3 / missing 2
wj(os.path.join(COPY_RUN, "06_checks", "lock_coverage.json"), cov(3, 0, 2, 0, 5))

MOVED = {"x.mp3|[10:00.00]": "x.mp3|[09:59.84]"}

print("\n[1] 逐条状态")
st = LC.states(RJ, os.path.join(PROD_RUN, "05_term_lock", RJ), os.path.join(PROD_LOCKS, RJ + ".json"))
ck("生产：.mp3 缺失、.lrc 落地",
   st["x.mp3|[10:00.00]"] == "missing" and st["x.mp3.lrc|[10:00.00]"] == "landed",
   "%s / %s" % (st["x.mp3|[10:00.00]"], st["x.mp3.lrc|[10:00.00]"]))
ck("计数与 06 报告一致（total 5 / landed 4 / missing 1）",
   LC.counts(st)["landed"] == 4 and LC.counts(st)["missing"] == 1, LC.counts(st))
v = LC.verify_against(st, os.path.join(PROD_RUN, "06_checks", "lock_coverage.json"))
ck("verify_against 通过", v and v["ok"] is True, v and v["mismatch"])

print("\n[2] 逐条回归")
res = LC.check_work(RJ, PROD_RUN, COPY_RUN, PROD_LOCKS, COPY_LOCKS, MOVED)
bad = res["regressions"]
ck("抓到 2 条退化（别名被挤 + 原位重锚失效）", len(bad) == 2,
   [b["key"] for b in bad])
alias = [b for b in bad if b["key"] == "x.mp3.lrc|[10:00.00]"]
ck("别名那条 landed → missing",
   alias and alias[0]["was"] == "landed" and alias[0]["now"] == "missing",
   alias and (alias[0]["was"], alias[0]["now"]))
ck("归因到 cue 7 且点名挤掉它的迁移锁",
   alias and (alias[0]["diag"] or {}).get("cue") == 7
   and (alias[0]["diag"] or {}).get("evicted_by", [{}])[0].get("old_key") == "x.mp3|[10:00.00]",
   alias and alias[0]["diag"])
ck("迁移锁的目标行时间 = 599.84s",
   alias and (alias[0]["diag"] or {}).get("evicted_by", [{}])[0].get("row_ts") == 599.84,
   alias and alias[0]["diag"].get("evicted_by"))
re_ = [b for b in bad if b["key"] == "z.mp3|[30:00.00]"]
ck("原位重锚后锁文消失也报", re_ and re_[0]["was"] == "landed" and re_[0]["now"] == "missing",
   re_ and (re_[0]["was"], re_[0]["now"]))
ck("正常情况（同 cue 两行）不误报",
   not any(k.startswith("y.mp3") for k in res["contention"]), list(res["contention"]))
ck("同 cue 编号的其他轨道不算争用",
   res["contention"]["x.mp3|[10:00.00]"]["winners"] ==
   [{"key": "x.mp3|[09:59.84]", "row_ts": 599.84}])
ck("两条退化里有一条被迁入锁的改善抵消",
   res["counts"]["prod"]["landed"] - res["counts"]["copy"]["landed"] == 1
   and res["counts"]["prod"]["missing"] - res["counts"]["copy"]["missing"] == -1,
   "%s vs %s" % (res["counts"]["prod"], res["counts"]["copy"]))

print("\n[3] 基线漂移检测")
wj(os.path.join(COPY_RUN, "06_checks", "lock_coverage_drift.json"), cov(5, 0, 0, 0, 5))
v2 = LC.verify_against(LC.states(RJ, os.path.join(COPY_RUN, "05_term_lock", RJ),
                                 os.path.join(COPY_LOCKS, RJ + ".json")),
                       os.path.join(COPY_RUN, "06_checks", "lock_coverage_drift.json"))
ck("06 报告对不上时 verify 报 ok=False", v2 and v2["ok"] is False, v2 and v2["mismatch"])

print("\n[4] CLI 退出码")
PLAN = os.path.join(TMP, "plan.json")
wj(PLAN, {"works": [{"rj": RJ, "items": [
    {"old_key": "x.mp3|[10:00.00]", "new_key": "x.mp3|[09:59.84]", "result": "move"}]}]})
buf = io.StringIO()
old = sys.stdout
sys.stdout = buf
try:
    code_bad = LC.main(["--rj", RJ, "--prod-run", PROD_RUN, "--copy-run", COPY_RUN,
                        "--prod-locks", PROD_LOCKS, "--copy-locks", COPY_LOCKS,
                        "--plan", PLAN])
finally:
    sys.stdout = old
ck("有退化 → 退出码 1", code_bad == 1, code_bad)
_o = buf.getvalue()
ck("报告里带作品/轨名/原键/目标行时间",
   "x.mp3.lrc" in _o and "目标行时间 599.84s" in _o,
   "输出 %d 行" % len(_o.splitlines()))

def run_cli():
    return LC.main(["--rj", RJ, "--prod-run", PROD_RUN, "--copy-run", COPY_RUN,
                    "--prod-locks", PROD_LOCKS, "--copy-locks", COPY_LOCKS])


# 把副本换成和生产线一致 → 不应再有退化
shutil.copy2(os.path.join(PROD_RUN, "05_term_lock", RJ, "x.mp3.lrc"),
             os.path.join(COPY_RUN, "05_term_lock", RJ, "x.mp3.lrc"))
shutil.copy2(os.path.join(PROD_RUN, "05_term_lock", RJ, "z.mp3.lrc"),
             os.path.join(COPY_RUN, "05_term_lock", RJ, "z.mp3.lrc"))
shutil.copy2(os.path.join(PROD_LOCKS, RJ + ".json"), os.path.join(COPY_LOCKS, RJ + ".json"))
report = os.path.join(COPY_RUN, "06_checks", "lock_coverage.json")
wj(report, cov(4, 0, 1, 0, 5))
res2 = LC.check_work(RJ, PROD_RUN, COPY_RUN, PROD_LOCKS, COPY_LOCKS, {})
ck("成品一致 → 零退化、退出码 0", not res2["regressions"] and run_cli() == 0)
ck("可诊断当前已有争用，无需迁移映射",
   "x.mp3|[10:00.00]" in res2["contention"])

wj(report, cov(5, 0, 0, 0, 5))
ck("无退化且 06 对不上 → 退出码 2", run_cli() == 2)
wt(report, "{")
ck("06 报告损坏 → 退出码 2", run_cli() == 2)
os.remove(report)
ck("缺少 06 → 退出码 2", run_cli() == 2)
ck("空批次 → 退出码 2", LC.main(["--batch", os.path.join(TMP, "empty")]) == 2)

copy_records = dict(PROD_A, **PROD_B, **PROD_C)
del copy_records["z.mp3|[30:00.00]"]
wj(os.path.join(COPY_LOCKS, RJ + ".json"), copy_records)
wj(report, cov(3, 0, 1, 0, 4))
ck("副本缺少未迁移的键 → 退出码 2", run_cli() == 2)

wt(os.path.join(COPY_RUN, "05_term_lock", RJ, "x.mp3.lrc"), "[10:00.00]乙乙乙\n")
wj(os.path.join(COPY_LOCKS, RJ + ".json"), dict(COPY_A, **PROD_B, **PROD_C))
wj(report, cov(4, 0, 1, 0, 5))
move_miss = LC.check_work(RJ, PROD_RUN, COPY_RUN, PROD_LOCKS, COPY_LOCKS, MOVED)
ck("无附带退化但迁移未落地 → 退出码 1",
   not move_miss["regressions"] and move_miss["moves_not_landed"][0]["state"] == "missing"
   and LC.result_code(move_miss) == 1)

print("\n[5] 同轨远距离短句")
far_no_anchor = "d.mp3|[10:00.00]"
far_missing = "d.mp3|[10:05.00]"
far_assigned = "d.mp3|[10:30.00]"
near = "d.mp3|[11:00.00]"
records = {far_no_anchor: "呵呵", far_missing: {"zh": "呵呵", "ja": "刑務所"},
           far_assigned: {"zh": "别走", "ja": "行かないで"},
           near: {"zh": "马上来", "ja": "すぐ行くよ"}}
for lock_dir in (PROD_LOCKS, COPY_LOCKS):
    wj(os.path.join(lock_dir, RJ + ".json"), records)
wt(os.path.join(PROD_RUN, "05_term_lock", RJ, "d.mp3.lrc"),
   "[02:00.00]呵呵 我知道了\n[02:08.00]别走\n[10:29.00]马上来\n")
wt(os.path.join(COPY_RUN, "05_term_lock", RJ, "d.mp3.lrc"),
   "[02:00.00]我知道了\n[02:08.00]等等\n[10:29.00]你先去吧\n")
before_assign = os.path.join(PROD_RUN, "04_polish", RJ, "_lock_assign.json")
wj(before_assign, {"records": {far_assigned: {"row_ts": 128.0}, far_missing: {"row_ts": None}}})
wj(os.path.join(PROD_RUN, "06_checks", "lock_coverage.json"), cov(0, 4, 0, 0, 4))
wj(report, cov(0, 0, 3, 1, 4))
res = LC.check_work(RJ, PROD_RUN, COPY_RUN, PROD_LOCKS, COPY_LOCKS)
ck("超出迁移窗且 04 没有落点 → 记录待复核", {i["key"] for i in res["out_of_window"]} ==
   {far_no_anchor, far_missing} and all(i["nearest_distance_sec"] > LC.MAX_MOVE for i in res["out_of_window"]))
ck("窗内错位或 04 确认的落点消失 → 仍拦截",
   {i["key"] for i in res["regressions"]} == {far_assigned, near} and LC.result_code(res) == 1)
ck("逐条状态仍能与 06 历史汇总对账", all(v["ok"] for v in res["verify"].values()))
os.remove(before_assign)
res = LC.check_work(RJ, PROD_RUN, COPY_RUN, PROD_LOCKS, COPY_LOCKS)
ck("缺少 04 落点账本时保留全部告警", len(res["regressions"]) == 4 and not res["out_of_window"])

print("\n结果：%d/%d" % (sum(ok), len(ok)))
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(0 if all(ok) else 1)
