# -*- coding: utf-8 -*-
"""只读看板：把 runs/*/manifest.json 汇成一页 HTML（`runs/dashboard.html`）。

**定位**（2026-10-26 定）：项目里已经有 `scripts/review.py`（句级审阅+锁定）、
`label_pack*/index.html`（标注）、`listen_*/index.html`（盲听）这些交互页。
所以这里**不重写审阅 UI**，只做「索引 + 状态」：有哪些 run、跑到哪、门禁过没过、
产物在哪、要修的行在哪 —— 并链到已有报告。

硬约束（写死在这个文件里，改之前先想清楚）：
- **零写入**：除了输出这一个 HTML，不碰任何文件；不 import pipeline_lib（避免副作用）。
- **无 JS**：页面里不出现 `<script>`，纯静态；所有文本 `html.escape`。
- **无外部资源**：不加载 CDN/字体/图片，离线可看。
- **读不到就显示 `—`**，任何单个 run 解析失败都不许让整页崩。

用法：
  python work/pipeline/tools/dashboard.py            # → work/runs/dashboard.html
  python work/pipeline/tools/dashboard.py --out work/tmp/x.html --limit 10
"""
import argparse
import glob
import html
import json
import os
import time
from pathlib import Path
from urllib.parse import quote

# pipeline/tools/dashboard.py → 上两级才是项目根（KIKOERU_ROOT 可覆盖，便于沙箱验证）
ROOT = os.path.abspath(os.environ.get(
    "KIKOERU_ROOT",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")))
RUNS = os.environ.get("KIKOERU_RUNS", os.path.join(ROOT, "runs"))
QUEUE_LOCK = os.path.join(ROOT, "data", "tmp", "pipeline_queue", "gpu.lock")
OVERLAY = os.path.join(ROOT, "data", "repair_overlay")
KNOW = os.environ.get("KIKOERU_KNOWLEDGE", os.path.join(ROOT, "knowledge"))
KNOW_REG = os.path.join(KNOW, "registry.json")
PROPOSALS = os.path.join(KNOW, "proposals")

BADGE = {
    "ok": ("通过", "b-ok"),
    "imported": ("接管", "b-info"),
    "adopted": ("接管", "b-info"),
    "running": ("运行中", "b-run"),
    "created": ("未开始", "b-mut"),
    "incomplete": ("未完成", "b-mut"),
    "gate_failed": ("门禁未过", "b-warn"),
    "failed": ("失败", "b-bad"),
    "interrupted": ("中断", "b-pur"),
    "dry_run": ("干跑", "b-mut"),
    "partial": ("部分", "b-warn"),
}
STAGE_ORDER = ["01_asr", "02_asr_fix", "03_translate", "04_polish",
               "05_term_lock", "06_checks"]


def esc(x):
    return html.escape("" if x is None else str(x))


def read_json(p, default=None):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def human(n):
    try:
        n = float(n)
    except Exception:
        return "—"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return "%.0f %s" % (n, unit) if unit == "B" else "%.1f %s" % (n, unit)
        n /= 1024.0
    return "%.1f TB" % n


def dur(sec):
    if not sec:
        return "—"
    sec = float(sec)
    if sec < 60:
        return "%.0f 秒" % sec
    if sec < 3600:
        return "%.1f 分" % (sec / 60)
    return "%.1f 时" % (sec / 3600)


def badge(status):
    label, cls = BADGE.get(status, (status or "?", "b-mut"))
    return '<span class="badge %s">%s</span>' % (cls, esc(label))


def load_runs(limit=0):
    out = []
    for d in sorted(glob.glob(os.path.join(RUNS, "*"))):
        m = os.path.join(d, "manifest.json")
        if not os.path.exists(m):
            continue
        data = read_json(m, {})
        if not isinstance(data, dict) or not data:
            continue
        data["_dir"] = d
        out.append(data)
    out.sort(key=lambda x: x.get("created_at") or "", reverse=True)
    return out[:limit] if limit else out


def stage_cells(m):
    """阶段进度：n/m + 每个阶段的小方块。"""
    planned = m.get("planned_stages") or [s for s in STAGE_ORDER
                                          if (m.get("stages") or {}).get(s)]
    stages = m.get("stages") or {}
    done = sum(1 for s in planned
               if (stages.get(s) or {}).get("status") in ("ok", "imported"))
    blocks = []
    for s in STAGE_ORDER:
        st = stages.get(s)
        if not st:
            blocks.append('<i class="sq off" title="%s 未跑"></i>' % esc(s))
            continue
        sst = st.get("status")
        cls = {"ok": "on", "imported": "imp", "gate_failed": "warn",
               "failed": "bad", "running": "run"}.get(sst, "off")
        blocks.append('<i class="sq %s" title="%s %s"></i>'
                      % (cls, esc(s), esc(sst)))
    return "%d/%d" % (done, len(planned)), "".join(blocks)


def gate_cell(m):
    g = ((m.get("stages") or {}).get("06_checks") or {}).get("gate") or {}
    if not g:
        return "—"
    det = g.get("detail") or {}
    if not det:
        return badge("ok" if g.get("ok") else "gate_failed")
    parts = []
    for k, v in det.items():
        cls = "ok" if v.get("ok") else ("bad" if v.get("hard") else "warn")
        parts.append('<span class="g %s" title="%s %s">%s</span>'
                     % (cls, esc(k), esc(v.get("summary") or ""), esc(k)))
    return " ".join(parts)


def kv_rows(d):
    """dict → 两列小表（参数/环境这类）。"""
    if not isinstance(d, dict) or not d:
        return "—"
    items = []
    for k in sorted(d):
        v = d[k]
        if isinstance(v, (dict, list)):
            v = json.dumps(v, ensure_ascii=False)[:80]
        items.append("<code>%s=%s</code>" % (esc(k), esc(v)))
    return " ".join(items)


def report_href(path, out_dir):
    try:
        relative = os.path.relpath(path, out_dir)
    except ValueError:  # Windows: output and runs can be on different drives.
        return Path(path).resolve().as_uri()
    return quote(Path(relative).as_posix())


def run_details(m, out_dir):
    rj = m.get("project") or "?"
    stages = m.get("stages") or {}
    rows = []
    for s in STAGE_ORDER:
        st = stages.get(s)
        if not st:
            continue
        gate = st.get("gate") or {}
        rows.append(
            "<tr><td><code>%s</code></td><td>%s</td><td>%s</td><td>%s</td>"
            "<td class=mut>%s</td><td class=mut>%s</td></tr>"
            % (esc(s), badge(st.get("status")),
               esc(dur(st.get("duration_sec"))),
               "✅" if gate.get("ok") else ("❌" if gate else "—"),
               esc(st.get("cache_miss_reason") or ""),
               esc(kv_rows(st.get("env") or {}))))
    stage_tbl = ("<table class=t><thead><tr><th>阶段</th><th>状态</th><th>耗时</th>"
                 "<th>门禁</th><th>重跑原因</th><th>env</th></tr></thead><tbody>%s"
                 "</tbody></table>" % "".join(rows)) if rows else "<p class=mut>没有阶段记录</p>"

    rep = (stages.get("07_repair") or {})
    changes = rep.get("changes") or []
    rep_html = ""
    if changes:
        lis = "".join(
            "<li><code>%s</code> <span class=mut>%.2fs</span><br>"
            "<span class=old>%s</span> → <span class=new>%s</span>"
            "<br><span class=mut>%s</span></li>"
            % (esc(c.get("track", "")[:44]), float(c.get("t0") or 0),
               esc(c.get("old")), esc(c.get("new")), esc(c.get("why") or ""))
            for c in changes)
        rep_html = ("<h4>修复记录（%d 行，%s）</h4><ul class=chg>%s</ul>"
                    % (len(changes), esc(rep.get("started_at")), lis))

    pro = (stages.get("07_promote") or {}).get("extra") or {}
    pro_html = ""
    if pro:
        pro_html = ("<p class=mut>已进生产：%s（%d 个文件，改动 %d 个，备份 %s）</p>"
                    % (esc(pro.get("dest")), pro.get("files") or 0,
                       len(pro.get("changed") or []), esc(pro.get("backup"))))

    base = os.path.relpath(m["_dir"], RUNS).replace("\\", "/")
    links = [
        ("扫描报告", "%s/06_checks/scan/VIOLATIONS.md" % base),
        ("门禁明细", "%s/06_checks/gates.json" % base),
        ("manifest", "%s/manifest.json" % base),
    ]
    lk = " · ".join('<a href="%s">%s</a>' % (esc(report_href(os.path.join(RUNS, u), out_dir)), esc(t))
                    for t, u in links)
    k = m.get("knowledge_at_creation") or m.get("knowledge") or {}
    return ("<details><summary><b>%s</b> %s <span class=mut>%s / %s · %s</span>"
            "</summary><div class=box>%s%s<p class=mut>知识表 %s · 源 %s · 目录 <code>runs/%s</code></p>"
            "<p>%s</p></div></details>"
            % (esc(rj), badge(m.get("status")), esc(m.get("profile")),
               esc(m.get("run_id")), esc(m.get("note") or ""),
               stage_tbl, rep_html, esc(k.get("version")),
               esc(m.get("source") or "—"), esc(base), lk))


def overview(runs):
    from collections import Counter
    c = Counter(r.get("status") for r in runs)
    reg = read_json(KNOW_REG, {}) or {}
    lock = read_json(QUEUE_LOCK, None)
    lock_s = "空闲" if not lock else "占用（%s / pid %s）" % (lock.get("job"), lock.get("pid"))
    pend = 0
    for p in glob.glob(os.path.join(OVERLAY, "*.json")):
        for e in (read_json(p, {}) or {}).get("entries") or []:
            if e.get("status") == "pending_listen":
                pend += 1
    props = 0
    for p in glob.glob(os.path.join(PROPOSALS, "*.json")):
        if (read_json(p, {}) or {}).get("status") in ("candidate", "needs_review",
                                                     "validated"):
            props += 1
    cards = [
        ("run 总数", len(runs), "共 %d 个" % len(runs)),
        ("通过", c.get("ok", 0) + c.get("imported", 0) + c.get("adopted", 0), "ok/接管"),
        ("门禁未过", c.get("gate_failed", 0), "内容缺陷被拦"),
        ("失败/中断", c.get("failed", 0) + c.get("interrupted", 0), ""),
        ("知识表版本", esc(reg.get("current") or "—"), "%d 个快照" % len(reg.get("versions") or [])),
        ("GPU 锁", esc(lock_s), ""),
        ("待处理提案", props, "knowledge/proposals"),
        ("待听条目", pend, "repair_overlay pending_listen"),
    ]
    return "".join('<div class=card><div class=k>%s</div><div class=v>%s</div>'
                   '<div class=mut>%s</div></div>' % (esc(a), b, esc(d))
                   for a, b, d in cards)


CSS = """
*{box-sizing:border-box}
body{font-family:system-ui,"Segoe UI","Microsoft YaHei",sans-serif;background:#121524;
     color:#eef1ff;margin:0;padding:22px 26px;line-height:1.55}
h1{font-size:22px;margin:0 0 6px;color:#fff;letter-spacing:.3px}
h4{margin:14px 0 6px;font-size:13px;color:#ec6b92}
.mut{color:#8d97bd;font-size:12px}
.cards{display:flex;flex-wrap:wrap;gap:12px;margin:16px 0 20px}
.card{background:#1a1e33;border:1px solid #2e3557;border-radius:12px;padding:12px 16px;min-width:138px}
.card .k{font-size:11.5px;color:#8d97bd}
.card .v{font-size:21px;font-weight:700;color:#fff;margin:2px 0}
table.t{width:100%;border-collapse:collapse;background:#1a1e33;border:1px solid #2e3557;
        border-radius:12px;overflow:hidden;font-size:13px}
table.t th{background:#212640;text-align:left;padding:9px 11px;font-weight:600;color:#c4cbe6;
           border-bottom:1px solid #2e3557;white-space:nowrap}
table.t td{padding:8px 11px;border-bottom:1px solid #252b46;vertical-align:top}
table.t tr:last-child td{border-bottom:none}
.badge{display:inline-block;padding:2px 9px;border-radius:99px;font-size:11.5px;font-weight:600;
       border:1px solid transparent;white-space:nowrap}
.b-ok{background:rgba(74,222,160,.15);color:#4adea0;border-color:rgba(74,222,160,.35)}
.b-warn{background:rgba(251,191,36,.15);color:#fbbf24;border-color:rgba(251,191,36,.35)}
.b-bad{background:rgba(248,113,113,.15);color:#f87171;border-color:rgba(248,113,113,.35)}
.b-info{background:rgba(123,140,255,.16);color:#9aa8ff;border-color:rgba(123,140,255,.35)}
.b-run{background:rgba(236,107,146,.16);color:#f48fb1;border-color:rgba(236,107,146,.35)}
.b-pur{background:rgba(192,132,252,.16);color:#d8b4fe;border-color:rgba(192,132,252,.35)}
.b-mut{background:rgba(141,151,189,.12);color:#9aa3c7;border-color:rgba(141,151,189,.25)}
.g{font-size:11px;padding:1px 6px;border-radius:5px;border:1px solid}
.g.ok{background:rgba(74,222,160,.14);color:#4adea0;border-color:rgba(74,222,160,.32)}
.g.warn{background:rgba(251,191,36,.14);color:#fbbf24;border-color:rgba(251,191,36,.32)}
.g.bad{background:rgba(248,113,113,.14);color:#f87171;border-color:rgba(248,113,113,.32)}
.sq{display:inline-block;width:9px;height:9px;border-radius:3px;margin-right:3px;background:#2e3557}
.sq.on{background:#4adea0}.sq.imp{background:#7b8cff}.sq.warn{background:#fbbf24}
.sq.bad{background:#f87171}.sq.run{background:#ec6b92}
details{background:#1a1e33;border:1px solid #2e3557;border-radius:12px;margin:9px 0;padding:11px 15px}
summary{cursor:pointer;font-size:14px;color:#eef1ff}
summary::-webkit-details-marker{color:#ec6b92}
.box{margin-top:10px}
ul.chg{margin:6px 0;padding-left:18px;font-size:13px}
ul.chg li{margin:6px 0}
.old{color:#f87171;text-decoration:line-through}
.new{color:#4adea0}
a{color:#8da0ff;text-decoration:none}a:hover{color:#ec6b92;text-decoration:underline}
code{background:#212640;border:1px solid #2e3557;color:#c7d0f0;border-radius:4px;padding:1px 5px;font-size:12px}
.foot{margin-top:18px;color:#8d97bd;font-size:12px}
"""


def build(runs, out_dir):
    head = ("<!DOCTYPE html><html lang=zh-CN><head><meta charset=utf-8>"
            "<meta name=viewport content='width=device-width,initial-scale=1'>"
            "<title>kikoeru 管线看板</title><style>%s</style></head><body>" % CSS)
    body = ["<h1>kikoeru 管线看板</h1>",
            "<p class=mut>只读索引：数据来自 <code>runs/*/manifest.json</code>。"
            "审阅/修改请用 <code>scripts/review.py</code>（本页不写任何文件）。"
            "生成于 %s</p>" % esc(time.strftime("%Y-%m-%d %H:%M:%S")),
            "<div class=cards>%s</div>" % overview(runs)]

    rows = []
    for m in runs:
        prog, blocks = stage_cells(m)
        rows.append("<tr><td><b>%s</b><div class=mut>%s</div></td><td>%s</td>"
                    "<td>%s <span class=mut>%s</span></td><td>%s</td><td>%s</td>"
                    "<td class=mut>%s</td><td class=mut>%s</td></tr>"
                    % (esc(m.get("project")), esc(m.get("profile")),
                       badge(m.get("status")), esc(prog), blocks,
                       gate_cell(m),
                       esc((m.get("knowledge_at_creation") or {}).get("version")
                           or (m.get("knowledge") or {}).get("version") or "—"),
                       esc((m.get("created_at") or "").replace("T", " ")),
                       esc(m.get("run_id"))))
    body.append("<table class=t><thead><tr><th>作品</th><th>状态</th><th>阶段</th>"
                "<th>门禁</th><th>知识表</th><th>创建</th><th>run_id</th></tr></thead>"
                "<tbody>%s</tbody></table>" % "".join(rows))
    body.append("<h4 style='margin-top:20px'>明细（点开）</h4>")
    body.append("".join(run_details(m, out_dir) for m in runs))
    body.append("<p class=foot>本页无 JS、无外部资源；只读。"
                "要改字幕/锁定请走 <code>review.py</code>，要跑管线请走 "
                "<code>pipeline.py</code>。</p></body></html>")
    return head + "".join(body)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(RUNS, "dashboard.html"))
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()
    runs = load_runs(a.limit)
    if not runs:
        raise SystemExit("runs/ 下没有 manifest.json，先跑一次 pipeline")
    out_dir = os.path.dirname(os.path.abspath(a.out))
    html_str = build(runs, out_dir)
    os.makedirs(out_dir, exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        f.write(html_str)
    print("已生成 %s（%d 个 run，%.1f KB）"
          % (a.out, len(runs), os.path.getsize(a.out) / 1024))


if __name__ == "__main__":
    main()
