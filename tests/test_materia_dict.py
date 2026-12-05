"""M2 materia_dict 单元测试：顺序无关等价类归并代表元与禁用别称表（TRAP-22）。"""

from __future__ import annotations

import random
import tempfile
import unittest
from pathlib import Path

from herb_term_search.core.pharmacopoeia_store import PharmacopoeiaStore
from herb_term_search.materia_dict.contracts import BannedAliasNotice, MateriaEntry
from herb_term_search.materia_dict.service import MateriaDictService
from herb_term_search.script_cleaner.service import ScriptCleanerService

SAMPLE_CATALOG = Path(__file__).resolve().parents[1] / "sample_data" / "pharmacopoeia_catalog.json"


class TestMateriaDict(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = PharmacopoeiaStore(Path(self.tmp.name) / "dict.sqlite3")
        self.cleaner = ScriptCleanerService()
        self.service = MateriaDictService(store=self.store, cleaner=self.cleaner)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_equivalence_class_representative_invariant_under_shuffled_edges_trap22(self) -> None:
        # TRAP-22: 打乱同一饮片多俗名等价类输入边顺序，归并后的代表元恒定为药典正名
        entries = [
            MateriaEntry("CP001", "黄芪", "Astragali Radix", "root", "生", ("生", "蜜炙"), 9.0, 30.0),
            MateriaEntry("CP002", "白术", "Atractylodis Rhizoma", "rhizome", "麸炒", ("生", "麸炒"), 6.0, 12.0),
        ]
        base_pairs = [
            ("北芪", "绵芪"),
            ("绵芪", "黄耆"),
            ("箭芪", "北芪"),
            ("棉黄芪", "黄芪"),
            ("黄耆", "棉黄芪"),
            ("于术", "冬术"),
            ("浙术", "白朮"),
            ("白朮", "于术"),
            ("冬术", "天生术"),
        ]

        baseline = self.service.merge_aliases_in_memory(entries, base_pairs)
        rng = random.Random(20250701)
        for _ in range(12):
            shuffled = list(base_pairs)
            rng.shuffle(shuffled)
            flipped = [(b, a) if rng.random() > 0.5 else (a, b) for a, b in shuffled]
            merged = self.service.merge_aliases_in_memory(entries, flipped)
            self.assertEqual(merged, baseline)

        reps = {cls.representative: cls.members for cls in baseline}
        self.assertIn("黄芪", reps)
        self.assertIn("白术", reps)
        self.assertIn("北芪", reps["黄芪"])
        self.assertIn("于术", reps["白术"])

    def test_load_catalog_and_resolve_regional_aliases(self) -> None:
        stats = self.service.load_catalog_file(SAMPLE_CATALOG)
        self.assertGreaterEqual(stats["entries"], 10)
        self.assertGreaterEqual(stats["banned_aliases"], 3)

        lookup = self.service.lookup("黃耆")
        self.assertTrue(lookup.found)
        self.assertEqual(lookup.canonical_name, "黄芪")
        self.assertIsNotNone(lookup.entry)
        self.assertIn("北芪", lookup.equivalence_members)

    def test_transitive_alias_edge_registration_updates_state_fingerprint(self) -> None:
        self.service.load_catalog_file(SAMPLE_CATALOG)
        before_snap = self.store.get_state_snapshot()

        self.service.register_alias_pair("老北芪", "北芪", source_tag="regional_pack")
        after_snap = self.store.get_state_snapshot()

        self.assertGreater(after_snap.generation_seq, before_snap.generation_seq)
        self.assertNotEqual(after_snap.state_fingerprint, before_snap.state_fingerprint)

        lookup = self.service.lookup("老北芪")
        self.assertEqual(lookup.canonical_name, "黄芪")

    def test_banned_alias_revision_scoping(self) -> None:
        self.service.load_catalog_file(SAMPLE_CATALOG)
        self.service.upsert_banned_alias(
            BannedAliasNotice(
                alias="木通",
                reason="2025版禁用笼统木通写法",
                risk_level="HIGH",
                notice_id="CP2025-NOTICE-018",
                suggested_canonical="川木通",
                introduced_in_revision="CP-2025-R2",
            )
        )

        r1_lookup = self.service.lookup("木通", active_revision="CP-2020-R1")
        self.assertIsNone(r1_lookup.banned_notice)

        r2_lookup = self.service.lookup("木通", active_revision="CP-2025-R2")
        self.assertIsNotNone(r2_lookup.banned_notice)
        assert r2_lookup.banned_notice is not None
        self.assertEqual(r2_lookup.banned_notice.notice_id, "CP2025-NOTICE-018")

    def test_unknown_term_lookup_returns_not_found_without_error(self) -> None:
        self.service.load_catalog_file(SAMPLE_CATALOG)
        lookup = self.service.lookup("火星七星草")
        self.assertFalse(lookup.found)
        self.assertIsNone(lookup.canonical_name)
        self.assertIsNone(lookup.banned_notice)

    def test_empty_alias_pair_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.service.register_alias_pair("  ", "北芪")


if __name__ == "__main__":
    unittest.main()
