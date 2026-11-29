#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""把人工确认的 repair plan 转成行级 lock（只读 plan，写 locks）。

为什么必须转（2026-11-07）：
  `repair --apply` 改的是 05_term_lock 的产物，而 manifest 只记
  `{at, n, plan: "tmp/daily/xxx.json"}` —— **实质内容只存在 tmp 里**。
  任何一次上游重跑（改 errata / 改 glossary / 改 04 代码）都会覆盖 05，
  130 处人工修复全部消失，而 manifest 还留着一条「修过 10 行」的记录，
  看起来像修过。

  GPT 2026-11-07 B3/B4 的建议正是这条：人工确认的修复要进**行级锁**
  （05 会自动应用），并绑定原译文，内容变化时拒绝盲目重放。

lock 格式（data/style/locks/<RJ>.json）：
  "文件名.mp3.lrc|[03:51.36]": {"zh": "锁定译文", "ja": "日文锚点", "old": "原译文"}

用法：
  python work/scripts/repair_to_lock.py --dry --plan repair_RJ9000001.json
  python work/scripts/repair_to_lock.py --plan repair_RJ9000001.json --run-id <run_id>
"""
import argparse
import glob
import io
import json
import os
import re
import shutil
import sys
import time

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

HERE = os.path.dirname(os.path.abspath(__file__))
# ⚠️ 2026-11-08 修：原来多 dirname 了一层，指到 repo 根（那里没有 data/locks 也没有 tmp/daily），
# 导致「缺 plan」全报错、一条锁也没写成。与 paths.ROOT 同口径：work 才是 ROOT。
ROOT = os.path.dirname(HERE)
LOCKS = os.path.join(ROOT, "data", "locks")   # 与 lock_coverage.py 同口径（不是 data/style/locks）


def ts_key(start):
    """231.36 → [03:51.36]"""
    m, s = divmod(float(start), 60)
    return "[%02d:%05.2f]" % (int(m), s)


def read_lrc_map(path):
    """{秒(取2位): 中文} —— 用来抓「原译文」做绑定。"""
    out = {}
    if not os.path.exists(path):
        return out
    for line in io.open(path, encoding="utf-8-sig"):
        mm = re.match(r"\[(\d+):(\d+\.\d+)\](.*)", line.strip())
        if mm:
            out[round(int(mm.group(1)) * 60 + float(mm.group(2)), 2)] = mm.group(3)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--plan", action="append", required=True, help="指定包含作品号的 plan 文件（可多次）")
    ap.add_argument("--run-id", help="同一作品有多个运行目录时，明确指定要绑定的运行 ID")
    a = ap.parse_args()
    if a.run_id and len(a.plan) != 1:
        ap.error("--run-id 只适用于一个 plan")

    items = []
    for pp in a.plan:
        path = next((p for p in (pp, os.path.join(ROOT, pp)) if os.path.isfile(p)), None)
        if not path:
            ap.error("找不到 plan：%s" % pp)
        match = re.search(r"(RJ[0-9]+)", os.path.basename(path))
        if not match:
            ap.error("plan 文件名里没有作品号：%s" % os.path.basename(path))
        rj = match.group(1)
        runs = sorted(glob.glob(os.path.join(ROOT, "runs", "*_%s_production" % rj)))
        names = [os.path.basename(run) for run in runs if os.path.isdir(run)]
        if a.run_id:
            if a.run_id not in names:
                ap.error("找不到与 %s 匹配的生产运行" % rj)
            rid = a.run_id
        elif len(names) == 1:
            rid = names[0]
        else:
            ap.error("%s 的生产运行无法唯一确定，请指定 --run-id" % rj)
        items.append((path, rj, rid))

    total = 0
    for pp, rj, rid in items:
        if not os.path.exists(pp):
            print("⚠️ 缺 plan：%s" % pp)
            continue
        plan = json.load(io.open(pp, encoding="utf-8"))
        lp = os.path.join(LOCKS, rj + ".json")
        locks = {}
        if os.path.exists(lp):
            locks = json.load(io.open(lp, encoding="utf-8"))
        before = len(locks)

        # 原译文：从 04_polish 读（repair 前的样子），抓不到就留空
        d04 = os.path.join(ROOT, "runs", rid, "04_polish", rj)
        added = []
        for it in plan:
            track = it["track"]
            key = "%s|%s" % (track, ts_key(it["start"]))
            old = read_lrc_map(os.path.join(d04, track)).get(round(float(it["start"]), 2), "")
            rec = {"zh": it["zh"]}
            if it.get("ja"):
                rec["ja"] = it["ja"]
            if old:
                rec["old"] = old
            locks[key] = rec
            added.append(key)

        print("%-11s plan %2d 条 → locks %d → %d 条" % (rj, len(plan), before, len(locks)))
        total += len(added)
        if a.dry:
            for k in added[:3]:
                print("    %s  →  %s" % (k[:60], locks[k]["zh"][:30]))
            continue
        os.makedirs(LOCKS, exist_ok=True)
        if os.path.exists(lp):
            shutil.copy2(lp, "%s.bak_%s" % (lp, time.strftime("%Y%m%d")))
        json.dump(locks, io.open(lp, "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)
    print("\n合计写入 %d 条 lock%s" % (total, "（dry-run，未写盘）" if a.dry else ""))


if __name__ == "__main__":
    main()
