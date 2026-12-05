"""M4 炮制工艺抽取与受控束搜索服务门面。"""

from __future__ import annotations

from dataclasses import replace

from herb_term_search.dosage_parser.beam_decoder import (
    ControlledBeamDecoder,
    is_processing_transition_legal,
    wu_length_penalty,
)
from herb_term_search.dosage_parser.contracts import (
    BeamSearchResult,
    DosageSpec,
    ParsedPrescriptionTerm,
)
from herb_term_search.materia_dict.contracts import MateriaEntry
from herb_term_search.materia_dict.service import MateriaDictService
from herb_term_search.script_cleaner.contracts import CleanPrescriptionResult
from herb_term_search.script_cleaner.service import ScriptCleanerService


class DosageParserService:
    """结合 M1 文本清洗与 M2 药典词典执行炮制规格抽取和受控束搜索纠错。"""

    def __init__(
        self,
        cleaner: ScriptCleanerService,
        materia_dict: MateriaDictService,
        beam_width: int = 6,
        max_steps: int = 4,
        length_penalty_alpha: float = 0.7,
    ) -> None:
        self._cleaner = cleaner
        self._materia_dict = materia_dict
        self._decoder = ControlledBeamDecoder(
            beam_width=beam_width,
            max_steps=max_steps,
            length_penalty_alpha=length_penalty_alpha,
        )

    def parse_and_expand(
        self,
        raw_query: str,
        cleaned: CleanPrescriptionResult | None = None,
    ) -> BeamSearchResult:
        clean_res = cleaned or self._cleaner.clean(raw_query)
        entries = self._materia_dict.list_entries()
        eq_classes = self._materia_dict.list_equivalence_classes()
        entries_by_name = {entry.canonical_name: entry for entry in entries}
        term_to_canonical: dict[str, str] = {}
        for eq_cls in eq_classes:
            if eq_cls.representative in entries_by_name:
                for member in eq_cls.members:
                    term_to_canonical[member] = eq_cls.representative

        known_terms = set(self._materia_dict.list_known_terms()) | set(term_to_canonical.keys())
        annotation_texts = tuple(ann.text for ann in clean_res.annotations)

        parsed = self._decoder.parse_structure(
            raw_query=raw_query,
            core_text=clean_res.core_text,
            annotation_texts=annotation_texts,
            known_terms=known_terms,
        )

        # 通过 M1 精确反查 herb_stem 在原始处方字符串中的偏移切片
        if parsed.herb_stem:
            proof = self._cleaner.locate_substring(clean_res, parsed.herb_stem)
            if proof is not None:
                parsed = replace(
                    parsed,
                    stem_orig_span=(proof.orig_start, proof.orig_end),
                    stem_orig_text=proof.orig_substring,
                )

        result = self._decoder.decode(
            parsed=parsed,
            entries_by_name=entries_by_name,
            term_to_canonical=term_to_canonical,
            eq_classes=eq_classes,
        )

        # 用首位匹配饮片的药典剂量区间校验克重合规性
        if result.candidates and result.parsed.dosage and result.parsed.dosage.grams is not None:
            top_entry = entries_by_name.get(result.candidates[0].canonical_herb)
            if top_entry is not None:
                updated_dosage = self._validate_dosage_range(result.parsed.dosage, top_entry)
                updated_parsed = replace(result.parsed, dosage=updated_dosage)
                result = replace(result, parsed=updated_parsed)

        return result

    def _validate_dosage_range(self, dosage: DosageSpec, entry: MateriaEntry) -> DosageSpec:
        grams = dosage.grams
        if grams is None:
            return dosage
        if grams < entry.min_grams:
            return replace(
                dosage,
                within_pharmacopoeia_range=False,
                range_note=f"低于药典常规下限({entry.min_grams}g)",
            )
        if grams > entry.max_grams:
            return replace(
                dosage,
                within_pharmacopoeia_range=False,
                range_note=f"超出药典常规上限({entry.max_grams}g)",
            )
        return replace(
            dosage,
            within_pharmacopoeia_range=True,
            range_note=f"在药典常用范围[{entry.min_grams}g, {entry.max_grams}g]内",
        )

    def check_transition_legality(self, entry: MateriaEntry, method: str) -> tuple[bool, str]:
        return is_processing_transition_legal(entry, method)

    def compute_length_penalty(self, length: int) -> float:
        return wu_length_penalty(length, self._decoder.length_penalty_alpha)
