"""M1 script_cleaner 单元测试：繁简异体清洗与精确字符 Offset 还原（TRAP-45）。"""

from __future__ import annotations

import unittest

from herb_term_search.script_cleaner.service import ScriptCleanerService


class TestScriptCleaner(unittest.TestCase):
    def setUp(self) -> None:
        self.cleaner = ScriptCleanerService()

    def test_traditional_and_variant_normalization_preserves_exact_slice_trap45(self) -> None:
        # TRAP-45: 含全角空格、零宽字符、异体字黃耆与全角克重的处方词保字符级 Offset 还原
        raw = "\u3000蜜炙黃耆\u200b　１５ｇ（先煎）"
        res = self.cleaner.clean(raw)

        self.assertEqual(res.core_text, "蜜炙黄芪 15g")
        self.assertEqual(res.removed_invisible_count, 1)
        self.assertGreaterEqual(res.variant_replacements, 2)
        self.assertGreaterEqual(res.fullwidth_conversions, 4)

        proof = self.cleaner.locate_substring(res, "黄芪")
        self.assertIsNotNone(proof)
        assert proof is not None
        self.assertEqual(proof.orig_substring, "黃耆")
        self.assertEqual(raw[proof.orig_start : proof.orig_end], "黃耆")

        dose_proof = self.cleaner.locate_substring(res, "15g")
        self.assertIsNotNone(dose_proof)
        assert dose_proof is not None
        self.assertEqual(raw[dose_proof.orig_start : dose_proof.orig_end], "１５ｇ")

    def test_compat_multi_char_unit_expansion_offset_alignment_trap45(self) -> None:
        # TRAP-45: 单字符兼容单位 ㎎ 展开为 2 字符 mg 时，反向切片仍精确落回原 1 字符区间
        raw = "炙甘草 500㎎【包煎】"
        res = self.cleaner.clean(raw)
        self.assertEqual(res.core_text, "炙甘草 500mg")

        unit_proof = self.cleaner.locate_substring(res, "mg")
        self.assertIsNotNone(unit_proof)
        assert unit_proof is not None
        self.assertEqual(unit_proof.orig_substring, "㎎")
        self.assertEqual(unit_proof.orig_end - unit_proof.orig_start, 1)
        self.assertEqual(raw[unit_proof.orig_start : unit_proof.orig_end], "㎎")

    def test_multiple_bracket_annotations_extracted_with_exact_spans(self) -> None:
        raw = "煅五花龍骨（先煎）[打碎] 20g【另煎】"
        res = self.cleaner.clean(raw)

        self.assertEqual(res.core_text, "煅五花龙骨 20g")
        self.assertEqual([a.text for a in res.annotations], ["先煎", "打碎", "另煎"])
        for ann in res.annotations:
            self.assertEqual(raw[ann.orig_start : ann.orig_end], ann.raw_text)

    def test_punctuation_and_annotations_only_yields_empty_core(self) -> None:
        raw = "  （先煎）？！  \u200b"
        res = self.cleaner.clean(raw)
        self.assertEqual(res.core_text, "")
        self.assertEqual(len(res.annotations), 1)
        self.assertEqual(res.annotations[0].text, "先煎")

    def test_invalid_slice_range_raises_value_error(self) -> None:
        res = self.cleaner.clean("白朮 12g")
        with self.assertRaises(ValueError):
            self.cleaner.slice_back(res, -1, 2)
        with self.assertRaises(ValueError):
            self.cleaner.slice_back(res, 0, len(res.core_text) + 5)

    def test_batch_clean_and_normalize_term(self) -> None:
        batch = self.cleaner.batch_clean(["麩炒白朮 12g", "酒炒當歸 10g"])
        self.assertEqual([item.core_text for item in batch], ["麸炒白术 12g", "酒炒当归 10g"])
        self.assertEqual(self.cleaner.normalize_term("　川黃蘗　"), "川黄柏")


if __name__ == "__main__":
    unittest.main()
