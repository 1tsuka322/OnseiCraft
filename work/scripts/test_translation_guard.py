"""Regression tests for source-anchored v3.7 output guards."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from translation_guard import guard_translation

ROOT = Path(__file__).resolve().parents[1]


class TranslationGuardTests(unittest.TestCase):
    def test_source_anchored_cases(self):
        cases = [
            ("……", "我讨厌这样", "", "……"),
            ("…", "任意脑补", "", "……"),
            ("...", "错误内容", "", "……"),
            ("普通台词", "「A」✗「B」✓「C」", "", "……"),
            ("普通台词", "A✘B✔", "", "……"),
            ("こちょこちょ", "……", "", "挠痒痒"),
            ("こちょこちょこちょ", "……", "", "挠痒痒 挠痒痒"),
            ("こちょ?", "小洞", "", "痒吗？"),
            ("こちょ？", "……", "", "痒吗？"),
            ("カリカリ", "耳屎", "耳かき", "沙沙……"),
            ("カリカリー", "耳屎", "耳垢", "沙沙……"),
            ("小さな穴", "小小的洞", "", "小穴"),
            ("小さな穴がある", "有个小小的洞", "", "有个小穴"),
            ("小さいの", "小穴", "", "小的那个"),
            ("小さいのが取れた", "取出小穴了", "耳かき 耳垢", "取出小块了"),
            ("小さいのが取れた", "小的取出来了", "", "小的取出来了"),
            ("まんこの小さいの", "小穴", "耳かき", "小穴"),
            ("カリカリしたパン", "酥脆的面包", "", "酥脆的面包"),
            ("どうしたの？", "怎么了？", "", "怎么了？"),
            ("普通台词", "正常内容", "", "正常内容"),
        ]
        for source, translated, context, expected in cases:
            with self.subTest(source=source, translated=translated):
                self.assertEqual(guard_translation(source, translated, context), expected)

    def test_check_gate_blocks_marks(self):
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder) / "fixture.lrc"
            env = dict(os.environ, PYTHONUTF8="1", KIKOERU_STYLE=str(ROOT / "presets"))
            for text, expected in (("正常字幕", 0), ("A✗B✓C", 1), ("A✘B✔C", 1)):
                p.write_text("[00:00.00]" + text + "\n", encoding="utf-8")
                result = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/check.py"), folder],
                                        env=env, capture_output=True, text=True, encoding="utf-8")
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                if expected:
                    self.assertIn("格式泄漏", result.stdout)

    def test_polish_normal_entrypoint(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ("asr", "draft", "out"):
                (root / name).mkdir()
            fixtures = [
                ("pause", "……", "A✗B✓C", "……"),
                ("tickle", "こちょこちょこちょ", "……", "挠痒痒 挠痒痒"),
                ("scratch", "カリカリー", "耳屎", "沙沙……"),
                ("small", "小さいの", "小穴", "小的那个"),
            ]
            for name, source, translated, expected in fixtures:
                data = {"source": name + ".wav", "duration": 2,
                        "segments": [{"start": 0, "end": 1.5, "text": source}]}
                (root / "asr" / (name + ".wav.json")).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                (root / "draft" / (name + ".wav.lrc")).write_text("[00:00.00]" + translated + "\n", encoding="utf-8")
            env = dict(os.environ, PYTHONUTF8="1", KIKOERU_ROOT=str(ROOT),
                       KIKOERU_STYLE=str(ROOT / "presets"), KIKOERU_NO_LOCKS="1", KIKOERU_CUE_PIPELINE="1")
            result = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/polish.py"),
                                     str(root / "asr"), str(root / "draft"), str(root / "out"),
                                     "--cleanup-only"], env=env, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            for name, source, translated, expected in fixtures:
                text = (root / "out" / (name + ".wav.lrc")).read_text(encoding="utf-8")
                self.assertIn(expected, text)
                self.assertNotRegex(text, "[✗✓✘✔]")


if __name__ == "__main__":
    unittest.main()