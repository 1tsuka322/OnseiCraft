"""Deterministic, source-anchored translation guards."""
import json
import re
import unicodedata
from pathlib import Path
import styleloc

_terms_path = Path(styleloc.table("context_terms.json"))
if not _terms_path.is_file():
    _terms_path = Path(__file__).resolve().parents[1] / "presets" / "context_terms.json"
TERM_MAP = json.loads(_terms_path.read_text(encoding="utf-8"))
COMPARISON_MARKS = re.compile("[✗✓✘✔]")
PAUSE_ONLY = re.compile(r"[\s.…⋯‥。、，,・〜～ー—-]+")
EAR_CONTEXT = re.compile("耳かき|耳垢|耳掻き")
EXPLICIT_ORGAN = re.compile("まんこ|マンコ|膣|陰部|陰道|小さな穴")


def guard_translation(source, translated, context=""):
    source = unicodedata.normalize("NFKC", source or "").strip()
    translated = translated or ""
    if COMPARISON_MARKS.search(translated) or (source and PAUSE_ONLY.fullmatch(source)):
        return "……"
    core = re.sub(r"[\s、。，,.!?！？…～〜ー]", "", source)
    if re.fullmatch(r"(?:こちょ)+", core):
        if core == "こちょ" and re.search("[?？]", source):
            return TERM_MAP["こちょ?"]
        count = (len(core) // len("こちょ") + 1) // 2
        return " ".join([TERM_MAP["こちょこちょ"]] * count)
    if re.fullmatch(r"(?:カリカリ|かりかり)+", core):
        return TERM_MAP["カリカリ"]
    if core == "小さな穴":
        return TERM_MAP["小さな穴"]
    if "小さな穴" in source:
        return re.sub("小小的[洞孔穴]|小孔|小洞", TERM_MAP["小さな穴"], translated)
    if core == "小さいの":
        return "小的那个"
    if EAR_CONTEXT.search(context) and "小さいの" in source and not EXPLICIT_ORGAN.search(source):
        if core == "小さいの":
            return "小的那个"
        return re.sub("小穴|阴道|陰道|阴部|陰部|私处", "小块", translated)
    return translated
