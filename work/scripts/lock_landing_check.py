# -*- coding: utf-8 -*-
"""锁迁移的**逐条**落地回归：同一部作品，迁移前 vs 迁移后，哪条锁从落地退化了。

## 为什么需要它（2026-11-16）

`06_checks/lock_coverage.json` 只给**汇总**：`landed / missing / misplaced` 三个数。
迁移可以一边把 A 条从 missing 变 landed、一边把 B 条从 landed 变 missing，**汇总一个数都不动**。
真实案例 RJ80000010：

```
生产： landed 77 / missing 12 / misplaced 7
副本： landed 77 / missing 12 / misplaced 7      ← 汇总完全相同
逐条： 生产 missing 的是  【Track03】…mp3|[19:30.28]
       副本 missing 的是  【Track03】…mp3.lrc|[19:30.28]
```

机制（`polish.apply_lock`）：一条锁只落到**一个显示行**，落完即 `recs.pop()` 消费。
迁移把一条**本来被别名顶掉、不生效**的锁挪到同一 cue 里的另一个时间点，于是这个 cue
里同时有两条活跃锁，而它只切出**一个**显示行 —— 先到的那条拿走，另一条永远留在
`recs` 里没人消费 → 06 判 `missing`。

## 口径

逐条状态**完全复用** `lock_coverage` 的口径（`squash` / `track_lines` / `TOL=3.0` /
`retired` 跳过），只是**不截断**（`audit_one` 的 `*_detail` 上限 200 条，历史报告会缺）。
`verify_against()` 会拿本文件的计数去对 06 的 `rows[0]`，**对不上就报错**，防止两份口径漂移。
对于旧版仅报错位的锁，若所有中文命中都在迁移时间窗之外，且生产 04 未记录该锁落到显示行，
回归报告将它列入 `out_of_window` 供复核。06 的汇总口径沿用同轨文本审计。

## 用法

    # 单部：迁移前 run（生产）vs 迁移后 run（副本）
    python work/scripts/lock_landing_check.py --rj RJ80000010 \\
        --prod-run work/runs/20261028-203424_RJ80000010_production \\
        --copy-run <batch>/work/runs/20261028-203424_RJ80000010_production \\
        --copy-locks <batch>/work/data/locks

    # 带上迁移映射，把「谁把谁挤掉」也说出来
    python work/scripts/lock_landing_check.py --rj RJ80000010 ... --plan <batch>/plan.json

退出码：0 = 对账通过；1 = 有退化或迁移未落地；2 = 基线缺失或无法对账。
"""
import argparse
import io
import json
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from lock_coverage import squash, track_lines, parse_ts  # noqa: E402
from lock_realign import MAX_MOVE  # noqa: E402
import rootloc  # noqa: E402

TOL = 3.0        # 与 lock_coverage.audit_one 的 TOL 同值：锁文允许的时间漂移
RETIRED = ("retired", "review_required")
# 状态好坏排序：只关心「变差」，同级的来回不算
RANK = {"landed": 3, "misplaced": 2, "missing": 1, "no_anchor": 1,
        "unreadable": 1, "retired": 1, "gone": 0}


def states(rj, lrc_dir, locks_path):
    """逐条锁状态（**不截断**）：`{原键: landed/misplaced/missing/no_anchor/unreadable/retired}`。"""
    return _snapshot(lrc_dir, locks_path)[0]


def _snapshot(lrc_dir, locks_path):
    with io.open(locks_path, encoding="utf-8-sig") as file:
        d = json.load(file)
    if not isinstance(d, dict):
        raise ValueError("锁文件顶层不是对象：%s" % locks_path)
    out, offsets, cache = {}, {}, {}
    for k, v in d.items():
        if "|" not in k:
            continue
        if isinstance(v, dict) and (v.get("status") or "") in RETIRED:
            out[k] = "retired"
            continue
        fn, ts = k.split("|", 1)
        if fn.lower().endswith(".lrc"):
            fn = fn[:-4]
        zh = (v.get("zh") if isinstance(v, dict) else str(v)) or ""
        ja = (v.get("ja") or "") if isinstance(v, dict) else ""
        z = squash(zh)
        if not z:
            out[k] = "unreadable"
            continue
        if fn not in cache:
            cache[fn] = track_lines(lrc_dir, fn)
        lines = cache[fn]
        if lines is None:
            out[k] = "unreadable"
            continue
        hit = [t for t, line in lines if z in line]
        if not hit:
            out[k] = "missing" if ja.strip() else "no_anchor"
            continue
        lt = parse_ts(ts)
        distance = min(abs(t - lt) for t in hit) if lt is not None else 0.0
        if distance <= TOL:
            out[k] = "landed"
        else:
            out[k] = "misplaced"
            offsets[k] = distance
    return out, offsets


def counts(st):
    """与 `lock_coverage.audit_one` 的 total 口径一致：retired 不计入。"""
    c = dict(total=0, landed=0, misplaced=0, missing=0, no_anchor=0, unreadable=0)
    for k, v in st.items():
        if v == "retired":
            continue
        c["total"] += 1
        c[v] += 1
    return c


def verify_against(st, cov_json, rj=None):
    """用 06 同一作品的汇总核对逐条计数。"""
    if not cov_json or not os.path.exists(cov_json):
        return None
    try:
        with io.open(cov_json, encoding="utf-8-sig") as file:
            report = json.load(file)
        rows = report.get("rows") if isinstance(report, dict) else None
        matches = [row for row in (rows or []) if isinstance(row, dict)
                   and (rj is None or row.get("rj") == rj)]
        if len(matches) != 1:
            return {"ok": False, "mismatch": ["rows"]}
    except (OSError, ValueError, TypeError) as exc:
        return {"ok": False, "mismatch": ["report"], "error": str(exc)}
    row = matches[0]
    mine = counts(st)
    bad = [k for k in ("total", "landed", "misplaced", "missing", "no_anchor", "unreadable")
           if row.get(k) != mine[k]]
    return {"ok": not bad, "mismatch": bad,
            "mine": mine, "report": dict((k, row.get(k)) for k in
                                         ("total", "landed", "misplaced", "missing",
                                          "no_anchor", "unreadable"))}


def regressions(before, after, moved=None):
    """`before` 里落地/错位的锁，在 `after` 里变差 → 退化。

    `moved`: {原键: 新键}。迁移过的键按新键另行核对（旧键在 `after` 里已经不存在），
    这里跳过它们，只查**没被迁移**的锁有没有被殃及。

    ⚠️ 键**整个消失**（`after` 里没有）不算退化，见 `vanished()`：`apply_plan` 只会
    删掉它自己迁移过的键，所以「没迁移却消失了」一定是副本锁文件与生产不同步
    （批次副本是批次开始时的快照，生产后来可能又加过锁），不是迁移造成的。
    """
    moved = moved or {}
    out = []
    for k, was in sorted(before.items()):
        if was not in ("landed", "misplaced"):
            continue
        if k in moved:
            continue
        now = after.get(k)
        if now is None:
            continue
        if RANK.get(now, 0) < RANK[was]:
            out.append({"key": k, "was": was, "now": now})
    return out


def vanished(before, after, moved=None):
    """生产有、副本没有、又不是迁移改名来的键 → 批次副本与生产不同步（基线漂移）。"""
    moved = moved or {}
    targets = set(moved.values())
    return sorted(k for k in before
                  if k not in after and k not in moved and k not in targets)


def moved_map_from_plan(plan_path, rj=None):
    """从计划里取 {原键: 新键}（只取 move；reanchor 的键没变，走普通核对）。"""
    d = json.load(io.open(plan_path, encoding="utf-8"))
    out = {}
    for w in d.get("works") or []:
        if rj and w.get("rj") != rj:
            continue
        for it in w.get("items") or []:
            if it.get("result") == "move" and it.get("new_key"):
                out[it["old_key"]] = it["new_key"]
    return out


def load_assign(run_dir, rj):
    """04 的锁落点账本 → {规范化键(fn|ts): record}。没有就返回 None。"""
    p = os.path.join(run_dir, "04_polish", rj, "_lock_assign.json")
    if not os.path.exists(p):
        return None
    return (json.load(io.open(p, encoding="utf-8")) or {}).get("records") or {}


def _assign_key(key):
    """锁键 → 04 账本里的键：`.mp3.lrc|[t]` 与 `.mp3|[t]` 在 04 眼里是同一个（`fn` 已去 `.lrc`）。"""
    fn, ts = key.split("|", 1) if "|" in key else (key, "")
    if fn.lower().endswith(".lrc"):
        fn = fn[:-4]
    return "%s|%s" % (fn, ts)


def cue_contention(assign):
    """列出每轨同一 cue 中未获显示行的锁，以及已获得显示行的锁。"""
    by_cue = {}
    for key, rec in (assign or {}).items():
        cue = rec.get("cue")
        if cue is not None:
            by_cue.setdefault((key.split("|", 1)[0], cue), []).append((key, rec.get("row_ts")))
    out = {}
    for (_, cue), entries in by_cue.items():
        winners = [{"key": key, "row_ts": ts} for key, ts in entries if ts is not None]
        if winners:
            for key, ts in entries:
                if ts is None:
                    out[key] = {"cue": cue, "winners": winners}
    return out


def diagnose(bad_key, copy_assign, moved, contention):
    """解释一条退化的锁：它被分配到了哪个 cue、有没有落到行、被谁抢先。"""
    rec = (copy_assign or {}).get(_assign_key(bad_key))
    if rec is None:
        return {"why": "04 没有给这条锁分配 cue（整轨无落点或歧义）"}
    cue = rec.get("cue")
    info = {"cue": cue, "row_ts": rec.get("row_ts"), "how": rec.get("how"),
            "lock_ts": rec.get("lock_ts")}
    if rec.get("row_ts") is None:
        winners = contention.get(_assign_key(bad_key), {}).get("winners", [])
        moved_sources = {_assign_key(new): (old, new) for old, new in (moved or {}).items()}
        rivals = [{"old_key": moved_sources[w["key"]][0], "new_key": moved_sources[w["key"]][1],
                   "row_ts": w["row_ts"]} for w in winners if w["key"] in moved_sources]
        if rivals:
            info["why"] = ("分配到 cue #%s 但没落到任何显示行；同 cue 里 %d 条迁移锁拿到了行"
                           % (cue, len(rivals)))
            info["evicted_by"] = rivals
        else:
            info["why"] = ("分配到 cue #%s 但没落到任何显示行；同 cue 里没有迁移锁，"
                           "可能是显示行数不够" % cue)
    else:
        info["why"] = "04 写到 %.2fs，需检查 05 的译文及时间归属" % rec["row_ts"]
    return info


def check_work(rj, prod_run, copy_run, prod_locks, copy_locks, moved=None):
    """一部作品的完整核对，返回可直接塞进验收 JSON 的结果。"""
    res = {"rj": rj, "prod_run": prod_run, "copy_run": copy_run}
    for tag, run in (("prod", prod_run), ("copy", copy_run)):
        if not run or not os.path.isdir(run):
            res.setdefault("errors", []).append("%s run 不存在：%s" % (tag, run))
        elif not os.path.isdir(os.path.join(run, "05_term_lock", rj)):
            res.setdefault("errors", []).append("%s 缺少 05 成品目录：%s" % (tag, run))
    if res.get("errors"):
        return res

    try:
        prod_st, prod_offsets = _snapshot(os.path.join(prod_run, "05_term_lock", rj),
                                         os.path.join(prod_locks, rj + ".json"))
        copy_st = states(rj, os.path.join(copy_run, "05_term_lock", rj),
                         os.path.join(copy_locks, rj + ".json"))
    except (OSError, ValueError) as exc:
        res["errors"] = [str(exc)]
        return res
    res["counts"] = {"prod": counts(prod_st), "copy": counts(copy_st)}
    res["verify"] = {
        "prod": verify_against(prod_st, os.path.join(prod_run, "06_checks", "lock_coverage.json"), rj),
        "copy": verify_against(copy_st, os.path.join(copy_run, "06_checks", "lock_coverage.json"), rj),
    }
    prod_assign = load_assign(prod_run, rj)
    bad, out_of_window = [], []
    for item in regressions(prod_st, copy_st, moved):
        key = item["key"]
        distance = prod_offsets.get(key)
        if (distance is not None and distance > MAX_MOVE and prod_assign
                and (prod_assign.get(_assign_key(key)) or {}).get("row_ts") is None):
            out_of_window.append(dict(item, nearest_distance_sec=round(distance, 2)))
        else:
            bad.append(item)
    res["out_of_window"] = out_of_window
    res["vanished"] = vanished(prod_st, copy_st, moved)
    moved = moved or {}
    expected = (prod_st.keys() - moved.keys()) | set(moved.values())
    res["unexpected_keys"] = sorted(copy_st.keys() - expected)
    res["moves_not_landed"] = [
        {"old_key": old, "new_key": new, "state": copy_st.get(new, "gone")}
        for old, new in moved.items() if old in prod_st and copy_st.get(new) != "landed"
    ]
    copy_assign = load_assign(copy_run, rj)
    res["contention"] = cue_contention(copy_assign)
    for b in bad:
        b["track"] = b["key"].split("|", 1)[0]
        b["diag"] = diagnose(b["key"], copy_assign, moved, res["contention"])
    res["regressions"] = bad
    res["moved"] = dict(moved)
    return res


def result_code(res):
    """对账证据不足时返回 2，证据有效但有退化或迁移未落地时返回 1。"""
    if res.get("errors") or res["vanished"] or res["unexpected_keys"]:
        return 2
    if any(not v or not v["ok"] for v in res["verify"].values()):
        return 2
    return int(bool(res["regressions"] or res["moves_not_landed"]))


def print_report(res):
    print("=" * 78)
    print("作品 %s" % res["rj"])
    print("  生产 %s" % res.get("prod_run"))
    print("  副本 %s" % res.get("copy_run"))
    if res.get("errors"):
        for e in res["errors"]:
            print("  ⚠️ %s" % e)
        return
    for tag in ("prod", "copy"):
        c = res["counts"][tag]
        v = res["verify"][tag]
        line = ("  %-4s 落地 %3d / 错位 %2d / 缺失 %3d / 无锚 %3d / 不可读 %d（总 %d）"
                % (tag, c["landed"], c["misplaced"], c["missing"], c["no_anchor"],
                   c["unreadable"], c["total"]))
        if v is None:
            line += "  ⚠️ 缺少 06 覆盖报告"
        elif not v["ok"]:
            line += "  ⚠️ 与 06 报告不一致：%s" % v["mismatch"]
        print(line)
    if res.get("vanished"):
        print("  ⚠️ 副本少 %d 个预期保留的键：%s"
              % (len(res["vanished"]), " / ".join(res["vanished"][:3])))
    if res["unexpected_keys"]:
        print("  ⚠️ 副本多出 %d 个计划外的键：%s"
              % (len(res["unexpected_keys"]), " / ".join(res["unexpected_keys"][:3])))
    for move in res["moves_not_landed"]:
        print("  ❌ 迁移未落地：%(old_key)s → %(new_key)s（%(state)s）" % move)
    contention = res["contention"]
    if contention:
        print("  04 同轨同 cue 已分配但未获显示行：%d 条（含既有争用，详见 JSON）" % len(contention))
    for item in res["out_of_window"]:
        print("  ℹ️ %s 最近同轨文本相距 %.2fs，生产 04 无显示行记录"
              % (item["key"], item["nearest_distance_sec"]))
    bad = res.get("regressions") or []
    if not bad:
        if result_code(res) == 0:
            print("  ✅ 逐条落地对账通过")
        return
    print("  ❌ %d 条锁退化：" % len(bad))
    for b in bad:
        d = b.get("diag") or {}
        print("     %s  %s → %s" % (b["key"], b["was"], b["now"]))
        print("        轨名：%s" % b["track"])
        print("        原因：%s" % d.get("why"))
        for r in d.get("evicted_by") or []:
            print("        原键 %s → 目标行时间 %.2fs（迁移后落在 %s）"
                  % (r["old_key"], r["row_ts"], r["new_key"].split("|")[-1]))


def batch(batch_dir, plan_path="", prod_runs="", prod_locks="", copy_locks=""):
    """整批核对：`<batch>/work/runs/*_production` ↔ 生产同名 run。

    批次目录就是 `review_realign_batch_*.py` 建的那个沙箱（`work/runs` + `work/data/locks`）。
    """
    import glob
    import re
    prod_runs = prod_runs or os.path.join(rootloc.ROOT, "runs")
    prod_locks = prod_locks or os.path.join(rootloc.DATA, "locks")
    copy_locks = copy_locks or os.path.join(batch_dir, "work", "data", "locks")
    out = []
    for d in sorted(glob.glob(os.path.join(batch_dir, "work", "runs", "*_production"))):
        rid = os.path.basename(d)
        m = re.search(r"_(RJ\d+)_", rid)
        if not m:
            continue
        rj = m.group(1)
        p = os.path.join(prod_runs, rid)
        if not os.path.isdir(p):
            out.append({"rj": rj, "prod_run": p, "copy_run": d,
                        "errors": ["生产没有同名 run：%s" % rid]})
            continue
        moved = moved_map_from_plan(plan_path, rj) if plan_path else {}
        out.append(check_work(rj, p, d, prod_locks, copy_locks, moved))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="锁迁移的逐条落地回归（迁移前 vs 迁移后）")
    ap.add_argument("--rj", default="", help="单部作品；与 --batch 二选一")
    ap.add_argument("--batch", default="", help="批次沙箱目录（含 work/runs 与 work/data/locks）")
    ap.add_argument("--prod-run", default="", help="迁移前的 run（生产）")
    ap.add_argument("--copy-run", default="", help="迁移后的 run（副本）")
    ap.add_argument("--prod-locks", default=rootloc.DATA + "/locks")
    ap.add_argument("--copy-locks", default="", help="副本的锁目录（默认同 --prod-locks）")
    ap.add_argument("--plan", default="", help="迁移计划 json（取 原键→新键 映射）")
    ap.add_argument("--json", default="", help="把结果写成 json")
    a = ap.parse_args(argv)

    if a.batch:
        results = batch(a.batch, a.plan, prod_runs="", prod_locks=a.prod_locks,
                        copy_locks=a.copy_locks)
    elif a.rj and a.prod_run and a.copy_run:
        moved = moved_map_from_plan(a.plan, a.rj) if a.plan else {}
        results = [check_work(a.rj, a.prod_run, a.copy_run, a.prod_locks,
                              a.copy_locks or a.prod_locks, moved)]
    else:
        sys.stderr.write("要么给 --rj/--prod-run/--copy-run，要么给 --batch\n")
        return 2

    nbad = 0
    for res in results:
        print_report(res)
        nbad += len(res.get("regressions") or [])
    drift = [r["rj"] for r in results if result_code(r) == 2]
    if drift:
        print("\n⚠️ 这些作品无法完成基线对账：%s"
              % " ".join(drift))
    print("\n合计：%d 部，逐条退化 %d 条" % (len(results), nbad))
    if a.json:
        with io.open(a.json, "w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False, indent=1)
        print("结果写入 %s" % a.json)
    if not results:
        print("⚠️ 批次没有可比较的 run")
    return max((result_code(r) for r in results), default=2)


if __name__ == "__main__":
    raise SystemExit(main())
