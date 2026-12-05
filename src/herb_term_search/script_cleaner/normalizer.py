"""繁简/异体字/全半角字符流转换器与精确 Offset 切片映射引擎（TRAP-45）。"""

from __future__ import annotations

import unicodedata

from herb_term_search.script_cleaner.contracts import (
    AnnotationSpan,
    CharOffsetSpan,
    CleanPrescriptionResult,
    OffsetSliceProof,
)

# 中药饮片高频繁体与药典异体字映射表（全部为真实繁/异体 -> 规范简体单字映射，1-to-1 保偏移）
TCM_VARIANT_CHAR_MAP: dict[str, str] = {
    "黃": "黄",
    "耆": "芪",
    "茋": "芪",
    "當": "当",
    "歸": "归",
    "朮": "术",
    "術": "术",
    "麩": "麸",
    "麥": "麦",
    "龍": "龙",
    "蠣": "蛎",
    "藥": "药",
    "薑": "姜",
    "乾": "干",
    "製": "制",
    "鹽": "盐",
    "煆": "煅",
    "棗": "枣",
    "黨": "党",
    "參": "参",
    "蔘": "参",
    "陳": "陈",
    "連": "连",
    "翹": "翘",
    "蒼": "苍",
    "瀉": "泻",
    "澤": "泽",
    "紅": "红",
    "銀": "银",
    "廣": "广",
    "關": "关",
    "蘗": "柏",
    "檗": "柏",
    "貝": "贝",
    "錢": "钱",
    "兩": "两",
    "雙": "双",
    "蘇": "苏",
    "葉": "叶",
    "實": "实",
    "殼": "壳",
    "於": "于",
    "綿": "绵",
    "漢": "汉",
    "順": "顺",
    "華": "华",
    "細": "细",
    "頭": "头",
    "遠": "远",
    "雞": "鸡",
    "鬱": "郁",
    "靈": "灵",
    "鉤": "钩",
    "龜": "龟",
    "鱉": "鳖",
    "蟲": "虫",
    "蘆": "芦",
    "薈": "荟",
    "蘭": "兰",
    "蓮": "莲",
    "鬚": "须",
    "膠": "胶",
    "梔": "栀",
    "檳": "槟",
    "萊": "莱",
    "蘿": "萝",
    "車": "车",
    "豬": "猪",
    "劉": "刘",
    "馬": "马",
    "鈴": "铃",
    "獨": "独",
    "風": "风",
    "荊": "荆",
    "蟬": "蝉",
    "蛻": "蜕",
    "飄": "飘",
    "烏": "乌",
    "鎖": "锁",
    "陽": "阳",
    "蓯": "苁",
    "補": "补",
    "續": "续",
    "斷": "断",
    "懷": "怀",
    "沒": "没",
    "稜": "棱",
    "內": "内",
    "麴": "曲",
    "穀": "谷",
    "蔞": "蒌",
    "瀝": "沥",
    "藶": "苈",
    "決": "决",
    "硃": "朱",
    "歡": "欢",
    "飴": "饴",
    "絲": "丝",
    "貞": "贞",
    "訶": "诃",
    "荳": "豆",
    "餘": "余",
    "糧": "粮",
    "罌": "罂",
    "櫻": "樱",
    "賊": "贼",
    "已": "己",
}

# 多字符兼容扩张表（如 ㎎ -> mg），精确保持原始单字符区间 [i, i+1)
COMPAT_UNIT_EXPANSIONS: dict[str, str] = {
    "㎎": "mg",
    "㎏": "kg",
    "㎍": "ug",
    "㎖": "ml",
    "℃": "C",
    "㎝": "cm",
}

BRACKET_PAIRS: dict[str, tuple[str, str]] = {
    "(": (")", "round_ascii"),
    "（": ("）", "round_fullwidth"),
    "[": ("]", "square_ascii"),
    "【": ("】", "lenticular_cjk"),
    "〔": ("〕", "tortoise_cjk"),
}

INVISIBLE_CHARS: frozenset[str] = frozenset(
    {
        "\u200b",
        "\u200c",
        "\u200d",
        "\u2060",
        "\ufeff",
        "\u00ad",
    }
)

TRAILING_NOISE_CHARS: frozenset[str] = frozenset("，,。.;；:：!！?？、~～·•/\\|")


class PrescriptionOffsetNormalizer:
    """单趟字符级转换器，保持清洗串到原始处方串的精确 Offset 映射。"""

    def __init__(self, extra_variant_map: dict[str, str] | None = None) -> None:
        self._variant_map = dict(TCM_VARIANT_CHAR_MAP)
        if extra_variant_map:
            self._variant_map.update(extra_variant_map)

    def normalize(self, raw_text: str) -> CleanPrescriptionResult:
        if not isinstance(raw_text, str):
            raw_text = str(raw_text)

        full_chars: list[str] = []
        full_offsets: list[CharOffsetSpan] = []
        removed_invisible = 0
        variant_count = 0
        fullwidth_count = 0

        for idx, ch in enumerate(raw_text):
            if ch in INVISIBLE_CHARS or unicodedata.category(ch) == "Cf":
                removed_invisible += 1
                continue

            orig_start, orig_end = idx, idx + 1

            if ch in COMPAT_UNIT_EXPANSIONS:
                expanded = COMPAT_UNIT_EXPANSIONS[ch]
                clean_start = len(full_chars)
                for sub_ch in expanded:
                    full_chars.append(sub_ch)
                clean_end = len(full_chars)
                full_offsets.append(
                    CharOffsetSpan(
                        clean_start=clean_start,
                        clean_end=clean_end,
                        orig_start=orig_start,
                        orig_end=orig_end,
                        transform_kind="compat_expand",
                    )
                )
                fullwidth_count += 1
                continue

            if ch == "\u3000" or ch.isspace():
                normalized_ch = " "
                kind = "fullwidth_space" if ch == "\u3000" else "whitespace"
                if ch == "\u3000":
                    fullwidth_count += 1
                clean_start = len(full_chars)
                full_chars.append(normalized_ch)
                full_offsets.append(
                    CharOffsetSpan(
                        clean_start=clean_start,
                        clean_end=clean_start + 1,
                        orig_start=orig_start,
                        orig_end=orig_end,
                        transform_kind=kind,
                    )
                )
                continue

            mapped = self._variant_map.get(ch)
            if mapped is not None and mapped != ch:
                variant_count += 1
                clean_start = len(full_chars)
                full_chars.append(mapped)
                full_offsets.append(
                    CharOffsetSpan(
                        clean_start=clean_start,
                        clean_end=clean_start + 1,
                        orig_start=orig_start,
                        orig_end=orig_end,
                        transform_kind="tcm_variant",
                    )
                )
                continue

            if ch in BRACKET_PAIRS or ch in {v[0] for v in BRACKET_PAIRS.values()}:
                clean_start = len(full_chars)
                full_chars.append(ch)
                full_offsets.append(
                    CharOffsetSpan(
                        clean_start=clean_start,
                        clean_end=clean_start + 1,
                        orig_start=orig_start,
                        orig_end=orig_end,
                        transform_kind="bracket_keep",
                    )
                )
                continue

            nfkc = unicodedata.normalize("NFKC", ch)
            if nfkc != ch:
                fullwidth_count += 1
                kind = "nfkc_fullwidth"
            else:
                kind = "identity"
            clean_start = len(full_chars)
            for sub_ch in nfkc:
                full_chars.append(sub_ch)
            clean_end = len(full_chars)
            full_offsets.append(
                CharOffsetSpan(
                    clean_start=clean_start,
                    clean_end=clean_end,
                    orig_start=orig_start,
                    orig_end=orig_end,
                    transform_kind=kind,
                )
            )

        normalized_full = "".join(full_chars)
        annotations, stripped_chars, stripped_spans = self._extract_annotations_and_core(
            raw_text, full_chars, full_offsets
        )
        core_text, core_offsets = self._collapse_whitespace_and_trim(
            stripped_chars, stripped_spans
        )

        return CleanPrescriptionResult(
            raw_text=raw_text,
            normalized_full=normalized_full,
            core_text=core_text,
            full_offsets=tuple(full_offsets),
            core_offsets=tuple(core_offsets),
            annotations=tuple(annotations),
            removed_invisible_count=removed_invisible,
            variant_replacements=variant_count,
            fullwidth_conversions=fullwidth_count,
        )

    def _char_index_to_orig_bounds(
        self, full_offsets: list[CharOffsetSpan], total_len: int
    ) -> list[tuple[int, int, str]]:
        char_bounds: list[tuple[int, int, str]] = [(0, 0, "identity")] * total_len
        for span in full_offsets:
            for pos in range(span.clean_start, span.clean_end):
                char_bounds[pos] = (span.orig_start, span.orig_end, span.transform_kind)
        return char_bounds

    def _extract_annotations_and_core(
        self,
        raw_text: str,
        full_chars: list[str],
        full_offsets: list[CharOffsetSpan],
    ) -> tuple[list[AnnotationSpan], list[str], list[tuple[int, int, str]]]:
        char_bounds = self._char_index_to_orig_bounds(full_offsets, len(full_chars))
        annotations: list[AnnotationSpan] = []
        core_chars: list[str] = []
        core_bounds: list[tuple[int, int, str]] = []

        idx = 0
        total = len(full_chars)
        while idx < total:
            ch = full_chars[idx]
            if ch in BRACKET_PAIRS:
                close_ch, style = BRACKET_PAIRS[ch]
                end_idx = -1
                for scan in range(idx + 1, total):
                    if full_chars[scan] == close_ch:
                        end_idx = scan
                        break
                if end_idx != -1:
                    inner_text = "".join(full_chars[idx + 1 : end_idx]).strip()
                    orig_start = char_bounds[idx][0]
                    orig_end = char_bounds[end_idx][1]
                    annotations.append(
                        AnnotationSpan(
                            text=inner_text,
                            raw_text=raw_text[orig_start:orig_end],
                            orig_start=orig_start,
                            orig_end=orig_end,
                            bracket_style=style,
                        )
                    )
                    idx = end_idx + 1
                    continue
            if ch not in TRAILING_NOISE_CHARS:
                core_chars.append(ch)
                core_bounds.append(char_bounds[idx])
            idx += 1

        return annotations, core_chars, core_bounds

    def _collapse_whitespace_and_trim(
        self,
        chars: list[str],
        bounds: list[tuple[int, int, str]],
    ) -> tuple[str, list[CharOffsetSpan]]:
        out_chars: list[str] = []
        out_spans: list[CharOffsetSpan] = []
        prev_space = True

        for ch, (orig_s, orig_e, kind) in zip(chars, bounds):
            if ch == " ":
                if prev_space:
                    continue
                prev_space = True
            else:
                prev_space = False
            c_idx = len(out_chars)
            out_chars.append(ch)
            out_spans.append(
                CharOffsetSpan(
                    clean_start=c_idx,
                    clean_end=c_idx + 1,
                    orig_start=orig_s,
                    orig_end=orig_e,
                    transform_kind=kind,
                )
            )

        while out_chars and out_chars[-1] == " ":
            out_chars.pop()
            out_spans.pop()

        return "".join(out_chars), out_spans

    def map_core_span_to_raw(
        self,
        result: CleanPrescriptionResult,
        clean_start: int,
        clean_end: int,
    ) -> OffsetSliceProof:
        if clean_start < 0 or clean_end > len(result.core_text) or clean_start > clean_end:
            raise ValueError(
                f"Invalid core span [{clean_start}, {clean_end}) for length {len(result.core_text)}"
            )
        if clean_start == clean_end:
            return OffsetSliceProof(
                clean_start=clean_start,
                clean_end=clean_end,
                clean_substring="",
                orig_start=0,
                orig_end=0,
                orig_substring="",
            )

        matched_spans = [
            sp
            for sp in result.core_offsets
            if sp.clean_end > clean_start and sp.clean_start < clean_end
        ]
        if not matched_spans:
            return OffsetSliceProof(
                clean_start=clean_start,
                clean_end=clean_end,
                clean_substring=result.core_text[clean_start:clean_end],
                orig_start=0,
                orig_end=0,
                orig_substring="",
            )

        orig_start = min(sp.orig_start for sp in matched_spans)
        orig_end = max(sp.orig_end for sp in matched_spans)
        return OffsetSliceProof(
            clean_start=clean_start,
            clean_end=clean_end,
            clean_substring=result.core_text[clean_start:clean_end],
            orig_start=orig_start,
            orig_end=orig_end,
            orig_substring=result.raw_text[orig_start:orig_end],
        )
