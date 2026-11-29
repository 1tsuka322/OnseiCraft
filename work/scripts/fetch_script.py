# -*- coding: utf-8 -*-
"""从显式配置的兼容源读取作品台本，支持 PDF 与按轨 TXT。

只选取 Kikoeru 音轨树中其他文件里的 PDF 与文件名包含台本标识的 TXT。
竖排 PDF 由同目录的 extract_script.py 转换为文本。

示例：python fetch_script.py RJ9000001 --api-base https://api.example.com
可用 ONSEICRAFT_API_BASE 和 ONSEICRAFT_SOURCE_TOKEN 设置源地址及可选凭据。
"""
import os
import re
import sys
sys.stdout.reconfigure(encoding="utf-8")
import json
import glob
import argparse
import shutil
import subprocess
import tempfile
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import rootloc

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(rootloc.ROOT, "app"))
from studio.daily_picks import PicksError, parse_origin, parse_token  # noqa: E402

SCRIPT_WORD = re.compile(r"台本|セリフ|せりふ|script|シナリオ", re.I)
# ⚠️ 2026-10-19 新踩：部分作品把台本**按语言**各放一份
# （`05_別言語(Multilingual)/英語_English` / `簡体字` / `繁体字`），
# 而日文原件在 `03_台本`。不过滤的话会一次下 25 个 PDF、提取出 3 种语言的正文，
# 拿去和日文 ASR 对齐 → 全段不匹配、被当「演出指示」整段丢掉。
NONJA_DIR = re.compile(r"英語|English|簡体|简体|繁体|繁體|中文|中国語|韓国|Korean|"
                       r"別言語|Multilingual", re.I)


def split_lang(items):
    """按路径把台本分成 (日文候选, 非日文候选)。路径里出现「台本」的优先算日文。"""
    ja, other = [], []
    for it in items:
        p = it[2] if len(it) > 2 else ""
        (other if NONJA_DIR.search(p) else ja).append(it)
    return ja, other



class _HTTPSRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parts = urlsplit(newurl)
        if parts.scheme != "https" or req.has_header("Authorization") or parts.username is not None:
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_source(url, api, token):
    parts = urlsplit(url)
    try:
        origin = parse_origin(f"{parts.scheme}://{parts.netloc}")
    except PicksError:
        raise ValueError("源返回了无效或非 HTTPS 的资源地址。") from None
    headers = {"User-Agent": "OnseiCraft Script Fetch"}
    if token and origin == api:
        headers["Authorization"] = "Bearer " + token
    return build_opener(_HTTPSRedirect()).open(Request(url, headers=headers), timeout=40)


def walk_tracks(rows, path=()):
    for row in rows:
        if row.get("type") == "folder":
            yield from walk_tracks(row.get("children") or [], (*path, row.get("title") or ""))
        else:
            yield row, path


def find_scripts(api, token, wid):
    """返回 (pdfs, txts)：[(title, url, path)]。"""
    with open_source(f"{api}/api/tracks/{wid}", api, token) as response:
        tr = json.load(response)
    pdfs, txts = [], []
    for n, _p in walk_tracks(tr):
        t = n.get("type")
        ti = (n.get("title") or "").replace("\\", "/").rsplit("/", 1)[-1]
        url = n.get("mediaDownloadUrl") or ""
        if not url:
            continue
        lo = ti.lower()
        path = "/".join(_p)
        if t == "other" and lo.endswith(".pdf"):
            pdfs.append((ti, url, path))
        elif t == "text" and lo.endswith(".txt") and SCRIPT_WORD.search(ti):
            txts.append((ti, url, path))
    return pdfs, txts


def fetch(api, token, url, dst):
    if os.path.exists(dst) and os.path.getsize(dst) > 0:
        return os.path.getsize(dst)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = None
    try:
        with open_source(url, api, token) as response, tempfile.NamedTemporaryFile(
                dir=os.path.dirname(dst), delete=False) as output:
            tmp = output.name
            shutil.copyfileobj(response, output)
        os.replace(tmp, dst)
        return os.path.getsize(dst)
    except (OSError, ValueError):
        return 0
    finally:
        if tmp and os.path.exists(tmp):
            os.remove(tmp)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("rj", help="RJ 号，可带前导零")
    ap.add_argument("--api-base", default=os.environ.get("ONSEICRAFT_API_BASE", ""), help="外部 API 的 HTTPS 地址")
    ap.add_argument("--draft-root", default="")
    ap.add_argument("--force", action="store_true", help="已有提取结果也重做")
    a = ap.parse_args()
    if not a.api_base:
        ap.error("请通过 --api-base 或 ONSEICRAFT_API_BASE 指定外部源。")
    try:
        api = parse_origin(a.api_base)
        token = parse_token(os.environ.get("ONSEICRAFT_SOURCE_TOKEN", ""))
    except PicksError as exc:
        ap.error(str(exc))

    m = re.match(r"^(?:RJ)?0*(\d+)$", a.rj.strip(), re.I)
    if not m:
        raise SystemExit("RJ 号格式不对：%s" % a.rj)
    wid = int(m.group(1))
    # ⚠️ 不能 `RJ%07d`：RJ 号有 6/7/8 位（RJ9000013 / RJ80000081 / RJ01234567），
    #    补零会把 6 位的写成 RJ80000082，台本落到一个**不存在的作品目录**，
    #    后面 script_align 找不到 ASR（实测 2026-10-19）。
    rj = "RJ%d" % wid

    draft_root = a.draft_root or rootloc.DRAFT
    out_dir = os.path.join(draft_root, rj, "script")
    os.makedirs(out_dir, exist_ok=True)

    try:
        pdfs, txts = find_scripts(api, token, wid)
    except (URLError, ValueError, TypeError) as exc:
        raise SystemExit(f"无法读取外部源的台本目录：{exc}") from None
    print("%s：PDF 台本 %d 个 / txt 台本 %d 个" % (rj, len(pdfs), len(txts)))
    if not pdfs and not txts:
        print("→ 该作品**没有台本**，走正常 ASR 流程")
        return 1

    # 多语言台本：只取日文那份（没有日文才退回全部，并明确警告）
    pdfs_ja, pdfs_other = split_lang(pdfs)
    txts_ja, txts_other = split_lang(txts)
    if pdfs_other or txts_other:
        print("   ⚠️ 跳过非日文台本 %d 个（%s…）"
              % (len(pdfs_other) + len(txts_other),
                 ((pdfs_other + txts_other)[0][2] or "")[:28]))
    if pdfs_ja or txts_ja:
        pdfs, txts = pdfs_ja, txts_ja
    else:
        print("   ⚠️ 没找到日文目录的台本，退回全部（对齐很可能失败）")

    # 逐轨 txt 先落地（它们已经是纯文本，最省事）
    for ti, url, _path in txts:
        dst = os.path.join(out_dir, ti)
        sz = fetch(api, token, url, dst)
        print("  txt  %-34s %7d B" % (ti[:34], sz))

    # PDF 提取成 txt（同名 .txt）
    for ti, url, _path in pdfs:
        pdf_dst = os.path.join(out_dir, ti)
        sz = fetch(api, token, url, pdf_dst)
        print("  pdf  %-34s %7d B" % (ti[:34], sz))
        if sz <= 0:
            continue
        out_txt = os.path.join(out_dir, os.path.splitext(ti)[0] + ".extracted.txt")
        if os.path.exists(out_txt) and not a.force:
            print("       已有提取结果，跳过")
            continue
        r = subprocess.run([sys.executable, os.path.join(HERE, "extract_script.py"),
                            pdf_dst, "--out", out_txt], capture_output=True, text=True)
        if r.returncode == 0:
            print("       → %s" % os.path.basename(out_txt))
        else:
            print("       提取失败：%s" % (r.stderr or "")[-160:])

    got = glob.glob(os.path.join(out_dir, "*.txt"))
    print("\n台本就绪：%s（%d 个 txt）" % (out_dir, len(got)))
    print("下一步：python script_align.py %s <asr_dir> <asr_dir>" % out_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
