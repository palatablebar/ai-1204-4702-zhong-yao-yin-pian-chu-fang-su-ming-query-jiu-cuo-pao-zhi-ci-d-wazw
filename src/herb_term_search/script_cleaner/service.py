"""M1 处方文本清洗服务门面。"""

from __future__ import annotations

from herb_term_search.script_cleaner.contracts import (
    CleanPrescriptionResult,
    OffsetSliceProof,
)
from herb_term_search.script_cleaner.normalizer import PrescriptionOffsetNormalizer


class ScriptCleanerService:
    """对外暴露的处方繁简/异体/全半角清洗与字符 Offset 还原服务。"""

    def __init__(self, extra_variant_map: dict[str, str] | None = None) -> None:
        self._normalizer = PrescriptionOffsetNormalizer(extra_variant_map=extra_variant_map)

    def clean(self, raw_query: str) -> CleanPrescriptionResult:
        return self._normalizer.normalize(raw_query)

    def normalize_term(self, term: str) -> str:
        cleaned = self._normalizer.normalize(term)
        return cleaned.core_text.replace(" ", "")

    def slice_back(
        self,
        result: CleanPrescriptionResult,
        clean_start: int,
        clean_end: int,
    ) -> OffsetSliceProof:
        return self._normalizer.map_core_span_to_raw(result, clean_start, clean_end)

    def locate_substring(
        self,
        result: CleanPrescriptionResult,
        substring: str,
    ) -> OffsetSliceProof | None:
        if not substring:
            return None
        idx = result.core_text.find(substring)
        if idx < 0:
            compact = result.core_text.replace(" ", "")
            c_idx = compact.find(substring)
            if c_idx < 0:
                return None
            # 将去空格索引映射回 core_text 索引
            non_space_positions = [
                pos for pos, ch in enumerate(result.core_text) if ch != " "
            ]
            start_pos = non_space_positions[c_idx]
            end_pos = non_space_positions[c_idx + len(substring) - 1] + 1
            return self.slice_back(result, start_pos, end_pos)
        return self.slice_back(result, idx, idx + len(substring))

    def batch_clean(self, raw_queries: list[str]) -> list[CleanPrescriptionResult]:
        return [self.clean(q) for q in raw_queries]
