"""炮制工艺与克重联合抽取 + 受控束搜索纠错解码器（TRAP-49）。"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from herb_term_search.dosage_parser.contracts import (
    BeamCandidate,
    BeamSearchResult,
    DosageSpec,
    ParsedPrescriptionTerm,
)
from herb_term_search.materia_dict.contracts import AliasEquivalenceClass, MateriaEntry

# 按长度降序排列的炮制工艺前缀映射（避免单字前缀截断双字工艺）
METHOD_ALIAS_LIST: tuple[tuple[str, str], ...] = (
    ("麦麸炒", "麸炒"),
    ("麸炒", "麸炒"),
    ("蜜炙", "蜜炙"),
    ("蜜炒", "蜜炙"),
    ("酒炙", "酒炙"),
    ("酒炒", "酒炙"),
    ("酒制", "酒炙"),
    ("酒洗", "酒炙"),
    ("醋炙", "醋炙"),
    ("醋炒", "醋炙"),
    ("醋制", "醋炙"),
    ("盐炙", "盐炙"),
    ("盐炒", "盐炙"),
    ("盐制", "盐炙"),
    ("清炒", "炒"),
    ("炒制", "炒"),
    ("炒炭", "炭"),
    ("炒焦", "炭"),
    ("明煅", "煅"),
    ("煅制", "煅"),
    ("蒸制", "制"),
    ("炮制", "制"),
    ("生用", "生"),
    ("净制", "生"),
    ("炙用", "蜜炙"),
    ("生", "生"),
    ("炒", "炒"),
    ("炙", "蜜炙"),
    ("煅", "煅"),
    ("制", "制"),
    ("熟", "制"),
    ("炭", "炭"),
    ("焦", "炭"),
)

# 炮制工艺可适用的药材基原部位集合（用于非法工艺转移硬掩码）
METHOD_ALLOWED_PARTS: dict[str, frozenset[str]] = {
    "生": frozenset({"root", "rhizome", "bark", "flower", "leaf", "fruit", "seed", "mineral", "shell", "resin", "whole_herb"}),
    "炒": frozenset({"root", "rhizome", "seed", "fruit", "bark", "flower"}),
    "麸炒": frozenset({"root", "rhizome", "fruit"}),
    "蜜炙": frozenset({"root", "rhizome", "bark", "leaf"}),
    "酒炙": frozenset({"root", "rhizome", "bark", "fruit"}),
    "醋炙": frozenset({"root", "rhizome", "resin", "shell"}),
    "盐炙": frozenset({"root", "rhizome", "bark", "seed"}),
    "煅": frozenset({"mineral", "shell"}),
    "制": frozenset({"root", "rhizome", "toxic_root"}),
    "炭": frozenset({"root", "rhizome", "flower", "fruit", "bark"}),
}

UNIT_TO_GRAMS: dict[str, float] = {
    "g": 1.0,
    "G": 1.0,
    "克": 1.0,
    "公克": 1.0,
    "mg": 0.001,
    "毫克": 0.001,
    "kg": 1000.0,
    "公斤": 1000.0,
    "钱": 3.125,
    "两": 31.25,
    "分": 0.3125,
}

# 饮片高频形近/音近错别字双向纠错表
CONFUSABLE_CHAR_EDITS: dict[str, tuple[tuple[str, float], ...]] = {
    "奇": (("芪", -0.45),),
    "艺": (("芪", -0.55),),
    "木": (("术", -0.50),),
    "未": (("术", -0.55),),
    "白": (("百", -0.65),),
    "百": (("白", -0.65),),
    "己": (("已", -0.35),),
    "已": (("己", -0.35),),
    "归": (("龟", -0.75),),
    "柏": (("白", -0.60),),
    "柴": (("紫", -0.70),),
    "薄": (("蒲", -0.65),),
    "附": (("府", -0.65), ("符", -0.65)),
    "府": (("附", -0.45),),
    "符": (("附", -0.45),),
    "芪": (("耆", -0.30),),
    "术": (("木", -0.60),),
    "甘": (("干", -0.55),),
    "干": (("甘", -0.55),),
}

DOSAGE_RE = re.compile(
    r"(?P<qty>\d+(?:\.\d+)?)\s*(?P<unit>kg|mg|g|G|公克|毫克|公斤|克|钱|两|分)\b"
)

DECOCTING_KEYWORDS: tuple[str, ...] = (
    "先煎",
    "后下",
    "包煎",
    "另煎",
    "烊化",
    "冲服",
    "打碎",
    "研末",
    "捣碎",
)


def wu_length_penalty(length: int, alpha: float = 0.7) -> float:
    """Wu 长度归一化因子 ((5 + L) / 6)^alpha，消除短串偏向。"""
    effective_len = max(1, length)
    return ((5.0 + float(effective_len)) / 6.0) ** alpha


def levenshtein_distance(left: str, right: str) -> int:
    if left == right:
        return 0
    if not left:
        return len(right)
    if not right:
        return len(left)
    prev = list(range(len(right) + 1))
    for i, ch_l in enumerate(left, 1):
        curr = [i]
        for j, ch_r in enumerate(right, 1):
            cost = 0 if ch_l == ch_r else 1
            curr.append(min(curr[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


def is_processing_transition_legal(entry: MateriaEntry, method: str) -> tuple[bool, str]:
    """检查目标炮制工艺对指定饮片是否合法，返回 (是否合法, 掩码原因)。"""
    if not method:
        return True, ""
    if method == "生" and entry.toxic_raw:
        return False, f"MASK_TOXIC_RAW:{entry.canonical_name}:生"
    allowed_parts = METHOD_ALLOWED_PARTS.get(method)
    if allowed_parts is not None and entry.plant_part not in allowed_parts:
        return False, f"MASK_ILLEGAL_PART:{entry.canonical_name}({entry.plant_part}):{method}"
    if entry.allowed_methods and method not in entry.allowed_methods:
        return False, f"MASK_DISALLOWED_METHOD:{entry.canonical_name}:{method}"
    return True, ""


@dataclass(frozen=True)
class _BeamState:
    term: str
    method: str
    raw_score: float
    edits: int
    path: tuple[str, ...]
    visited_terms: frozenset[str]


class ControlledBeamDecoder:
    """受控束搜索解码器：带长度归一化、非法工艺转移硬掩码与编辑环阻断。"""

    def __init__(
        self,
        beam_width: int = 6,
        max_steps: int = 4,
        length_penalty_alpha: float = 0.7,
    ) -> None:
        self.beam_width = max(1, beam_width)
        self.max_steps = max(1, max_steps)
        self.length_penalty_alpha = length_penalty_alpha

    def parse_structure(
        self,
        raw_query: str,
        core_text: str,
        annotation_texts: tuple[str, ...],
        known_terms: set[str],
    ) -> ParsedPrescriptionTerm:
        decocting: list[str] = []
        for ann in annotation_texts:
            for kw in DECOCTING_KEYWORDS:
                if kw in ann and kw not in decocting:
                    decocting.append(kw)

        working = core_text
        dosage_spec: DosageSpec | None = None
        match = DOSAGE_RE.search(working)
        if match:
            qty = float(match.group("qty"))
            unit = match.group("unit")
            grams = round(qty * UNIT_TO_GRAMS[unit], 4)
            dosage_spec = DosageSpec(
                raw_expression=match.group(0),
                quantity=qty,
                unit=unit,
                grams=grams,
            )
            working = (working[: match.start()] + " " + working[match.end() :]).strip()

        for kw in DECOCTING_KEYWORDS:
            if kw in working:
                if kw not in decocting:
                    decocting.append(kw)
                working = working.replace(kw, " ").strip()

        compact = re.sub(r"\s+", "", working)
        extracted_methods: list[str] = []
        raw_tokens: list[str] = []
        repeated_collapsed = False

        # 若整词本身已是已知饮片或已知禁用词（如“生附子”“熟地”“炙草”），不强行拆掉前缀
        # 除非存在重复工艺前缀（如“炒炒白术”）
        guard_iterations = 0
        while compact and guard_iterations < 4:
            guard_iterations += 1
            if compact in known_terms and not self._has_repeated_method_prefix(compact):
                break
            matched_alias = None
            for alias_prefix, canonical_method in METHOD_ALIAS_LIST:
                if compact.startswith(alias_prefix) and len(compact) > len(alias_prefix):
                    remainder = compact[len(alias_prefix) :]
                    # 防止把“生地”“熟地”误拆成单字“地”
                    if len(remainder) == 1 and remainder not in known_terms:
                        continue
                    matched_alias = (alias_prefix, canonical_method)
                    break
            if matched_alias is None:
                break
            prefix_str, method_label = matched_alias
            raw_tokens.append(prefix_str)
            if extracted_methods and extracted_methods[-1] == method_label:
                repeated_collapsed = True
            else:
                extracted_methods.append(method_label)
            compact = compact[len(prefix_str) :]

        final_method = extracted_methods[0] if extracted_methods else ""
        if len(extracted_methods) > 1:
            repeated_collapsed = True

        return ParsedPrescriptionTerm(
            raw_query=raw_query,
            core_text=core_text,
            extracted_method=final_method,
            raw_method_tokens=tuple(raw_tokens),
            herb_stem=compact,
            dosage=dosage_spec,
            decocting_notes=tuple(decocting),
            repeated_prefix_collapsed=repeated_collapsed,
        )

    def _has_repeated_method_prefix(self, text: str) -> bool:
        for alias_prefix, _ in METHOD_ALIAS_LIST:
            if text.startswith(alias_prefix + alias_prefix):
                return True
        return False

    def decode(
        self,
        parsed: ParsedPrescriptionTerm,
        entries_by_name: dict[str, MateriaEntry],
        term_to_canonical: dict[str, str],
        eq_classes: list[AliasEquivalenceClass],
    ) -> BeamSearchResult:
        stem = parsed.herb_stem
        if not stem:
            return BeamSearchResult(
                parsed=parsed,
                candidates=(),
                masked_transitions=(),
                cycles_blocked=1 if parsed.repeated_prefix_collapsed else 0,
                expanded_states=0,
            )

        requested_method = parsed.extracted_method
        masked_transitions: list[str] = []
        cycles_blocked = 1 if parsed.repeated_prefix_collapsed else 0
        expanded_states = 0

        # 束搜索展开：从原始 stem 经受控形近/音近替换与词典近邻扩展
        beam: list[_BeamState] = [
            _BeamState(
                term=stem,
                method=requested_method,
                raw_score=0.0,
                edits=0,
                path=(f"INIT:{stem}",),
                visited_terms=frozenset({stem}),
            )
        ]
        explored_best: dict[str, _BeamState] = {stem: beam[0]}
        known_terms = sorted(term_to_canonical.keys())

        for _step in range(min(self.max_steps, 3)):
            next_beam: list[_BeamState] = []
            for state in beam:
                expanded_states += 1
                # 1) 混淆字符替换转移
                for pos, ch in enumerate(state.term):
                    for repl_ch, delta_score in CONFUSABLE_CHAR_EDITS.get(ch, ()):
                        cand_term = state.term[:pos] + repl_ch + state.term[pos + 1 :]
                        if cand_term in state.visited_terms:
                            cycles_blocked += 1
                            continue
                        new_score = state.raw_score + delta_score
                        new_state = _BeamState(
                            term=cand_term,
                            method=state.method,
                            raw_score=new_score,
                            edits=state.edits + 1,
                            path=state.path + (f"SUB:{ch}->{repl_ch}:{cand_term}",),
                            visited_terms=state.visited_terms | {cand_term},
                        )
                        prev = explored_best.get(cand_term)
                        if prev is None or new_state.raw_score > prev.raw_score:
                            explored_best[cand_term] = new_state
                            next_beam.append(new_state)

                # 2) 单字增删或子串前缀匹配词典词条
                if state.edits < 2:
                    for dict_term in known_terms:
                        if dict_term in state.visited_terms:
                            if dict_term == state.term:
                                continue
                            cycles_blocked += 1
                            continue
                        if abs(len(dict_term) - len(state.term)) > 1:
                            continue
                        dist = levenshtein_distance(state.term, dict_term)
                        if dist == 1 and len(state.term) >= 2:
                            new_score = state.raw_score - 1.15
                            new_state = _BeamState(
                                term=dict_term,
                                method=state.method,
                                raw_score=new_score,
                                edits=state.edits + 1,
                                path=state.path + (f"EDIT1:{state.term}->{dict_term}",),
                                visited_terms=state.visited_terms | {dict_term},
                            )
                            prev = explored_best.get(dict_term)
                            if prev is None or new_state.raw_score > prev.raw_score:
                                explored_best[dict_term] = new_state
                                next_beam.append(new_state)

            if not next_beam:
                break
            next_beam.sort(
                key=lambda s: s.raw_score / wu_length_penalty(len(s.term), self.length_penalty_alpha),
                reverse=True,
            )
            beam = next_beam[: self.beam_width]

        # 汇总候选并施加炮制工艺合法性硬掩码 + Wu 长度归一化
        best_by_key: dict[tuple[str, str], BeamCandidate] = {}
        for term_str, state in explored_best.items():
            canonical = term_to_canonical.get(term_str)
            if canonical is None:
                continue
            entry = entries_by_name.get(canonical)
            if entry is None:
                continue

            # 精确命中基础分 + 完整炮制词串长度特征分
            base_match_logit = 6.0 if state.edits == 0 else max(1.0, 5.2 + state.raw_score)
            chosen_method = requested_method or entry.default_method
            method_corrected = False

            legal, mask_reason = is_processing_transition_legal(entry, chosen_method)
            if not legal:
                masked_transitions.append(mask_reason)
                # 对非法工艺施加 -inf 硬掩码后，退化生成一条受控纠偏候选（使用该饮片药典默认合法工艺）
                chosen_method = entry.default_method
                method_corrected = True
                base_match_logit -= 1.6

            if requested_method and not method_corrected and requested_method == chosen_method:
                base_match_logit += 0.85

            surface_len = len(chosen_method) + len(canonical)
            lp = wu_length_penalty(surface_len, self.length_penalty_alpha)
            normalized_score = base_match_logit / lp
            if not math.isfinite(normalized_score):
                continue

            candidate = BeamCandidate(
                canonical_herb=canonical,
                herb_code=entry.herb_code,
                processing_method=chosen_method,
                matched_term=term_str,
                raw_logit=base_match_logit,
                normalized_score=normalized_score,
                length_penalty=lp,
                edit_distance=state.edits,
                transition_path=state.path + (f"METHOD:{chosen_method}",),
                method_corrected=method_corrected,
            )
            key = (canonical, chosen_method)
            existing = best_by_key.get(key)
            if existing is None or candidate.normalized_score > existing.normalized_score:
                best_by_key[key] = candidate

        ranked = sorted(
            best_by_key.values(),
            key=lambda item: (-item.normalized_score, item.edit_distance, item.herb_code, item.processing_method),
        )[: self.beam_width]

        return BeamSearchResult(
            parsed=parsed,
            candidates=tuple(ranked),
            masked_transitions=tuple(sorted(set(masked_transitions))),
            cycles_blocked=cycles_blocked,
            expanded_states=expanded_states,
        )
